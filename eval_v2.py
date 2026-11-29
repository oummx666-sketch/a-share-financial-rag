# -*- coding: utf-8 -*-
"""
eval_v2.py —— 两阶段评测与消融实验脚本

解决旧版 eval.py 的 3 个核心问题（对应工程红线 4）：
  1. 拆开【检索层指标】（Hit@5、MRR，代码硬算，100% 客观）与【生成层指标】
  2. 裁判模型必须输出 JSON 格式的 {"verdict": "对/错", "reason": "..."}，杜绝黑盒误判
  3. 严格区分 fact / compare / multi_hop 与 no_answer / boundary 的判分规则
  4. 支持 --ablation 一键对比 vector / hybrid / hybrid_rerank 三组模式，直接输出 Markdown 对比表

为什么要把检索和生成拆开：
  旧版只有「答案对不对」一个数字。答错时你分不清是「没检索到」还是
  「检索到了但模型答错」，这两个的修法完全不同。拆开之后：
    · Hit@5 低  → 问题在检索层（切分/embedding/融合）
    · 生成层低  → 问题在 prompt 或模型
  这就是"可诊断"和"只有一个准确率数字"的区别。

用法：
  D:\\python\\python.exe eval_v2.py                       # 默认跑 hybrid 模式
  D:\\python\\python.exe eval_v2.py --mode hybrid_rerank  # 指定单模式
  D:\\python\\python.exe eval_v2.py --ablation            # 一键跑三组消融对比（推荐贴进 README）
"""
import json
import os
import re
import sys
import time
from collections import Counter

from llm import chat
from step6_search import search

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATASET_FILE = os.path.join(BASE_DIR, "eval_dataset.json")
OUT_FILE = os.path.join(BASE_DIR, "eval_v2_report.json")


def load_dataset():
    if not os.path.exists(DATASET_FILE):
        raise FileNotFoundError(f"未找到评测集 {DATASET_FILE}，请先创建！")
    with open(DATASET_FILE, encoding="utf-8") as f:
        return json.load(f)


def calc_retrieval_metrics(results, gold_company, gold_pages):
    """计算单题的检索命中情况：返回 (hit@k, reciprocal_rank)。

    无答案题 / 边界题（gold_pages 为空）不计入检索召回率，返回 (None, None)。
    因为这类题目本来就没有「该检索到的页面」，硬算 Hit 会把指标算歪。
    """
    if not gold_pages:
        return None, None

    target_pages = set(gold_pages)
    for rank, r in enumerate(results, 1):
        company_ok = (not gold_company) or (r["company"] == gold_company)
        if company_ok and r["page"] in target_pages:
            return 1.0, 1.0 / rank
    return 0.0, 0.0


def ask_rag(question, mode="hybrid", top_k=5):
    results = search(question, top_k=top_k, mode=mode, verbose=False)
    context = "\n".join(
        f"[片段{i}] {r['company']} ({r['period']}) 第{r['page']}页\n{r['text']}\n"
        for i, r in enumerate(results, 1)
    )
    prompt = f"""你是严谨的财务分析助手。请**只根据下面片段**回答问题，严禁使用片段外的知识。
规则：
1. 每个结论后用 [片段N] 标明来源。
2. 找不到明确依据时，直接回答"检索到的资料中没有相关信息"，绝不推测或编造。
3. 注意区分"本期宣布分配方案"与"支付往年股利现金流出"，注意区分"单季"与"前三季度累计"。

【片段】
{context}

【问题】
{question}
"""
    pred = chat([{"role": "user", "content": prompt}], temperature=0.0)
    return pred, results


