# -*- coding: utf-8 -*-
"""table_extract.py — P4-A 表格保真解析。

职责：
1. find_tables() 抽取表格并保留行列关系，输出带元信息的 Markdown。
2. 按表格 bbox 剔除正文中的表格区域，避免表格和碎片正文重复入库。
3. 用四重护栏继承跨页表头，防止把下一张财务主表误当成续表。
4. 修复错位数字并与同页 TXT 交叉核对；无法核实的数字单元格留空。
5. 只处理调用方传入的 PDF，不主动扫描年报。

诊断：
    D:\\python\\python.exe table_extract.py --diagnose
    D:\\python\\python.exe table_extract.py --diagnose --company 隆基绿能
    D:\\python\\python.exe table_extract.py --diagnose --company 601398
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import pymupdf

try:
    from report import fix_number as _report_fix_number
except Exception:
    _report_fix_number = None

try:
    from config import COMPANY_NAMES
except Exception:
    COMPANY_NAMES = {}

sys.stdout.reconfigure(encoding="utf-8")

PRIMARY_STATEMENT_GUARD_KEYWORDS = (
    "资产", "负债", "所有者权益", "股东权益", "经营活动", "投资活动", "筹资活动",
    "项目", "营业总收入", "现金流量", "資產", "負債", "所有者權益", "股東權益",
    "經營活動", "投資活動", "籌資活動", "項目", "營業總收入", "現金流量",
)

NEW_SECTION_PATTERNS = [
    re.compile(r"^[一二三四五六七八九十]+[、.．]\s*\S+"),
    re.compile(r"^[（(][一二三四五六七八九十\d]+[）)]\s*\S+"),
    re.compile(r"^\d+[\.、]\s*[\u4e00-\u9fff]{2,}"),
    re.compile(
        r"(主要会计数据|主要會計數據|非经常性损益|非經常性損益|股东信息|股東信息|"
        r"前十名股东|前十名股東|前10名股东|前10名股東|合并资产负债表|合併資產負債表|"
        r"合并利润表|合併利潤表|合并现金流量表|合併現金流量表|财务报表|財務報表|母公司)"
    ),
]

TABLE_TYPE_RULES = [
    ("主要会计数据和财务指标", (
        "主要会计数据", "主要财务数据", "主要财务指标", "主要會計數據", "主要財務數據",
        "主要財務指標", "会计数据和财务指标", "會計數據和財務指標",
    )),
    ("非经常性损益项目和金额", ("非经常性损益", "非經常性損益")),
    ("前十名无限售条件股东持股情况", (
        "无限售条件股东", "無限售條件股東", "流通股股东", "流通股股東",
    )),
    ("前十名股东持股情况", (
        "前十名股东", "前十名股東", "前10名股东", "前10名股東", "股东名称", "股東名稱",
        "持股比例", "普通股股东", "普通股股東",
    )),
    ("合并资产负债表", ("合并资产负债表", "合併資產負債表", "资产负债表", "資產負債表")),
    ("合并利润表", ("合并利润表", "合併利潤表", "利润表", "利潤表", "损益表", "損益表")),
    ("合并现金流量表", (
        "合并现金流量表", "合併現金流量表", "现金流量表", "現金流量表",
    )),
]

HEADER_HINT_KEYWORDS = (
    "项目", "項目", "指标", "指標", "本报告期", "本報告期", "年初至报告期末",
    "年初至報告期末", "股东名称", "股東名稱", "持股数量", "持股數量", "持股比例",
    "股份性质", "股份性質", "股东性质", "股東性質", "报告期末", "報告期末", "上年度末",
    "增减变动", "增減變動", "金额", "金額", "说明", "說明", "附注", "附註",
    "期末余额", "期末餘額", "期初余额", "期初餘額",
)

UNIT_EXPLICIT_RE = re.compile(r"(?:单位|單位)\s*[：:]\s*([^\n\r。；;]{1,28})")
UNIT_FALLBACK_RE = re.compile(
    r"(人民币百万元|人民幣百萬元|人民币万元|人民幣萬元|人民币千元|人民幣千元|"
    r"人民币亿元|人民幣億元|人民币元|人民幣元|百万元|百萬元|万元|萬元|千元|亿元|億元)"
)
PAGE_MARKER_RE = re.compile(r"===\s*第\s*(\d+)\s*页\s*=")

MIN_TABLE_ROWS = 2
MIN_TABLE_COLS = 2
BBOX_OVERLAP_THRESHOLD = 0.45
CONTINUATION_TOP_RATIO = 0.28
MAX_TABLE_CHUNK_CHARS = 1800

# 已实测的 PyMuPDF 2.0 原生层崩溃页（页码从 1 开始）。仅对这些页使用
# 内存重打包副本；其他页仍读原始 PDF，避免重打包造成部分中文字体 ToUnicode 丢失。
NATIVE_CRASH_FALLBACK_PAGES = {"000858_2026-10-28": {7}}


@dataclass
class TableBlock:
    company: str
    period: str
    page_num: int
    table_index: int
    table_name: str
    unit: str
    bbox: Tuple[float, float, float, float]
    headers: List[str]
    rows: List[List[str]]
    inherited_header: bool = False
    verified_num_cells: int = 0
    cleared_num_cells: int = 0

    def header_tag(self) -> str:
        return (
            f"[公司：{self.company} | 报告期：{self.period} | 第{self.page_num}页 | "
            f"表名：{self.table_name} | 单位：{self.unit}]"
        )

    def to_markdown_chunks(self, max_chars: int = MAX_TABLE_CHUNK_CHARS) -> List[str]:
        col_count = max(len(self.headers), max((len(r) for r in self.rows), default=0))
        if col_count == 0:
            return []
        headers = _pad_row(self.headers, col_count)
        prefix = "\n".join([
            self.header_tag(), _format_md_row(headers),
            "| " + " | ".join(["---"] * col_count) + " |",
        ])
        if not self.rows:
            return [prefix]

        chunks, lines, current_len = [], [prefix], len(prefix)
        for row in self.rows:
            line = _format_md_row(_pad_row(row, col_count))
            if len(lines) > 1 and current_len + len(line) + 1 > max_chars:
                chunks.append("\n".join(lines))
                lines, current_len = [prefix, line], len(prefix) + len(line) + 1
            else:
                lines.append(line)
                current_len += len(line) + 1
        if lines:
            chunks.append("\n".join(lines))
        return chunks


@dataclass
class PageExtractionResult:
    page_num: int
    clean_text: str
    tables: List[TableBlock] = field(default_factory=list)


@dataclass
class ExtractionStats:
    company: str
    pdf_path: str
    total_pages: int = 0
    total_tables: int = 0
    inherited_tables: int = 0
    verified_num_cells: int = 0
    cleared_num_cells: int = 0
    has_shareholder_table: bool = False
    shareholder_row_count: int = 0

    def to_dict(self):
        return asdict(self)


def clean_cell_text(raw: Optional[str]) -> str:
    if raw is None:
        return ""
    text = str(raw).replace("\r", "\n")
    text = re.sub(r"\s*\n\s*", " ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text.replace("|", "｜")


def safe_fix_number(text: str) -> str:
    """只修复错位数字；已经正常的数字原样保留，尤其不能破坏四位小数 EPS。"""
    s = clean_cell_text(text)
    if not s or s in ("-", "--", "—", "——", "/", "N/A", "不适用", "不適用"):
        return s
    s = s.translate(str.maketrans("０１２３４５６７８９，．－％（）", "0123456789,.-%()"))
    # 股东持股数后的 (1) 常为脚注编号，不属于数值本身。
    s = re.sub(r"(?<=\d)\([1-9]\d*\)(?=\s|$)", "", s)
    # PDF 常把负号排到数字后面（如「043 - .」「112722617569 - , , , .」），
    # 括号负数的右括号也可能出现在标点串之前：「(2394392805747) , , , .」。
    # 只要字符集合完全属于数字格式就进入修复，最终仍由 TXT 交叉核对兜底。
    if not re.search(r"\d", s) or not re.fullmatch(r"[\d\s\(\),\.¥￥\$%\+\-]+", s):
        return s

    percent = "%" in s
    neg_paren = bool(re.match(r"^\s*\([^)]*\)", s))
    core = s.strip().strip("()").strip()
    if percent:
        core = core.replace("%", "").strip()
    core = core.replace("¥", "").replace("￥", "").replace("$", "").strip()
    sign = ""
    if core.startswith(("+", "-")):
        sign, core = core[0], core[1:].strip()

    # 正常的整数、千分位整数、小数：不做“末两位必为小数”的猜测。
    normal = core.replace(",", "")
    if re.fullmatch(r"\d+(?:\.\d+)?", core) or (
        re.fullmatch(r"\d+(?:\.\d+)?", normal)
        and ("," not in core or re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", core))
    ):
        fixed = core
    else:
        candidate = sign + core
        fixed = ""
        if _report_fix_number is not None:
            try:
                value = _report_fix_number(candidate)
                if isinstance(value, str) and value.strip():
                    fixed = value.strip()
            except Exception:
                pass
        if not fixed:
            fixed = re.sub(r"(?<=\d)\s+(?=\d)", "", candidate)
            fixed = re.sub(r"\s*([,\.\-])\s*", r"\1", fixed)

    if neg_paren and not fixed.startswith("-"):
        fixed = "-" + fixed.lstrip("+")
    if percent and not fixed.endswith("%"):
        fixed += "%"
    return fixed


def _alternate_decimal_candidates(raw: str) -> List[str]:
    """为错位小数生成候选，最终只保留能被 TXT 原文核实的候选。

    report.fix_number() 默认末两位是小数，适用于金额，但 EPS 常有四位小数。
    例如「2 5043 .」必须结合原文恢复为 2.5043，而不是 250.43。
    """
    text = clean_cell_text(raw)
    if "." not in text and "．" not in text:
        return []
    digits = "".join(re.findall(r"\d", text))
    if len(digits) < 3:
        return []
    negative = "(" in text or ")" in text or "-" in text or "－" in text
    percent = "%" in text or "％" in text
    candidates = []
    for split_at in range(1, len(digits)):
        int_part, decimal_part = digits[:split_at], digits[split_at:]
        if not decimal_part:
            continue
        # 金额使用千分位；小数位数保持原样，包括末尾的 0。
        grouped_int = f"{int(int_part):,}"
        value = ("-" if negative else "") + grouped_int + "." + decimal_part
        if percent:
            value += "%"
        candidates.append(value)
    return candidates


def _recover_merged_number_cells(cell: str, txt_norm_corpus: str) -> Optional[List[str]]:
    """恢复 PDF 将 3 个相邻数值合并到一格的受限情形。

    只处理已观察到的一组三位数字 + 错位标点；每个结果必须分别通过 TXT
    交叉核对。调用方还要求同列至少两行成功，避免把单个异常单元格拆错。
    """
    if not re.fullmatch(r"[\d\s,\.\-]+", cell or ""):
        return None
    special = re.fullmatch(r"(\d+)\s+(\d+)\s+-\s+\.", cell)
    if special:
        values = [special.group(1), safe_fix_number(special.group(2) + " ."), "-"]
    else:
        groups = re.findall(r"\d+", cell)
        if len(groups) != 3:
            return None
        # 单个正常错位数字若能整体核实，不做多值拆分。
        _, was_num, cleared = verify_number_cell_against_txt(
            safe_fix_number(cell), txt_norm_corpus,
        )
        if was_num and not cleared:
            return None
        marks = re.findall(r"[,\.]", cell)
        if len(marks) == 3:
            suffixes = [" " + mark for mark in marks]
        elif marks == [".", "."]:
            suffixes = [" .", "", " ."]
        else:
            return None
        values = [safe_fix_number(group + suffix) for group, suffix in zip(groups, suffixes)]

    for value in values:
        if value == "-":
            continue
        verified, was_num, cleared = verify_number_cell_against_txt(value, txt_norm_corpus)
        if not was_num or cleared or not verified:
            return None
    return values


def _expand_verified_merged_columns(matrix: List[List[str]], txt_norm_corpus: str):
    """同列至少两行成功时才扩展；表头文字按相同列数同步拆分。"""
    recovered = {}
    votes = {}
    for row_index, row in enumerate(matrix):
        for col_index, cell in enumerate(row):
            values = _recover_merged_number_cells(cell, txt_norm_corpus)
            if values and len(values) >= 2:
                recovered[(row_index, col_index)] = values
                votes[(col_index, len(values))] = votes.get((col_index, len(values)), 0) + 1
    expansions = {col: count for (col, count), votes_count in votes.items() if votes_count >= 2}
    if not expansions:
        return matrix, 0

    expanded = []
    for row_index, row in enumerate(matrix):
        new_row = []
        for col_index, cell in enumerate(row):
            count = expansions.get(col_index, 1)
            if (row_index, col_index) in recovered:
                new_row.extend(recovered[(row_index, col_index)])
            elif count > 1:
                text_parts = cell.split()
                if len(text_parts) == count:
                    new_row.extend(text_parts)
                else:
                    new_row.extend([cell] + [""] * (count - 1))
            else:
                new_row.append(cell)
        expanded.append(new_row)
    return expanded, len(recovered)


def load_txt_pages(txt_path: Optional[Path]) -> Dict[int, str]:
    txt_path = Path(txt_path) if txt_path else None
    if not txt_path or not txt_path.exists():
        return {}
    raw = txt_path.read_text(encoding="utf-8", errors="ignore")
    matches = list(PAGE_MARKER_RE.finditer(raw))
    if not matches:
        return {1: raw}
    pages = {}
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        pages[int(match.group(1))] = raw[match.end():end]
    return pages


def _normalize_for_num_lookup(text: str) -> str:
    text = text.translate(str.maketrans("０１２３４５６７８９，．－％", "0123456789,.-%"))
    return re.sub(r"\s+", "", text)


def verify_number_cell_against_txt(cell_value: str, txt_norm_corpus: str) -> Tuple[str, bool, bool]:
    """返回（最终值、是否属于数字核对、是否因无法核实而清空）。"""
    if not cell_value or not txt_norm_corpus:
        return cell_value, False, False
    if not re.fullmatch(r"[+-]?\d[\d,]*(?:\.\d+)?%?", cell_value):
        return cell_value, False, False
    if len(re.sub(r"[^0-9]", "", cell_value)) < 3:
        return cell_value, True, False

    unsigned = cell_value.lstrip("+-")
    candidates = {
        cell_value, cell_value.replace(",", ""), unsigned, unsigned.replace(",", ""),
        cell_value.rstrip("%"), cell_value.rstrip("%").replace(",", ""),
        unsigned.rstrip("%"), unsigned.rstrip("%").replace(",", ""),
    }
    corpus_no_comma = txt_norm_corpus.replace(",", "")
    for candidate in candidates:
        if candidate and (candidate in txt_norm_corpus or candidate in corpus_no_comma):
            return cell_value, True, False

    # 个别 PDF 与原 TXT 的小数精度不同；整数部分至少 4 位才允许退化核对。
    if "." in cell_value:
        int_part = unsigned.split(".")[0].replace(",", "")
        if len(int_part) >= 4 and int_part in corpus_no_comma:
            return cell_value, True, False
    return "", True, True


def _rect_overlap_ratio(block_bbox, table_bbox) -> float:
    bx0, by0, bx1, by1 = block_bbox
    tx0, ty0, tx1, ty1 = table_bbox
    area = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    if area <= 0:
        return 0.0
    ix0, iy0 = max(bx0, tx0 - 2), max(by0, ty0 - 2)
    ix1, iy1 = min(bx1, tx1 + 2), min(by1, ty1 + 2)
    return max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0) / area


def _extract_text_above_bbox(text_blocks, table_bbox, max_vertical_gap=120.0) -> str:
    ty0 = table_bbox[1]
    above = []
    for bx0, by0, bx1, by1, text in text_blocks:
        if by1 <= ty0 + 4 and ty0 - by1 <= max_vertical_gap:
            above.append((by0, text.strip()))
    above.sort(key=lambda x: x[0])
    return "\n".join(text for _, text in above if text)


def detect_table_name(above_text: str, headers: Sequence[str], first_rows) -> str:
    combined = "\n".join([
        above_text, " ".join(headers), " ".join(" ".join(row) for row in first_rows[:2]),
    ])
    for name, keywords in TABLE_TYPE_RULES:
        if any(keyword in combined for keyword in keywords):
            return name
    lines = [line.strip() for line in above_text.splitlines() if line.strip()]
    for line in reversed(lines[-4:]):
        if any(word in line for word in ("单位", "單位", "币种", "幣種")):
            continue
        if not re.search(r"[\u4e00-\u9fff]", line):
            continue
        if 3 <= len(line) <= 36:
            return line
    return "未命名财务表格"


def detect_unit(above_text: str, page_full_text: str, last_known_unit="未注明") -> str:
    for scope in (above_text, page_full_text):
        match = UNIT_EXPLICIT_RE.search(scope or "")
        if match:
            unit = re.split(r"\s{2,}|币种|幣種|（注|\(注", match.group(1).strip())[0]
            unit = unit.strip(" ：:()（）")
            if unit:
                return unit
    for scope in (above_text, page_full_text):
        match = UNIT_FALLBACK_RE.search(scope or "")
        if match:
            return match.group(1)
    return last_known_unit


def _has_new_section_title(above_text: str) -> bool:
    for line in above_text.splitlines():
        line = line.strip()
        if not line or re.fullmatch(r"\d{1,3}", line) or re.fullmatch(r"-?\s*\d+\s*-?", line):
            continue
        if "季度报告" in line or "季度報告" in line:
            continue
        if any(pattern.search(line) for pattern in NEW_SECTION_PATTERNS):
            return True
    return False


def _row_looks_like_header(row: Sequence[str]) -> bool:
    joined = " ".join(row)
    hits = sum(1 for keyword in HEADER_HINT_KEYWORDS if keyword in joined)
    if hits >= 2:
        return True
    non_empty = [cell for cell in row if cell.strip()]
    num_cells = sum(1 for cell in non_empty if re.search(r"\d{3,}", cell))
    return hits >= 1 and len(non_empty) >= 3 and num_cells == 0


def _contains_primary_statement_guard(rows) -> bool:
    sample = " ".join(" ".join(row) for row in rows[:3])
    return any(keyword in sample for keyword in PRIMARY_STATEMENT_GUARD_KEYWORDS)


def can_inherit_header(prev_table, curr_page_num, curr_table_index_on_page, curr_bbox,
                       page_height, above_text, curr_rows) -> bool:
    if prev_table is None or not prev_table.headers or not curr_rows:
        return False
    if curr_page_num != prev_table.page_num + 1 or curr_table_index_on_page != 0:
        return False
    if page_height > 0 and curr_bbox[1] > page_height * CONTINUATION_TOP_RATIO:
        return False
    if _has_new_section_title(above_text):
        return False
    current_cols = max(len(row) for row in curr_rows)
    if abs(current_cols - len(prev_table.headers)) > 1:
        return False
    if _contains_primary_statement_guard(curr_rows) or _row_looks_like_header(curr_rows[0]):
        return False
    return True


def _pad_row(row: Sequence[str], target_cols: int) -> List[str]:
    values = list(row[:target_cols])
    return values + [""] * (target_cols - len(values))


def _format_md_row(cells: Sequence[str]) -> str:
    return "| " + " | ".join(cell if cell else " " for cell in cells) + " |"


def _clean_raw_table_matrix(raw_matrix) -> List[List[str]]:
    rows = []
    for raw_row in raw_matrix:
        row = [clean_cell_text(cell) for cell in raw_row]
        if any(row):
            rows.append(row)
    if not rows:
        return []
    max_cols = max(len(row) for row in rows)
    rows = [_pad_row(row, max_cols) for row in rows]
    keep = [col for col in range(max_cols) if any(row[col] for row in rows)]
    return [[row[col] for col in keep] for row in rows] if keep else []


def extract_pdf_pages_with_tables(pdf_path: Path, company: str, period: str,
                                  txt_path: Optional[Path] = None):
    pdf_path = Path(pdf_path)
    txt_path = Path(txt_path) if txt_path else None
    txt_pages = load_txt_pages(txt_path)
    stats = ExtractionStats(company=company, pdf_path=str(pdf_path))
    results = []
    doc = pymupdf.open(str(pdf_path))
    normalized_doc = None
    fallback_pages = NATIVE_CRASH_FALLBACK_PAGES.get(pdf_path.stem, set())
    if fallback_pages:
        normalized_pdf = doc.convert_to_pdf()
        normalized_doc = pymupdf.open(stream=normalized_pdf, filetype="pdf")
    stats.total_pages = len(doc)
    last_table_of_prev_page = None
    last_known_unit = "未注明"

    try:
        for page_index in range(len(doc)):
            page_num = page_index + 1
            source_doc = normalized_doc if page_num in fallback_pages else doc
            page = source_doc[page_index]
            page_full_text = page.get_text("text") or ""
            text_blocks = []
            for block in page.get_text("blocks") or []:
                if len(block) >= 7 and block[6] == 0 and str(block[4]).strip():
                    text_blocks.append(tuple(float(v) for v in block[:4]) + (str(block[4]).strip(),))
            text_blocks.sort(key=lambda item: (round(item[1], 1), round(item[0], 1)))

            try:
                finder = page.find_tables()
                found_tables = list(finder.tables) if finder else []
            except Exception:
                found_tables = []
            found_tables.sort(key=lambda table: (float(table.bbox[1]), float(table.bbox[0])))

            txt_corpus = txt_pages.get(page_num, "") + "\n" + txt_pages.get(page_num - 1, "")
            txt_norm = _normalize_for_num_lookup(txt_corpus)
            page_tables, valid_bboxes = [], []

            for table in found_tables:
                try:
                    matrix = _clean_raw_table_matrix(table.extract())
                except Exception:
                    continue
                if len(matrix) < MIN_TABLE_ROWS or max(len(row) for row in matrix) < MIN_TABLE_COLS:
                    continue
                matrix, _ = _expand_verified_merged_columns(matrix, txt_norm)
                bbox = tuple(float(value) for value in table.bbox)
                above_text = _extract_text_above_bbox(text_blocks, bbox)
                inherited = can_inherit_header(
                    last_table_of_prev_page, page_num, len(page_tables), bbox,
                    float(page.rect.height), above_text, matrix,
                )
                if inherited:
                    headers = list(last_table_of_prev_page.headers)
                    data_rows = matrix
                    table_name = last_table_of_prev_page.table_name.replace("（续表）", "") + "（续表）"
                    unit = last_table_of_prev_page.unit
                else:
                    headers, data_rows = matrix[0], matrix[1:]
                    table_name = detect_table_name(above_text, headers, data_rows)
                    unit = detect_unit(above_text, page_full_text, last_known_unit)
                    if unit != "未注明":
                        last_known_unit = unit

                cleaned_rows, verified, cleared = [], 0, 0
                for row in data_rows:
                    new_row = []
                    for cell in row:
                        fixed = safe_fix_number(cell)
                        value, was_num, was_cleared = verify_number_cell_against_txt(fixed, txt_norm)
                        if was_cleared:
                            # 金额通常两位小数，EPS 等可能四位；候选必须经 TXT 核实。
                            for candidate in _alternate_decimal_candidates(cell):
                                alt_value, _, alt_cleared = verify_number_cell_against_txt(
                                    candidate, txt_norm,
                                )
                                if not alt_cleared and alt_value:
                                    value, was_cleared = alt_value, False
                                    break
                        verified += int(was_num)
                        cleared += int(was_cleared)
                        new_row.append(value)
                    cleaned_rows.append(new_row)

                block = TableBlock(
                    company=company, period=period, page_num=page_num,
                    table_index=len(page_tables), table_name=table_name, unit=unit,
                    bbox=bbox, headers=headers, rows=cleaned_rows,
                    inherited_header=inherited, verified_num_cells=verified,
                    cleared_num_cells=cleared,
                )
                page_tables.append(block)
                valid_bboxes.append(bbox)
                stats.total_tables += 1
                stats.inherited_tables += int(inherited)
                stats.verified_num_cells += verified
                stats.cleared_num_cells += cleared
                if "股东持股情况" in table_name or "股東持股情況" in table_name:
                    stats.has_shareholder_table = True
                    stats.shareholder_row_count += len(cleaned_rows)

            clean_lines = []
            for block in text_blocks:
                if not any(_rect_overlap_ratio(block[:4], bbox) >= BBOX_OVERLAP_THRESHOLD
                           for bbox in valid_bboxes):
                    clean_lines.append(block[4])
            results.append(PageExtractionResult(page_num, "\n".join(clean_lines).strip(), page_tables))
            last_table_of_prev_page = page_tables[-1] if page_tables else None
    finally:
        doc.close()
        if normalized_doc is not None:
            normalized_doc.close()
    return results, stats


def _guess_company_and_period(pdf_path: Path) -> Tuple[str, str]:
    match = re.search(r"(?<!\d)(\d{6})(?!\d)", pdf_path.stem)
    code = match.group(1) if match else ""
    company = COMPANY_NAMES.get(code, code or pdf_path.stem.split("_")[0])
    return company, "2026Q3"


def run_diagnose(data_dir: Path, company_filter: Optional[str] = None) -> None:
    pdf_files = sorted(path for path in data_dir.glob("*.pdf") if path.is_file())
    print(f"开始诊断 {len(pdf_files)} 份 PDF（目录：{data_dir}）\n")
    print(f"{'公司':<10} {'页数':>4} {'表格':>5} {'继承':>5} {'数字核对':>8} {'留空':>6} {'股东表':>10}")
    print("-" * 76)
    all_stats, spot_checks = [], {"隆基绿能": [], "贵州茅台": []}

    for pdf_path in pdf_files:
        company, period = _guess_company_and_period(pdf_path)
        if company_filter and not (
            company_filter == company or company_filter in pdf_path.name or company_filter in pdf_path.stem
        ):
            continue
        txt_path = pdf_path.with_suffix(".txt")
        pages, stats = extract_pdf_pages_with_tables(
            pdf_path, company, period, txt_path if txt_path.exists() else None,
        )
        all_stats.append(stats)
        shareholder = f"YES({stats.shareholder_row_count})" if stats.has_shareholder_table else "NO"
        print(f"{company:<10} {stats.total_pages:>4} {stats.total_tables:>5} "
              f"{stats.inherited_tables:>5} {stats.verified_num_cells:>8} "
              f"{stats.cleared_num_cells:>6} {shareholder:>10}")
        if company in spot_checks:
            for page in pages:
                for table in page.tables:
                    if "主要会计数据" in table.table_name:
                        spot_checks[company].extend(table.to_markdown_chunks())

    print("-" * 76)
    print(f"汇总：{len(all_stats)} 家 | 表格 {sum(s.total_tables for s in all_stats)} 张 | "
          f"跨页继承 {sum(s.inherited_tables for s in all_stats)} 张 | "
          f"数字核对 {sum(s.verified_num_cells for s in all_stats)} 格 | "
          f"留空 {sum(s.cleared_num_cells for s in all_stats)} 格 | "
          f"股东表覆盖 {sum(s.has_shareholder_table for s in all_stats)}/{len(all_stats)}")
    for company, chunks in spot_checks.items():
        if chunks:
            print(f"\n========== 抽检：{company} 主要会计数据表 ==========")
            print(chunks[0][:1600])


def main() -> None:
    parser = argparse.ArgumentParser(description="P4-A 表格保真解析诊断")
    parser.add_argument("--diagnose", action="store_true")
    parser.add_argument("--data-dir", default=str(Path(__file__).resolve().parent / "data"))
    parser.add_argument("--company", default=None, help="公司简称、股票代码或文件名关键字")
    args = parser.parse_args()
    if args.diagnose:
        run_diagnose(Path(args.data_dir), args.company)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
