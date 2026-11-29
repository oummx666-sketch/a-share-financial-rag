# -*- coding: utf-8 -*-
"""
report.py —— 六块结构化报告

输入一家公司的代码，输出六块：

    一、基本档案   巨潮公司概况（行业、法人、注册地、上市日期…）
    二、财务概览   三季报《主要会计数据和财务指标》表
    三、股权结构   三季报《前十名股东持股情况表》
    四、业务产品   年报《主营业务分行业/分产品》表 + 管理层讨论
    五、风险提示   年报《可能面对的风险》章节
    六、近期动态   三季报《重要事项》+ 年报《重大事项》

--------------------------------------------------------------------------
为什么是「结构化抽取 + RAG」混合，而不是全靠 RAG？

    RAG 擅长「在一堆文字里找相关段落」，但让它「把 10 个数字精确抄出来」
    非常不可靠——模型会串行、会少一位、会把同比当绝对值。财报数字必须
    用代码从表格里精确取，模型只负责把取到的结果组织成人话。

    这也正是这个项目解决「聚合题失败」的思路：
    聚合要算，不能检索。交接文档里那次「20 家里谁营收最高」答错，
    根因就是拿检索去干了 SQL 的活。

--------------------------------------------------------------------------
两个真实存在的坑（代码里都处理了）：

  1. PDF 表格里的数字是碎的：'4026748268456\\n, , , .'
     → 见 fix_number()，A 股财报通用规律：小数固定 2 位，逗号即千分位。

  2. 银行/保险的报表结构和制造业不一样（没有"营业收入"这一行，
     叫"营业总收入"或"利息净收入"），所以每个指标都给多个候选名，
     抽不到就标"未在报告中定位到"，绝不瞎编。

用法：
    D:\\python\\python.exe report.py 贵州茅台
    D:\\python\\python.exe report.py 600519 --json
"""
import glob
import json
import os
import re
import sys
from datetime import date, timedelta

import pymupdf

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
ANNUAL_DIR = os.path.join(DATA_DIR, "annual")
PROFILE_CACHE = os.path.join(DATA_DIR, "profile_cache.json")
ANNOUNCE_CACHE = os.path.join(DATA_DIR, "announce_cache.json")

# 公司清单统一放在 config.py（工程红线 1），这里只做「名称 -> 代码」的反查
from config import COMPANY_NAMES  # noqa: E402

NAME_TO_CODE = {v: k for k, v in COMPANY_NAMES.items()}


# ===========================================================================
# 0. 基础工具
# ===========================================================================

def _group3(s):
    """'168774585187' -> '168,774,585,187'"""
    if len(s) <= 3:
        return s
    out = []
    while len(s) > 3:
        out.insert(0, s[-3:])
        s = s[:-3]
    out.insert(0, s)
    return ",".join(out)


def fix_number(raw):
    r"""把 PDF 抽出来的错乱数字还原：'4026748268456\n, , , .' -> '40,267,482,684.56'

    PDF 表格里数字右对齐，逗号/小数点的字形和数字横向错开，PyMuPDF 按坐标
    排序后就成了「数字串 + 标点串」。A 股财报的规律很稳定：
      · 标点串有 '.'  → 小数固定 2 位，整数部分 = 数字串去掉末 2 位
      · 标点串没 '.'  → 纯整数（股东户数、股数）
      · 整数部分按 3 位一组加逗号

    注意：三季报的千分位是千分位逗号，年报的千分位是**空格**
    （'168 774 585 187.65'），去掉空格后逗号信息就没了。
    所以不能数逗号个数来决定分组次数，直接按 3 位分组才通用。
    """
    s = raw.replace("\n", "").replace(" ", "")
    digits = re.sub(r"[^0-9]", "", s)
    if not digits:
        return raw.strip()
    marks = re.findall(r"[.,\-−]", s)
    neg = any(m in "-−" for m in marks)

    if "." in marks:
        if len(digits) < 3:
            return raw.strip()
        intpart, decpart = digits[:-2], digits[-2:]
    else:
        intpart, decpart = digits, ""

    out = _group3(intpart)
    if decpart:
        out += "." + decpart
    return ("-" if neg else "") + out


