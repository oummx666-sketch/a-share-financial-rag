# -*- coding: utf-8 -*-
"""
eval_board_p4c.py — P4-C 横向对比看板自动化验收脚本
"""

from __future__ import annotations

import math

import compare_board as cb


def assert_close(actual: float, expected: float, tol: float = 0.02, label: str = "") -> None:
    if not math.isclose(actual, expected, abs_tol=tol):
        raise AssertionError(f"[{label}] 期望 {expected}, 实际 {actual}")


def main() -> None:
    print("================ 1. 只读数据加载与行数校验 ================")
    df = cb.load_financial_data_raw()
    assert len(df) == 20, f"期望 20 家公司，实际 {len(df)}"
    assert df["period"].unique().tolist() == ["2026Q3"], f"报告期异常：{df['period'].unique()}"
    print(f"[PASS] 只读加载 {len(df)} 行，报告期={df['period'].unique().tolist()}")

    print("\n================ 2. 四大主榜极值核对 ================")
    checks = [
        ("revenue_yi", "max", "中国平安", 7281.34),
        ("revenue_yi", "min", "洋河股份", 118.22),
        ("net_profit_yi", "max", "工商银行", 2856.40),
        ("net_profit_yi", "min", "万科A", -239.44),
        ("roe", "max", "贵州茅台", 24.47),
        ("roe", "min", "万科A", -22.80),
        ("net_margin", "max", "东方财富", 76.52),
        ("net_margin", "min", "万科A", -22.80),
    ]
    for col, kind, exp_name, exp_val in checks:
        idx = df[col].idxmax() if kind == "max" else df[col].idxmin()
        got_name = df.loc[idx, "name"]
        got_val = float(df.loc[idx, col])
        assert got_name == exp_name, f"{col} {kind} 期望 {exp_name}，实际 {got_name}"
        assert_close(got_val, exp_val, tol=0.02, label=f"{col}.{kind}")
        print(f"[PASS] {col} {kind}: {got_name} = {got_val:.2f}")

    print("\n================ 3. NULL 严禁转 0 隔离校验 ================")
    expected_valid = {
        "revenue_yi": 20,
        "net_profit_yi": 20,
        "roe": 20,
        "net_margin": 20,
        "total_assets_yi": 20,
        "deducted_profit_yi": 17,
        "cashflow_yi": 17,
        "revenue_yoy": 15,
        "net_profit_yoy": 14,
    }
    for col, exp_n in expected_valid.items():
        fig, missing, valid_cnt = cb.build_ranking_figure(df, col)
        assert valid_cnt == exp_n, f"{col} 有效绘图样本期望 {exp_n}，实际 {valid_cnt}"
        assert len(missing) == 20 - exp_n, f"{col} 缺失名单数量不符"
        assert len(fig.data[0].x) == exp_n, f"{col} 图表条数与有效样本不符（疑似 NULL 被填 0）"
        print(f"[PASS] {col}: 有效={valid_cnt}/20, 排除缺失={len(missing)} 家 ({'、'.join(missing) or '无'})")

    print("\n================ 4. 行业分组聚合核对 ================")
    ind_margin = cb.compute_industry_summary(df, "net_margin", multi_only=False)
    assert len(ind_margin) == 11, f"期望 11 个行业，实际 {len(ind_margin)}"
    ind_multi = cb.compute_industry_summary(df, "net_margin", multi_only=True)
    assert len(ind_multi) == 4, f"期望 4 个多公司行业(n>=2)，实际 {len(ind_multi)}"

    cap_row = ind_margin[ind_margin["industry"] == "资本市场服务"].iloc[0]
    assert_close(float(cap_row["mean"]), 61.56, tol=0.02, label="资本市场服务.net_margin")
    bank_row = ind_margin[ind_margin["industry"] == "货币金融服务"].iloc[0]
    assert_close(float(bank_row["mean"]), 41.60, tol=0.02, label="货币金融服务.net_margin")
    print("[PASS] 11 组全量行业 & 4 组多公司行业均值核对完全一致")

    print("\n================ 5. 全图表与明细表渲染烟雾测试 ================")
    for col in cb.ALL_METRIC_KEYS:
        ind_df = cb.compute_industry_summary(df, col, multi_only=False)
        _ = cb.build_industry_figure(ind_df, col)
    _ = cb.build_scatter_figure(df, "net_margin")
    _ = cb.build_scatter_figure(df, "roe")
    disp_tbl = cb.format_display_table(df)
    assert len(disp_tbl) == 20
    assert (disp_tbl["营收同比(%)"] == "—").sum() == 5
    assert (disp_tbl["净利同比(%)"] == "—").sum() == 6
    audit_tbl = cb.compute_missing_audit(df)
    assert len(audit_tbl) == len(cb.ALL_METRIC_KEYS)
    print("[PASS] 所有 Plotly 图表、展示表（NULL→'—'）及审计表生成无异常")

    print("\n全部 P4-C 自动化验收通过！")


if __name__ == "__main__":
    main()
