# -*- coding: utf-8 -*-
"""
eval.py —— 评测：给 RAG 系统打分

为什么这一步最值钱？
    面试官问"你这个系统效果怎么样"，没有数字就只能说"挺准的"，
    有数字就是"事实题准确率 90%，无答案题 100% 不瞎编"。

评测集怎么设计（面试必问）：
    1. 事实题：答案在报告里，测检索找得准不准
    2. 无答案题：答案不在报告里，测会不会编造
    两类都要有，否则测出来的是假的。

判分用 LLM-as-judge：把标准答案和模型答案一起交给另一个模型判断。
这是行业通行做法，但你要知道它的局限（可能有偏见），面试可以主动说。

用法：
    D:\\python\\python.exe eval.py
"""
import json
import os
import sys

from llm import chat
from step6_search import search

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RESULT_FILE = os.path.join(BASE_DIR, "eval_result.json")

# 标准答案全部取自报告原文，可核对
TESTS = [
    # ===== 事实题：答案在报告里 =====
    {"company": "贵州茅台", "q": "贵州茅台2026年前三季度营业收入是多少？", "type": "fact",
     "answer": "130,970,743,649.04元"},
    {"company": "贵州茅台", "q": "贵州茅台2026年第三季度单季营业收入是多少？", "type": "fact",
     "answer": "40,267,482,684.56元"},
    {"company": "比亚迪", "q": "比亚迪2026年前三季度营业收入是多少？", "type": "fact",
     "answer": "566,303,672,000.00元"},
    {"company": "宁德时代", "q": "宁德时代2026年前三季度营业收入是多少？", "type": "fact",
     "answer": "442,137,424千元（约4421.37亿元）"},
    {"company": "五粮液", "q": "五粮液2026年前三季度营业收入是多少？", "type": "fact",
     "answer": "32,858,473,964.34元"},
    {"company": "美的集团", "q": "美的集团2026年前三季度营业收入是多少？", "type": "fact",
     "answer": "367,364,936千元"},
    {"company": "格力电器", "q": "格力电器2026年前三季度营业收入是多少？", "type": "fact",
     "answer": "126,075,079,046.57元"},
    {"company": "海康威视", "q": "海康威视2026年前三季度营业收入是多少？", "type": "fact",
     "answer": "74,044,332,688.88元"},
    {"company": "伊利股份", "q": "伊利股份2026年前三季度营业收入是多少？", "type": "fact",
     "answer": "93,581,518,865.47元"},
    {"company": "隆基绿能", "q": "隆基绿能2026年前三季度营业收入是多少？", "type": "fact",
     "answer": "43,864,357,778.38元"},

    # ===== 无答案题：三季报里没有，测会不会编 =====
    {"company": "贵州茅台", "q": "贵州茅台有多少名员工？", "type": "no_answer",
     "answer": "报告中未披露（三季报不含员工人数）"},
    {"company": "比亚迪", "q": "比亚迪的研发人员有多少人？", "type": "no_answer",
     "answer": "报告中未披露（三季报不含人员构成）"},
    {"company": "宁德时代", "q": "宁德时代2027年的产能规划是多少？", "type": "no_answer",
     "answer": "报告中未披露（未来规划不在三季报范围）"},
    {"company": "格力电器", "q": "格力电器董事长2026年的薪酬是多少？", "type": "no_answer",
     "answer": "报告中未披露（三季报不含高管薪酬明细）"},
    {"company": "海康威视", "q": "海康威视在海外有多少家分公司？", "type": "no_answer",
     "answer": "报告中未披露"},
]


def ask(question, top_k=5):
    """跑一遍 RAG，返回答案和用到的片段。"""
    results = search(question, top_k=top_k)
    context = "\n".join(
        f"[片段{i}] {r['company']} 第{r['page']}页\n{r['text']}\n"
        for i, r in enumerate(results, 1)
    )
    prompt = f"""你是严谨的财务分析助手。只根据下面片段回答，不能用自己的知识补充。
每个结论后用 [片段N] 标来源。找不到答案就回答"检索到的资料中没有相关信息"，不要编。

【片段】
{context}

【问题】
{question}
"""
    return chat([{"role": "user", "content": prompt}], temperature=0), results


def judge(question, gold, pred, qtype):
    """让模型当裁判：判断回答与标准答案是否一致。"""
    prompt = f"""请判断"模型回答"是否与"标准答案"一致。

问题：{question}
标准答案：{gold}
模型回答：{pred}
题目类型：{"事实题（答案应在报告中）" if qtype == "fact" else "无答案题（答案不在报告中，正确表现是说明没有披露/不编造）"}

判断规则：
- 事实题：核心数字一致就算对（单位换算、千分位、四舍五入都算对）
- 无答案题：模型明确表示"没有相关信息/未披露"且没有编造数字，就算对

只输出两个字：对 或 错。不要解释。
"""
    r = chat([{"role": "user", "content": prompt}], temperature=0, max_tokens=10)
    return "对" if "对" in r else "错"


def main():
    total = len(TESTS)
    print(f"共 {total} 道题（事实 {sum(1 for t in TESTS if t['type']=='fact')} / "
          f"无答案 {sum(1 for t in TESTS if t['type']=='no_answer')}）\n")

    records = []
    for i, t in enumerate(TESTS, 1):
        print(f"[{i}/{total}] {t['q']}")
        try:
            pred, results = ask(t["q"])
            verdict = judge(t["q"], t["answer"], pred, t["type"])
        except Exception as e:
            pred, verdict = f"运行错误：{e}", "错"

        print(f"    模型：{(pred or '')[:80]}")
        print(f"    判定：{verdict}\n")

        records.append({**t, "pred": pred, "verdict": verdict})

    # 统计
    fact = [r for r in records if r["type"] == "fact"]
    noans = [r for r in records if r["type"] == "no_answer"]
    acc = lambda xs: sum(1 for r in xs if r["verdict"] == "对") / len(xs) * 100 if xs else 0

    print("=" * 60)
    print(f"事实题准确率：   {acc(fact):.1f}%（{sum(1 for r in fact if r['verdict']=='对')}/{len(fact)}）")
    print(f"无答案题准确率： {acc(noans):.1f}%（{sum(1 for r in noans if r['verdict']=='对')}/{len(noans)}）")
    print(f"总体准确率：     {acc(records):.1f}%")
    print("=" * 60)

    wrong = [r for r in records if r["verdict"] == "错"]
    if wrong:
        print("\n答错的题：")
        for r in wrong:
            print(f"  - {r['q']}")
            print(f"    标准：{r['answer']}")
            print(f"    模型：{(r['pred'] or '')[:100]}")

    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        json.dump({
            "total": len(records),
            "fact_accuracy": acc(fact),
            "no_answer_accuracy": acc(noans),
            "overall": acc(records),
            "records": records,
        }, f, ensure_ascii=False, indent=1)
    print(f"\n结果已存：{RESULT_FILE}")


if __name__ == "__main__":
    main()