def resolve_code(keyword):
    """公司名或代码 -> 6 位代码。"""
    kw = keyword.strip()
    if kw in COMPANY_NAMES:
        return kw
    if kw in NAME_TO_CODE:
        return NAME_TO_CODE[kw]
    # 允许模糊（"茅台" -> 贵州茅台）
    for name, code in NAME_TO_CODE.items():
        if kw and (kw in name or name in kw):
            return code
    return None


def find_pdf(code, kind="quarterly"):
    """找 PDF。kind=quarterly 用 data/，annual 用 data/annual/。"""
    base = ANNUAL_DIR if kind == "annual" else DATA_DIR
    hits = sorted(glob.glob(os.path.join(base, f"{code}_*.pdf")))
    return hits[-1] if hits else None


def iter_tables(pdf_path, pages=None):
    """遍历 PDF 里的表格，yield (页码, 二维数组)。pages 为 None 时全扫。"""
    doc = pymupdf.open(pdf_path)
    try:
        rng = pages if pages is not None else range(len(doc))
        for pno in rng:
            if pno >= len(doc):
                continue
            try:
                tabs = doc[pno].find_tables()
            except Exception:
                continue
            for t in tabs.tables:
                try:
                    data = t.extract()
                except Exception:
                    continue
                if data:
                    yield pno + 1, data
    finally:
        doc.close()


def pages_with(pdf_path, keyword, limit=400):
    """返回含关键词的页码（0-based 列表）。年报 200 页，先定位再抽表才快。"""
    doc = pymupdf.open(pdf_path)
    try:
        hits = []
        for i, page in enumerate(doc):
            if i >= limit:
                break
            if keyword in page.get_text():
                hits.append(i)
        return hits
    finally:
        doc.close()


def flat(row):
    """把一行单元格拼成一个字符串，方便做关键词判断。"""
    return "".join((c or "") for c in row).replace("\n", "").replace(" ", "")


# ===========================================================================
# 1. 基本档案
# ===========================================================================

PROFILE_FIELDS = [
    ("公司名称", "公司全称"),
    ("A股简称", "证券简称"),
    ("A股代码", "证券代码"),
    ("所属行业", "所属行业"),
    ("所属市场", "上市板块"),
    ("法人代表", "法定代表人"),
    ("注册资金", "注册资本"),
    ("成立日期", "成立日期"),
    ("官方网站", "公司官网"),
    ("注册地址", "注册地址"),
    ("主营业务", "主营业务"),
]


def fetch_profile(code):
    """从巨潮拉公司概况，带本地缓存。

    为什么用巨潮不用东财：东财 push2 接口限流很凶（交接文档记过，今天又复现了
    Push2RateLimitError），巨潮 0.7 秒就回来了。
    """
    cache = {}
    if os.path.exists(PROFILE_CACHE):
        with open(PROFILE_CACHE, encoding="utf-8") as f:
            cache = json.load(f)
    if code in cache:
        return cache[code], "cache"

    import akshare as ak
    try:
        df = ak.stock_profile_cninfo(symbol=code)
        row = df.iloc[0].to_dict()
        cache[code] = {str(k): ("" if v is None else str(v)).strip()
                       for k, v in row.items()}
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(PROFILE_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=1)
        return cache[code], "api"
    except Exception as e:
        print(f"[!] 巨潮公司概况拉取失败：{type(e).__name__}: {str(e)[:80]}", file=sys.stderr)
        return {}, "fail"


def block_profile(code):
    prof, src = fetch_profile(code)
    items = []
    for key, label in PROFILE_FIELDS:
        val = prof.get(key, "")
        if val and val not in ("--", "-", "None"):
            items.append((label, val))

    # 兜底：至少保证名称和代码
    if not items:
        items = [("证券简称", COMPANY_NAMES.get(code, "")), ("证券代码", code)]

    note = "数据来源：巨潮资讯 · 公司概况"
    if src == "cache":
        note += "（本地缓存）"
    return {
        "key": "profile",
        "title": "一、基本档案",
        "items": items,
        "source": note,
    }


# ===========================================================================
# 2. 财务概览
# ===========================================================================

