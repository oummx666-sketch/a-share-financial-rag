# -*- coding: utf-8 -*-
"""build_db.py —— 把已核对的财务指标落成 SQLite，供意图路由走结构化查询

为什么要有这个库：
    RAG 检索擅长回答「哪份报告第几页说了什么」，不擅长回答「这 20 家里谁最高」。
    排序、聚合、比较这类问题必须交给 SQL——这是 Phase 3 要救回来的 5 道聚合题。

数据口径：
    唯一数据源是 _gold_merged.json（P2 逐家回原文核对过），不是 report.py 的表格抽取
    （那张表对 5 家公司的列语义是错的，交接文档第三节有记录）。
    金额统一换算成「亿元」存 REAL，避免下游每次自己除 1e8 除错。

一个必须记住的坑：
    EPS 和 ROE 是比率，不能随报表单位放大。招行以「百万元」列报，
    旧脚本把 EPS 4.57 乘了 1e6 变成 4570000，建库时如果照抄会直接污染整列。

可追溯：
    原文核对过的特殊处理写在 OVERRIDE / FORCE_NULL 里，每条带原文出处；
    覆盖率写进 db_build_report.md，缺口标 NULL，不编数字填空。

用法：
    D:\\python\\python.exe build_db.py              # 建库 + 自检
    D:\\python\\python.exe build_db.py --no-shareholders   # 跳过股东表（不读 PDF，快）
"""
import json
import os
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "financial.db")
GOLD = os.path.join(BASE, "_gold_merged.json")
PROFILE = os.path.join(BASE, "data", "profile_cache.json")
REPORT = os.path.join(BASE, "db_build_report.md")

PERIOD = "2026Q3"
YI = 1e8

# 金额字段的合理区间（单位：元）。超出区间说明抽错了，宁可留空也不入库。
# 上限放到 1e15（100 万亿）：工行总资产 57.8 万亿、招行 13.8 万亿，用 1e13 会把银行全筛掉。
AMOUNT_GATE = (1e7, 1e15)        # 0.1 亿 ~ 100 万亿

# ---------------------------------------------------------------------------
# 人工核对过的覆盖值（值单位：亿元；eps 为元/股；roe 为 %）
# 每条都在 data/*.txt 原文里看过，备注写清页码与原始数字
# ---------------------------------------------------------------------------
OVERRIDE = {
    ("600036", "cashflow_yi"): (
        1461.88, "第1页 经营活动产生的现金流量净额 146,188（上年同期 176,134，同比 -17.00），表头单位：人民币百万元"),
    ("601318", "cashflow_yi"): (
        5668.72, "第2页 566,872（上年同期 340,147，同比 66.7），表头单位：人民币百万元；前 3 列「不适用」"),
    ("601318", "eps"): (
        5.55, "第2页 基本每股收益 0.23 / 3.69 / (93.8) / 5.55 / 7.56 / (26.6)，累计值取第 4 位 5.55"),
    ("601318", "roe"): (
        9.4, "第2页 加权平均净资产收益率 0.4 / 6.7 / 下降6.3个百分点 / 9.4 / 13.7，累计值取 9.4"),
    ("600030", "eps"): (
        2.01, "第1页 基本每股收益 8 列：累计 2.01 / 上年 1.53，2.01÷1.53-1=+31.4% 与披露的 +31.37% 吻合"),
    ("600030", "roe"): (
        10.21, "第1页 加权平均净资产收益率 累计 10.21 / 上年 8.23，差 +1.98 个百分点与披露的「增加1.98个百分点」吻合"),
    ("000002", "eps"): (
        -2.0069, "第2页 原文为 (2.0069)，会计括号=负数；旧正则只认两位小数，把负号丢了"),
    ("601398", "cashflow_yi"): (
        15446.50, "第2页 繁体公告 經營活動產生的現金流量淨額 1,544,650（同比 -0.29），单位人民币百万元"),
    ("601398", "roe"): (
        9.33, "第2页 繁体公告 加權平均權益回報率（%，年化）累計 9.33"),
    ("000333", "cashflow_yi"): (
        401.87, "第2页 40,187,380，表头单位千元；旧脚本漏乘 1e3，把 401.87 亿读成 0.4 亿"),

    # ---- 扣非：8 家因标签变体/跨行/单位写在标签里而漏抽，逐条回原文补 ----
    ("601318", "deducted_profit_yi"): (
        915.87, "第2页 扣除非经常性损益后的净利润 3,875/68,486/(94.3)/91,587/142,057/(35.5)，累计取 91,587 百万元"),
    ("000333", "deducted_profit_yi"): (
        287.88, "第2页 28,787,970，标签自带「（千元）」，累计值"),
    ("000333", "total_assets_yi"): (
        6291.11, "第2页 总资产（千元）629,110,812；gold 里 mult 记成 1.0，漏乘 1e3，会算成 6.29 亿"),
    ("002415", "deducted_profit_yi"): (
        126.96, "第2页 12,695,628,331.08 元，累计值"),
    ("300760", "deducted_profit_yi"): (
        76.29, "第1页管理层讨论原文「扣除非经常性损益后的净利润76.29亿元，同比下降0.81%」"),
    ("000568", "deducted_profit_yi"): (
        56.21, "第2页 5,620,637,939.28 元，累计值（比归母净利 56.71 亿略低，合理）"),
    ("000001", "deducted_profit_yi"): (
        391.24, "第2页 扣除非经常性损益后归属于本行股东的净利润 13,491/39,124，累计 39,124 百万元"),
    ("000001", "total_assets_yi"): (
        59523.54, "第2页 标签写作「资产总额」而非「总资产」，旧规则漏抽；5,952,354 百万元"),
    ("300059", "deducted_profit_yi"): (
        114.63, "第2页 11,463,112,307.40 元，累计值"),
}

