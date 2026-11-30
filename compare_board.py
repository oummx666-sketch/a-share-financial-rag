# -*- coding: utf-8 -*-
"""
compare_board.py — P4-C 横向对比看板模块

红线约束：
1. 数据唯一来源：financial.db（只读连接 mode=ro），严禁另建手工数字。
2. 严禁将 NULL 当作 0 参与绘图、排名或行业均值计算；缺失字段显式标注“—”及缺失名单。
3. 明确披露口径：2026Q3 前三季度报告期数据（ROE 未年化）；净利率由 net_profit_yi / revenue_yi * 100 现场计算。
4. 兼容 Python 3.12 + pandas 3.0.6 + plotly 7.2.0 + streamlit 1.67.0。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import router


@dataclass(frozen=True)
class MetricSpec:
    key: str
    label: str
    unit: str
    is_primary: bool
    note: str = ""


# 指标元数据定义（前 4 项为核心主榜，后 5 项为库内可扩展只读指标）
METRICS: Dict[str, MetricSpec] = {
    "revenue_yi": MetricSpec("revenue_yi", "营业收入", "亿元", True, "2026 前三季度累计"),
    "net_profit_yi": MetricSpec("net_profit_yi", "归母净利润", "亿元", True, "2026 前三季度累计"),
    "roe": MetricSpec("roe", "净资产收益率 (ROE)", "%", True, "报告期 ROE（前三季度未年化）"),
    "net_margin": MetricSpec(
        "net_margin",
        "净利率（现算）",
        "%",
        True,
        "归母净利润 ÷ 营业收入 × 100%；东方财富受证券收入口径列示影响偏高",
    ),
    "total_assets_yi": MetricSpec("total_assets_yi", "总资产", "亿元", False, "2026Q3 期末"),
    "deducted_profit_yi": MetricSpec("deducted_profit_yi", "扣非净利润", "亿元", False, "部分公司未披露，缺失留 NULL"),
    "cashflow_yi": MetricSpec("cashflow_yi", "经营活动现金流净额", "亿元", False, "部分公司未披露，缺失留 NULL"),
    "revenue_yoy": MetricSpec("revenue_yoy", "营收同比增速", "%", False, "部分公司口径未确认，缺失留 NULL"),
    "net_profit_yoy": MetricSpec("net_profit_yoy", "归母净利同比增速", "%", False, "部分公司口径未确认，缺失留 NULL"),
}

PRIMARY_METRIC_KEYS = ["revenue_yi", "net_profit_yi", "roe", "net_margin"]
ALL_METRIC_KEYS = list(METRICS.keys())

# 配色统一：正值蓝、负值红（个股榜与行业榜共用，避免同页两套色系）
COLOR_POS = "#2E6F9E"
COLOR_NEG = "#D9534F"

# compute_industry_summary 空结果时返回的列，保证下游 dropna(subset=["mean"]) 不会 KeyError
_INDUSTRY_COLUMNS = ["industry", "label", "total_n", "valid_n", "mean", "max_company", "min_company"]


def _connect_readonly() -> sqlite3.Connection:
    """复用 router.DB_PATH，强制以只读 URI 模式打开 financial.db"""
    db_uri = f"file:{router.DB_PATH}?mode=ro"
    return sqlite3.connect(db_uri, uri=True)


def load_financial_data_raw() -> pd.DataFrame:
    """从 financial.db 只读读取 company_financials 全表并现场计算净利率（不修改原库）"""
    query = """
        SELECT
            code,
            name,
            industry,
            period,
            revenue_yi,
            revenue_yoy,
            net_profit_yi,
            net_profit_yoy,
            deducted_profit_yi,
            cashflow_yi,
            total_assets_yi,
            roe
        FROM company_financials
        ORDER BY code ASC
    """
    conn = _connect_readonly()
    try:
        df = pd.read_sql_query(query, conn)
    finally:
        conn.close()

    # 显式转数值，确保任何 SQLite NULL 保持为 NaN，绝不填 0
    num_cols = [
        "revenue_yi", "revenue_yoy", "net_profit_yi", "net_profit_yoy",
        "deducted_profit_yi", "cashflow_yi", "total_assets_yi", "roe",
    ]
    for col in num_cols:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    # 现场计算净利率：仅当 revenue_yi 非空且 != 0 且 net_profit_yi 非空时计算，其余严格保留 NaN
    valid_margin = df["revenue_yi"].notna() & (df["revenue_yi"] != 0) & df["net_profit_yi"].notna()
    df["net_margin"] = np.where(
        valid_margin,
        df["net_profit_yi"] * 100.0 / df["revenue_yi"],
        np.nan,
    )
    return df


@st.cache_data(ttl=1800, show_spinner=False)
def load_financial_data() -> pd.DataFrame:
    return load_financial_data_raw()


def compute_missing_audit(df: pd.DataFrame) -> pd.DataFrame:
    """统计每个指标的有效家数、缺失家数与具体缺失公司名单"""
    rows = []
    total = len(df)
    for key in ALL_METRIC_KEYS:
        spec = METRICS[key]
        missing_mask = df[key].isna()
        missing_names = df.loc[missing_mask, "name"].tolist()
        valid_cnt = int((~missing_mask).sum())
        miss_cnt = int(missing_mask.sum())
        rows.append({
            "指标": f"{spec.label} ({spec.unit})",
            "字段名": key,
            "有效家数": f"{valid_cnt}/{total}",
            "缺失家数": miss_cnt,
            "缺失公司名单": "、".join(missing_names) if missing_names else "无",
            "口径备注": spec.note,
        })
    return pd.DataFrame(rows)


def build_ranking_figure(
    df: pd.DataFrame,
    metric_key: str,
) -> Tuple[go.Figure, List[str], int]:
    """
    构建单指标横向排行图（正值蓝色、负值红色）。
    严格剔除 NULL 行，返回 (Figure, 缺失公司名单, 有效样本数)。
    """
    spec = METRICS[metric_key]
    missing_names = df.loc[df[metric_key].isna(), "name"].tolist()
    plot_df = df.dropna(subset=[metric_key]).copy()
    plot_df = plot_df.sort_values(by=metric_key, ascending=True)  # 水平柱状图从下到上递增，最大值在最顶

    colors = [COLOR_NEG if v < 0 else COLOR_POS for v in plot_df[metric_key]]
    text_labels = [f"{v:,.2f}" for v in plot_df[metric_key]]

    fig = go.Figure(
        go.Bar(
            x=plot_df[metric_key],
            y=plot_df["name"],
            orientation="h",
            marker_color=colors,
            text=text_labels,
            textposition="outside",
            customdata=plot_df[["code", "industry", "period"]],
            hovertemplate=(
                "<b>%{y}</b> (%{customdata[0]})<br>"
                "行业：%{customdata[1]}<br>"
                "报告期：%{customdata[2]}<br>"
                f"{spec.label}：%{{x:,.2f}} {spec.unit}<extra></extra>"
            ),
        )
    )
    fig.add_vline(x=0, line_width=1, line_color="#666666")
    fig.update_layout(
        title=f"{spec.label} 横向排行（单位：{spec.unit} | 有效样本 {len(plot_df)}/{len(df)} 家）",
        xaxis_title=f"{spec.label} ({spec.unit})",
        yaxis=dict(title="", automargin=True),
        height=max(360, 28 * len(plot_df) + 110),
        margin=dict(l=20, r=70, t=55, b=40),
        plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig, missing_names, len(plot_df)


def compute_industry_summary(
    df: pd.DataFrame,
    metric_key: str,
    multi_only: bool = False,
) -> pd.DataFrame:
    """
    按行业聚合（仅对非空值求均值，绝不将 NULL 填 0）。
    返回包含行业、总家数、有效样本数、均值、最大值公司、最小值公司的汇总表。
    """
    records = []
    for ind, grp in df.groupby("industry", sort=False):
        total_n = len(grp)
        if multi_only and total_n < 2:
            continue
        valid = grp.dropna(subset=[metric_key])
        valid_n = len(valid)
        if valid_n == 0:
            mean_val = np.nan
            max_desc = "—"
            min_desc = "—"
        else:
            mean_val = float(valid[metric_key].mean())
            idx_max = valid[metric_key].idxmax()
            idx_min = valid[metric_key].idxmin()
            max_desc = f"{valid.loc[idx_max, 'name']} ({valid.loc[idx_max, metric_key]:,.2f})"
            min_desc = f"{valid.loc[idx_min, 'name']} ({valid.loc[idx_min, metric_key]:,.2f})"

        records.append({
            "industry": ind,
            "label": f"{ind} (n={valid_n}/{total_n})" if valid_n != total_n else f"{ind} (n={valid_n})",
            "total_n": total_n,
            "valid_n": valid_n,
            "mean": mean_val,
            "max_company": max_desc,
            "min_company": min_desc,
        })

    if not records:
        # 空结果也必须带完整列名，否则下游 dropna(subset=["mean"]) 会 KeyError
        return pd.DataFrame(columns=_INDUSTRY_COLUMNS)

    out = pd.DataFrame(records)
    out = out.sort_values(by="mean", ascending=False, na_position="last").reset_index(drop=True)
    return out


def build_industry_figure(ind_df: pd.DataFrame, metric_key: str) -> go.Figure:
    """构建行业分组均值对比柱状图（自动剔除有效样本为 0 的行业）"""
    spec = METRICS[metric_key]
    plot_df = ind_df.dropna(subset=["mean"]).sort_values(by="mean", ascending=True)
    colors = [COLOR_NEG if v < 0 else COLOR_POS for v in plot_df["mean"]]

    fig = go.Figure(
        go.Bar(
            x=plot_df["mean"],
            y=plot_df["label"],
            orientation="h",
            marker_color=colors,
            text=[f"{v:,.2f}" for v in plot_df["mean"]],
            textposition="outside",
            customdata=plot_df[["valid_n", "total_n", "max_company", "min_company"]],
            hovertemplate=(
                "<b>%{y}</b><br>"
                f"行业均值：%{{x:,.2f}} {spec.unit}<br>"
                "有效样本：%{customdata[0]}/%{customdata[1]} 家<br>"
                "最高：%{customdata[2]}<br>"
                "最低：%{customdata[3]}<extra></extra>"
            ),
        )
    )
    fig.add_vline(x=0, line_width=1, line_color="#666666")
    fig.update_layout(
        title=f"分行业均值对比：{spec.label}（仅基于非空值计算；n=1 组均值即该单家公司值）",
        xaxis_title=f"行业均值 ({spec.unit})",
        yaxis=dict(title="", automargin=True),
        height=max(320, 34 * len(plot_df) + 110),
        margin=dict(l=20, r=70, t=55, b=40),
        plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig


def build_scatter_figure(df: pd.DataFrame, y_metric: str = "net_margin") -> go.Figure:
    """规模（营收）vs 盈利能力（净利率或 ROE）二维散点透视图

    公司名走 hover_name，不再固定标注在点上——20 家中文名在左下角会糊成一团。
    """
    y_spec = METRICS[y_metric]
    plot_df = df.dropna(subset=["revenue_yi", y_metric]).copy()
    fig = px.scatter(
        plot_df,
        x="revenue_yi",
        y=y_metric,
        color="industry",
        hover_name="name",
        hover_data={
            "code": True,
            "revenue_yi": ":.2f",
            "net_profit_yi": ":.2f",
            "roe": ":.2f",
            "net_margin": ":.2f",
        },
        labels={
            "revenue_yi": "营业收入（亿元）",
            y_metric: f"{y_spec.label}（{y_spec.unit}）",
            "industry": "行业",
        },
        title=f"规模 vs 盈利能力透视：营业收入 vs {y_spec.label}",
    )
    fig.update_traces(marker=dict(size=11, opacity=0.88))
    fig.add_hline(y=0, line_dash="dot", line_color="#888888")
    fig.update_layout(
        height=520,
        margin=dict(l=20, r=20, t=55, b=40),
        legend=dict(orientation="h", yanchor="top", y=-0.18),
    )
    return fig


def format_display_table(df: pd.DataFrame) -> pd.DataFrame:
    """生成用于展示的全量只读明细表（NULL 统一显示为 '—'，兼容 pandas 3.0）"""
    cols = [
        ("code", "代码"),
        ("name", "公司"),
        ("industry", "行业"),
        ("period", "报告期"),
        ("revenue_yi", "营收(亿)"),
        ("net_profit_yi", "归母净利(亿)"),
        ("roe", "ROE(%)"),
        ("net_margin", "净利率(%)*"),
        ("total_assets_yi", "总资产(亿)"),
        ("deducted_profit_yi", "扣非净利(亿)"),
        ("cashflow_yi", "经营现金流(亿)"),
        ("revenue_yoy", "营收同比(%)"),
        ("net_profit_yoy", "净利同比(%)"),
    ]
    out = pd.DataFrame()
    for raw_col, cn_col in cols:
        if raw_col in ("code", "name", "industry", "period"):
            out[cn_col] = df[raw_col].fillna("—").astype(str)
        else:
            out[cn_col] = df[raw_col].map(lambda v: "—" if pd.isna(v) else f"{v:,.2f}")
    return out


# ==================== Streamlit 渲染入口 ====================

def render_compare_board() -> None:
    """渲染 P4-C 横向对比看板页（供 app.py 第 3 个 Tab 调用）"""
    st.subheader("📈 20 家 A 股核心公司财务横向对比看板")

    try:
        df = load_financial_data()
    except Exception as exc:
        st.error(f"只读加载 financial.db 失败：{exc}")
        return

    if df.empty:
        st.warning("financial.db 中 company_financials 表为空，暂无可展示数据。")
        return

    periods = sorted(df["period"].dropna().unique().tolist())
    period_text = " / ".join(periods) if periods else "未知"
    industry_counts = df["industry"].value_counts()
    single_ind_cnt = int((industry_counts == 1).sum())

    # 1. 顶层概览 KPI（全部由 df 现场计算，不写死任何数字）
    primary_filled = int(df[PRIMARY_METRIC_KEYS].notna().all(axis=1).sum())
    miss_rev_yoy = int(df["revenue_yoy"].isna().sum())
    miss_np_yoy = int(df["net_profit_yoy"].isna().sum())

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("覆盖公司数", f"{len(df)} 家")
    c2.metric("当前报告期", period_text)
    c3.metric("行业分组数", f"{len(industry_counts)} 组", delta=f"{single_ind_cnt} 组仅1家", delta_color="off")
    c4.metric(
        "主榜 4 指标齐全",
        f"{primary_filled} / {len(df)} 家",
        delta=f"同比缺失：营收 {miss_rev_yoy} 家 / 净利 {miss_np_yoy} 家",
        delta_color="off",
    )

    # 2. 显式口径与诚实边界声明
    with st.expander("📌 口径说明与数据边界（点击展开/收起）", expanded=True):
        st.markdown(
            """
