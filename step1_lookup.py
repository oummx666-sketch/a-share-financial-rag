# -*- coding: utf-8 -*-
"""
step1_lookup.py —— 公司开盒器 第 1 步：输入公司名，查出代码 + 最近公告

这一步不涉及 AI，只是把"数据从哪来"这件事打通。
跑通它，你就有了整个项目的原料。

用法：
    D:\\python\\python.exe step1_lookup.py 贵州茅台
    D:\\python\\python.exe step1_lookup.py 宁德时代
"""
import json
import os
import sys
from datetime import date, timedelta

import akshare as ak

# Windows 终端默认 GBK，这行让它能正常显示中文
sys.stdout.reconfigure(encoding="utf-8")

CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stocks_cache.json")


def load_all_stocks():
    """把沪市 + 深市的股票列表拼成一张表，并缓存到本地。

    为什么要缓存？因为 akshare 的数据源会限流——短时间内重复请求会被
    断连（我们刚才就被东财限流过）。缓存是真实工程里的必备动作。
    """
    # 缓存 24 小时有效
    if os.path.exists(CACHE_FILE):
        age = date.today().toordinal() - date.fromtimestamp(os.path.getmtime(CACHE_FILE)).toordinal()
        if age < 1:
            with open(CACHE_FILE, encoding="utf-8") as f:
                return json.load(f)

    print("[*] 拉取沪深股票列表（首次较慢，之后走缓存）...")
    rows = []

    sh = ak.stock_info_sh_name_code()
    for _, r in sh.iterrows():
        rows.append({"code": str(r["证券代码"]), "name": str(r["证券简称"]), "market": "沪"})

    sz = ak.stock_info_sz_name_code()
    for _, r in sz.iterrows():
        rows.append({"code": str(r["A股代码"]), "name": str(r["A股简称"]), "market": "深"})

    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)
    print(f"[*] 共 {len(rows)} 只股票，已缓存")
    return rows


def find_code(stocks, keyword):
    """按公司名模糊匹配，返回命中的前 5 条。"""
    keyword = keyword.strip().replace(" ", "")
    hits = [s for s in stocks if keyword in s["name"]]
    return hits[:5]


def recent_announcements(code, days=90):
    """拉最近 N 天的公告（巨潮源，不经过东财，比较稳）。"""
    end = date.today()
    start = end - timedelta(days=days)
    df = ak.stock_zh_a_disclosure_report_cninfo(
        symbol=code,
        market="沪深京",
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
    )
    return df


def main():
    # 有参数就用参数（方便批量跑），没有就现场问你要（方便手动跑）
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
        print(f"[!] 没找到「{keyword}」，换个简称试试（比如 贵州茅台 / 茅台）")
        return

    print(f"\n=== 匹配到 {len(hits)} 个结果 ===")
    for h in hits:
        print(f"  {h['code']}  {h['name']}  ({h['market']}市)")

    target = hits[0]
    print(f"\n=== 用第一个：{target['name']} ({target['code']}) 拉最近 90 天公告 ===")

    try:
        df = recent_announcements(target["code"])
        if df is None or df.empty:
            print("  （这段时间没有公告）")
            return
        for _, r in df.head(5).iterrows():
            print(f"  [{r['公告时间']}] {r['公告标题']}")
            print(f"      {r['公告链接']}")
        print(f"\n  共 {len(df)} 条公告")
    except Exception as e:
        print(f"[!] 公告接口出错：{e}")
        print("    这很正常，数据源会限流/超时，第 1 周我们会给每个接口加重试和缓存。")


if __name__ == "__main__":
    main()
