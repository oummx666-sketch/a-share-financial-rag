# -*- coding: utf-8 -*-
"""
eval_hard.py —— 难例评测：专门打 RAG 的软肋

基础题（eval.py）测的是"能不能找到单个数字"，那太简单了。
真实使用里更难的是这五类，每一类都对应 RAG 的一个经典短板：

    1. 比较题    —— 要同时检索两家公司，再比大小
    2. 聚合题    —— 要跨全部 20 家公司扫一遍（元数据过滤会失效）
    3. 多跳计算  —— 找到两个数还要算一下
    4. 趋势题    —— 要分清"本报告期"和"年初至报告期末"
    5. 拒答边界  —— 报告里有相关信息但不足以回答

跑完你会得到一个更真实的数字，那个数字才敢放进简历。

用法：
    D:\\python\\python.exe eval_hard.py
"""
import json
import os
import sys

from eval import ask, judge

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RESULT_FILE = os.path.join(BASE_DIR, "eval_hard_result.json")

TESTS = [
    {
        "q": "五粮液和泸州老窖2026年前三季度营业收入哪个更高？差多少？",
        "type": "compare",
        "answer": "五粮液更高。五粮液 32,858,473,964.34 元，泸州老窖 14,667,616,562.73 元，"
                  "相差约 181.9 亿元",
    },
    {
        "q": "这20家公司里，2026年前三季度营业收入最高的是哪家？",
        "type": "aggregate",
        "answer": "中国平安 728,134 百万元（约 7281.34 亿元），其次是中国平安？—— 正确排序："
                  "中国平安 7281 亿 > 比亚迪 5663 亿 > 宁德时代 4421 亿 > 美的 3674 亿 > 招商银行 2648 亿",
    },
    {
        "q": "贵州茅台第三季度单季营收占前三季度总营收的比例大约是多少？",
        "type": "multi_hop",
        "answer": "约 30.7%（40,267,482,684.56 ÷ 130,970,743,649.04）",
    },
    {
        "q": "比亚迪2026年第三季度营业收入同比增长了多少？",
        "type": "trend",
        "answer": "13.59%",
    },
    {
        "q": "贵州茅台2026年前三季度是否进行了利润分配（分红）？",
        "type": "boundary",
        "answer": "报告中未披露三季度分红方案（三季报通常不披露分配预案，需以专门公告为准）",
    },
]


def main():
    total = len(TESTS)
    print(f"共 {total} 道难例\n")

    records = []
    for i, t in enumerate(TESTS, 1):
        print(f"[{i}/{total}] [{t['type']}] {t['q']}")
        try:
            pred, _ = ask(t["q"])
            verdict = judge(t["q"], t["answer"], pred, "fact")
        except Exception as e:
            pred, verdict = f"运行错误：{e}", "错"

        print(f"    模型：{(pred or '')[:120]}")
        print(f"    判定：{verdict}\n")
        records.append({**t, "pred": pred, "verdict": verdict})

    ok = sum(1 for r in records if r["verdict"] == "对")
    print("=" * 60)
    print(f"难例准确率：{ok / total * 100:.1f}%（{ok}/{total}）")
    print("=" * 60)

    print("\n按类型的表现：")
    for typ in ("compare", "aggregate", "multi_hop", "trend", "boundary"):
        xs = [r for r in records if r["type"] == typ]
        if xs:
            got = sum(1 for r in xs if r["verdict"] == "对")
            print(f"  {typ:10s} {got}/{len(xs)}")

    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        json.dump({"total": total, "accuracy": ok / total * 100, "records": records},
                  f, ensure_ascii=False, indent=1)
    print(f"\n结果已存：{RESULT_FILE}")


if __name__ == "__main__":
    main()
