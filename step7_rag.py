# -*- coding: utf-8 -*-
"""
step7_rag.py —— 完整的 RAG：检索 + 生成

这是整个项目的核心。流程：
    问题 → 检索 Top5 → 拼成带编号的上下文 → 模型只根据上下文回答并标出处

和第 3 章那个"全文塞进去"的笨办法比，区别在于：
    笨办法：给它整份报告，让它自己找（贵、慢、容易看漏）
    RAG   ：先帮你找到 5 块，再让它答（省 token、可溯源、答不出能说不知道）

Phase 3 之后，排序/聚合类问题不再直接走这里，而是先经 router.py 判断：
    「哪家营收最高」→ SQL；「三季报为什么营收下滑」→ 还是走这条 RAG 链路。

用法：
    D:\\python\\python.exe step7_rag.py "贵州茅台第三季度营业收入是多少"
"""
import sys

from step6_search import search
from llm import chat

sys.stdout.reconfigure(encoding="utf-8")

TOP_K = 5


def build_context(results):
    """把检索结果拼成带编号的上下文，并在每块前标出处。

    期间必须从块自己的 period 取，不能写死「2026年三季报」——
    语料里同时有 2026 三季报和 2025 年报，写死会让模型把年报数字当季报用。
    """
    lines = []
    for i, r in enumerate(results, 1):
        period = r.get("period", "")
        lines.append(f"[片段{i}] 来源：{r['company']} {period} 第{r['page']}页")
        lines.append(r["text"])
        lines.append("")
    return "\n".join(lines)


def answer_rag(question, verbose=True):
    """检索 + 生成，返回统一结构，供 router / app / 评测脚本复用。"""
    results = search(question, verbose=verbose)
    context = build_context(results)

    prompt = f"""你是一名严谨的财务分析助手。

下面是从上市公司定期报告里检索出的片段。请**只根据这些片段**回答问题。

要求：
1. 答案必须来自片段，不能用自己的知识补充
2. 每个结论后面用 [片段N] 标注来源
3. 如果片段里找不到答案，直接回答"检索到的资料中没有相关信息"，不要编
4. 数字保留原文的精度和单位

【片段】
{context}

【问题】
{question}

请按这个格式回答：
答案：……
依据：……（引用原文数字 + [片段N]）
"""
    answer = chat([{"role": "user", "content": prompt}], temperature=0.1)

    return {
        "answer": answer,
        "sources": [
            {"i": i, "company": r["company"], "period": r.get("period", ""),
             "page": r["page"], "final": r["final"], "text": r["text"]}
            for i, r in enumerate(results, 1)
        ],
    }


def main():
    if len(sys.argv) >= 2:
        question = " ".join(sys.argv[1:])
    else:
        question = input("你的问题：").strip()

    # Phase 3 起主入口改走路由：聚合题落 SQL，其余仍走上面的 RAG
    from router import LABEL, ask

    print(f"\n问题：{question}")
    result = ask(question)

    print(f"[路由] {LABEL[result['route']]}（{result['reason']}）")
    if result["route"] == "SQL_QUERY":
        print(f"[SQL ] {result['sql']}")

    print("=" * 60)
    print(result["answer"])
    print("=" * 60)

    if result["route"] == "RAG_QA":
        print("\n本次用到的片段：")
        for s in result["sources"]:
            print(f"  [片段{s['i']}] {s['company']} 第{s['page']}页（相似度 {s['final']:.3f}）")
    else:
        print(f"\n本次走结构化查询，返回 {len(result['rows'])} 行，未使用向量检索。")


if __name__ == "__main__":
    main()