# 指标名 -> 候选行标签（制造业用"营业收入"，银行可能叫"营业总收入"）
METRIC_ALIASES = [
    ("营业总收入", ["营业总收入"]),
    ("营业收入", ["营业收入", "营业总收入"]),
    ("归母净利润", ["归属于上市公司股东的净利润", "归属于母公司股东的净利润",
                    "归属于本行股东的净利润", "归属于母公司股东的净利润"]),
    ("扣非净利润", ["扣除非经常性损益的净利润", "扣除非经常性损益后归属于",
                    "归属于上市公司股东的扣除非经常性损益的净利润"]),
    ("经营现金流净额", ["经营活动产生的现金流量净额"]),
    ("基本每股收益", ["基本每股收益"]),
    ("加权平均ROE", ["加权平均净资产收益率"]),
    ("总资产", ["总资产"]),
]

# 列语义：表头里出现这些字样时，这一列是什么
#
# 注意判断顺序（这里踩过坑）：
#   "本报告期末" 同时含 "本报告期" 和 "末"，它是个时点数，不是本期发生额
#   "年初至报告期末" 含 "年初" 和 "末"，它是累计发生额，不是同比
#   → 先判「是不是同比列」，再判「是不是时点」，最后才判「本期/累计」
def classify_col(h):
    h = h.replace("\n", "").replace(" ", "")
    if not h:
        return None
    is_delta = ("增减" in h) or ("变动" in h) or ("比上" in h) or ("%" in h)
    is_end = "末" in h
    is_cum = "年初" in h or "累计" in h
    is_last = "上年" in h

    if is_delta:
        if is_cum:
            return "累计同比"
        if is_end:
            return "期末同比"
        return "本期同比"
    if is_end:
        if is_last:
            return "上年末"
        if is_cum:
            # 「年初至报告期末」是累计发生额，不是时点数——这里错一次就会
            # 把茅台 1309 亿的前三季营收显示成"期末"，含义完全变了
            return "累计"
        return "期末"
    if is_cum:
        return "累计"
    return "本期"


# 表头行的判据：至少两个单元格含这些字样。
# 不能用「有 2 个单元格能分类」——数据行的数字都会被 classify_col 判成"本期"，
# 那样数据行就会被当成表头，列语义全乱。
HEADER_HINTS = ("本报告期", "年初至报告", "上年度末", "增减", "变动", "期末")


def detect_unit(pdf_path, pages=range(0, 4)):
    """识别报表金额单位，返回 (倍数, 说明)。

    为什么必须做：招行/工行的报表单位是「人民币百万元」，不是元。
    同一张表按「元」显示，营收就会从 2649 亿变成 26.49 万——不是排版问题，
    是事实错误。而单位声明的位置也不固定：制造业写在正文「单位：元」，
    银行写在表格第一格「（人民币百万元 特别注明除外）」。
    """
    doc = pymupdf.open(pdf_path)
    try:
        txt = "\n".join(doc[i].get_text() for i in pages if i < len(doc))
    finally:
        doc.close()

    m = re.search(r"单位[:：]\s*(?:人民币)?\s*(亿元|百万元|万元|千元|元)", txt)
    if not m:
        m = re.search(r"[（(]\s*人民币\s*(亿元|百万元|万元|千元|元)", txt)
    if not m:
        return 1, "元（未标注，按元处理）"

    label = m.group(1)
    mult = {"亿元": 1e8, "百万元": 1e6, "万元": 1e4, "千元": 1e3, "元": 1}[label]
    return mult, f"人民币{label}"


