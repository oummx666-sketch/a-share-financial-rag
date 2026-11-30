# -*- coding: utf-8 -*-
"""router.py —— 意图路由：把「排序/统计类」问题交给 SQL，其余留给 RAG

为什么需要它：
    RAG 的召回单位是「一段原文」。问「哪家营收最高」，它只能捞回若干家公司各自的段落，
    排序这件事模型根本做不了——这也是评测集 #36~#40 五道聚合题必挂的原因。
    这五道题的正确解法是查表，不是查文档。

设计原则：
    1. 路由先看规则，规则不确定才问模型——每题都调模型既慢又不可控。
    2. 生成的 SQL 一律当不可信输入对待：必须 SELECT 开头、单条语句、无写操作关键字，
       并且用只读连接执行，三道闸门任何一道不过就退回 RAG。
    3. SQL 只负责取数，措辞交给模型，但数字必须来自查询结果，不让模型自己算。

用法：
    D:\\python\\python.exe router.py "这20家公司里2026年前三季度营业收入最高的前3家分别是谁？"
    D:\\python\\python.exe router.py            # 交互模式
"""
import os
import re
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")

from config import detect_companies, detect_period          # noqa: E402
from llm import chat                                        # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "financial.db")

SQL_QUERY = "SQL_QUERY"
RAG_QA = "RAG_QA"

LABEL = {SQL_QUERY: "SQL 结构化查询", RAG_QA: "RAG 文本检索"}

# 聚合/排序意图：命中这些模式说明答案需要「在全集上比大小」，检索式回答做不了。
# 必须用带边界的正则，不能用裸关键词——「前三」会命中「前三季度」，
# 这一版就栽在这上面：15 道事实题全被判成了 SQL。
SQL_PATTERNS = [
    (r"最(高|低|大|小|多|少)", "极值"),
    (r"排(名|序|行)", "排序"),
    (r"前\s*[0-9一二三四五六七八九十]+\s*(家|名|位)", "Top-N"),
    (r"(哪|谁).{0,8}最", "谁是第一"),
    (r"哪些(公司|家)|哪几家|有几家|几家(公司)?", "名单/计数"),
    (r"平均|合计|总共|一共", "汇总"),
]

# 文本型问题：答案在正文段落里，表里没有，必须走检索
TEXT_HINTS = [
    "第几页", "原文", "公告", "风险", "业务", "产品", "主营", "员工", "薪酬",
    "规划", "产能", "分红", "利润分配", "预告", "员工持股", "市值", "法定代表人",
    "地址", "简介", "经营范围", "客户", "供应商", "研发", "专利", "诉讼", "担保",
    # 股东明细只有 5 家能抽到（见 db_build_report.md），不足 20 家，
    # 拿表答「前十大股东」会漏答，所以这类问题一律回检索
    "股东", "持股",
]

SCHEMA_DOC = """数据库 financial.db（SQLite），2026 年三季报口径，共 20 家 A 股公司。

表 company_financials
    code                TEXT    股票代码，如 '600519'
    name                TEXT    公司简称，如 '贵州茅台'
    industry            TEXT    所属行业
    period              TEXT    报告期，固定 '2026Q3'（2026 年前三季度）
    revenue_yi          REAL    营业收入（亿元）
    revenue_yoy         REAL    营收同比（%）
    net_profit_yi       REAL    归母净利润（亿元，亏损为负）
    net_profit_yoy      REAL    净利同比（%）
    deducted_profit_yi  REAL    扣非净利润（亿元）
    cashflow_yi         REAL    经营活动现金流净额（亿元）
    total_assets_yi     REAL    总资产（亿元）
    roe                 REAL    加权平均净资产收益率（%）

表 shareholders
    code, name, rank INTEGER, holder_name TEXT, holder_type TEXT, shares REAL, pct REAL
    rank 为 1~10 的持股名次；只有 5 家公司有明细，其余为空。

注意事项：
    · 金额字段单位一律是「亿元」，不要再去乘除 1e8。
    · 净利率 = net_profit_yi * 100.0 / revenue_yi，表里没有这个列，要自己算。
    · 字段可能是 NULL（原文未披露）。做排序或聚合时加 WHERE 字段 IS NOT NULL，避免 NULL 干扰。
"""

