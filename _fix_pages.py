# -*- coding: utf-8 -*-
"""用 chunks 的真实页码回填 eval_dataset 的 gold_pages。

锚点是答案/证据里的原始数字串（去千分位、去空白后）在哪个 chunk 里出现。
找不到就报出来人工处理，绝不猜。
"""
import json
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.abspath(__file__))
ds = json.load(open(os.path.join(BASE, "eval_dataset.json"), encoding="utf-8"))
chunks = json.load(open(os.path.join(BASE, "chunks.json"), encoding="utf-8"))

from config import COMPANY_ALIASES, COMPANY_NAMES  # noqa: E402

NAME2CODE = dict(COMPANY_NAMES)
for a, c in COMPANY_ALIASES.items():
    NAME2CODE.setdefault(a, c)

by_code = {}
for c in chunks:
    by_code.setdefault(c["code"], []).append(c)

NUM_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2}")


def norm(s):
    return s.replace(",", "").replace(" ", "").replace("\n", "").replace("\t", "")


def anchors(item):
    """从 answer + evidence 抓原始数字串（至少 6 位整数或带 2 位小数）。"""
    txt = (item.get("answer") or "") + " " + (item.get("evidence") or "")
    out = []
    for m in NUM_RE.findall(txt):
        core = m.replace(",", "")
        if len(core.split(".")[0]) >= 4 or "." in core:
            out.append(core)
    # 去重保序
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res


def find_pages(code, anc):
    hits = []
    for c in by_code.get(code, []):
        t = norm(c["text"])
        if anc in t:
            hits.append(c["page"])
    return sorted(set(hits))


changed = 0
unresolved = []
for item in ds:
    if item["type"] in ("aggregate", "no_answer", "boundary"):
        item["gold_pages"] = []
        continue
    code = NAME2CODE.get(item.get("gold_company", ""))
    if not code:
        unresolved.append((item["id"], "公司识别失败"))
        continue

    got = []
    for anc in anchors(item):
        pages = find_pages(code, anc)
        if pages:
            got.extend(pages)
    got = sorted(set(got))

    if not got:
        unresolved.append((item["id"], f"未找到任何锚点数字 {anchors(item)[:3]}"))
        continue
    if got != item.get("gold_pages"):
        changed += 1
    item["gold_pages"] = got

json.dump(ds, open(os.path.join(BASE, "eval_dataset.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=2)

print(f"回填完成，页码有变化的题：{changed} / {len(ds)}")
print(f"未解决：{len(unresolved)}")
for i, why in unresolved:
    print(f"  #{i} {why}")