def extract_financials(code):
    """从三季报表格里抽主要会计数据。返回 (dict 指标->列值, 页码集合, 单位倍数, 单位说明)。"""
    pdf = find_pdf(code, "quarterly")
    if not pdf:
        return {}, set(), 1, "元"

    unit, unit_label = detect_unit(pdf)
    result = {}
    page_hits = set()
    col_map = None          # 当前表格的列语义列表（按列序）

    for pno, data in iter_tables(pdf, pages=range(0, min(5, 20))):
        for row in data:
            cells = [(c or "").strip() for c in row]
            joined = flat(row)
            if not joined:
                continue

            # --- 表头行：至少 2 个单元格含表头线索词 ---
            if cells and sum(1 for c in cells if any(h in c for h in HEADER_HINTS)) >= 2:
                col_map = [classify_col(c) for c in cells]
                continue

            # --- 数据行：首列匹配指标名 ---
            first = cells[0].replace("\n", "").replace(" ", "") if cells else ""
            if not first:
                continue
            for label, aliases in METRIC_ALIASES:
                if label in result:
                    continue
                if not any(a in first for a in aliases):
                    continue
                # 排除「总资产收益率/总资产回报率」这类被"总资产"误命中的行
                if label == "总资产" and re.search(r"(收益|回报|周转|负债)率", first):
                    break
                # 收集这一行的数值
                vals = []
                seen_sem = set()
                for ci, c in enumerate(cells):
                    if ci == 0 or not c:
                        continue
                    fixed = fix_number(c)
                    if not re.search(r"\d", fixed):
                        continue
                    sem = col_map[ci] if col_map and ci < len(col_map) else f"列{ci}"
                    sem = sem or f"列{ci}"
                    # 同一列语义只取第一个非空值：招行的稀疏表里
                    # 「报告期末 / 上年末 / 报告期末比」三列会都被判成"期末"，
                    # 不去重的话最后一个值（同比 5.28）会把真的总资产顶掉
                    if sem in seen_sem:
                        continue
                    seen_sem.add(sem)
                    vals.append((sem, fixed))
                if vals:
                    result[label] = vals
                    page_hits.add(pno)
                break

    return result, page_hits, unit, unit_label


AMOUNT_LABELS = {"营业总收入", "营业收入", "归母净利润", "扣非净利润",
                 "经营现金流净额", "总资产"}

SHOW_ORDER = [
    ("本期", "本季"),
    ("本期同比", "本季同比"),
    ("累计", "前三季"),
    ("累计同比", "累计同比"),
    ("期末", "期末"),
    ("上年末", "上年末"),
    ("期末同比", "期末同比"),
]


def fmt_amount(v, unit=1):
    """把 '130,970,743,649.04' 显示成 '1,309.71 亿'，财报里这样更好读。

    unit 是报表单位倍数（百万元=1e6），不做的话招行的 13,760,456 会显示成
    「1,376.05 万」，其实是 13.76 万亿。
    """
    try:
        num = float(v.replace(",", "")) * unit
    except Exception:
        return v
    a = abs(num)
    if a >= 1e8:
        return f"{num / 1e8:,.2f} 亿"
    if a >= 1e4:
        return f"{num / 1e4:,.2f} 万"
    return v


def block_financials(code):
    data, pages, unit, unit_label = extract_financials(code)
    if not data:
        return {
            "key": "financials", "title": "二、财务概览",
            "items": [], "source": "三季报",
            "note": "未能在三季报中定位到财务指标表（可能是报表结构特殊，需人工核对）",
        }

    items = []
    for label, vals in data.items():
        d = dict(vals)
        parts = []
        for key, name in SHOW_ORDER:
            if key not in d or not re.search(r"\d", d[key]):
                continue
            v = d[key]
            # 同比列是百分比，不乘报表单位。乘了会出「本季同比 641.00 万%」
            if "同比" in key and "百分点" not in v:
                parts.append(f"{name} {v}%")
                continue
            if label in AMOUNT_LABELS:
                v = fmt_amount(v, unit)
            parts.append(f"{name} {v}")
        if not parts:
            parts = [f"{k} {v}" for k, v in vals]
        items.append((label, " · ".join(parts)))

    pg = "、".join(str(p) for p in sorted(pages))
    return {
        "key": "financials", "title": "二、财务概览",
        "items": items,
        "source": f"2026 年三季报 · 第 {pg} 页",
        "note": f"报表单位：{unit_label}。本季＝第三季度单季，前三季＝年初至报告期末。"
                "数字从 PDF 表格精确抽取，未经模型改写。",
        "raw": data,
    }


# ===========================================================================
# 3. 股权结构
# ===========================================================================

