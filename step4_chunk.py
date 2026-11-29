# -*- coding: utf-8 -*-
"""
step4_chunk.py —— 把长文本切成小块（chunk）

为什么切？
    - 模型上下文有限，整份报告塞不进去
    - 塞进去也是浪费：问一个数字，没必要让它读 3 万字
    - 切得越准，检索越准

怎么切？（本脚本的策略，也是面试要讲清的重点）
    1. 先按页切——页是天然边界，而且保留了出处
    2. 页内按段落累积，到 600 字左右切一刀
    3. 相邻块重叠 100 字——防止一句话被切断，前后文丢一半

输出：chunks.json，每块带公司、日期、页码，方便后面标出处。

用法：
    D:\\python\\python.exe step4_chunk.py                 # 只切三季报（默认，762 块）
    D:\\python\\python.exe step4_chunk.py --include-annual # 三季报 + 年报一起切

为什么要这个开关：年报 558 万字，全量切会到 1.5 万块，检索噪声和 embedding
成本都会上去。按路线图，年报走「精选章节入库」（P2），P0 阶段先只切三季报。
"""
import glob
import json
import os
import re
import sys

from step2_fetch import DATA_DIR

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(BASE_DIR, "chunks.json")

CHUNK_SIZE = 600   # 每块目标字数
OVERLAP = 100      # 相邻块重叠字数

# 两套语料，各带一个 period 标签：
#   data/*.txt          三季报，报告期 2026Q3 —— 只有 12 页，有财务数据/股东/重要事项
#   data/annual/*.txt   年报，  报告期 2025A  —— 一百多页，有管理层讨论、主营业务、风险
#
# 为什么必须打这个标签：问「2026 年营收」时，如果把 2025 年报的块也混进来，
# 数字就是去年的，答案直接错。检索时按 period 过滤就能挡住。
SOURCES = [
    (os.path.join(BASE_DIR, "data"), "2026Q3"),
    (os.path.join(BASE_DIR, "data", "annual"), "2025A"),
]


def split_text(text, size=CHUNK_SIZE, overlap=OVERLAP):
    """按段落累积切块，块间重叠 overlap 字。"""
    paras = [p.strip() for p in text.split("\n") if p.strip()]
    chunks, buf = [], ""

    for p in paras:
        # 单段超长（比如一整张表），先硬切
        if len(p) > size:
            if buf:
                chunks.append(buf)
                buf = ""
            for i in range(0, len(p), size):
                chunks.append(p[i:i + size])
            continue

        if len(buf) + len(p) <= size:
            buf = (buf + "\n" + p) if buf else p
        else:
            if buf:
                chunks.append(buf)
                tail = buf[-overlap:] if len(buf) > overlap else buf
                buf = tail + "\n" + p
            else:
                buf = p

    if buf.strip():
        chunks.append(buf)
    return chunks


def parse_pages(text):
    """把带 '=== 第N页 ===' 标记的文本拆成 [(页号, 页内容), ...]。"""
    pages, cur_page, buf = [], 0, []
    for line in text.split("\n"):
        m = re.match(r"^=== 第(\d+)页 ===$", line.strip())
        if m:
            if buf:
                pages.append((cur_page, "\n".join(buf)))
                buf = []
            cur_page = int(m.group(1))
        else:
            buf.append(line)
    if buf:
        pages.append((cur_page, "\n".join(buf)))
    return pages


def main():
    include_annual = "--include-annual" in sys.argv
    sources = SOURCES if include_annual else SOURCES[:1]
    if not include_annual:
        print("[提示] 默认只切三季报；要把年报也切进去，加 --include-annual")

    all_chunks = []

    for src_dir, period in sources:
        txts = sorted(glob.glob(os.path.join(src_dir, "*.txt")))
        if not txts:
            print(f"[!] {src_dir} 里没有 txt，跳过")
            continue
        print(f"\n===== {period} · {len(txts)} 份 · {os.path.basename(src_dir)}/ =====")

        for path in txts:
            name = os.path.splitext(os.path.basename(path))[0]
            code, ann_date = name.split("_", 1)

            with open(path, encoding="utf-8") as f:
                text = f.read()

            pages = parse_pages(text)
            page_chunks = 0
            for page_no, page_text in pages:
                for piece in split_text(page_text):
                    if len(piece.strip()) < 30:   # 太碎的直接丢（页码、页眉）
                        continue
                    all_chunks.append({
                        "code": code,
                        "date": ann_date,
                        "period": period,
                        "page": page_no,
                        "text": piece.strip(),
                    })
                    page_chunks += 1
            print(f"  {name}: {len(pages)} 页 -> {page_chunks} 块")

    # 加全局 id
    for i, c in enumerate(all_chunks):
        c["id"] = i

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(all_chunks, f, ensure_ascii=False, indent=1)

    sizes = [len(c["text"]) for c in all_chunks]
    print(f"\n总计 {len(all_chunks)} 块 -> chunks.json")

    from collections import Counter
    per = Counter(c["period"] for c in all_chunks)
    print("按报告期：" + " / ".join(f"{k} {v} 块" for k, v in sorted(per.items())))

    print(f"块大小：最小 {min(sizes)} / 平均 {sum(sizes)//len(sizes)} / 最大 {max(sizes)} 字")


if __name__ == "__main__":
    main()
