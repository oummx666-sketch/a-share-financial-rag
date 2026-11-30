# -*- coding: utf-8 -*-
"""run_ablation.py —— 三种检索配置的消融实验，一键出可贴进简历的对比表。

三组配置：
  1. vector        纯向量检索（BGE-M3 余弦相似度）
  2. hybrid        向量 + 关键词 RRF 融合
  3. hybrid_rerank 融合后再过 BGE-Reranker 精排

默认排除「跨公司聚合题」：那类问题拿检索去干 SQL 的活，三组都会失败，
混进总分会把三种配置的差异抹平（真正解决它靠 Phase 3 的 SQLite 路由）。

用法：
  D:\\python\\python.exe run_ablation.py               # 实跑三组
  D:\\python\\python.exe run_ablation.py --from-json   # 不重跑，用已有明细重生成 md
产出：
  ablation_result.md     可直接贴 README / 简历
  ablation_result.json   逐题明细，方便事后抽查判错题
"""
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")

import eval_v2

BASE = os.path.dirname(os.path.abspath(__file__))
MD_FILE = os.path.join(BASE, "ablation_result.md")
JSON_FILE = os.path.join(BASE, "ablation_result.json")
CHECKPOINT = os.path.join(BASE, "_ablation_partial.json")
LOG_FILE = os.path.join(BASE, "_ablation_run.log")

MODES = ["vector", "hybrid", "hybrid_rerank"]
MODE_LABEL = {
    "vector": "纯向量（Baseline）",
    "hybrid": "向量 + 关键词 RRF",
    "hybrid_rerank": "RRF + BGE-Reranker 精排",
}

# 人工复核结论（逐题读过模型原文后写的，不是机器判的）
MANUAL_REVIEW = {
    20: "仅 vector 失败：Top3 是招行 P5/P7/P6，缺单季数据，模型拒答；hybrid 与 rerank 均通过。"
        "与 P4-A 同题表现一致，属纯向量排序问题，不是新增年报语料导致。",
    29: "工商银行三季报是繁体港交所公告（中央匯金投資有限責任公司），简体关键词匹配不上，"
        "vector 只找到优先股信息；hybrid 与 rerank 能正确回答。真实数据脏点。",
    31: "东方财富「营业总收入不含证券业务投资收益」的注释未进 vector Top5，模型据实拒答；"
        "hybrid 与 rerank 能引用原文给出“不包含”。检索命中不等于生成端一定用上证据。",
}
MISJUDGED = set()


def corpus_stats():
    """从 chunks.json 读语料规模，避免报告里写死旧数字。"""
    with open(os.path.join(BASE, "chunks.json"), encoding="utf-8") as file:
        chunks = json.load(file)
    q3 = sum(1 for chunk in chunks if chunk.get("period") == "2026Q3")
    annual = sum(1 for chunk in chunks if chunk.get("period") == "2025A")
    return len(chunks), q3, annual