def extract_shareholders(code):
    """抽股东总数 + 前十大股东。返回 (总数, [(名称, 性质, 持股数, 比例)], 页码)。

    这里踩过一个坑：原来用一个 in_holder_table 布尔量跨表保持状态，
    结果股东表结束后，第 5 页的资产负债表（"货币资金 / 拆出资金…"）也被
    当成股东行，抽出一堆「货币资金 49,926,813,769.81 股 · 占比 51,690,610,946.50%」。
    改成一张表一张表独立判断，状态不外溢；再用「比例必须 ≤ 100」兜底。
    """
    pdf = find_pdf(code, "quarterly")
    if not pdf:
        return None, [], set()

    total = None
    holders = []
    page_hits = set()
    prev_was_holder = False

    for pno, data in iter_tables(pdf, pages=range(0, min(6, 60))):
        # 1) 这张表有没有股东表头
        header_i = None
        for i, row in enumerate(data):
            j = flat(row)
            if "股东名称" in j and ("持股比例" in j or "持股数" in j):
                header_i = i
                break

        # 前十大股东经常跨页：第 3 页 4 个，第 4 页续表 6 个，但续表没有表头。
        # 记住上一张是不是股东表，续页才接得上；再用「资产/负债/项目」把财报表挡掉。
        rows_start = None
        if header_i is not None:
            rows_start = header_i + 1
            prev_was_holder = True
        elif prev_was_holder and len(holders) < 10:
            head3 = "".join(flat(r) for r in data[:3])
            if not any(k in head3 for k in ("资产", "负债", "项目", "期末余额",
                                            "经营活动", "投资活动", "筹资活动")):
                rows_start = 0
            else:
                prev_was_holder = False
        else:
            prev_was_holder = False

        if rows_start is None:
            # 不是股东表：只顺便捞一下「股东总数」（银行常写成文字段落）
            if total is None:
                for row in data:
                    if "股东总数" in flat(row):
                        for c in row:
                            fx = fix_number(c or "")
                            if re.fullmatch(r"[\d,]{4,}", fx):
                                total = fx
                                page_hits.add(pno)
                                break
            continue

        page_hits.add(pno)

        # 2) 股东总数常在表头上面一行
        if total is None:
            for row in data[:rows_start]:
                if "股东总数" in flat(row):
                    for c in row:
                        fx = fix_number(c or "")
                        if re.fullmatch(r"[\d,]{4,}", fx):
                            total = fx
                            break

        # 3) 逐行抽股东
        for row in data[rows_start:]:
            cells = [(c or "").strip() for c in row]
            name = cells[0].replace("\n", "") if cells else ""
            if len(name) < 3 or not re.search(r"[\u4e00-\u9fa5]", name):
                continue
            if any(k in name for k in ("股东名称", "合计", "备注", "注", "股份状态")):
                continue

            nature = ""
            for c in cells[1:3]:
                if re.search(r"(国有法人|境内法人|境外法人|境内自然人|境外自然人|"
                             r"法人|自然人|其他|未知|国家)", c):
                    nature = c.replace("\n", "")
                    break

            nums = []
            for c in cells[1:]:
                fx = fix_number(c)
                if re.fullmatch(r"[\d,]+(\.\d{2})?", fx):
                    nums.append(fx)

            # 至少是「持股数 + 比例」，且比例必须落在 0~100
            if len(nums) >= 2:
                try:
                    pct = float(nums[1].replace(",", ""))
                except Exception:
                    continue
                if 0 < pct <= 100:
                    holders.append((name, nature, nums[0], f"{pct:.2f}"))
            if len(holders) >= 10:
                break

        if len(holders) >= 10:
            break

    return total, holders[:10], page_hits


def block_shareholders(code):
    total, holders, pages = extract_shareholders(code)
    items = []
    if total:
        items.append(("股东总数", f"{total} 户"))
    for i, (name, nature, cnt, pct) in enumerate(holders, 1):
        tail = f"（{nature}）" if nature else ""
        items.append((f"{i}. {name}{tail}", f"{cnt} 股 · 占比 {pct}%"))

    if not items:
        return {
            "key": "shareholders", "title": "三、股权结构",
            "items": [], "source": "三季报",
            "note": "未在三季报中定位到股东表（部分银行用文字段落披露，需人工核对）",
        }

    pg = "、".join(str(p) for p in sorted(pages))
    return {
        "key": "shareholders", "title": "三、股权结构",
        "items": items,
        "source": f"2026 年三季报 · 第 {pg} 页",
        "note": "前十大股东，按报告期末持股排序。",
    }


