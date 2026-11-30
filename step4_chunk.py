# -*- coding: utf-8 -*-
r"""step4_chunk.py — P4-A 表格保真切块 + P4-B 精选年报章节。

三季报正文仍按页、约 600 字、100 字重叠切分；表格以 Markdown 整表入库，
长表只按整行拆分，并在每个子块重复公司/报告期/页码/表名/单位和表头。
表格 bbox 内的正文碎片已在 table_extract.py 中剔除，避免双重入库。

P4-B 通过 --include-annual 追加 business/risk/events 三类 2025A 章节；
三季报块保持原有顺序和 ID，年报块从 761 之后追加。

兼容契约：保留下游使用的 id/code/date/period/page/text 字段；
新增 chunk_type/table_name/unit/inherited_header/section 等可选字段。

用法：
  D:\python\python.exe step4_chunk.py                  # 仅 P4-A 三季报
  D:\python\python.exe step4_chunk.py --include-annual # P4-B 三季报 + 精选年报
"""
import glob
import json
import os
import re
import sys
from collections import Counter

from config import COMPANY_NAMES
from step2_fetch import DATA_DIR  # 保留原项目的数据目录入口
from table_extract import extract_pdf_pages_with_tables
from annual_extract import CATEGORIES, CATEGORY_TITLES, extract_sections

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(BASE_DIR, "chunks.json")
CHUNK_SIZE = 600
OVERLAP = 100


def split_text(text, size=CHUNK_SIZE, overlap=OVERLAP):
    """按行累积切正文；仅在单行自身超长时硬切。"""
    paras = [p.strip() for p in text.split("\n") if p.strip()]
    chunks, buf = [], ""
    for para in paras:
        if len(para) > size:
            if buf:
                chunks.append(buf)
                buf = ""
            for i in range(0, len(para), size):
                chunks.append(para[i:i + size])
            continue
        if len(buf) + len(para) <= size:
            buf = (buf + "\n" + para) if buf else para
        else:
            if buf:
                chunks.append(buf)
                tail = buf[-overlap:] if len(buf) > overlap else buf
                buf = tail + "\n" + para
            else:
                buf = para
    if buf.strip():
        chunks.append(buf)
    return chunks


def parse_pages(text):
    """保留旧 TXT 解析作为 PDF 缺失时的可读回退。"""
    pages, cur_page, buf = [], 0, []
    for line in text.split("\n"):
        match = re.match(r"^=== 第(\d+)页 ===$", line.strip())
        if match:
            if buf:
                pages.append((cur_page, "\n".join(buf)))
                buf = []
            cur_page = int(match.group(1))
        else:
            buf.append(line)
    if buf:
        pages.append((cur_page, "\n".join(buf)))
    return pages


def _append_chunk(all_chunks, code, ann_date, period, page_no, text, chunk_type, **extra):
    text = text.strip()
    if chunk_type == "text" and len(text) < 30:
        return 0
    record = {
        "code": code,
        "company": COMPANY_NAMES.get(code, code),
        "date": ann_date,
        "period": period,
        "page": page_no,
        "text": text,
        "chunk_type": chunk_type,
    }
    record.update(extra)
    all_chunks.append(record)
    return 1