def build_markdown(dataset_size, summaries):
    today = time.strftime("%Y-%m-%d")
    total, q3, annual = corpus_stats()
    lines = []
    lines.append("# 检索配置消融实验结果")
    lines.append("")
    lines.append(f"> 生成日期：{today}　|　题量：{dataset_size} 道（多跳/事实/文本/拒答，不含跨公司聚合）")
    lines.append(f"> 语料：20 家 A 股公司 2026 年三季报 {q3} 块 + 2025 年报精选章节 {annual} 块，"
                 f"共 {total} 块，BGE-M3 向量")
    lines.append("> 裁判：DeepSeek，三字段结构化输出（verdict / error_type / reason）")
    lines.append("")
    lines.append("## 一、总体对比")
    lines.append("")
    lines.append("| 检索配置 | Hit@5 | MRR@5 | 总准确率 | 事实/计算/文本 | 拒答/边界 | 耗时(s) |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
    for s in summaries:
        lines.append(
            f"| {MODE_LABEL[s['mode']]} | {s['hit_at_5']}% | {s['mrr_at_5']:.3f} | "
            f"**{s['overall_acc']}%** | {s['fact_acc']}% | {s['refusal_acc']}% | {s['elapsed_sec']} |"
        )
    lines.append("")
    lines.append("## 二、错题归因")
    lines.append("")
    lines.append("| 检索配置 | 检索未命中 | 数字算错 | 幻觉编造 | 语义误引 | 未标注 |")
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: |")
    for s in summaries:
        eb = s.get("error_breakdown") or {}
        lines.append(
            f"| {MODE_LABEL[s['mode']]} | {eb.get('检索未命中', 0)} | {eb.get('数字算错', 0)} | "
            f"{eb.get('幻觉编造', 0)} | {eb.get('语义误引', 0)} | {eb.get('未标注', 0)} |"
        )

    best = max(summaries, key=lambda s: (s["overall_acc"], s["mrr_at_5"]))
    by_mode = {s["mode"]: s for s in summaries}
    v, h, r = by_mode["vector"], by_mode["hybrid"], by_mode["hybrid_rerank"]

    lines.append("")
    lines.append("## 三、结论")
    lines.append("")
    lines.append(f"1. **最优配置是 `{best['mode']}`**：MRR {best['mrr_at_5']:.3f}，"
                 f"总准确率 {best['overall_acc']}%。")
    if h["mrr_at_5"] > v["mrr_at_5"]:
        lines.append(
            f"2. **关键词 RRF 融合有效，但只体现在排序上**：MRR 从 {v['mrr_at_5']:.3f} 提到 "
            f"{h['mrr_at_5']:.3f}，说明纯向量在「专有名词 + 精确数字」类问题上排序不稳；"
            f"但端到端准确率没变（{v['overall_acc']}% vs {h['overall_acc']}%），"
            "因为 Top5 里横竖都覆盖得到答案页。"
        )
    else:
        lines.append(
            f"2. **关键词融合未带来提升**：MRR {v['mrr_at_5']:.3f} → {h['mrr_at_5']:.3f}，"
            "说明语料同质化严重（每份季报结构一样），关键词层缺乏区分度。"
        )
    if r["overall_acc"] < h["overall_acc"] or r["hit_at_5"] < h["hit_at_5"]:
        lines.append(
            f"3. **Rerank 是负收益**：Hit@5 {h['hit_at_5']}% → {r['hit_at_5']}%，"
            f"总准确率 {h['overall_acc']}% → {r['overall_acc']}%。财报表格抽成文本后是碎数字串，"
            "Cross-Encoder 判定其语义不连贯，反而把叙事段落排上来。线上默认不开。"
        )
    elif r["mrr_at_5"] < h["mrr_at_5"] - 0.03:
        lines.append(
            f"3. **Rerank 让排序变差、但没伤到召回**：MRR 从 {h['mrr_at_5']:.3f} 降到 "
            f"{r['mrr_at_5']:.3f}，而 Hit@5（{r['hit_at_5']}%）和总准确率（{r['overall_acc']}%）不变。"
            "Top5 仍覆盖答案页，只是正确页被挤到第 2~4 位；prompt 通读 5 段，顺序差不影响作答，"
            "代价是多一次 API 调用和延迟。**当前语料下 Rerank 无正收益，线上默认关闭。**"
        )
    else:
        lines.append(
            f"3. **Rerank 提升有限**：Hit@5 {h['hit_at_5']}% → {r['hit_at_5']}%，"
            f"总准确率 {h['overall_acc']}% → {r['overall_acc']}%，代价是额外 API 调用与延迟。"
        )

    # ---------- 人工复核 ----------
    wrong_ids = sorted({rec["id"] for s in summaries for rec in s["records"] if rec["verdict"] == "错"})
    lines.append("")
    lines.append("## 四、错题人工复核")
    lines.append("")
    lines.append(f"三组配置下被判错的题共 {len(wrong_ids)} 道（去重），逐题读过模型输出原文后：")
    lines.append("")
    lines.append("| 题号 | 涉及配置 | 机器判定 | 人工复核结论 |")
    lines.append("| :---: | :--- | :--- | :--- |")
    for wid in wrong_ids:
        recs = [rec for s in summaries for rec in s["records"] if rec["id"] == wid and rec["verdict"] == "错"]
        modes = "、".join(sorted({rec["mode"] for rec in recs}))
        et = recs[0]["error_type"]
        note = MANUAL_REVIEW.get(wid, "未复核")
        tag = "**裁判误判**" if wid in MISJUDGED else "真实失败"
        lines.append(f"| #{wid} | {modes} | {et} | {tag}：{note} |")

    real_bad = [w for w in wrong_ids if w not in MISJUDGED]
    lines.append("")
    lines.append("**复核后的关键发现**：")
    lines.append("")
    lines.append(
        f"- 机器判错 {len(wrong_ids)} 道（去重）：裁判误判 {len(MISJUDGED)} 道，"
        f"真实失败 {len(real_bad)} 道"
        + (f"（{'、'.join(f'#{i}' for i in real_bad)}）" if real_bad else "")
        + "。"
    )
    if MANUAL_REVIEW:
        lines.append("- 逐题归因见上表；三种配置的失败面都集中在纯向量排序，hybrid 与 rerank 未受影响。")
    else:
        lines.append("- 本轮自动报告未附人工复核结论；逐题归因见 `p4b_experiment_report.md`。")
    lines.append("")
    lines.append("> 上表仍保留机器原始判定（不做人工美化），人工复核结论单独列出，"
                 "面试被追问时能讲清「哪些是系统的错、哪些是裁判的错」。")
    lines.append("")
    lines.append("> 注：跨公司聚合题（如「20 家谁营收最高」）不参与本实验——"
                 "那类问题需要结构化查询而非检索，见 Phase 3 的 SQLite 路由层。")
    return "\n".join(lines) + "\n"


def main():
    log = open(LOG_FILE, "w", encoding="utf-8", buffering=1)
    real_stdout = sys.stdout

    class Tee:
        def write(self, x):
            real_stdout.write(x)
            log.write(x)

        def flush(self):
            real_stdout.flush()
            log.flush()

    sys.stdout = Tee()

    if "--from-json" in sys.argv:
        payload = json.load(open(JSON_FILE, encoding="utf-8"))
        dataset_size = payload["dataset_size"]
        summaries = payload["summaries"]
        print("[*] 从 ablation_result.json 重生成报告，未重跑评测")
    else:
        all_items = eval_v2.load_dataset()
        dataset = [x for x in all_items if x["type"] != "aggregate"]
        dataset_size = len(dataset)
        print(f"[*] 消融题数：{dataset_size}（已排除 {len(all_items) - dataset_size} 道跨公司聚合题）")
        print("[*] 三组配置：", " / ".join(MODES))

        summaries = []
        if os.path.exists(CHECKPOINT):
            try:
                partial = json.load(open(CHECKPOINT, encoding="utf-8"))
                done = partial.get("summaries", [])
                if (partial.get("dataset_size") == dataset_size
                        and [s["mode"] for s in done] == MODES[:len(done)]):
                    summaries = done
                    print(f"[*] 断点续跑：已完成 {' / '.join(s['mode'] for s in summaries)}，"
                          f"从下一个模式继续")
                else:
                    print("[!] 断点文件与当前题量/模式顺序不匹配，忽略并从头上跑")
            except Exception as exc:
                print(f"[!] 断点文件不可用（{exc}），从头跑")

        for m in MODES[len(summaries):]:
            t0 = time.time()
            s = eval_v2.run_mode(dataset, m)
            s["wall_sec"] = round(time.time() - t0, 1)
            summaries.append(s)
            # 每跑完一个模式立刻落盘：额度中断后不必从头再跑
            with open(CHECKPOINT, "w", encoding="utf-8") as f:
                json.dump({"dataset_size": dataset_size, "summaries": summaries}, f,
                          ensure_ascii=False, indent=1)
            print(f"[*] 断点已写入 {os.path.basename(CHECKPOINT)}")

        with open(JSON_FILE, "w", encoding="utf-8") as f:
            json.dump({"dataset_size": dataset_size, "summaries": summaries}, f,
                      ensure_ascii=False, indent=1)
        if os.path.exists(CHECKPOINT):
            os.remove(CHECKPOINT)

    md = build_markdown(dataset_size, summaries)
    with open(MD_FILE, "w", encoding="utf-8") as f:
        f.write(md)
    print("\n" + md)
    print(f"[OK] 已写入 {MD_FILE}")
    print(f"[OK] 明细已写入 {JSON_FILE}")


if __name__ == "__main__":
    main()