# ===========================================================================
# 4~6. 年报里抽（业务 / 风险 / 动态）
# ===========================================================================

BIZ_TAGS = ["分行业", "分产品", "分地区", "分销售模式"]


def extract_business_tables(code):
    """从年报抽「主营业务分行业/分产品/分地区/分销售模式」表。

    返回 [(维度, [[类别, 收入, 成本, 毛利率, 收入同比, 成本同比, 毛利率同比], ...])]

    为什么不用原文节选：财报表格在 PDF 文本层里是「每个单元格一行」，
    原文抽出来是「酒类 / 168,774,585.19 / 14,805,900.14 / 91.23...」竖排一列，
    人根本读不了。必须用 find_tables 拿回二维结构再排版。
    """
    pdf = find_pdf(code, "annual")
    if not pdf:
        return []

    # 年报里这套表有两种标题写法，必须都找：
    #   茅台/隆基/伊利/恒瑞/中信：'主营业务分行业、分产品、分地区情况'
    #   五粮液/比亚迪/宁德/美的/格力…：'（1）营业收入构成' + 下面才是分行业表
    # 只按前者找，20 家里只能抽到 5 家。
    pages = sorted(
        set(pages_with(pdf, "主营业务分行业", limit=120))
        | set(pages_with(pdf, "营业收入构成", limit=120))
    )
    if not pages:
        pages = pages_with(pdf, "分行业", limit=120)
    if not pages:
        return []

    out, seen = [], set()
    for pno, data in iter_tables(pdf, pages=pages[:6]):
        for i, row in enumerate(data):
            first = (row[0] or "").replace("\n", "").strip()
            if first not in BIZ_TAGS or first in seen:
                continue

            rows = []
            for r in data[i + 1:i + 12]:
                cells = [fix_number(c) if c else "" for c in r]
                name = cells[0].replace("\n", "").strip()
                # 遇到下一个维度（「主营业务分产品情况」或「分产品」表头）就收手，
                # 否则分行业的表会把分产品的行也一起吃进来
                if name.endswith("情况") or name in BIZ_TAGS:
                    break
                if not name:
                    continue
                if len(cells) < 3 or not re.search(r"\d", cells[1]):
                    continue          # 表头行（"营业收入"不含数字）
                rows.append(cells)
            if rows:
                out.append((first, rows))
                seen.add(first)
    return out


def block_business(code):
    tables = extract_business_tables(code)
    items = []
    for dim, rows in tables:
        lines = []
        for cells in rows:
            name = cells[0].replace("\n", "").strip()
            line = f"{name}：收入 {fmt_amount(cells[1])}"
            if len(cells) > 3 and re.search(r"\d", cells[3]):
                line += f" · 毛利率 {cells[3]}%"
            if len(cells) > 4 and re.search(r"\d", cells[4]):
                line += f" · 同比 {cells[4]}%"
            lines.append(line)
        items.append((dim.replace("分", "按", 1), "\n".join(lines)))

    sec = annual_sections(code).get("business", "")
    if not items and not sec:
        return {"key": "business", "title": "四、业务与产品", "items": [],
                "source": "2025 年年报",
                "note": "未在年报中定位到主营业务章节，需人工核对"}

    note = "收入来自年报《主营业务分行业/分产品情况》表，按年口径。"
    if not items and sec:
        items = [("主营业务（原文）", sec[:800])]
        note = "未抽到结构化业务表，此处为年报原文节选。"
    return {
        "key": "business", "title": "四、业务与产品",
        "items": items,
        "source": "2025 年年报 · 管理层讨论与分析",
        "note": note,
        "raw": sec,
    }