FEW_SHOT = """示例 1：
问：这20家公司里2026年前三季度营业收入最高的前3家分别是谁？
答：SELECT name, revenue_yi FROM company_financials WHERE revenue_yi IS NOT NULL ORDER BY revenue_yi DESC LIMIT 3

示例 2：
问：这20家公司里2026年前三季度归母净利润为亏损的有哪几家？
答：SELECT name, net_profit_yi FROM company_financials WHERE net_profit_yi < 0 ORDER BY net_profit_yi

示例 3：
问：这20家公司里净利率最高的是哪家？
答：SELECT name, ROUND(net_profit_yi * 100.0 / revenue_yi, 2) AS margin FROM company_financials WHERE revenue_yi IS NOT NULL AND net_profit_yi IS NOT NULL ORDER BY margin DESC LIMIT 3

示例 4：
问：哪个行业的公司平均营收最高？
答：SELECT industry, ROUND(AVG(revenue_yi), 2) AS avg_rev FROM company_financials WHERE revenue_yi IS NOT NULL GROUP BY industry ORDER BY avg_rev DESC LIMIT 5
"""


# ---------------------------------------------------------------------------
# 一、路由
# ---------------------------------------------------------------------------
def route_query(question):
    """返回 {'route': SQL_QUERY|RAG_QA, 'reason': str}。

    顺序很重要：先排掉文本型，再看报告期，最后才认聚合词。
    「2025 年年报里营收最高的是谁」这种问题有聚合词，但 SQLite 只有 2026Q3 财务指标，
    必须走 RAG，否则会拿错报告期的数字硬答。
    """
    q = question.strip()

    hit_text = [k for k in TEXT_HINTS if k in q]
    if hit_text:
        return {"route": RAG_QA, "reason": f"文本型关键词：{hit_text[0]}"}

    if detect_period(q) == "2025A":
        return {"route": RAG_QA, "reason": "2025 年报走文本检索；SQLite 仅含 2026Q3 财务指标"}

    hit_sql = [(label, m.group(0)) for pat, label in SQL_PATTERNS
               for m in [re.search(pat, q)] if m]
    if hit_sql:
        label, frag = hit_sql[0]
        return {"route": SQL_QUERY, "reason": f"{label}意图「{frag}」"}

    # 没有聚合词时，多家公司比较（「A 和 B 差多少」）仍交给 RAG —— 那类题需要原文解释
    return {"route": RAG_QA, "reason": "未命中聚合意图，按检索问答处理"}


# ---------------------------------------------------------------------------
# 二、SQL 生成与安全校验
# ---------------------------------------------------------------------------
_BAD_KW = ("insert", "update", "delete", "drop", "alter", "create", "replace",
           "attach", "detach", "pragma", "vacuum", "trigger", "reindex", "grant")


def clean_sql(text):
    """剥掉模型爱加的 ```sql 围栏和多余空白。"""
    s = (text or "").strip()
    s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    return s.strip().rstrip(";").strip()


def check_sql(sql):
    """三道闸门：单语句、SELECT 开头、不含任何写操作关键字。返回 (ok, 原因)。"""
    if not sql:
        return False, "空 SQL"

    s = sql.strip().rstrip(";").strip()
    if ";" in s:
        return False, "包含多条语句（; 只允许出现在末尾）"

    low = s.lower()
    if not (low.startswith("select") or low.startswith("with")):
        return False, "不是 SELECT 查询"

    # 用词边界匹配，避免把 net_profit_yi 里的 update 之类误判
    for kw in _BAD_KW:
        if re.search(rf"\b{kw}\b", low):
            return False, f"含写操作关键字 {kw}"

    if not re.search(r"\bfrom\b", low):
        return False, "缺少 FROM 子句"

    return True, ""


