# -*- coding: utf-8 -*-
"""
config.py —— 全局配置与轻量级实体/报告期识别

作用：
  1. 收敛分散在多个文件里的 COMPANY_NAMES，避免改一处漏五处
  2. 支持公司简称（茅台/招行/工行）与 6 位股票代码识别
  3. 识别问题针对的报告期（2026Q3 vs 2025A），防止跨期数据串味

为什么单独抽出来：
  原来 COMPANY_NAMES 在 step1/step2/step4/step6/app.py/report.py 里各抄一份，
  加一家公司要改 6 个文件，漏一个就会出现「一处认识、一处不认识」的怪现象。
  这个文件是工程红线第 1 条要求落地的。
"""
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHUNKS_FILE = os.path.join(BASE_DIR, "chunks.json")
VECTORS_FILE = os.path.join(BASE_DIR, "vectors.npy")

COMPANY_NAMES = {
    "600519": "贵州茅台", "000858": "五粮液", "000568": "泸州老窖",
    "002594": "比亚迪", "300750": "宁德时代", "601012": "隆基绿能",
    "600036": "招商银行", "601398": "工商银行", "000001": "平安银行",
    "600030": "中信证券", "300059": "东方财富", "601318": "中国平安",
    "000333": "美的集团", "000651": "格力电器", "002415": "海康威视",
    "600276": "恒瑞医药", "300760": "迈瑞医疗", "600887": "伊利股份",
    "002304": "洋河股份", "000002": "万科A",
}

# 常用简称映射（按匹配优先级：先匹配长词，避免「平安银行」被误判为「中国平安」）
COMPANY_ALIASES = {
    "平安银行": "000001",
    "中国平安": "601318",
    "贵州茅台": "600519", "茅台": "600519",
    "五粮液": "000858",
    "泸州老窖": "000568", "老窖": "000568",
    "比亚迪": "002594",
    "宁德时代": "300750", "宁德": "300750", "宁王": "300750",
    "隆基绿能": "601012", "隆基": "601012",
    "招商银行": "600036", "招行": "600036",
    "工商银行": "601398", "工行": "601398",
    "中信证券": "600030", "中信": "600030",
    "东方财富": "300059", "东财": "300059",
    "美的集团": "000333", "美的": "000333",
    "格力电器": "000651", "格力": "000651",
    "海康威视": "002415", "海康": "002415",
    "恒瑞医药": "600276", "恒瑞": "600276",
    "迈瑞医疗": "300760", "迈瑞": "300760",
    "伊利股份": "600887", "伊利": "600887",
    "洋河股份": "002304", "洋河": "002304",
    "万科A": "000002", "万科": "000002",
}

# 按别名长度降序排列，防止短别名抢先命中
_SORTED_ALIASES = sorted(COMPANY_ALIASES.items(), key=lambda x: -len(x[0]))


def get_env_key(env_name):
    """统一读取环境变量或同目录 .env 文件。"""
    key = os.environ.get(env_name)
    if key:
        return key.strip()
    env_path = os.path.join(BASE_DIR, ".env")
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith(f"{env_name}="):
                    return line.split("=", 1)[1].strip()
    raise RuntimeError(f"找不到 {env_name}：环境变量和 .env 里都没有")


def detect_companies(question):
    """识别问题中提到的所有公司（支持全称、简称、6位股票代码），保持出现顺序去重。"""
    found = []
    masked = question

    # 1. 先匹配 6 位股票代码
    # 注意不能用 \b\d{6}\b：「600519的2025年年报」里，600519 后面紧跟中文，
    # 而 Python 的 \w 默认包含汉字，所以没有单词边界，\b 会匹配失败。
    # 用「前后都不是数字」来定界才可靠。
    for code in re.findall(r"(?<!\d)\d{6}(?!\d)", question):
        if code in COMPANY_NAMES and code not in found:
            found.append(code)

    # 2. 按别名长度从长到短匹配，命中后遮盖防止二次误命中（如平安银行 -> 平安）
    for alias, code in _SORTED_ALIASES:
        if alias in masked:
            if code not in found:
                found.append(code)
            masked = masked.replace(alias, " ")

    return found


def detect_period(question):
    """判断问题指向哪个报告期：返回 '2026Q3' / '2025A' / None（不过滤）。"""
    q = question
    if any(k in q for k in ("2026", "三季报", "第三季度", "前三季度", "前三季", "单季")):
        return "2026Q3"
    if any(k in q for k in (
        "2025", "年报", "年度报告", "全年", "可能面对的风险", "可能面临的风险",
        "未来潜在的风险", "主营业务分行业", "主营业务", "业务综述", "业务情况",
        "风险管理", "重要事项", "重大事项",
    )):
        return "2025A"
    return None


if __name__ == "__main__":
    # Windows 终端默认 GBK，不加这行自检的中文全是乱码（看着像坏了，其实 7/7 全过）
    sys.stdout.reconfigure(encoding="utf-8")

    # 自检：简称/代码/报告期识别
    sys_tests = [
        ("茅台第三季度营业收入是多少", ["600519"], "2026Q3"),
        ("五粮液和老窖哪个营收更高", ["000858", "000568"], None),
        ("招行2026年前三季度营业收入", ["600036"], "2026Q3"),
        ("平安银行和中国平安谁的总资产大", ["000001", "601318"], None),
        ("宁德时代2027年产能规划", ["300750"], None),
        ("600519的2025年年报里提到了哪些风险", ["600519"], "2025A"),
        ("工行和建行哪个好", ["601398"], None),
    ]
    ok = 0
    for q, want_codes, want_period in sys_tests:
        got = detect_companies(q)
        per = detect_period(q)
        flag = "OK " if (got == want_codes and per == want_period) else "FAIL"
        if flag.strip() == "OK":
            ok += 1
        print(f"[{flag}] {q}")
        print(f"       公司 {got}（期望 {want_codes}）· 报告期 {per}（期望 {want_period}）")
    print(f"\n{ok}/{len(sys_tests)} 通过")
