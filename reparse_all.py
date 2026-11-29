# -*- coding: utf-8 -*-
"""
reparse_all.py —— 把 data/ 里已有的 PDF 重新解析一遍（加上页码标记）

只解析，不重新下载——PDF 都在本地，几秒就能跑完。
"""
import glob
import os
import sys

from step2_fetch import DATA_DIR, pdf_to_text

sys.stdout.reconfigure(encoding="utf-8")


def main():
    pdfs = sorted(glob.glob(os.path.join(DATA_DIR, "*.pdf")))
    print(f"找到 {len(pdfs)} 个 PDF\n")

    total = 0
    for p in pdfs:
        name = os.path.splitext(os.path.basename(p))[0]
        txt_path = os.path.join(DATA_DIR, name + ".txt")
        text = pdf_to_text(p)
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(text)
        total += len(text)
        print(f"  {name}: {len(text):,} 字")

    print(f"\n完成：{len(pdfs)} 份，共 {total:,} 字")


if __name__ == "__main__":
    main()
