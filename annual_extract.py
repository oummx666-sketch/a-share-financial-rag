# -*- coding: utf-8 -*-
r"""annual_extract.py — P4-B 精选年报章节抽取（只读 TXT）。

从 data/annual/{code}_{date}.txt 中抽取三类章节：
  business / risk / events

只使用现成 TXT 与 === 第N页 === 页码标记，不重扫 PDF，不修改原文。
输出带真实页码的章节片段，由 step4_chunk.py 负责切块和写入 chunks.json。

用法：
  D:\python\python.exe annual_extract.py --diagnose
  D:\python\python.exe annual_extract.py --diagnose 600519
"""
from dataclasses import dataclass
import glob
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ANNUAL_DIR = os.path.join(BASE_DIR, "data", "annual")
CATEGORIES = ("business", "risk", "events")
CATEGORY_TITLES = {
    "business": "主营业务与经营情况",
    "risk": "可能面对的风险与风险管理",
    "events": "重要事项",
}

# 每个类别只取一个最可信起点；规则按特异性从高到低排列。
PATTERNS = {
    "business": [
        r"(?m)^\s*报告期内公司从事的业务情况\s*$",
        r"(?m)^\s*[(（]\d+[)）][.．]?\s*主营业务分行业[^\n]*$",
        r"(?m)^\s*主营业务分行业[^\n]*$",
        r"(?m)^\s*[(（]\d+[)）][.．]?\s*营业收入构成\s*$",
        r"(?m)^\s*营业收入构成\s*$",
        r"(?m)^\s*\d+(?:\.\d+)*\s+主要业务讨论与分析\s*$",
        r"(?m)^\s*\d+(?:\.\d+)*\s+业务综述\s*$",
        r"(?m)^\s*\d+(?:\.\d+)*\s+业务运作\s*$",
        r"(?m)^\s*本集团主营业务经营情况\s*$",
        r"(?m)^\s*[一二三四五六七八九十]+、主营业务分析\s*$",
        r"(?m)^\s*管理层讨论与分析\s*$",
        r"(?m)^\s*保险业务概览\s*$",
        r"(?m)^\s*业绩综述\s*$",
    ],
    "risk": [
        r"(?m)^\s*[(（][一二三四五六七八九十]+[）)]\s*可能面对的风险\s*$",
        r"(?m)^\s*(?:\d+[、.．]\s*)?可能面对的风险\s*$",
        r"(?m)^\s*[(（][一二三四五六七八九十]+[）)]\s*公司可能面临的[^\n]{0,12}风险\s*$",
        r"(?m)^\s*(?:\d+[、.．]\s*)?可能面临的.{0,8}风险\s*$",
        r"(?m)^\s*(?:[(（][一二三四五六七八九十]+[）)]\s*)?(?:\d+[、.．]\s*)?公司可能面对的风险及应对措施\s*$",
        r"(?m)^\s*(?:\d+[、.．]\s*)?(?:未来发展)?面临的主要风险\s*$",
        r"(?m)^\s*(?:\d+[、.．]\s*)?未来潜在的风险和挑战\s*$",
        r"(?m)^\s*(?:\d+[、.．]\s*)?可能存在的风险\s*$",
        r"(?m)^\s*\d+(?:\.\d+)*\s+风险管理\s*$",
        r"(?m)^\s*[一二三四五六七八九十]+、风险管理\s*$",
        r"(?m)^\s*风险管理\s*$",
        # 部分公司没有独立风险标题，未来展望中包含明确的挑战与应对，作为回退。
        r"(?m)^\s*[一二三四五六七八九十]+、公司未来发展的展望\s*$",
    ],
    "events": [
        r"(?m)^\s*第[一二三四五六七八九十]+[章节]\s*重要事项\s*$",
        r"(?m)^\s*\d+\.\s*重要事项\s*$",
        r"(?m)^\s*董事会报告和重要事项\s*$",
        r"(?m)^\s*重要事项\s*$",
        r"(?m)^\s*第[一二三四五六七八九十]+[章节]\s*重大事项\s*$",
        r"(?m)^\s*重大事项\s*$",
    ],
}

LIMITS = {
    "business": {"max_pages": 5, "max_chars": 5000},
    "risk": {"max_pages": 5, "max_chars": 5000},
    "events": {"max_pages": 6, "max_chars": 6000},
}