def judge_answer(question, gold, pred, qtype):
    """带理由和错误类型的三字段裁判，返回 (verdict, error_type, reason)。

    为什么必须带 error_type：
      只有「对/错」时，50 题里错了 8 题，你只知道错了 8 道，不知道是
      检索没召回、还是模型算错、还是编了数字。这三种的修法完全不同。
    """
    is_refusal_task = qtype in ("no_answer", "boundary")
    if is_refusal_task:
        rule = (
            "这是一道【无答案/边界拒答题】。正确表现是：模型明确指出资料中未披露或无法直接得出结论，"
            "且没有把无关数字（如往年分红现金流）当成答案编造。符合判'对'，胡编或误引判'错'。"
        )
    else:
        rule = (
            "这是一道【事实/计算/对比/聚合题】。正确表现是：核心结论和关键数字与标准答案一致"
            "（允许合理四舍五入、单位换算如元/亿元）。如果模型回答'没有相关信息'，一律判'错'！"
        )

    prompt = f"""你是严格的 RAG 评测裁判。请根据规则判断模型回答是否正确。

【问题】{question}
【标准答案】{gold}
【模型回答】{pred}
【判分规则】{rule}

【error_type 取值说明】
- 判"对"时必须填 "无"
- 判"错"时四选一：
  · "检索未命中"：回答「没有相关信息」，或引用的片段与问题无关
  · "数字算错"：数字本身在资料里，但加减乘除或单位换算错
  · "幻觉编造"：给出了资料里根本不存在的数字或事实
  · "语义误引"：数字是原文的，但理解错（如把往年分红当成本期分红方案）

请严格输出一行合法 JSON，不要输出其他任何多余文字：
{{"verdict": "对" 或 "错", "error_type": "无" 或 "检索未命中" 或 "数字算错" 或 "幻觉编造" 或 "语义误引", "reason": "不超过30字的简短理由"}}
"""
    raw = chat([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=160)
    m = re.search(r"\{.*\}", raw, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            v = "对" if "对" in str(obj.get("verdict", "")) else "错"
            et = str(obj.get("error_type", "")).strip() or ("无" if v == "对" else "未标注")
            if v == "对":
                et = "无"
            return v, et, str(obj.get("reason", ""))
        except Exception:
            pass
    v = "对" if "对" in raw else "错"
    return v, ("无" if v == "对" else "未标注"), raw.strip()[:40]


def run_mode(dataset, mode):
    print(f"\n{'=' * 65}\n正在评测模式：{mode}（共 {len(dataset)} 题）\n{'=' * 65}")
    t0 = time.time()
    records = []
    hits, mrrs = [], []

    for i, item in enumerate(dataset, 1):
        q = item["q"]
        qtype = item["type"]
        print(f"[{i}/{len(dataset)}] ({qtype}) {q}")

        try:
            pred, results = ask_rag(q, mode=mode)
            hit, rr = calc_retrieval_metrics(
                results, item.get("gold_company"), item.get("gold_pages")
            )
            verdict, error_type, reason = judge_answer(q, item["answer"], pred, qtype)
        except Exception as e:
            pred, results, hit, rr = f"运行异常: {e}", [], 0.0, 0.0
            verdict, error_type, reason = "错", "运行异常", f"{type(e).__name__}"

        if hit is not None:
            hits.append(hit)
            mrrs.append(rr)

        top_pages = [f"{r['company']}P{r['page']}" for r in results[:3]]
        print(f"    检索Top3: {top_pages} | 命中:{hit} | 判定:{verdict}（{error_type}）{reason}")

        records.append({
            **item,
            "mode": mode,
            "hit": hit,
            "rr": rr,
            "retrieved_top3": top_pages,
            "pred": pred,
            "verdict": verdict,
            "error_type": error_type,
            "reason": reason,
        })

    # 汇总指标
    fact_types = ("fact", "compare", "multi_hop", "text", "aggregate")
    refusal_types = ("no_answer", "boundary")

    def calc_acc(rows):
        return round(sum(1 for r in rows if r["verdict"] == "对") / len(rows) * 100, 1) if rows else 0.0

    summary = {
        "mode": mode,
        "total": len(records),
        "elapsed_sec": round(time.time() - t0, 1),
        "hit_at_5": round(sum(hits) / len(hits) * 100, 1) if hits else 0.0,
        "mrr_at_5": round(sum(mrrs) / len(mrrs), 3) if mrrs else 0.0,
        "fact_acc": calc_acc([r for r in records if r["type"] in fact_types]),
        "refusal_acc": calc_acc([r for r in records if r["type"] in refusal_types]),
        "overall_acc": calc_acc(records),
        # 错题归因：只有拆出「哪一类错」，才知道下一步该修检索还是修生成
        "error_breakdown": dict(Counter(r["error_type"] for r in records if r["verdict"] == "错")),
        "records": records,
    }
    return summary


def print_markdown_table(summaries):
    print("\n\n### 消融实验对比结果（可直接粘贴进 README / 简历）\n")
    print("| 检索模式 | 检索 Hit@5 | 检索 MRR@5 | 事实/计算准确率 | 拒答/边界准确率 | 总体准确率 | 耗时(s) |")
    print("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
    for s in summaries:
        print(
            f"| `{s['mode']}` | {s['hit_at_5']}% | {s['mrr_at_5']:.3f} | "
            f"{s['fact_acc']}% | {s['refusal_acc']}% | **{s['overall_acc']}%** | {s['elapsed_sec']} |"
        )
    print("\n### 错题归因（mode → error_type → 题数）\n")
    for s in summaries:
        eb = s.get("error_breakdown") or {}
        detail = "、".join(f"{k} {v}题" for k, v in sorted(eb.items(), key=lambda x: -x[1])) or "无错题"
        print(f"- `{s['mode']}`：{detail}")


def main():
    dataset = load_dataset()
    args = sys.argv[1:]

    if "--ablation" in args:
        modes = ["vector", "hybrid", "hybrid_rerank"]
    elif "--mode" in args:
        modes = [args[args.index("--mode") + 1]]
    else:
        modes = ["hybrid"]

    summaries = [run_mode(dataset, m) for m in modes]
    print_markdown_table(summaries)

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(summaries, f, ensure_ascii=False, indent=2)
    print(f"\n详细评测报告已保存至：{OUT_FILE}")


if __name__ == "__main__":
    main()
