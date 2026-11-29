# -*- coding: utf-8 -*-
"""
step8_fetch_annual.py —— 补抓 20 家的「2025 年年度报告」

为什么需要这一步：
    三季报只有 12 页，只有「主要财务数据 + 股东 + 重要事项 + 财务报表」，
    没有「管理层讨论与分析」，也就没有「主营业务分行业/分产品」和
    「可能面对的风险」——而这两块正是六块结构化报告里缺的。年报有。

三个技术要点（都是踩过的坑）：
    1. 巨潮公告接口单次跨度超过 ~180 天就超时。2025 年报是 2026 年 3-4 月
       披露的，距今 200-270 天，所以必须按 120 天分段查，再合并去重。
    2. 年报 PDF 体积大（5-20MB），下载超时要放宽到 300 秒。
    3. 年报可能有英文版、摘要版、更正版。按标题排除，只留正文。

数据落地：
    年报 PDF 存 data/annual/，和现有三季报（data/）分开，绝不覆盖。
    文件名同样是 {代码}_{公告日期}.pdf / .txt。

用法：
    D:\\python\\python.exe step8_fetch_annual.py            # 全部 20 家
    D:\\python\\python.exe step8_fetch_annual.py 600519     # 只跑一家
"""
import glob
import os
import re
import sys
import time
from datetime import date, timedelta

import akshare as ak
import pymupdf
import requests

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ANNUAL_DIR = os.path.join(BASE_DIR, "data", "annual")
os.makedirs(ANNUAL_DIR, exist_ok=True)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}

COMPANIES = [
    ("600519", "贵州茅台"), ("000858", "五粮液"), ("000568", "泸州老窖"),
    ("002594", "比亚迪"), ("300750", "宁德时代"), ("601012", "隆基绿能"),
    ("600036", "招商银行"), ("601398", "工商银行"), ("000001", "平安银行"),
    ("600030", "中信证券"), ("300059", "东方财富"), ("601318", "中国平安"),
    ("000333", "美的集团"), ("000651", "格力电器"), ("002415", "海康威视"),
    ("600276", "恒瑞医药"), ("300760", "迈瑞医疗"), ("600887", "伊利股份"),
    ("002304", "洋河股份"), ("000002", "万科A"),
]

TARGET_YEAR = 2025
# 年报披露季大概在次年 3-4 月。从今天往前扫 480 天，按 120 天一段。
SCAN_DAYS = 480
SEG_DAYS = 120
SLEEP_BETWEEN = 3


def fetch_segment(code, start, end, retries=3):
    """拉一个时间段的公告。带重试，巨潮偶发超时。"""
    last_err = None
    for i in range(retries):
        try:
            return ak.stock_zh_a_disclosure_report_cninfo(
                symbol=code,
                market="沪深京",
                start_date=start.strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"),
            )
        except Exception as e:
            last_err = e
            print(f"      [!] 第 {i + 1}/{retries} 次失败：{type(e).__name__}，等 5 秒")
            time.sleep(5)
    raise last_err


def fetch_announcements_windowed(code):
    """分段拉取公告，合并去重。返回 list[dict]。"""
    today = date.today()
    rows = []
    seen = set()
    n_seg = SCAN_DAYS // SEG_DAYS
    for k in range(n_seg):
        end = today - timedelta(days=SEG_DAYS * k)
        start = end - timedelta(days=SEG_DAYS)
        try:
            df = fetch_segment(code, start, end)
        except Exception as e:
            print(f"      [!] 段 {start}~{end} 拉取失败：{type(e).__name__}")
            continue
        if df is None or len(df) == 0:
            continue
        for _, r in df.iterrows():
            key = str(r.get("公告链接", "")) + str(r.get("公告标题", ""))
            if key in seen:
                continue
            seen.add(key)
            rows.append({
                "title": str(r["公告标题"]),
                "time": str(r["公告时间"]),
                "link": str(r["公告链接"]),
            })
        time.sleep(1.5)
    return rows


def pick_annual(rows, year=TARGET_YEAR):
    """从公告里挑出「{year}年年度报告」正文（排除摘要/英文/更正/已取消）。

    标题有两种写法，都要认：
        制造业：贵州茅台2025年年度报告     （"年"+"年度报告"）
        银行：  工商银行2025年度报告       （"年度报告"，没有重复的"年"）
    一开始只写了 `{year}年年度报告`，招行和工行就整家被漏掉了。
    """
    pat = re.compile(rf"{year}\s*(?:年)?\s*(?:年度报告|年报)")
    # 必须排除 H 股版：工行的 H 股年报是繁体（"營業收入"/"歸屬於"），
    # 而且章节结构也不同（没有「可能面对的风险」），后处理全对不上。
    bad = ("摘要", "英文", "已取消", "说明", "问询", "回复", "意见", "审计报告",
           "内部控制", "社会责任", "ESG", "可持续发展", "债券", "募集资金",
           "半年度", "季度", "H股", "H 股", "H股公告")
    cands = []
    for r in rows:
        t = r["title"]
        if not pat.search(t):
            continue
        if any(b in t for b in bad):
            continue
        cands.append(r)
    if not cands:
        return None
    # 多份时取最晚披露的（通常是最终版）
    cands.sort(key=lambda r: r["time"], reverse=True)
    return cands[0]