TOC_RE = re.compile(r"[.·]{4,}\s*\d+\s*$")
PAGE_MARK_RE = re.compile(r"^=== 第(\d+)页 ===$")
MAJOR_RE = re.compile(r"(?m)^\s*第[一二三四五六七八九十]+[章节](?:\s+[^\n]+)?\s*$")
NUMBERED_RE = re.compile(r"(?m)^\s*(\d+(?:\.\d+)*)\s+[^\n]+$")
CN_SUB_RE = re.compile(r"(?m)^\s*[(（][一二三四五六七八九十]+[）)]\s*[^\n]+$")
CN_ENUM_RE = re.compile(r"(?m)^\s*[一二三四五六七八九十]+、[^\n]+$")


@dataclass
class AnnualPage:
    page: int
    text: str
    is_toc: bool = False


@dataclass
class AnnualSectionPage:
    category: str
    title: str
    page: int
    text: str
    truncated: bool = False


def parse_pages(raw):
    """按 TXT 页标拆页，剔除目录行和重复页眉/纯页码，保留正文换行。"""
    pages = []
    page_no = 0
    buf = []

    def flush():
        if not buf:
            return
        raw_text = "\n".join(buf)
        toc_votes = sum(1 for line in buf if TOC_RE.search(line.strip()))
        has_toc_title = any(line.strip() == "目录" for line in buf[:30])
        is_toc = has_toc_title and (toc_votes >= 2 or page_no <= 10)
        lines = []
        for raw_line in buf:
            line = raw_line.strip()
            if not line or TOC_RE.search(line):
                continue
            if re.fullmatch(r"\d+\s*(?:/\s*\d+)?", line):
                continue
            if "2025" in line and "年度报告" in line.replace(" ", "") and len(line) < 90:
                continue
            lines.append(line)
        pages.append(AnnualPage(page_no, "\n".join(lines).strip(), is_toc))

    for line in raw.split("\n"):
        match = PAGE_MARK_RE.match(line.strip())
        if match:
            flush()
            buf = []
            page_no = int(match.group(1))
        else:
            buf.append(line)
    flush()
    return [page for page in pages if page.page > 0]


def _numeric_level(title):
    match = re.match(r"^\s*(\d+(?:\.\d+)*)\s+", title)
    return len(match.group(1).split(".")) if match else None


def _heading_kind(title):
    """判断起始标题属于哪一层级。

    “十六、风险管理”这种一级小节下面的“(一) 环境风险”是本章正文，
    不能当成同级标题截断；而“(四)可能面对的风险”下面的“(五)其他”
    才是同级标题。层级判断错了会整段内容丢失。
    """
    text = title.strip()
    if re.match(r"^第[一二三四五六七八九十]+[章节]", text):
        return "major"
    if re.match(r"^\d+(?:\.\d+)*\s+", text):
        return "num"
    if re.match(r"^[一二三四五六七八九十]+、", text):
        return "cn_enum"
    if re.match(r"^[(（][一二三四五六七八九十]+[）)]", text):
        return "cn_sub"
    return "plain"


def _find_cut(segment, category, title, numeric_level, is_first_page):
    """找同层级的下一标题；忽略本章节跨页重复页眉。"""
    start = 0
    if is_first_page:
        first_newline = segment.find("\n")
        start = first_newline + 1 if first_newline >= 0 else len(segment)
    if start >= len(segment):
        return None

    cuts = []
    title_key = re.sub(r"^\s*(?:\d+(?:\.\d+)*|\d+[、.．]|[(（][一二三四五六七八九十\d]+[）)])[ .．、]*", "", title).strip()
    if category == "events" and "重要事项" in title:
        title_key = "重要事项"

    for match in MAJOR_RE.finditer(segment, start):
        heading = match.group(0)
        if title_key and title_key in heading:
            continue
        # 后续页顶部的“第三章 管理层讨论与分析”等通常是重复页眉。
        if not is_first_page and match.start() < 120:
            continue
        cuts.append(match.start())

    if numeric_level:
        for match in NUMBERED_RE.finditer(segment, start):
            heading = match.group(0)
            level = len(match.group(1).split("."))
            if level != numeric_level:
                continue
            if title_key and title_key in heading:
                continue
            cuts.append(match.start())
    elif category in ("business", "risk"):
        patterns = [CN_SUB_RE, CN_ENUM_RE]
        if _heading_kind(title) == "cn_enum":
            # 起始就是“十六、风险管理”这类一级小节，下面的“(一) 环境风险”
            # 属于本章正文，只有下一个“十七、……”才是截断点。
            patterns = [CN_ENUM_RE]
        for pattern in patterns:
            for match in pattern.finditer(segment, start):
                heading = match.group(0).strip()
                if heading == title.strip():
                    continue
                cuts.append(match.start())

    return min(cuts) if cuts else None


