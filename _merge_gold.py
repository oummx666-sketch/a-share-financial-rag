# -*- coding: utf-8 -*-
"""临时脚本：合并自动抽取 + 人工核对 override，输出 20 家完整指标表。

override 里每条都在原文核对过（见注释里的原文数字），是评测集 gold 的唯一来源。
"""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.abspath(__file__))

# 四家格式特殊、自动抽取不可靠的公司：人工从原文抄录（乘数已折算到「元」）
OVERRIDE = {
    "601398": {  # 繁体港交所公告，第2页，单位人民币百万元
        "revenue": 667137 * 1e6, "net_profit": 285640 * 1e6, "total_assets": 57823437 * 1e6,
        "src": "600036 第2页（繁体公告）",
    },
    "601318": {  # 8 列结构（单季/上年同期/同比/累计/上年同期/同比），第2页
        "revenue": 728134 * 1e6, "net_profit": 96645 * 1e6, "total_assets": 14455313 * 1e6,
    },
    "600030": {  # 8 列（含调整前/调整后），第2页
        "revenue": 66590306144.15, "net_profit": 31021994688.23,
    },
    "300059": {  # 表头叫「营业总收入（元）」，第2页
        "revenue": 15559791853.09, "net_profit": 11907023170.67,
    },
    "000333": {  # 单位千元，单位写在标签里不在文件头
        "revenue": 367364936 * 1e3, "net_profit": 41393371 * 1e3,
    },
    "601012": {  # 亏损，抽取器把负号丢了
        "net_profit": -4713270772.66,
    },
}

fin = json.load(open(os.path.join(BASE, "_final_fin_20261129.json"), encoding="utf-8"))

merged = {}
for code, rec in fin.items():
    ov = OVERRIDE.get(code, {})
    out = {"name": rec["name"], "mult": rec["mult"], "unit": rec["unit"]}

    for key in ("revenue", "net_profit", "deducted", "cashflow", "eps", "roe", "total_assets"):
        vals = (rec.get(key) or {}).get("vals") or []
        page = (rec.get(key) or {}).get("page")

        if key in ov:
            out[key] = {"raw": ov[key], "page": page, "src": "override"}
            continue
        if not vals:
            out[key] = None
            continue

        # 判定「累计值」：多数 4 列是 [单季, 同比, 累计, 同比]；
        # 但也存在只有 2 个值（现金流）或 6 个值（8 列表）的情况。
        def to_float(s):
            return float(s.replace(",", ""))

        try:
            if key in ("total_assets",):
                value = to_float(vals[0]) * rec["mult"]
            elif len(vals) >= 3:
                value = to_float(vals[2]) * rec["mult"]
            else:
                value = None
        except Exception:
            value = None
        out[key] = {"raw": value, "page": page, "vals": vals}

    merged[code] = out

with open(os.path.join(BASE, "_gold_merged.json"), "w", encoding="utf-8") as f:
    json.dump(merged, f, ensure_ascii=False, indent=1)

print("%-10s %8s %10s %10s %12s" % ("公司", "单位", "营收亿", "净利亿", "总资产亿"))
print("-" * 60)
rows = []
for code, v in merged.items():
    def yi(k):
        d = v.get(k)
        if not d or d.get("raw") is None:
            return None
        return round(d["raw"] / 1e8, 2)
    rows.append((v["name"], code, v["unit"], yi("revenue"), yi("net_profit"), yi("total_assets")))

for name, code, unit, r, n, a in sorted(rows, key=lambda x: -(x[3] or 0)):
    print("%-10s %8s %10s %10s %12s" % (name, unit, r, n, a))