def build_pdf_url(ann_time, ann_id):
    return f"http://static.cninfo.com.cn/finalpage/{str(ann_time)[:10]}/{ann_id}.PDF"


def download_pdf(url, path):
    r = requests.get(url, headers=HEADERS, timeout=300, stream=True)
    r.raise_for_status()
    total = 0
    with open(path, "wb") as f:
        for chunk in r.iter_content(chunk_size=1 << 20):
            if chunk:
                f.write(chunk)
                total += len(chunk)
    return total


def pdf_to_text(pdf_path):
    """逐页抽文字 + 页码标记（和 step2 保持同一格式，切块代码才能通用）。"""
    doc = pymupdf.open(pdf_path)
    parts = []
    for i, page in enumerate(doc, 1):
        parts.append(f"\n=== 第{i}页 ===\n")
        parts.append(page.get_text())
    doc.close()
    return "".join(parts)


def already_done(code):
    return bool(glob.glob(os.path.join(ANNUAL_DIR, f"{code}_*.txt")))


def process(code, name):
    if already_done(code):
        print(f"  [跳过] {name} ({code}) 已有年报文本")
        return "skip"

    rows = fetch_announcements_windowed(code)
    print(f"      公告 {len(rows)} 条", end="")
    rep = pick_annual(rows)
    if rep is None:
        print("  → 没找到 2025 年年度报告")
        return "miss"

    m = re.search(r"announcementId=(\d+)", rep["link"])
    if not m:
        print("  → 解析不出公告 ID")
        return "fail"

    d = rep["time"][:10]
    print(f"  → 选中《{rep['title']}》（{d}）")
    url = build_pdf_url(rep["time"], m.group(1))
    pdf_path = os.path.join(ANNUAL_DIR, f"{code}_{d}.pdf")
    txt_path = os.path.join(ANNUAL_DIR, f"{code}_{d}.txt")

    if os.path.exists(pdf_path) and os.path.getsize(pdf_path) > 100_000:
        size = os.path.getsize(pdf_path)
        print(f"      PDF 已存在 {size / 1024 / 1024:.1f}MB，跳过下载")
    else:
        size = download_pdf(url, pdf_path)
        print(f"      下载 {size / 1024 / 1024:.1f}MB")

    text = pdf_to_text(pdf_path)
    if len(text.strip()) < 5000:
        print(f"      [!] 只抽出 {len(text)} 字，疑似扫描件，跳过")
        return "scan"

    with open(txt_path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"      解析完成 {len(text):,} 字")
    return "ok"


def main():
    only = sys.argv[1] if len(sys.argv) >= 2 else None
    targets = [c for c in COMPANIES if not only or c[0] == only]
    if not targets:
        print(f"没找到代码 {only}")
        return

    print(f"目标 {len(targets)} 家 · 年报存 {ANNUAL_DIR}\n")
    stats = {"ok": 0, "skip": 0, "miss": 0, "scan": 0, "fail": 0}
    failed = []

    for i, (code, name) in enumerate(targets, 1):
        print(f"[{i}/{len(targets)}] {name} ({code})")
        t0 = time.time()
        try:
            res = process(code, name)
        except Exception as e:
            print(f"      [失败] {type(e).__name__}: {str(e)[:100]}")
            res = "fail"
        stats[res] += 1
        if res == "fail":
            failed.append(f"{name}({code})")
        print(f"      ({time.time() - t0:.1f}s)")
        if i < len(targets):
            time.sleep(SLEEP_BETWEEN)

    print("\n===== 汇总 =====")
    print(f"成功 {stats['ok']} / 跳过 {stats['skip']} / 无年报 {stats['miss']} / "
          f"扫描件 {stats['scan']} / 失败 {stats['fail']}")
    if failed:
        print("失败：", "、".join(failed))
        print("再跑一次会只重试失败的（已有文本自动跳过）")

    txts = glob.glob(os.path.join(ANNUAL_DIR, "*.txt"))
    total = sum(os.path.getsize(p) for p in txts)
    print(f"\ndata/annual/ 共 {len(txts)} 个文本，{total / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