def generate_sql(question):
    """让模型把问题翻译成一条只读 SELECT。"""
    prompt = f"""你是 SQLite 查询生成器。根据表结构，把用户问题翻译成**一条** SELECT 语句。

{SCHEMA_DOC}

{FEW_SHOT}
硬性要求：
1. 只输出 SQL，不要解释、不要 markdown 代码块
2. 只能是一条 SELECT，禁止 INSERT/UPDATE/DELETE/DROP/ALTER/CREATE
3. 只查上面两张表，只用到存在的列
4. 金额已是亿元，直接用，不要再换算
5. 需要具体公司名时返回 name 列

问题：{question}
SQL："""
    return clean_sql(chat([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=500))


def run_sql(sql, limit_guard=200):
    """只读执行。连接用 mode=ro，从驱动层就写不进去。"""
    if "limit" not in sql.lower():
        sql = f"{sql}\nLIMIT {limit_guard}"

    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        cur = conn.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = cur.fetchall()
        return cols, rows, sql
    finally:
        conn.close()


def render_rows(cols, rows, max_rows=25):
    """把查询结果排成等宽小表，喂给模型和终端都用它。"""
    if not rows:
        return "（查询结果为空）"
    body = [[("—" if v is None else (f"{v:,.2f}" if isinstance(v, float) else str(v))) for v in r]
            for r in rows[:max_rows]]
    widths = [max(len(str(cols[i])), *(len(r[i]) for r in body)) for i in range(len(cols))]
    out = [" | ".join(str(cols[i]).ljust(widths[i]) for i in range(len(cols)))]
    out.append("-+-".join("-" * w for w in widths))
    for r in body:
        out.append(" | ".join(r[i].ljust(widths[i]) for i in range(len(cols))))
    if len(rows) > max_rows:
        out.append(f"…（共 {len(rows)} 行，只显示前 {max_rows} 行）")
    return "\n".join(out)


def phrase_answer(question, cols, rows, sql):
    """数字来自 SQL，模型只负责组织语言，不允许自己算或补。"""
    table = render_rows(cols, rows)
    prompt = f"""你是财务分析助手。下面是为用户问题执行的查询和返回结果。

问题：{question}
执行的 SQL：{sql}
查询结果（金额单位：亿元）：
{table}

请用中文回答，要求：
1. 直接给结论，数字必须来自上面的结果，不要自己再算或补充别家
2. 金额保留两位小数并带「亿元」；比率带「%」
3. 三行以内，不要复述 SQL，不要说「根据查询结果」这类废话
4. 如果结果为空或关键字段是「—」，直说数据未披露，不要编

回答："""
    return chat([{"role": "user", "content": prompt}], temperature=0.1, max_tokens=600).strip()


def answer_sql(question, verbose=False):
    """完整 SQL 分支：生成 → 校验 → 执行 → 措辞。任何一步失败都返回 None 交给 RAG 兜底。"""
    sql = generate_sql(question)
    ok, why = check_sql(sql)
    if not ok:
        if verbose:
            print(f"[!] SQL 校验未通过：{why}\n    {sql}")
        return None

    try:
        cols, rows, sql = run_sql(sql)
    except sqlite3.Error as e:
        if verbose:
            print(f"[!] SQL 执行失败：{e}\n    {sql}")
        return None

    answer = phrase_answer(question, cols, rows, sql)
    return {"sql": sql, "columns": cols, "rows": rows, "answer": answer}


def ask(question, verbose=True):
    """对外总入口：先路由，SQL 不通就退回 RAG。返回 dict。"""
    decision = route_query(question)
    route = decision["route"]

    if route == SQL_QUERY:
        result = answer_sql(question, verbose=verbose)
        if result is not None:
            result["route"] = SQL_QUERY
            result["reason"] = decision["reason"]
            return result
        route = RAG_QA
        decision = {"route": RAG_QA, "reason": "SQL 分支失败，回退检索"}

    # RAG 分支放在这里 import，避免没建库时也加载向量索引
    from step7_rag import answer_rag

    out = answer_rag(question, verbose=verbose)
    out["route"] = RAG_QA
    out["reason"] = decision["reason"]
    return out


def main():
    if len(sys.argv) >= 2:
        question = " ".join(sys.argv[1:])
    else:
        question = input("你的问题：").strip()

    print(f"\n问题：{question}")
    result = ask(question)

    print(f"[路由] {LABEL[result['route']]}（{result['reason']}）")
    if result["route"] == SQL_QUERY:
        print(f"[SQL ] {result['sql']}")
        print(render_rows(result["columns"], result["rows"]))
    else:
        src = result.get("sources") or []
        for s in src:
            print(f"  [片段{s['i']}] {s['company']} 第{s['page']}页")

    print("=" * 70)
    print(result["answer"])
    print("=" * 70)


if __name__ == "__main__":
    main()
