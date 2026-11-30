# -*- coding: utf-8 -*-
"""
step6_search.py —— 升级版混合检索（向后兼容 app.py / step7_rag.py）

核心升级（对应工程红线 2、3）：
  1. 内存缓存 chunks.json 与归一化后的 vectors.npy，避免每次查询重读硬盘
  2. 复用 config.py，支持简称/代码识别 + period 报告期过滤
  3. 关键词打分先剔除公司名与高频停用词，减少噪声污染
  4. 改用 RRF（倒数排名融合）替代拍脑袋的 0.6/0.4 线性加权
  5. 支持硅基流动 BAAI/bge-reranker-v2-m3 精排，提供 3 种 mode 供消融实验：
       - "vector"        仅向量检索
       - "hybrid"        向量 + 关键词 RRF 融合（默认）
       - "hybrid_rerank" 混合初排 + Rerank 精排

为什么原来 0.6/0.4 是错的：
  向量余弦相似度的量纲是 0~1 且集中在小数点后两三位，关键词命中率是
  「命中的 n-gram 占比」。两者相加本身就难说是公平的，权重 0.6/0.4 是我
  拍脑袋定的，没有任何依据。RRF 只看「排第几」，彻底绕开量纲问题。

用法：
  D:\\python\\python.exe step6_search.py "茅台第三季度营业收入是多少"
  D:\\python\\python.exe step6_search.py "五粮液和老窖哪个营收更高" --mode hybrid_rerank
"""
import json
import os
import re
import sys

import numpy as np
import requests

from config import (
    CHUNKS_FILE,
    COMPANY_ALIASES,
    COMPANY_NAMES,
    VECTORS_FILE,
    detect_companies,
    detect_period,
    get_env_key,
)

sys.stdout.reconfigure(encoding="utf-8")

EMBED_URL = "https://api.siliconflow.cn/v1/embeddings"
EMBED_MODEL = "BAAI/bge-m3"
RERANK_URL = "https://api.siliconflow.cn/v1/rerank"
RERANK_MODEL = "BAAI/bge-reranker-v2-m3"

# 常见问句停用词（避免这些词拉高无关段落的关键词分）
#
# 期间词必须放进来：每一页页眉都是「XX公司2026 年第三季度报告 N / 12」，
# 所以「第三季度」这几个 n-gram 会在**每一个块**里命中，等于给所有块加同样的
# 基线分，把真正含答案的块（营业收入 130,970,743,649.04）压下去。
# 期间信息由 detect_period 单独处理，不进关键词打分。
STOPWORDS = (
    "请问", "是多少", "多少", "什么", "哪些", "哪个", "更高", "最高", "最低",
    "是否", "有没有", "进行了", "大约", "左右", "以及", "公司", "报告", "情况",
    "第三季度", "前三季度", "三季度", "季度", "单季", "上半年", "半年度",
    "年度报告", "年报", "三季报",
    "2025年", "2026年", "2025", "2026", "的", "了", "吗", "呢", "在", "和", "与",
)

# 页眉/页脚：'贵州茅台酒股份有限公司2026 年第三季度报告 8 / 12'
HEADER_RE = re.compile(r"[^\n]{0,40}?\d{4}\s*年\s*第[一二三四]季度\s*报告\s*[\d\s/]+")

# 模块级内存缓存，整个进程生命周期只加载一次
_INDEX_CACHE = {"chunks": None, "v_norm": None}


def load_index():
    """加载并缓存 chunks 与归一化后的向量矩阵。"""
    if _INDEX_CACHE["chunks"] is None:
        with open(CHUNKS_FILE, encoding="utf-8") as f:
            chunks = json.load(f)
        vectors = np.load(VECTORS_FILE).astype(np.float32)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        _INDEX_CACHE["chunks"] = chunks
        _INDEX_CACHE["v_norm"] = vectors / norms
    return _INDEX_CACHE["chunks"], _INDEX_CACHE["v_norm"]


def embed_query(text, key):
    r = requests.post(
        EMBED_URL,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={"model": EMBED_MODEL, "input": [text]},
        timeout=60,
    )
    r.raise_for_status()
    q = np.array(r.json()["data"][0]["embedding"], dtype=np.float32)
    norm = np.linalg.norm(q)
    return q / norm if norm > 0 else q


