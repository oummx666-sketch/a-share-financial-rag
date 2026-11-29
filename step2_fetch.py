# -*- coding: utf-8 -*-
"""
step2_fetch.py —— 把公司的定期报告 PDF 下载下来，转成纯文本

这是 RAG 的"数据管道"：没有干净的文本，后面切分、检索都无从谈起。

用法：
    D:\\python\\python.exe step2_fetch.py 贵州茅台
    D:\\python\\python.exe step2_fetch.py 002594
"""
import os
import re
import sys
import time
from datetime import date, timedelta

import akshare as ak
import pymupdf
import requests

from step1_lookup import find_code, load_all_stocks

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}


def pick_report(df, keywords=("季度报告", "半年度报告", "年度报告")):
    """从公告列表里挑出定期报告（按时间倒序，拿最新的一份）。"""
    for _, r in df.iterrows():
        title = str(r["公告标题"])
        # 排除摘要、英文版、更正版这类干扰项
        if any(k in title for k in keywords) and "摘要" not in title and "英文" not in title:
            return r
    return None


def build_pdf_url(ann_time, ann_id):
    """巨潮的 PDF 直链规则：finalpage/{日期}/{公告ID}.PDF"""
    d = str(ann_time)[:10]
    return f"http://static.cninfo.com.cn/finalpage/{d}/{ann_id}.PDF"


def download_pdf(url, path):
    r = requests.get(url, headers=HEADERS, timeout=120)
    r.raise_for_status()
    with open(path, "wb") as f:
        f.write(r.content)
    return len(r.content)


def pdf_to_text(pdf_path):
    """逐页抽文字，并在每页前打一个页码标记。

    为什么要页码？因为 RAG 回答要给出处，"出自第 7 页"比"出自某个片段"
    可信得多，面试也一定会问你怎么做溯源。

    注意：扫描件（图片型 PDF）抽出来会是空的。
    """
    doc = pymupdf.open(pdf_path)
    parts = []
    for i, page in enumerate(doc, 1):
        parts.append(f"\n=== 第{i}页 ===\n")
        parts.append(page.get_text())
    doc.close()
    return "".join(parts)


def fetch_announcements(code, days=180, retries=3):
    """拉公告列表。带了重试——真实网络接口会偶发超时，必须兜住。"""
    end = date.today()
    start = end - timedelta(days=days)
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
            print(f"[!] 第 {i + 1}/{retries} 次请求失败：{type(e).__name__}，等 5 秒重试")
            time.sleep(5)
    raise last_err


def main():
    if len(sys.argv) >= 2:
        keyword = sys.argv[1]
    else:
        keyword = input("请输入公司名或股票代码：").strip()
    if not keyword:
        print("没输入内容，退出。")
        return

    stocks = load_all_stocks()
    hits = find_code(stocks, keyword)
    if not hits:
        print(f"[!] 没找到「{keyword}」")
        return

    target = hits[0]
    print(f"[*] 目标公司：{target['name']} ({target['code']})")

    # 拉近 180 天公告，覆盖最近一期定期报告
    print("[*] 拉取公告列表...")
    df = fetch_announcements(target["code"])

    report = pick_report(df)
    if report is None:
        print("[!] 这批公告里没找到定期报告")
        return

    title = str(report["公告标题"])
    ann_time = str(report["公告时间"])
    m = re.search(r"announcementId=(\d+)", str(report["公告链接"]))
    if not m:
        print("[!] 从公告链接里解析不出 ID")
        return
    ann_id = m.group(1)

    print(f"[*] 选中的报告：{title}（{ann_time[:10]}）")

    pdf_name = f"{target['code']}_{ann_time[:10]}.pdf"
    pdf_path = os.path.join(DATA_DIR, pdf_name)
    url = build_pdf_url(ann_time, ann_id)

    if os.path.exists(pdf_path):
        print(f"[*] PDF 已存在，跳过下载：{pdf_name}")
    else:
        print(f"[*] 下载中：{url}")
        size = download_pdf(url, pdf_path)
        print(f"[*] 下载完成：{size / 1024:.0f} KB")
        print(f"    -> {pdf_path}")

    print("[*] 解析中...")
    text = pdf_to_text(pdf_path)

    if len(text.strip()) < 500:
        print("[!] 抽出来的字太少，很可能是扫描件（图片型 PDF）")
        print("    这种情况要用 OCR，第 1 周先跳过，我们下个阶段再处理。")
        return

    txt_name = f"{target['code']}_{ann_time[:10]}.txt"
    txt_path = os.path.join(DATA_DIR, txt_name)
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write(text)

    print(f"[*] 完成：{len(text):,} 字")
    print(f"    -> {txt_path}")
    print(f"\n--- 前 300 字预览 ---\n{text[:300]}")


if __name__ == "__main__":
    main()