def _strip_toc(text):
    """去掉目录行。'第五节 重要事项........ 37' 这类带引导点 + 页码的行。

    不去的后果：grab('第五节 重要事项') 会命中目录，输出「第五节 重要事项……37」
    这种目录内容，看起来像抓到了，其实是空的。
    """
    out = []
    for ln in text.split("\n"):
        if re.search(r"[.·]{4,}\s*\d+\s*$", ln):
            continue
        out.append(ln)
    return "\n".join(out)


_SECTION_CACHE = {}


def annual_sections(code):
    """在年报里定位章节文本。返回 dict(business/risk/events -> str)。

    带模块级缓存：build_report 会连调三次，年报有 100+ 页，不能重复读三遍。
    """
    if code in _SECTION_CACHE:
        return _SECTION_CACHE[code]

    pdf = find_pdf(code, "annual")
    if not pdf:
        return {}

    doc = pymupdf.open(pdf)
    try:
        full = "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()
    full = _strip_toc(full)

    def grab(start_pat, end_pats, max_len=2500):
        m = re.search(start_pat, full)
        if not m:
            return ""
        seg = full[m.end():]          # 从匹配“结束处”开始，不是固定跳 200 字
        cut = len(seg)
        for ep in end_pats:
            me = re.search(ep, seg)
            if me and me.start() < cut:
                cut = me.start()
        return seg[:min(cut, max_len)].strip()

    def grab_last(start_pat, end_pats, max_len=2500, min_len=15):
        """从后往前找匹配，取第一段内容够长的。

        为什么不用 grab：「可能面对的风险」在正文开头常有一句
        「详见本报告第三节可能面对的风险」，目录里也有一份。用第一个匹配会
        抓到这句空话，真正的章节在几百页之后。

        min_len 只能设很小（15 字）：茅台的风险章节就一句
        「一是宏观经济风险；二是安全风险；三是舆情风险；四是环境保护风险。」，
        设成 80 会把真内容过滤掉，反而让茅台的风险块变空。
        """
        matches = list(re.finditer(start_pat, full))
        for m in reversed(matches):
            seg = full[m.end():]
            cut = len(seg)
            for ep in end_pats:
                me = re.search(ep, seg)
                if me and me.start() < cut:
                    cut = me.start()
            text = seg[:min(cut, max_len)].strip()
            # 指引性文字不算章节内容：「详见本报告第三节…」这类只是路标
            if ("详见本报告" in text or "参见本报告" in text) and len(text) < 300:
                continue
            if len(text) >= min_len:
                return text
        return ""

    END_SUB = r"\n[（(][一二三四五六七八九十]+[）)]"
    END_SEC = r"\n第[一二三四五六七八九十]+节"
    END_NUM = r"\n[(（]\d+[)）]\s*[.．]"

    # 风险章节的标题各家用得不一样，按可能性从具体到宽泛依次试
    RISK_PATTERNS = [
        r"[（(][一二三四五六七八九十]+[）)]\s*可能面对的风险",
        r"可能面对的风险",
        r"可能面临的.{0,4}风险",
        r"公司可能面对的风险及应对措施",
        r"(?:未来发展)?面临的主要风险",
        r"可能存在的风险",
    ]
    risk_text = ""
    for pat in RISK_PATTERNS:
        risk_text = grab_last(pat, [END_SEC, END_SUB, END_NUM], max_len=2000)
        if risk_text:
            break

    result = {
        "business": grab(
            r"主营业务分行业[^\n]{0,40}",
            [END_SEC, END_NUM, END_SUB, r"\n[一二三四五六七八九十]+、"],
            2500,
        ),
        "risk": risk_text,
        "events": grab(
            r"第[一二三四五六七八九十]+节\s*重要事项[^\n]{0,20}",
            [END_SEC],
            2000,
        ),
    }
    _SECTION_CACHE[code] = result
    return result


def block_risks(code):
    sec = annual_sections(code).get("risk", "")
    if not sec:
        return {"key": "risks", "title": "五、风险提示", "items": [],
                "source": "2025 年年报",
                "note": "未在年报中定位到风险章节，需人工核对"}
    return {
        "key": "risks", "title": "五、风险提示",
        "items": [("可能面对的风险", sec[:1500])],
        "source": "2025 年年报 · 可能面对的风险",
        "note": "年报原文节选。",
        "raw": sec,
    }