def clean_question_for_kw(question):
    """剔除公司名、标点和停用词，只留真正有区分度的业务词。"""
    q = question
    for alias in sorted(COMPANY_ALIASES.keys(), key=lambda x: -len(x)):
        q = q.replace(alias, " ")
    for sw in STOPWORDS:
        q = q.replace(sw, " ")
    q = re.sub(r"[，。？！、；：？\s“”‘’（）()\[\]【】]", "", q)
    return q


def keyword_score(text, clean_q):
    """去噪后的 2~4 字 n-gram 命中率。

    打分前先剥掉页眉页脚：那行「XX公司2026 年第三季度报告 N / 12」每块都有，
    留着会让所有块共享同一批命中，关键词分失去区分度。
    """
    if not clean_q:
        return 0.0
    text = HEADER_RE.sub("", text)
    grams = set()
    for n in (2, 3, 4):
        for i in range(len(clean_q) - n + 1):
            grams.add(clean_q[i:i + n])
    if not grams:
        return 1.0 if clean_q in text else 0.0
    hit = sum(1 for g in grams if g in text)
    return hit / len(grams)


def rrf_rank(idxs, chunks, vector_scores, clean_q, mode="hybrid", k_rrf=60):
    """在候选索引集合 idxs 内排序，返回 [(idx, final_score, kw_score), ...]。"""
    if not idxs:
        return []

    kw_map = {i: keyword_score(chunks[i]["text"], clean_q) for i in idxs}

    if mode == "vector":
        ranked = sorted(idxs, key=lambda i: -float(vector_scores[i]))
        return [(i, float(vector_scores[i]), kw_map[i]) for i in ranked]

    # RRF（Reciprocal Rank Fusion）：只看排名，彻底消除向量分与关键词分量纲差异
    vec_order = sorted(idxs, key=lambda i: -float(vector_scores[i]))
    kw_order = sorted(idxs, key=lambda i: -kw_map[i])

    vec_rank = {idx: r for r, idx in enumerate(vec_order, 1)}
    kw_rank = {idx: r for r, idx in enumerate(kw_order, 1)}

    fused = []
    for i in idxs:
        # 如果关键词命中为 0，不给关键词排名加分，防止纯噪声抬升排名
        kw_part = (1.0 / (k_rrf + kw_rank[i])) if kw_map[i] > 0 else 0.0
        score = (1.0 / (k_rrf + vec_rank[i])) + kw_part
        fused.append((i, score, kw_map[i]))

    fused.sort(key=lambda x: -x[1])
    return fused


def rerank_results(question, candidates, key, top_n):
    """调用硅基流动 BGE-Reranker 对初排候选做 Cross-Encoder 精排。"""
    if not candidates:
        return []
    docs = [c["text"] for c in candidates]
    try:
        r = requests.post(
            RERANK_URL,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": RERANK_MODEL,
                "query": question,
                "documents": docs,
                "top_n": min(top_n, len(docs)),
            },
            timeout=60,
        )
        r.raise_for_status()
        reranked = []
        for item in r.json().get("results", []):
            c = dict(candidates[item["index"]])
            c["rerank"] = float(item["relevance_score"])
            c["final"] = c["rerank"]
            reranked.append(c)
        return reranked
    except Exception as e:
        print(f"[!] Rerank 接口异常，自动降级为 RRF 结果：{type(e).__name__}: {str(e)[:80]}")
        return candidates[:top_n]


