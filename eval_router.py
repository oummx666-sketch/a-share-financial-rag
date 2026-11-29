# -*- coding: utf-8 -*-
"""eval_router.py —— Phase 3 验收：路由判得对不对，聚合题答得对不对

两部分：
    A. 路由层（不调模型，只看规则）：50 题里 aggregate 必须落 SQL，其余必须落 RAG。
       这一层纯规则，跑得很快，改 SQL_HINTS 时用来防回归。
    B. 端到端（调模型）：5 道聚合题全跑一遍，把答案里的公司顺序和评测集 gold 对齐。

为什么 A 和 B 分开：
    路由错和答案错是两类 bug。混在一起跑，一旦挂了不知道是该改关键词还是改 SQL。

用法：
    D:\\python\\python.exe eval_router.py           # 完整验收（A + B）
    D:\\python\\python.exe eval_router.py --route   # 只跑路由层，不花钱
"""
import json
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.abspath(__file__))
DATASET = os.path.join(BASE, "eval_dataset.json")

from config import COMPANY_NAMES  # noqa: E402
from router import RAG_QA, SQL_QUERY, ask, route_query  # noqa: E402

# 匹配公司名要按长度降序，否则「万科」会先命中「万科A」的一部分
_NAMES = sorted(COMPANY_NAMES.values(), key=len, reverse=True)


def names_in_order(text, pool=_NAMES):
    """按出现顺序抽出答案里提到的公司简称（去重）。"""
    hits = []
    masked = text or ""
    for name in pool:
        idx = masked.find(name)
        if idx >= 0:
            hits.append((idx, name))
            masked = masked.replace(name, "□" * len(name))
    return [n for _, n in sorted(hits)]


def check_routes(dataset):
    """A 层：aggregate 必须 SQL，其余必须 RAG。"""
    rows, bad = [], []
    for item in dataset:
        want = SQL_QUERY if item["type"] == "aggregate" else RAG_QA
        got = route_query(item["q"])["route"]
        ok = got == want
        rows.append((item["id"], item["type"], got, ok))
        if not ok:
            bad.append((item["id"], item["q"], want, got, route_query(item["q"])["reason"]))

    print("A. 路由层（规则，50 题）")
    print("-" * 78)
    print(f"   {'判对':<6}{sum(1 for r in rows if r[3])}/{len(rows)}")
    for qid, qtype, got, ok in rows:
        if not ok:
            print(f"   [FAIL] #{qid} [{qtype}] → {got}")

    # 按题型汇总
    from collections import Counter
    stat = Counter((t, ok) for _, t, _, ok in rows)
    print("\n   按题型：")
    for t in ("fact", "multi_hop", "text", "aggregate", "no_answer", "boundary"):
        ok = stat.get((t, True), 0)
        tot = ok + stat.get((t, False), 0)
        if tot:
            print(f"     {t:<11} {ok}/{tot}")

    for qid, q, want, got, reason in bad:
        print(f"     · #{qid} {q}\n       期望 {want}，实际 {got}（{reason}）")
    return len(bad) == 0


def is_list_question(q):
    """问「前 N 家 / 哪几家」要全部答全；问「哪家最高」只答一家就够了。

    同样要防「前三季度」：前 N 后面必须跟 家/名/位 才算 Top-N。
    """
    return bool(re.search(r"前\s*[0-9一二三四五六七八九十]+\s*(家|名|位)|哪几家|哪些(公司|家)|有(几|哪几)家", q))


def check_answers(dataset):
    """B 层：5 道聚合题端到端，比对公司顺序。"""
    items = [d for d in dataset if d["type"] == "aggregate"]
    print(f"\nB. 端到端（{len(items)} 道聚合题，调模型）")
    print("-" * 78)

    passed = 0
    for item in items:
        want = names_in_order(item["answer"])
        res = ask(item["q"], verbose=False)

        route_ok = res["route"] == SQL_QUERY
        got = names_in_order(res["answer"])

        # 名单题要求顺序完全一致；单点题（「哪家最高」）只要第一名对
        if is_list_question(item["q"]):
            ans_ok = got == want and bool(got)
        else:
            ans_ok = bool(got) and bool(want) and got[0] == want[0]

        ok = route_ok and ans_ok
        passed += ok

        print(f"[{'OK ' if ok else 'FAIL'}] #{item['id']} {item['q']}")
        print(f"       路径 {res['route']}")
        print(f"       期望 {want}")
        print(f"       实际 {got}")
        print(f"       回答 {res['answer'][:110]}…")
        if res["route"] == SQL_QUERY:
            print(f"       SQL  {res['sql']}")
        print()

    print(f"   {passed}/{len(items)} 通过")
    return passed == len(items)


def main():
    with open(DATASET, encoding="utf-8") as f:
        dataset = json.load(f)

    route_only = "--route" in sys.argv
    a_ok = check_routes(dataset)
    b_ok = True
    if not route_only:
        b_ok = check_answers(dataset)

    print("\n" + "=" * 78)
    print(f"验收结果：{'全部通过' if (a_ok and b_ok) else '有失败项'}")
    print("=" * 78)
    return 0 if (a_ok and b_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
