# -*- coding: utf-8 -*-
r"""p4b_validate.py — P4-B 结构、防串期和三类章节检索验收。

默认执行结构检查 + hybrid 实际检索（只调用嵌入，不调用生成模型）。
只检查，不修改 chunks.json、vectors.npy、评测集或数据库。

用法：
  D:\python\python.exe p4b_validate.py --structure
  D:\python\python.exe p4b_validate.py
"""
import argparse
from collections import Counter, defaultdict
import json
import os
import sys

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.abspath(__file__))
from annual_extract import CATEGORIES, CATEGORY_TITLES  # noqa: E402
from config import COMPANY_NAMES, detect_period  # noqa: E402


def load_json(path):
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def check_structure():
    chunks = load_json(os.path.join(BASE, "chunks.json"))
    baseline = load_json(os.path.join(BASE, "_p4a_baseline_backup", "chunks.json"))
    checks = []

    def record(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"[{'OK' if ok else 'FAIL'}] {name}: {detail}")

    q3 = [chunk for chunk in chunks if chunk.get("period") == "2026Q3"]
    annual = [chunk for chunk in chunks if chunk.get("period") == "2025A"]
    other = [chunk for chunk in chunks if chunk.get("period") not in ("2026Q3", "2025A")]

    record("三季报块数量", len(q3) == 761, f"{len(q3)} / 761")
    record("P4-A 前 761 块逐字段不变", chunks[:len(baseline)] == baseline,
           f"比较 {len(baseline)} 块")
    record("报告期枚举", not other, f"2026Q3={len(q3)}, 2025A={len(annual)}, 其他={len(other)}")
    record("ID 连续", [chunk.get("id") for chunk in chunks] == list(range(len(chunks))),
           f"0..{len(chunks) - 1}")
    record("必需字段", all(all(key in chunk for key in ("id", "code", "date", "period", "page", "text"))
                            for chunk in chunks), "id/code/date/period/page/text")

    coverage = defaultdict(set)
    for chunk in annual:
        if chunk.get("chunk_type") == "annual_section":
            coverage[chunk.get("section")].add(chunk["code"])
    for category in CATEGORIES:
        record(f"年报 {category} 覆盖", coverage[category] == set(COMPANY_NAMES),
               f"{len(coverage[category])}/{len(COMPANY_NAMES)}")

    record("年报块类型", all(chunk.get("chunk_type") == "annual_section" for chunk in annual),
           f"{sum(chunk.get('chunk_type') == 'annual_section' for chunk in annual)}/{len(annual)}")
    record("年报元信息", all("报告期：2025A" in chunk["text"] and "章节：" in chunk["text"]
                            for chunk in annual), "正文前缀含 2025A 与章节")

    # 只查“章节非空”会被导语蒙混过关，这里直接查正文是否真的包含关键内容。
    annual_text = defaultdict(str)
    for chunk in annual:
        if chunk.get("chunk_type") == "annual_section":
            annual_text[(chunk["code"], chunk.get("section"))] += chunk["text"]
    content_cases = [
        ("000002", "risk", "环境风险", 1500),
        ("000002", "events", "承诺事项", 3000),
        ("600519", "events", "关联交易", 3000),
        ("601318", "risk", "风险管理", 1000),
        ("600036", "risk", "信用风险", 2000),
    ]
    for code, section, keyword, min_len in content_cases:
        text = annual_text.get((code, section), "")
        record(f"章节完整性 · {code} {section}", len(text) >= min_len and keyword in text,
               f"{len(text)} 字 / 需≥{min_len} 字且含“{keyword}”")

    excerpt_chunks = sum(1 for chunk in chunks if "本节按篇幅上限节选" in chunk["text"])
    record("节选注记", excerpt_chunks > 0, f"{excerpt_chunks} 块带“节选”说明，避免把节选当全章")

    vectors = np.load(os.path.join(BASE, "vectors.npy"), mmap_mode="r")
    record("向量形状", vectors.shape == (len(chunks), 1024),
           f"{vectors.shape[0]}×{vectors.shape[1]} / {len(chunks)}×1024")

    period_cases = {
        "隆基绿能2026年前三季度归母净利润": "2026Q3",
        "贵州茅台2026年三季报扣非净利润": "2026Q3",
        "贵州茅台2025年年报主营业务": "2025A",
        "贵州茅台可能面对的风险": "2025A",
        "中国平安风险管理": "2025A",
        "万科A重要事项": "2025A",
        "工商银行业务综述": "2025A",
    }
    for question, expected in period_cases.items():
        actual = detect_period(question)
        record(f"period 识别 · {question}", actual == expected, f"{actual} / {expected}")

    summary = {
        "ok": all(check["ok"] for check in checks),
        "chunks": len(chunks),
        "q3_chunks": len(q3),
        "annual_chunks": len(annual),
        "annual_types": dict(Counter(chunk.get("chunk_type") for chunk in annual)),
        "sections": dict(Counter(chunk.get("section") for chunk in annual)),
        "coverage": {category: len(coverage[category]) for category in CATEGORIES},
        "excerpt_chunks": excerpt_chunks,
        "vector_shape": list(vectors.shape),
        "checks": checks,
    }
    return summary