# 原文确实没有可用绝对额 → 明确留空（而不是让错误值混进去）
FORCE_NULL = {
    ("600030", "deducted_profit_yi"): "原文主要指标表该行只披露同比 34.47%；gold 抽到的 96.10 亿与归母净利 310.22 亿矛盾（约为其 1/3，疑为单季或错列），未入库",
    ("000002", "cashflow_yi"): "原文 (222,235.10)/(588,934.78) 与主表「元」口径不一致（疑为万元），单位无法确认，未入库",
    ("600030", "cashflow_yi"): "原文主要指标表该行只披露同比 125.58% 与原因，无绝对额，未入库",
    ("601012", "cashflow_yi"): "原文该项为变动表（仅同比 -290.65%），旧抽取把它读成了扣非金额 -3,467,332,774.11，故留空",
}


def to_float(s):
    """把 '1,234.56' / '(23,943.93)' 转成 float；会计括号=负数。失败返回 None。"""
    if s is None:
        return None
    s = str(s).strip().replace(",", "").replace(" ", "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def cumulative(vals):
    """从数字序列里取「年初至报告期末」的累计值。

    4 列是 [单季, 单季同比, 累计, 累计同比]；2 列是 [累计, 累计同比]。
    返回 (值, 同比%) 或 (None, None)。
    """
    if not vals:
        return None, None
    if len(vals) >= 4:
        return to_float(vals[2]), to_float(vals[3])
    if len(vals) in (2, 3):
        return to_float(vals[0]), to_float(vals[1]) if len(vals) > 1 else None
    return None, None


def gated(v, gate=AMOUNT_GATE):
    """金额区间校验：区间外的值视为抽取失败。"""
    if v is None:
        return None
    return v if gate[0] <= abs(v) <= gate[1] else None


def load_industry():
    """从巨潮公司概况缓存里取「所属行业」，缺了返回空串，不编。"""
    if not os.path.exists(PROFILE):
        return {}
    with open(PROFILE, encoding="utf-8") as f:
        data = json.load(f)
    return {code: (rec.get("所属行业") or "").strip() for code, rec in data.items()}


def build_rows():
    with open(GOLD, encoding="utf-8") as f:
        gold = json.load(f)
    industry = load_industry()

    rows, notes, coverage = [], [], []

    for code, rec in gold.items():
        name = rec["name"]
        mult = rec.get("mult") or 1.0

        def amount(key):
            """取金额字段的「元」值：优先 raw，退化到 vals 的累计位并乘单位倍数。"""
            d = rec.get(key) or {}
            raw = d.get("raw")
            if raw is not None:
                return raw
            v, _ = cumulative(d.get("vals") or [])
            return None if v is None else v * mult

        revenue = amount("revenue")
        net_profit = amount("net_profit")
        total_assets = amount("total_assets")
        deducted = amount("deducted")

        # 同比：只在标准 4 列布局下取（8 列混合表的口径不一致，宁可留空）
        rev_yoy = None
        np_yoy = None
        if len((rec.get("revenue") or {}).get("vals") or []) == 4:
            rev_yoy = to_float(rec["revenue"]["vals"][3])
        if len((rec.get("net_profit") or {}).get("vals") or []) == 4:
            np_yoy = to_float(rec["net_profit"]["vals"][3])

        # 现金流：金额区间校验后再乘倍数
        cf_d = rec.get("cashflow") or {}
        cf = None
        if cf_d.get("raw") is not None:
            cf = cf_d["raw"]
        else:
            v, _ = cumulative(cf_d.get("vals") or [])
            cf = None if v is None else v * mult

        # EPS / ROE：比率，绝不乘 mult
        eps_d = rec.get("eps") or {}
        eps_v = eps_d.get("vals") or []
        eps = to_float(eps_v[2]) if len(eps_v) >= 3 else (to_float(eps_v[-1]) if eps_v else None)

        roe_d = rec.get("roe") or {}
        roe_v = roe_d.get("vals") or []
        roe = to_float(roe_v[2]) if len(roe_v) >= 3 else None

        # 先按「元」做区间校验，再统一换算成亿元入库
        def to_yi(v):
            v = gated(v)
            return None if v is None else round(v / YI, 4)

        row = {
            "code": code, "name": name, "industry": industry.get(code, ""), "period": PERIOD,
            "revenue_yi": to_yi(revenue), "revenue_yoy": rev_yoy,
            "net_profit_yi": to_yi(net_profit), "net_profit_yoy": np_yoy,
            "deducted_profit_yi": to_yi(deducted), "cashflow_yi": to_yi(cf),
            "total_assets_yi": to_yi(total_assets), "roe": roe,
        }

        # 覆盖与强制留空
        for (c, field), (val, why) in OVERRIDE.items():
            if c == code:
                row[field] = val
                notes.append((name, field, "覆盖：" + why))
        for (c, field), why in FORCE_NULL.items():
            if c == code:
                row[field] = None
                notes.append((name, field, "留空：" + why))

        # EPS / ROE 合理性兜底（比率不可能超过 200% 或低于 -200%）
        if row["roe"] is not None and not -200 <= row["roe"] <= 200:
            notes.append((name, "roe", f"留空：算出 {row['roe']}，超出合理区间，判定抽取错位"))
            row["roe"] = None

        rows.append(row)
        coverage.append((name, code, {k: row[k] is not None for k in
                                      ("revenue_yi", "net_profit_yi", "deducted_profit_yi",
                                       "cashflow_yi", "total_assets_yi", "roe",
                                       "revenue_yoy", "net_profit_yoy")}))

    rows.sort(key=lambda r: -(r["revenue_yi"] or 0))
    return rows, notes, coverage


def build_shareholders(with_pdf=True, refresh=False):
    """从三季报 PDF 抽前十大股东。只有部分公司能抽到，抽不到就留空。

    读 20 份 PDF 要 6 分钟，所以结果缓存到 _shareholders_cache.json：
    改指标时重跑建库不必再等一遍；股东表本身没变就不该重抽。
    """
    if not with_pdf:
        return [], []

    cache_path = os.path.join(BASE, "_shareholders_cache.json")
    if os.path.exists(cache_path) and not refresh:
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
        print("      复用股东表缓存（--refresh-shareholders 可强制重抽）")
        return cache["rows"], cache["log"]

    try:
        import report
    except Exception as e:                                  # pymupdf 缺失等
        print(f"[!] 跳过股东表：{type(e).__name__}: {e}")
        return [], []

    rows, log = [], []
    with open(GOLD, encoding="utf-8") as f:
        gold = json.load(f)

    for code, rec in gold.items():
        name = rec["name"]
        try:
            total, holders, _pages = report.extract_shareholders(code)
        except Exception as e:
            log.append([name, 0, f"抽取异常 {type(e).__name__}"])
            continue
        if not holders:
            log.append([name, 0, "未定位到股东表"])
            continue
        for i, (hname, nature, cnt, pct) in enumerate(holders, 1):
            rows.append({
                "code": code, "name": name, "rank": i,
                "holder_name": hname, "holder_type": nature or "",
                "shares": to_float(cnt), "pct": to_float(pct),
            })
        log.append([name, len(holders), "OK"])
        print(f"    {name:<8} 前十大股东 {len(holders)} 条")

    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump({"rows": rows, "log": log}, f, ensure_ascii=False, indent=1)
    return rows, log


SCHEMA = """
CREATE TABLE company_financials (
    code                TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    industry            TEXT,
    period              TEXT NOT NULL,
    revenue_yi          REAL,
    revenue_yoy         REAL,
    net_profit_yi       REAL,
    net_profit_yoy      REAL,
    deducted_profit_yi  REAL,
    cashflow_yi         REAL,
    total_assets_yi     REAL,
    roe                 REAL
);

CREATE TABLE shareholders (
    code        TEXT NOT NULL,
    name        TEXT NOT NULL,
    rank        INTEGER NOT NULL,
    holder_name TEXT NOT NULL,
    holder_type TEXT,
    shares      REAL,
    pct         REAL,
    PRIMARY KEY (code, rank)
);
"""


def write_db(rows, sh_rows):
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.executescript(SCHEMA)

    cols = ["code", "name", "industry", "period", "revenue_yi", "revenue_yoy",
            "net_profit_yi", "net_profit_yoy", "deducted_profit_yi", "cashflow_yi",
            "total_assets_yi", "roe"]
    cur.executemany(
        f"INSERT INTO company_financials ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [[r[c] for c in cols] for r in rows],
    )

    if sh_rows:
        cur.executemany(
            "INSERT INTO shareholders (code,name,rank,holder_name,holder_type,shares,pct)"
            " VALUES (?,?,?,?,?,?,?)",
            [[r["code"], r["name"], r["rank"], r["holder_name"],
              r["holder_type"], r["shares"], r["pct"]] for r in sh_rows],
        )

    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# 自检：直接对着评测集 #36~#40 的 gold 跑，建库对不对一眼看穿
# ---------------------------------------------------------------------------
def self_check(conn):
    cur = conn.cursor()

    def q(sql):
        return cur.execute(sql).fetchall()

    checks = []

    top_rev = q("SELECT name, revenue_yi FROM company_financials"
                " WHERE revenue_yi IS NOT NULL ORDER BY revenue_yi DESC LIMIT 3")
    checks.append((
        "#36 营收前三",
        [r[0] for r in top_rev],
        ["中国平安", "工商银行", "比亚迪"],
        " > ".join(f"{n}({v:.2f}亿)" for n, v in top_rev),
    ))

    top_np = q("SELECT name, net_profit_yi FROM company_financials"
               " WHERE net_profit_yi IS NOT NULL ORDER BY net_profit_yi DESC LIMIT 3")
    checks.append((
        "#37 净利前三",
        [r[0] for r in top_np],
        ["工商银行", "招商银行", "中国平安"],
        " > ".join(f"{n}({v:.2f}亿)" for n, v in top_np),
    ))

    bot_rev = q("SELECT name, revenue_yi FROM company_financials"
                " WHERE revenue_yi IS NOT NULL ORDER BY revenue_yi ASC LIMIT 3")
    checks.append((
        "#38 营收最低三家",
        [r[0] for r in bot_rev],
        ["洋河股份", "泸州老窖", "东方财富"],
        " < ".join(f"{n}({v:.2f}亿)" for n, v in bot_rev),
    ))

    loss = q("SELECT name, net_profit_yi FROM company_financials"
             " WHERE net_profit_yi < 0 ORDER BY net_profit_yi")
    checks.append((
        "#39 亏损家数",
        sorted(r[0] for r in loss),
        ["万科A", "隆基绿能"],
        "、".join(f"{n}({v:.2f}亿)" for n, v in loss) or "无",
    ))

    margin = q("SELECT name, net_profit_yi*100.0/revenue_yi AS m FROM company_financials"
               " WHERE revenue_yi IS NOT NULL AND net_profit_yi IS NOT NULL"
               " ORDER BY m DESC LIMIT 3")
    # P2 的 gold 写的是「贵州茅台最高」，实测东方财富 76.52% 才是第一（原文营收 155.60 亿、
    # 归母净利 119.07 亿），评测集 #40 已按原文改正。
    checks.append((
        "#40 净利率最高",
        [margin[0][0]] if margin else [],
        ["东方财富"],
        " > ".join(f"{n}({m:.2f}%)" for n, m in margin),
    ))

    print("\n自检（对照评测集 gold）")
    print("-" * 78)
    ok = 0
    for title, got, want, display in checks:
        passed = got == want
        ok += passed
        print(f"[{'OK ' if passed else 'FAIL'}] {title:<14} {display}")
        if not passed:
            print(f"       期望 {want}")
    print(f"\n{ok}/{len(checks)} 通过")

    # 覆盖率
    fields = ["revenue_yi", "revenue_yoy", "net_profit_yi", "net_profit_yoy",
              "deducted_profit_yi", "cashflow_yi", "total_assets_yi", "roe"]
    print("\n字段覆盖率（20 家）")
    print("-" * 78)
    cov = {}
    for f in fields:
        n = cur.execute(f"SELECT COUNT(*) FROM company_financials WHERE {f} IS NOT NULL").fetchone()[0]
        cov[f] = n
        bar = "█" * round(n / 20 * 20)
        print(f"  {f:<20} {n:>2}/20  {bar}")
    sh = cur.execute("SELECT COUNT(DISTINCT code) FROM shareholders").fetchone()[0]
    print(f"  {'shareholders(公司数)':<20} {sh:>2}/20")
    return ok == len(checks), cov, sh


def write_report(rows, notes, coverage, cov, sh_count, sh_log, passed):
    fields = ["revenue_yi", "revenue_yoy", "net_profit_yi", "net_profit_yoy",
              "deducted_profit_yi", "cashflow_yi", "total_assets_yi", "roe"]
    labels = {"revenue_yi": "营业收入", "revenue_yoy": "营收同比", "net_profit_yi": "归母净利",
              "net_profit_yoy": "净利同比", "deducted_profit_yi": "扣非净利",
              "cashflow_yi": "经营现金流", "total_assets_yi": "总资产", "roe": "ROE"}

    L = []
    L.append("# 建库报告 · financial.db\n")
    L.append(f"> 由 `build_db.py` 自动生成 · 报告期 {PERIOD} · 共 {len(rows)} 家公司\n")
    L.append(f"> 自检结果：{'5/5 通过' if passed else '未全部通过，先别接路由'}\n")

    L.append("\n## 一、字段覆盖率\n")
    L.append("| 字段 | 有效公司数 | 单位 |")
    L.append("| :--- | :---: | :--- |")
    for f in fields:
        unit = "%" if f.endswith("_yoy") or f == "roe" else "亿元"
        L.append(f"| {labels[f]} | {cov[f]}/20 | {unit} |")
    L.append(f"| 前十大股东 | {sh_count}/20 家 | 股 / % |")

    L.append("\n## 二、金额排行（亿元）\n")
    L.append("| 公司 | 营收 | 营收同比 | 归母净利 | 净利同比 | 扣非 | 经营现金流 | 总资产 | ROE |")
    L.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")

    def fmt(v, pct=False):
        if v is None:
            return "—"
        return f"{v:+.2f}%" if pct else f"{v:,.2f}"

    for r in rows:
        L.append("| {name} | {rev} | {ry} | {np} | {ny} | {ded} | {cf} | {ta} | {roe} |".format(
            name=r["name"], rev=fmt(r["revenue_yi"]), ry=fmt(r["revenue_yoy"], True),
            np=fmt(r["net_profit_yi"]), ny=fmt(r["net_profit_yoy"], True),
            ded=fmt(r["deducted_profit_yi"]), cf=fmt(r["cashflow_yi"]),
            ta=fmt(r["total_assets_yi"]), roe=fmt(r["roe"], True)))

    L.append("\n> 「—」= 原文未披露或抽取不可信，标空不入库，不用估值补。\n")

    L.append("\n## 三、人工核对与留空记录\n")
    if notes:
        L.append("| 公司 | 字段 | 处理 |")
        L.append("| :--- | :--- | :--- |")
        for name, field, why in notes:
            L.append(f"| {name} | {field} | {why} |")
    else:
        L.append("无。\n")

    if sh_log:
        L.append("\n## 四、股东表抽取情况\n")
        L.append("| 公司 | 条数 | 说明 |")
        L.append("| :--- | ---: | :--- |")
        for name, n, why in sh_log:
            L.append(f"| {name} | {n} | {why} |")
        L.append("\n> 只有 5 家能抽到前十大股东明细。其余公司季报把表头印在第 2 页、"
                 "数据行在第 3 页，跨页表头继承是 Phase 4 的表格保真解析要解决的，这里不编数据填补。\n")

    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    print(f"\n报告已写入 {os.path.basename(REPORT)}")


def main():
    with_sh = "--no-shareholders" not in sys.argv
    refresh = "--refresh-shareholders" in sys.argv

    print("[1/4] 读取已核对指标 + 行业分类")
    rows, notes, coverage = build_rows()
    print(f"      {len(rows)} 家，原始覆盖 {sum(1 for r in rows if r['revenue_yi'] is not None)} 家营收有效")

    print("[2/4] 抽股东表" + ("（读 PDF，稍慢）" if with_sh else "（已跳过）"))
    sh_rows, sh_log = build_shareholders(with_sh, refresh)

    print("[3/4] 写入 SQLite")
    conn = write_db(rows, sh_rows)
    print(f"      {DB_PATH}")

    print("[4/4] 自检")
    passed, cov, sh_count = self_check(conn)
    conn.close()

    write_report(rows, notes, coverage, cov, sh_count, sh_log, passed)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
