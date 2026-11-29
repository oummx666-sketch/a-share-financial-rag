# -*- coding: utf-8 -*-
"""
step5_embed.py —— 把每个 chunk 变成向量，存到本地

数据流向：
    chunks.json（762 块文本）
        ↓ 调 BGE-M3
    vectors.npy（762 × 1024 的矩阵）

为什么不装向量数据库？
    因为你要先看清"向量检索"到底在算什么。一个 1024 维的矩阵 + 一次
    点积，就是全部原理。等你理解了，第 3 周再换成 Chroma 也不迟。

用法：
    D:\\python\\python.exe step5_embed.py
"""
import json
import os
import sys
import time

import numpy as np
import requests

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHUNKS_FILE = os.path.join(BASE_DIR, "chunks.json")
VECTORS_FILE = os.path.join(BASE_DIR, "vectors.npy")

API_URL = "https://api.siliconflow.cn/v1/embeddings"
MODEL = "BAAI/bge-m3"
BATCH = 32          # 一次发 32 条，别一条条发
SLEEP = 0.3         # 请求之间歇一下，避免触发限流


def get_key():
    key = os.environ.get("SILICONFLOW_API_KEY")
    if key:
        return key.strip()
    env_path = os.path.join(BASE_DIR, ".env")
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("SILICONFLOW_API_KEY="):
                return line.split("=", 1)[1].strip()
    raise RuntimeError("找不到 SILICONFLOW_API_KEY")


def embed_batch(texts, key, retries=3):
    """调一次接口，返回这批文本的向量列表。"""
    for i in range(retries):
        try:
            r = requests.post(
                API_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": MODEL, "input": texts},
                timeout=120,
            )
            if r.status_code == 200:
                data = r.json()["data"]
                # 接口按 index 返回，排一下序保证和输入对齐
                data = sorted(data, key=lambda x: x["index"])
                return [d["embedding"] for d in data]
            print(f"    [{r.status_code}] {r.text[:150]}")
        except Exception as e:
            print(f"    [异常] {type(e).__name__}: {str(e)[:100]}")
        time.sleep(5)
    raise RuntimeError("这批连续失败 3 次")


def main():
    with open(CHUNKS_FILE, encoding="utf-8") as f:
        chunks = json.load(f)

    key = get_key()
    total = len(chunks)
    print(f"共 {total} 块，每批 {BATCH} 条，约 {total // BATCH + 1} 次请求\n")

    vectors = []
    for start in range(0, total, BATCH):
        batch = chunks[start:start + BATCH]
        texts = [c["text"] for c in batch]
        vecs = embed_batch(texts, key)
        vectors.extend(vecs)
        done = min(start + BATCH, total)
        print(f"  {done}/{total} 块已完成")
        time.sleep(SLEEP)

    arr = np.array(vectors, dtype=np.float32)
    np.save(VECTORS_FILE, arr)

    print(f"\n完成：{arr.shape[0]} 行 × {arr.shape[1]} 维")
    print(f"文件：vectors.npy（{arr.nbytes / 1024 / 1024:.1f} MB）")
    print(f"单块向量前 5 个值：{arr[0][:5]}")


if __name__ == "__main__":
    main()
