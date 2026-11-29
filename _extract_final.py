# -*- coding: utf-8 -*-
"""临时脚本：从三季报 txt 原文抽取核心财务指标（可信题源）。

与 report.py 的区别：不走 find_tables()，直接在 get_text() 落盘的 txt 上按
「标签 → 数字序列」解析，避免无框线表格漏指标、列语义错位。

产出 _final_fin_20261129.json，并打印一张核对表。
"""
import glob
import json
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

from config import COMPANY_NAMES

BASE = os.path.dirname(os.path.abspath(__file__))

# 标签别名（按优先级）；注意有的公司标签跨行
LABELS = {
    "revenue": ["营业收入", "营业总收入"],
    "net_profit": ["归属于上市公司股东的净利润", "归属于本行股东的净利润",
                   "归属于母公司股东的净利润", "归属于上市公司股东的净利"],
    "deducted": ["扣除非经常性损益", "扣除非经常性损益后归属于本行股东的"],
    "cashflow": ["经营活动产生的现金流量净额"],
    "eps": ["基本每股收益"],
    "roe": ["加权平均净资产收益率"],
    "total_assets": ["总资产"],
}

UNIT_MULT = {"元": 1.0, "千元": 1e3, "万元": 1e4, "百万元": 1e6, "亿元": 1e8}


def quarterly_txt(code):
    files = [f for f in glob.glob(os.path.join(BASE, "data", f"{code}_*.txt"))
             if "annual" not in f]
    return sorted(files)[-1] if files else None


def page_of(txt, pos):
    page = 1
    for m in re.finditer(r"=== 第(\d+)页 ===", txt[:pos]):
        page = int(m.group(1))
    return page


def detect_mult(txt):
    """判断报表单位倍数。

    只在文件头部 1200 字里找「单位：千元」或「（人民币百万元，特别注明除外）」，
    不能全文搜——正文里「实现营业收入 1,309.71 亿元」这种描述会把单位带偏。
    """
    head = txt[:1200]
    for pat in (
        r"单位[:：]\s*(人民币)?\s*(百万元|千元|万元|亿元|元)",
        r"（\s*(人民币)?\s*(百万元|千元|万元|亿元)\s*[，,]",
        # 美的这类把单位写在指标标签里：「营业收入（千元）」，文件头没有单位说明
        r"(?:营业收入|营业总收入|总资产)\s*[（(]\s*(人民币)?\s*(百万元|千元|万元|亿元|元)\s*[）)]",
    ):
        m = re.search(pat, head)
        if m:
            unit = m.group(2)
            return UNIT_MULT.get(unit, 1.0), unit
    return 1.0, "元"


def tolerate_ws(alias):
    """把标签转成正则：字与字之间允许任意空白（PDF 常把长标签换行拆开）。"""
    return r"\s*".join(re.escape(ch) for ch in alias)


def num_tokens(win):
    """从窗口里按顺序取数字 token（含负数、千分位、整数、小数、—）。"""
    toks = re.findall(r"-[-\d,]+(?:\.\d+)?|[\d,]+(?:\.\d+)?|—|－", win)
    return [t.replace("—", "").replace("－", "") for t in toks]


def parse_label(txt, aliases, start_from=0):
    """返回 (值列表, 页码) —— 取章节内标签后紧跟的数字序列。"""
    for alias in aliases:
        for m in re.finditer(tolerate_ws(alias), txt):
            if m.start() < start_from:
                continue
            win = txt[m.end():m.end() + 260]
            # 会计括号 = 负数：(23,943,928,057.47) 必须转成 -23,943,928,057.47，
            # 否则万科这类全年亏损的公司会被读成盈利，方向完全反了
            win = re.sub(r"[（(]\s*(\d[\d,]*\.\d{2})\s*[）)]", r"-\1", win)
            # 截断到下一个中文指标名，避免把下一条指标的值吃进来
            cut = re.search(r"[\u4e00-\u9fa5]{4,}（|[一二三四五六]、", win)
            if cut:
                win = win[:cut.start()]
            vals = [v for v in num_tokens(win) if v not in ("",)]
            vals = [v for v in vals if re.fullmatch(r"-?[\d,]+(\.\d+)?", v)]
            if len(vals) >= 2:
                return vals[:4], page_of(txt, m.start())
    return [], None


out = {}
rows = []
for code, name in COMPANY_NAMES.items():
    path = quarterly_txt(code)
    if not path:
        continue
    txt = open(path, encoding="utf-8").read()
    mult, unit_name = detect_mult(txt)

    # 章节起点：优先「主要会计数据」，退化到全文
    i = txt.find("主要会计数据")
    if i < 0:
        i = txt.find("主要财务数据")
    if i < 0:
        i = 0

    rec = {"name": name, "file": os.path.basename(path), "unit": unit_name, "mult": mult}
    for key, aliases in LABELS.items():
        vals, pg = parse_label(txt, aliases, start_from=i)
        rec[key] = {"vals": vals, "page": pg}

    # 营收累计值（第 3 个值），换算成亿元，用于排序题核对
    rv = rec["revenue"]["vals"]
    if len(rv) >= 3:
        try:
            yi = float(rv[2].replace(",", "")) * mult / 1e8
            rec["revenue_yi"] = round(yi, 2)
        except Exception:
            rec["revenue_yi"] = None
    np_ = rec["net_profit"]["vals"]
    if len(np_) >= 3:
        try:
            rec["net_profit_yi"] = round(float(np_[2].replace(",", "")) * mult / 1e8, 2)
        except Exception:
            rec["net_profit_yi"] = None

    out[code] = rec
    rows.append((name, code, unit_name, rec.get("revenue_yi"), rec.get("net_profit_yi"),
                 len(rv), rv[:4] if rv else []))

with open(os.path.join(BASE, "_final_fin_20261129.json"), "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)

print("%-10s %-6s %-8s %10s %12s  %s" % ("公司", "代码", "单位", "营收(亿)", "归母净利(亿)", "营收原始值"))
print("-" * 100)
for name, code, unit, rev, npr, n, rv in sorted(rows, key=lambda x: -(x[3] or 0)):
    print("%-10s %-6s %-8s %10s %12s  %s" % (name, code, unit, rev, npr, rv))