def fetch_recent_announcements(code, days=120, limit=12):
    """拉近期公告标题（带本地缓存）。

    为什么「近期动态」用公告、不用年报的「重大事项」：
      年报第五节讲的是承诺、关联交易、担保——那是合规披露，不是「最近发生了什么」；
      三季报干脆没有这一章（茅台 12 页季报只有「重要内容提示」）。
      用户问「最新动态」，答案应该来自公告。
    """
    cache = {}
    if os.path.exists(ANNOUNCE_CACHE):
        try:
            with open(ANNOUNCE_CACHE, encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            cache = {}
    if code in cache:
        return cache[code]

    import akshare as ak
    end = date.today()
    start = end - timedelta(days=days)
    try:
        df = ak.stock_zh_a_disclosure_report_cninfo(
            symbol=code, market="沪深京",
            start_date=start.strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d"),
        )
    except Exception as e:
        print(f"[!] 公告拉取失败 {code}：{type(e).__name__}", file=sys.stderr)
        return []

    rows = [{"title": str(r["公告标题"]), "time": str(r["公告时间"])[:10]}
            for _, r in df.iterrows()]
    rows.sort(key=lambda x: x["time"], reverse=True)
    rows = rows[:limit]
    cache[code] = rows
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(ANNOUNCE_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    return rows


def block_events(code):
    rows = fetch_recent_announcements(code)
    if rows:
        return {
            "key": "events", "title": "六、近期动态",
            "items": [(r["time"], r["title"]) for r in rows],
            "source": f"巨潮资讯 · 近 120 天公告（{len(rows)} 条）",
            "note": "按公告日期倒序。定期报告本身也在列表里——它往往就是最重要的动态。",
        }

    # 断网 / 接口失败时，退回年报的重大事项
    sec = annual_sections(code).get("events", "")
    if sec:
        return {
            "key": "events", "title": "六、近期动态",
            "items": [("2025 年年报 · 重大事项（原文）", sec[:800])],
            "source": "2025 年年报（公告接口不可用时的降级内容）",
            "note": "公告接口临时不可用，此处退回年报原文。",
        }
    return {"key": "events", "title": "六、近期动态", "items": [],
            "source": "", "note": "未取到近期公告"}


# ===========================================================================
# 组装 + 输出
# ===========================================================================

BLOCK_BUILDERS = [
    block_profile, block_financials, block_shareholders,
    block_business, block_risks, block_events,
]


def build_report(code):
    blocks = []
    for fn in BLOCK_BUILDERS:
        try:
            blocks.append(fn(code))
        except Exception as e:
            blocks.append({
                "key": fn.__name__, "title": fn.__name__, "items": [],
                "source": "", "note": f"[抽取失败] {type(e).__name__}: {str(e)[:100]}",
            })
    return {
        "code": code,
        "name": COMPANY_NAMES.get(code, code),
        "blocks": blocks,
    }


def render_text(rep):
    out = []
    out.append("=" * 66)
    out.append(f"  {rep['name']}（{rep['code']}）· 六块结构化报告")
    out.append("=" * 66)
    for b in rep["blocks"]:
        out.append(f"\n{b['title']}")
        out.append("-" * 66)
        if not b["items"]:
            out.append("  （无数据）")
        for k, v in b["items"]:
            if "\n" in str(v):
                out.append(f"  {k}：")
                for line in str(v).split("\n"):
                    if line.strip():
                        out.append(f"      {line.strip()}")
            else:
                out.append(f"  {k}：{v}")
        if b.get("note"):
            out.append(f"  ※ {b['note']}")
        if b.get("source"):
            out.append(f"  出处：{b['source']}")
    return "\n".join(out)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    as_json = "--json" in sys.argv

    if args:
        kw = args[0]
    else:
        kw = input("公司名或代码：").strip()
    code = resolve_code(kw)
    if not code:
        print(f"[!] 没找到「{kw}」")
        return

    rep = build_report(code)
    if as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        print(render_text(rep))


if __name__ == "__main__":
    main()