- **唯一数据源**：`financial.db`（`company_financials` 表，只读连接 `mode=ro`），看板不手工补数、不改库。
- **报告期与 ROE 口径**：全部数据为 **2026 年前三季度（`2026Q3`）**，不支持跨期对比；**ROE 为报告期未年化 ROE**，不可等同于年度 ROE。
- **净利率（现算）口径**：由 `归母净利润 ÷ 营业收入 × 100%` 现场计算。其中**东方财富（76.52%）**受证券业务收入列示口径影响；**万科A 报告期 ROE（-22.80%）与现算净利率（-22.80%）**为数值巧合重合，并非重复取数。
- **缺失值（NULL）红线**：未披露或口径未确认的字段在表中显示为 `—`，**严禁当作 `0` 参与排序、绘图或行业均值计算**。
            """.strip()
        )

    st.divider()

    # 3. 区块一：单指标横向排行
    st.markdown("### 1. 单指标横向排行")
    ctrl_col1, ctrl_col2 = st.columns([2, 3])
    with ctrl_col1:
        selected_metric = st.selectbox(
            "选择排行指标（前 4 项为核心主榜）",
            options=ALL_METRIC_KEYS,
            index=0,
            format_func=lambda k: f"{'★ ' if METRICS[k].is_primary else ''}{METRICS[k].label} ({METRICS[k].unit})",
            key="board_rank_metric",
        )
    with ctrl_col2:
        all_industries = sorted(df["industry"].dropna().unique().tolist())
        selected_industries = st.multiselect(
            "按行业筛选（留空表示全部 20 家）",
            options=all_industries,
            default=[],
            key="board_rank_industries",
        )

    filtered_df = df[df["industry"].isin(selected_industries)] if selected_industries else df
    rank_fig, missing_names, valid_cnt = build_ranking_figure(filtered_df, selected_metric)
    st.plotly_chart(rank_fig, use_container_width=True)

    spec = METRICS[selected_metric]
    if spec.note:
        st.caption(f"指标口径：{spec.note}")
    if missing_names:
        st.warning(
            f"当前指标【{spec.label}】共有 **{len(missing_names)} 家**公司为 `NULL`（未披露或口径未确认），"
            f"已严格排除出排行与绘图（绝不按 0 处理）：**{'、'.join(missing_names)}**。"
        )

    st.divider()

    # 4. 区块二：行业分组横向对比
    st.markdown("### 2. 行业分组横向对比")
    ind_col1, ind_col2 = st.columns([2, 2])
    with ind_col1:
        ind_metric = st.selectbox(
            "选择行业对比指标",
            options=ALL_METRIC_KEYS,
            index=3,  # 默认展示净利率或可自由切换
            format_func=lambda k: f"{'★ ' if METRICS[k].is_primary else ''}{METRICS[k].label} ({METRICS[k].unit})",
            key="board_ind_metric",
        )
    with ind_col2:
        multi_only = st.checkbox(
            "仅看多公司行业（n ≥ 2，隐藏仅含 1 家公司的行业）",
            value=False,
            key="board_ind_multi_only",
        )

    ind_summary = compute_industry_summary(df, ind_metric, multi_only=multi_only)
    if ind_summary.empty or ind_summary["mean"].isna().all():
        st.info("当前筛选条件下无有效非空数据可绘图。")
    else:
        ind_fig = build_industry_figure(ind_summary, ind_metric)
        st.plotly_chart(ind_fig, use_container_width=True)

        show_ind_tbl = pd.DataFrame({
            "行业": ind_summary["industry"],
            "有效样本/总家数": ind_summary.apply(lambda r: f"{r['valid_n']}/{r['total_n']}", axis=1),
            f"行业均值 ({METRICS[ind_metric].unit})": ind_summary["mean"].map(
                lambda v: "—" if pd.isna(v) else f"{v:,.2f}"
            ),
            "组内最高": ind_summary["max_company"],
            "组内最低": ind_summary["min_company"],
        })
        st.dataframe(show_ind_tbl, use_container_width=True, hide_index=True)

    st.divider()

    # 5. 区块三：规模 vs 盈利能力散点透视
    st.markdown("### 3. 规模 vs 盈利能力二维透视")
    scatter_y = st.radio(
        "选择纵轴盈利指标",
        options=["net_margin", "roe"],
        horizontal=True,
        format_func=lambda k: f"{METRICS[k].label} ({METRICS[k].unit})",
        key="board_scatter_y",
    )
    st.plotly_chart(build_scatter_figure(df, y_metric=scatter_y), use_container_width=True)

    st.divider()

    # 6. 区块四：全量 20 家只读明细表 + 缺失字段审计
    st.markdown("### 4. 全量 20 家财务明细与缺失字段审计（只读）")
    sort_col = st.selectbox(
        "明细表排序字段（降序，NULL 固定排在末尾）",
        options=ALL_METRIC_KEYS,
        index=0,
        format_func=lambda k: f"{METRICS[k].label} ({METRICS[k].unit})",
        key="board_table_sort",
    )
    sorted_df = df.sort_values(by=sort_col, ascending=False, na_position="last")
    st.dataframe(format_display_table(sorted_df), use_container_width=True, hide_index=True)
    st.caption("* 净利率为现场计算值（归母净利润 ÷ 营业收入 × 100%）；表中 `—` 表示原文未披露或口径未确认（SQLite NULL）。")

    with st.expander("🔍 字段覆盖率与 NULL 缺失公司明细审计", expanded=False):
        audit_df = compute_missing_audit(df)
        st.dataframe(audit_df, use_container_width=True, hide_index=True)