CASES = [
    {
        "question": "隆基绿能2026年前三季度归母净利润是多少？",
        "period": "2026Q3", "code": "601012", "contains": "-4,713,270,772.66",
    },
    {
        "question": "贵州茅台2026年三季报扣非归母净利润是多少？",
        "period": "2026Q3", "code": "600519", "contains": "64,324,824,599.18",
    },
    {
        "question": "贵州茅台主营业务分行业情况是什么？",
        "period": "2025A", "code": "600519", "section": "business", "contains": "酒类",
    },
    {
        "question": "贵州茅台可能面对的风险是什么？",
        "period": "2025A", "code": "600519", "section": "risk", "contains": "宏观经济风险",
    },
    {
        "question": "中国平安风险管理包括哪些内容？",
        "period": "2025A", "code": "601318", "section": "risk", "contains": "风险管理组织架构",
    },
    {
        "question": "万科A2025年年报可能面对的风险有哪些？",
        "period": "2025A", "code": "000002", "section": "risk", "contains": "环境风险",
    },
    {
        "question": "万科A重要事项有哪些？",
        "period": "2025A", "code": "000002", "section": "events", "contains": "承诺事项",
    },
    {
        "question": "工商银行业务综述说了什么？",
        "period": "2025A", "code": "601398", "section": "business", "contains": "经营分部信息概要",
    },
]


def check_retrieval():
    from step6_search import search

    records = []
    for case in CASES:
        question = case["question"]
        results = search(question, top_k=5, mode="hybrid", verbose=False)
        periods = sorted({item.get("period") for item in results})
        codes = sorted({item.get("code") for item in results})
        texts = [item["text"] for item in results]
        period_ok = bool(results) and periods == [case["period"]]
        company_ok = bool(results) and codes == [case["code"]]
        section_ok = True
        if case.get("section"):
            title = CATEGORY_TITLES[case["section"]]
            section_ok = any(f"章节：{title}" in text for text in texts)
        content_ok = any(case["contains"] in text for text in texts)
        ok = period_ok and company_ok and section_ok and content_ok
        record = {
            **case,
            "ok": ok,
            "periods": periods,
            "codes": codes,
            "period_ok": period_ok,
            "company_ok": company_ok,
            "section_ok": section_ok,
            "content_ok": content_ok,
            "top1_page": results[0]["page"] if results else None,
            "top1_text": texts[0][:160] if texts else "",
        }
        records.append(record)
        print(f"[{'OK' if ok else 'FAIL'}] {question}")
        print(f"  period={periods} code={codes} section={section_ok} content={content_ok} Top1=P{record['top1_page']}")

    return {"ok": all(record["ok"] for record in records), "records": records}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--structure", action="store_true", help="只查结构，不调用检索 API")
    parser.add_argument("--json", default="_p4b_validation.json", help="结果 JSON 文件名")
    args = parser.parse_args()

    print("===== P4-B 结构与报告期检查 =====")
    structure = check_structure()
    retrieval = None
    if args.structure or not structure["ok"]:
        if not structure["ok"]:
            print("[!] 结构检查失败，跳过检索，避免在错误索引上继续验收。")
    else:
        print("\n===== P4-B hybrid 实际检索与防串期检查 =====")
        retrieval = check_retrieval()

    output = {
        "ok": structure["ok"] and (retrieval is None or retrieval["ok"]),
        "structure": structure,
        "retrieval": retrieval,
    }
    output_path = args.json
    if not os.path.isabs(output_path):
        output_path = os.path.join(BASE, output_path)
    with open(output_path, "w", encoding="utf-8") as file:
        json.dump(output, file, ensure_ascii=False, indent=2)
    print(f"\n结果写入：{output_path}")
    return 0 if output["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