def search(question, top_k=5, per_company=3, mode="hybrid", verbose=True):
    """统一检索入口。

    Args:
        question: 用户问题
        top_k: 单公司或最终返回条数
        per_company: 多公司对比时每家取多少块
        mode: "vector" | "hybrid" | "hybrid_rerank"
        verbose: 是否打印调试信息
    """
    key = get_env_key("SILICONFLOW_API_KEY")
    chunks, v_norm = load_index()

    q_norm = embed_query(question, key)
    vector_scores = v_norm @ q_norm

    codes = detect_companies(question)
    target_period = detect_period(question)
    # 没识别出报告期时按主库 2026Q3 检索。年报块只在问题明确指向年报/2025/风险/
    # 重要事项等关键词时启用；否则“东方财富营业总收入口径”这类无年份的三季报问题
    # 会被年报块挤出 Top5（P4-B 实测 #31 回归）。
    if target_period is None:
        target_period = "2026Q3"
    clean_q = clean_question_for_kw(question)

    # 判断当前 chunks.json 里有哪些 period（兼容旧版未打 period 标签的文件）
    available_periods = {c.get("period", "2026Q3") for c in chunks}
    use_period = target_period if (target_period in available_periods) else None

    def filter_idxs(code=None):
        res = []
        for i, c in enumerate(chunks):
            if code is not None and c["code"] != code:
                continue
            if use_period is not None and c.get("period", "2026Q3") != use_period:
                continue
            res.append(i)
        return res

    # 如果开了 rerank，初排先多捞 3 倍候选再精排
    recall_mult = 3 if mode == "hybrid_rerank" else 1
    rank_mode = "vector" if mode == "vector" else "hybrid"

    picked = []
    if len(codes) >= 2:
        names = "、".join(COMPANY_NAMES[c] for c in codes)
        if verbose:
            print(f"[多公司|{mode}] {names}（报告期:{use_period or '全部'}）")
        for code in codes:
            idxs = filter_idxs(code)
            ranked = rrf_rank(idxs, chunks, vector_scores, clean_q, mode=rank_mode)
            picked.extend(ranked[:per_company * recall_mult])
        final_limit = per_company * len(codes)
    elif len(codes) == 1:
        code = codes[0]
        idxs = filter_idxs(code)
        if verbose:
            print(f"[单公司|{mode}] {COMPANY_NAMES[code]}({code}) · {len(idxs)} 块（报告期:{use_period or '全部'}）")
        picked = rrf_rank(idxs, chunks, vector_scores, clean_q, mode=rank_mode)[:top_k * recall_mult]
        final_limit = top_k
    else:
        idxs = filter_idxs(None)
        if verbose:
            print(f"[全库|{mode}] 未识别公司 · {len(idxs)} 块（报告期:{use_period or '全部'}）")
        picked = rrf_rank(idxs, chunks, vector_scores, clean_q, mode=rank_mode)[:top_k * 3]
        final_limit = top_k * 3

    results = []
    for idx, sc, kw in picked:
        c = chunks[idx]
        results.append({
            "final": sc,
            "vector": float(vector_scores[idx]),
            "keyword": kw,
            "code": c["code"],
            "company": COMPANY_NAMES.get(c["code"], c["code"]),
            "period": c.get("period", "2026Q3"),
            "date": c["date"],
            "page": c["page"],
            "text": c["text"],
        })

    if mode == "hybrid_rerank":
        # 多公司对比时，如果全混在一起 rerank 容易把某一家挤掉，所以按公司分别精排
        if len(codes) >= 2:
            merged = []
            for code in codes:
                sub = [r for r in results if r["code"] == code]
                merged.extend(rerank_results(question, sub, key, top_n=per_company))
            merged.sort(key=lambda x: -x["final"])
            return merged
        return rerank_results(question, results, key, top_n=final_limit)

    return results[:final_limit]


def main():
    args = sys.argv[1:]
    mode = "hybrid"
    if "--mode" in args:
        mi = args.index("--mode")
        mode = args[mi + 1]
        args = args[:mi] + args[mi + 2:]

    question = args[0] if args else input("你的问题：").strip()
    print(f"\n问题：{question}  (mode={mode})\n" + "=" * 60)

    for i, r in enumerate(search(question, mode=mode), 1):
        extra = f" + rerank {r['rerank']:.3f}" if "rerank" in r else ""
        print(f"\n[{i}] 综合 {r['final']:.4f}（向量 {r['vector']:.3f} + 关键词 {r['keyword']:.2f}{extra}）")
        print(f"    {r['company']} [{r['period']}] 第{r['page']}页")
        print("    " + r["text"][:220].replace("\n", " "))


if __name__ == "__main__":
    main()