def main():
    include_annual = "--include-annual" in sys.argv

    txts = sorted(glob.glob(os.path.join(DATA_DIR, "*.txt")))
    if not txts:
        raise SystemExit(f"[!] {DATA_DIR} 里没有三季报 TXT")

    all_chunks = []
    total_stats = Counter()
    covered_companies = 0
    print(f"===== P4-A 三季报表格保真切块 · {len(txts)} 家 =====")

    for txt_path in txts:
        name = os.path.splitext(os.path.basename(txt_path))[0]
        code, ann_date = name.split("_", 1)
        company = COMPANY_NAMES.get(code, code)
        pdf_path = os.path.join(DATA_DIR, name + ".pdf")
        before = len(all_chunks)
        body_count = table_count = inherited_count = 0

        if os.path.exists(pdf_path):
            pages, stats = extract_pdf_pages_with_tables(pdf_path, company, "2026Q3", txt_path)
            total_stats["tables"] += stats.total_tables
            total_stats["verified"] += stats.verified_num_cells
            total_stats["cleared"] += stats.cleared_num_cells
            total_stats["inherited_tables"] += stats.inherited_tables
            covered_companies += int(stats.has_shareholder_table)

            for page in pages:
                for piece in split_text(page.clean_text):
                    body_count += _append_chunk(
                        all_chunks, code, ann_date, "2026Q3", page.page_num, piece, "text",
                    )
                for table in page.tables:
                    for sub_index, piece in enumerate(table.to_markdown_chunks()):
                        table_count += _append_chunk(
                            all_chunks, code, ann_date, "2026Q3", page.page_num, piece, "table",
                            table_name=table.table_name, unit=table.unit,
                            inherited_header=table.inherited_header,
                            table_index=table.table_index, table_sub_index=sub_index,
                        )
                    inherited_count += int(table.inherited_header)
        else:
            # 数据缺失时保留可读性回退，并在报告中单列；当前 20 家 PDF 均存在。
            with open(txt_path, encoding="utf-8") as file:
                pages = parse_pages(file.read())
            print(f"  [!] {name}: PDF 缺失，退回旧正文切块")
            for page_no, page_text in pages:
                for piece in split_text(page_text):
                    body_count += _append_chunk(
                        all_chunks, code, ann_date, "2026Q3", page_no, piece, "text",
                    )

        print(
            f"  {name}: {len(pages)} 页 -> 正文 {body_count} 块 + 表格 {table_count} 块 "
            f"= {len(all_chunks) - before} 块；续表 {inherited_count} 张"
        )

    annual_coverage = {category: 0 for category in CATEGORIES}
    if include_annual:
        annual_dir = os.path.join(DATA_DIR, "annual")
        annual_txts = sorted(glob.glob(os.path.join(annual_dir, "*.txt")))
        print(f"\n===== P4-B 精选 2025 年报章节 · {len(annual_txts)} 家 =====")
        for txt_path in annual_txts:
            name = os.path.splitext(os.path.basename(txt_path))[0]
            code, ann_date = name.split("_", 1)
            company = COMPANY_NAMES.get(code, code)
            sections = extract_sections(txt_path)
            before = len(all_chunks)
            counts = Counter()

            for category in CATEGORIES:
                parts = sections[category]
                annual_coverage[category] += bool(parts)
                for part in parts:
                    body = part.text
                    if part.truncated:
                        body += "\n[注：本节按篇幅上限节选，未覆盖完整章节]"
                    for piece in split_text(body):
                        prefix = (
                            f"[公司：{company} | 报告期：2025A | 第{part.page}页 | "
                            f"章节：{CATEGORY_TITLES[category]} | 原标题：{part.title}]"
                        )
                        counts[category] += _append_chunk(
                            all_chunks, code, ann_date, "2025A", part.page,
                            prefix + "\n" + piece, "annual_section",
                            section=category, section_title=part.title,
                            source="data/annual/" + os.path.basename(txt_path),
                        )
            print(
                f"  {name}: business {counts['business']} + risk {counts['risk']} "
                f"+ events {counts['events']} = {len(all_chunks) - before} 块"
            )

    for index, chunk in enumerate(all_chunks):
        chunk["id"] = index

    with open(OUT_FILE, "w", encoding="utf-8") as file:
        json.dump(all_chunks, file, ensure_ascii=False, indent=1)

    sizes = [len(chunk["text"]) for chunk in all_chunks]
    kinds = Counter(chunk["chunk_type"] for chunk in all_chunks)
    periods = Counter(chunk["period"] for chunk in all_chunks)
    print(f"\n总计 {len(all_chunks)} 块 -> chunks.json")
    print("按类型：" + " / ".join(f"{key} {value} 块" for key, value in sorted(kinds.items())))
    print("按报告期：" + " / ".join(f"{key} {value} 块" for key, value in sorted(periods.items())))
    print(f"块大小：最小 {min(sizes)} / 平均 {sum(sizes) // len(sizes)} / 最大 {max(sizes)} 字")
    print(
        f"表格诊断：{total_stats['tables']} 张；跨页继承 {total_stats['inherited_tables']} 张；"
        f"数字核对 {total_stats['verified']} 格；留空 {total_stats['cleared']} 格；"
        f"股东表覆盖 {covered_companies}/{len(txts)} 家"
    )
    if include_annual:
        print(
            "年报章节覆盖：" + " / ".join(
                f"{category} {annual_coverage[category]}/{len(annual_txts)}"
                for category in CATEGORIES
            )
        )


if __name__ == "__main__":
    main()