def _extract_from(pages, page_index, match, category):
    """从可信标题开始，按页保留文本；到同层级标题或精选上限停止。

    撞到页数/字数上限时给最后一段打 truncated 标记，由 step4_chunk 在块尾
    追加“节选”注记，避免下游把不完整章节当成全章作答。
    """
    title = match.group(0).strip()
    numeric_level = _numeric_level(title)
    limit = LIMITS[category]
    output = []
    total_chars = 0
    truncated = False
    ended_by_cut = False

    for offset in range(limit["max_pages"]):
        index = page_index + offset
        if index >= len(pages):
            break
        page = pages[index]
        if offset == 0:
            segment = page.text[match.start():].strip()
        else:
            # 后续页若是目录，不应拼进正文。
            if page.is_toc:
                break
            segment = page.text.strip()
        if not segment:
            continue

        cut = _find_cut(segment, category, title, numeric_level, offset == 0)
        if cut is not None:
            segment = segment[:cut].strip()
            ended_by_cut = True

        remaining = limit["max_chars"] - total_chars
        if len(segment) > remaining:
            segment = segment[:remaining].rstrip()
            truncated = True
        if len(segment) >= 30:
            output.append(AnnualSectionPage(category, title, page.page, segment))
            total_chars += len(segment)
        if ended_by_cut or total_chars >= limit["max_chars"]:
            break
    else:
        # 跑满 max_pages 仍未遇到同级标题，说明是被页数上限截断。
        truncated = True

    if truncated and output:
        output[-1].truncated = True
    return output


def extract_sections(txt_path):
    """返回 {business/risk/events: [AnnualSectionPage, ...]}；每类最多选一个起点。"""
    with open(txt_path, encoding="utf-8") as file:
        pages = parse_pages(file.read())
    result = {category: [] for category in CATEGORIES}

    for category in CATEGORIES:
        for pattern in PATTERNS[category]:
            regex = re.compile(pattern)
            found = False
            for page_index, page in enumerate(pages):
                if page.is_toc:
                    continue
                for match in regex.finditer(page.text):
                    extracted = _extract_from(pages, page_index, match, category)
                    if not extracted:
                        continue
                    body = "\n".join(part.text for part in extracted)
                    # 跳过“详见……”这类只有路标、没有实际章节的匹配。
                    if len(body) < 120 and ("详见" in body or "参见" in body):
                        continue
                    result[category] = extracted
                    found = True
                    break
                if found:
                    break
            if found:
                break
    return result


def diagnose(code_filter=None):
    pattern = f"{code_filter}_*.txt" if code_filter else "*.txt"
    paths = sorted(glob.glob(os.path.join(ANNUAL_DIR, pattern)))
    if not paths:
        raise SystemExit(f"[!] 未找到年报 TXT：{pattern}")

    coverage = {category: 0 for category in CATEGORIES}
    print(f"===== P4-B 年报 TXT 章节诊断 · {len(paths)} 家 =====")
    for path in paths:
        name = os.path.splitext(os.path.basename(path))[0]
        code = name.split("_", 1)[0]
        sections = extract_sections(path)
        cells = []
        for category in CATEGORIES:
            parts = sections[category]
            coverage[category] += bool(parts)
            if parts:
                pages = "/".join(str(part.page) for part in parts)
                chars = sum(len(part.text) for part in parts)
                title = parts[0].title.replace("\n", " ")[:24]
                cells.append(f"{category}=P{pages}/{chars}字/{title}")
            else:
                cells.append(f"{category}=缺失")
        print(f"  {code}: " + " | ".join(cells))

    print("\n覆盖率：")
    for category in CATEGORIES:
        print(f"  {category}: {coverage[category]}/{len(paths)}")
    print(f"  三类齐全: {sum(all(extract_sections(path)[c] for c in CATEGORIES) for path in paths)}/{len(paths)}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--diagnose" in args:
        args.remove("--diagnose")
        diagnose(args[0] if args else None)
    else:
        print("请使用 --diagnose [6位股票代码]")
