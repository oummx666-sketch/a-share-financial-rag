# -*- coding: utf-8 -*-
"""
app.py —— 公司信息助手（Streamlit 界面）

三个功能页：
    1. 智能问答：RAG 混合检索 + DeepSeek 生成，答案带页码出处
    2. 六块报告：选一个公司，一键生成结构化档案
       （基本档案 / 财务概览 / 股权结构 / 业务与产品 / 风险提示 / 近期动态）
    3. 横向对比看板：20 家公司营收/归母净利/ROE/净利率排行 + 行业分组对比（只读 financial.db）

启动：
    D:\\python\\python.exe -m streamlit run app.py
然后浏览器打开 http://localhost:8501
"""
import os
import sys
import time

import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import COMPANY_NAMES  # 公司清单统一在 config.py，红线 1
from step6_search import detect_companies  # noqa: E402
import report as rpt  # noqa: E402
import router  # noqa: E402
import compare_board  # noqa: E402

st.set_page_config(page_title="公司信息助手", page_icon="📊", layout="wide")

EXAMPLES = [
    "这20家公司里2026年前三季度营业收入最高的前3家分别是谁？",
    "贵州茅台2026年前三季度营业收入是多少？",
    "五粮液和泸州老窖哪个营收更高？",
    "这20家公司里归母净利润为亏损的有哪几家？",
]


@st.cache_data(ttl=1800, show_spinner=False)
def build_report_cached(code):
    return rpt.build_report(code)


# ---------- 侧边栏 ----------
with st.sidebar:
    st.header("📚 语料范围")
    st.caption("20 家 A 股公司")
    st.caption("· 2026 年三季报（财务/股东/事项）")
    st.caption("· 2025 年年度报告（业务/风险）")
    st.caption("切块 + BGE-M3 1024 维向量 · 混合检索")
    st.caption("聚合/排序题 → SQLite；文本题 → 向量检索")

    st.divider()
    st.header("💡 试试这些问题")
    for ex in EXAMPLES:
        if st.button(ex, use_container_width=True, key=f"ex_{ex}"):
            st.session_state["question"] = ex
            st.rerun()

    st.divider()
    st.caption("技术栈：akshare 取数 · PyMuPDF 解析 · BGE-M3 向量化 · "
               "向量+关键词混合检索 · DeepSeek 生成")

# ---------- 主体 ----------
st.title("📊 公司信息助手")
st.caption("答案与数字只来自报告原文，标注页码；模型不参与数字计算。")

tab_qa, tab_report, tab_board = st.tabs(["💬 智能问答", "📋 六块结构化报告", "📈 横向对比看板"])

# =========================== 一、智能问答 ===========================
with tab_qa:
    if "question" not in st.session_state:
        st.session_state["question"] = ""

    question = st.text_input(
        "你的问题",
        value=st.session_state["question"],
        placeholder="例如：贵州茅台2026年前三季度营业收入是多少？",
    )

    col1, col2 = st.columns([1, 5])
    run = col1.button("查询", type="primary", use_container_width=True, key="btn_qa")

    if run and question.strip():
        start = time.time()

        with st.spinner("判断该查表还是查文档…"):
            result = router.ask(question, verbose=False)

        elapsed = time.time() - start
        route = result["route"]

        # 路径可见：这类项目最容易被问「你怎么知道该用 SQL」，界面上直接显示判断依据
        if route == router.SQL_QUERY:
            st.success(f"路径：**{router.LABEL[route]}** · 判断依据：{result['reason']}")
        else:
            st.info(f"路径：**{router.LABEL[route]}** · 判断依据：{result['reason']}")

        companies = detect_companies(question)
        if companies:
            tags = " ".join(f"`{COMPANY_NAMES[c]}`" for c in companies)
            st.markdown(f"**识别到：** {tags}")

        st.markdown("### 答案")
        st.markdown(result["answer"])

        if route == router.SQL_QUERY:
            st.caption(f"耗时 {elapsed:.1f} 秒 · 返回 {len(result['rows'])} 行 · 数字由 SQL 直接从库中取")
            with st.expander(f"查看生成的 SQL 与结果（{len(result['rows'])} 行）"):
                st.code(result["sql"], language="sql")
                if result["rows"]:
                    st.dataframe(
                        [dict(zip(result["columns"], r)) for r in result["rows"]],
                        use_container_width=True,
                    )
        else:
            st.caption(f"耗时 {elapsed:.1f} 秒 · 检索 {len(result['sources'])} 个片段")
            st.markdown("### 检索依据")
            for s in result["sources"]:
                with st.expander(
                    f"[片段{s['i']}] {s['company']} {s['period']} · 第{s['page']}页 · "
                    f"相似度 {s['final']:.3f}"
                ):
                    st.text(s["text"][:800])

    elif run:
        st.warning("请先输入问题。")

# =========================== 二、六块报告 ===========================
with tab_report:
    st.markdown("### 一键生成公司档案")
    st.caption("六块内容全部从财报原文抽取：能算的用代码算，能抽的用表格抽，"
               "模型不参与数字生成。")

    c1, c2 = st.columns([3, 1])
    target = c1.selectbox(
        "选择公司",
        options=list(COMPANY_NAMES.keys()),
        format_func=lambda c: f"{COMPANY_NAMES[c]}（{c}）",
        key="report_target",
    )
    gen = c2.button("生成报告", type="primary", use_container_width=True, key="btn_report")

    if gen:
        t0 = time.time()
        with st.spinner(f"正在解析 {COMPANY_NAMES[target]} 的财报…"):
            try:
                st.session_state["report"] = build_report_cached(target)
                st.session_state["report_secs"] = time.time() - t0
            except Exception as e:
                st.error(f"生成失败：{type(e).__name__}: {e}")
                st.session_state["report"] = None

    rep = st.session_state.get("report")
    if rep:
        st.success(
            f"{rep['name']}（{rep['code']}）· 六块报告已生成"
            f"（耗时 {st.session_state.get('report_secs', 0):.1f} 秒）"
        )
        st.divider()

        for b in rep["blocks"]:
            st.markdown(f"#### {b['title']}")

            if not b["items"]:
                st.info(b.get("note", "（无数据）"))
            else:
                for k, v in b["items"]:
                    v_str = str(v)
                    if "\n" in v_str:
                        st.markdown(f"**{k}**")
                        for line in v_str.split("\n"):
                            if line.strip():
                                st.markdown(f"- {line.strip()}")
                    else:
                        st.markdown(f"- **{k}**：{v_str}")

            foot = []
            if b.get("source"):
                foot.append(f"出处：{b['source']}")
            if b.get("note"):
                foot.append(b["note"])
            if foot:
                st.caption(" ｜ ".join(foot))
            st.divider()

        with st.expander("查看原始 JSON"):
            st.json(rep)
    else:
        st.info("选一家公司，点「生成报告」。首次生成会解析 PDF，约 2~8 秒。")

# =========================== 三、横向对比看板 ===========================
with tab_board:
    compare_board.render_compare_board()
