# -*- coding: utf-8 -*-
"""
batch_download.py —— 批量下载 20 家公司的定期报告

这一步是纯工程，没有新概念，只练四件事：
    循环、重试（直接复用 step2 的函数）、断点续传、失败汇总

断点续传很重要：跑一半断了，再跑一次会自动跳过已完成的公司，
不用从头再来。这就是"工程思维"和"写个小脚本"的区别。

用法：
    D:\\python\\python.exe batch_download.py
"""
import glob
import os
import sys
import time

from step1_lookup import load_all_stocks
from step2_fetch import (
    DATA_DIR,
    build_pdf_url,
    download_pdf,
    fetch_announcements,
    pdf_to_text,
    pick_report,
)

sys.stdout.reconfigure(encoding="utf-8")

# 20 家，覆盖不同行业——后面做 RAG 时，行业不同才有对比价值
COMPANIES = [
    ("600519", "贵州茅台"), ("000858", "五粮液"), ("000568", "泸州老窖"),
    ("002594", "比亚迪"), ("300750", "宁德时代"), ("601012", "隆基绿能"),
    ("600036", "招商银行"), ("601398", "工商银行"), ("000001", "平安银行"),
    ("600030", "中信证券"), ("300059", "东方财富"), ("601318", "中国平安"),
    ("000333", "美的集团"), ("000651", "格力电器"), ("002415", "海康威视"),
    ("600276", "恒瑞医药"), ("300760", "迈瑞医疗"), ("600887", "伊利股份"),
    ("002304", "洋河股份"), ("000002", "万科A"),
]

# 公司之间间隔几秒，别把巨潮和东财的接口打爆
SLEEP_BETWEEN = 3


def already_done(code):
    """断点续传：已经有 txt 就跳过。"""
    return bool(glob.glob(os.path.join(DATA_DIR, f"{code}_*.txt")))


def process(code, name):
    if already_done(code):
        print(f"  [跳过] {name} ({code}) 已有文本")
        return "skip"

    try:
        df = fetch_announcements(code, days=200)
        report = pick_report(df)
        if report is None:
            print(f"  [错过] {name} ({code}) 200 天内没有定期报告")
            return "miss"

        title = str(report["公告标题"])
        ann_time = str(report["公告时间"])
        import re

        m = re.search(r"announcementId=(\d+)", str(report["公告链接"]))
        if not m:
            print(f"  [失败] {name} ({code}) 解析不出公告 ID")
            return "fail"

        url = build_pdf_url(ann_time, m.group(1))
        pdf_path = os.path.join(DATA_DIR, f"{code}_{ann_time[:10]}.pdf")
        txt_path = os.path.join(DATA_DIR, f"{code}_{ann_time[:10]}.txt")

        if not os.path.exists(pdf_path):
            size = download_pdf(url, pdf_path)
        else:
            size = os.path.getsize(pdf_path)

        text = pdf_to_text(pdf_path)
        if len(text.strip()) < 500:
            print(f"  [扫描件] {name} ({code}) 抽不出字，先跳过")
            return "scan"

        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(text)

        print(f"  [完成] {name} ({code}) {size / 1024:.0f}KB -> {len(text):,} 字 | {title[:30]}")
        return "ok"

    except Exception as e:
        print(f"  [失败] {name} ({code}) {type(e).__name__}: {str(e)[:80]}")
        return "fail"


def main():
    print(f"共 {len(COMPANIES)} 家公司，目标目录：{DATA_DIR}\n")
    stats = {"ok": 0, "skip": 0, "miss": 0, "scan": 0, "fail": 0}
    failed = []

    for i, (code, name) in enumerate(COMPANIES, 1):
        print(f"[{i}/{len(COMPANIES)}] {name} ({code})")
        result = process(code, name)
        stats[result] += 1
        if result == "fail":
            failed.append(f"{name}({code})")

        if i < len(COMPANIES):
            time.sleep(SLEEP_BETWEEN)

    print("\n===== 汇总 =====")
    print(f"成功 {stats['ok']} 家 / 跳过 {stats['skip']} 家 / 无报告 {stats['miss']} 家 / "
          f"扫描件 {stats['scan']} 家 / 失败 {stats['fail']} 家")

    if failed:
        print("失败清单：" + "、".join(failed))
        print("再跑一次本脚本会自动重试这些（已完成的不受影响）")

    txts = glob.glob(os.path.join(DATA_DIR, "*.txt"))
    total = sum(os.path.getsize(p) for p in txts)
    print(f"\ndata/ 现有 {len(txts)} 个文本文件，共 {total / 1024:.0f} KB")


if __name__ == "__main__":
    main()
