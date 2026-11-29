# -*- coding: utf-8 -*-
"""校验 eval_dataset.json：题量、类型分布、gold_pages 是否存在、答案数字是否真在原文里。

这是「不编数字」的机器兜底：fact 题答案里的原始数字必须在对应 (公司, 页码) 的
chunk 原文中出现，否则报错。
"""
import json
import os
import re
import sys
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.abspath(__file__))
ds = json.load(open(os.path.join(BASE, "eval_dataset.json"), encoding="utf-8"))
chunks = json.load(open(os.path.join(BASE, "chunks.json"), encoding="utf-8"))

# (code, page) -> 文本
pages = {}
for c in chunks:
    pages.setdefault((c["code"], c["page"]), []).append(c["text"])

from config import COMPANY_ALIASES, COMPANY_NAMES  # noqa: E402

NAME2CODE = dict(COMPANY_NAMES)
for alias, code in COMPANY_ALIASES.items():
    NAME2CODE.setdefault(alias, code)


def code_of(name):
    if not name:
        return None
    if name in COMPANY_NAMES:
        return name
    return NAME2CODE.get(name)


print(f"总题数：{len(ds)}")
print("类型分布：", dict(Counter(x["type"] for x in ds)))
print("id 是否 1..N 连续：", [x["id"] for x in ds] == list(range(1, len(ds) + 1)))

problems = []
for item in ds:
    code = code_of(item.get("gold_company", ""))
    gps = item.get("gold_pages") or []

    if gps:
        if not code:
            problems.append(f"#{item['id']} 有 gold_pages 但 gold_company 无法识别：{item.get('gold_company')}")
            continue
        for pg in gps:
            if (code, pg) not in pages:
                problems.append(f"#{item['id']} {item['gold_company']} 第{pg}页 在 chunks 中不存在")

    # 数字校验：只对本公司/本页的 fact、text 题做
    if item["type"] in ("fact", "text") and gps and code:
        text = "".join("".join(pages.get((code, pg), [])) for pg in gps)
        text_nodigit = text.replace(",", "").replace(" ", "")
        # 取答案里第一个带小数或 6 位以上的原始数字串
        cands = re.findall(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d[\d,]*\.\d{2}|\d{6,}", item["answer"])
        cands = [c.replace(",", "") for c in cands][:2]
        if not cands:
            # 文字结论题（如「未经审计」「不包含」）没有数字，人工已核，不报错
            continue
        for c in cands:
            # 去掉小数点后两位精度后再比，兼容 2,648.52 亿元 这种概数
            if c not in text_nodigit and c.split(".")[0] not in text_nodigit:
                problems.append(f"#{item['id']} 数字 {c} 未出现在 {item['gold_company']} 第{gps}页原文")

print("\n" + ("=" * 60))
if problems:
    print(f"发现 {len(problems)} 个问题：")
    for p in problems:
        print("  -", p)
else:
    print("全部校验通过：页码存在、fact/text 题答案数字都能在原文找到。")

# 统计各类占比
c = Counter(x["type"] for x in ds)
print("\n分类目标 vs 实际：")
target = {"fact": 15, "multi_hop": 10, "text": 10, "aggregate": 5, "no_answer": 7, "boundary": 3}
for k, v in target.items():
    print(f"  {k:10s} 目标{v:2d} 实际{c.get(k, 0):2d} {'OK' if c.get(k, 0) == v else '不一致'}")
