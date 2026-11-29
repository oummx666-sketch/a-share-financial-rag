# -*- coding: utf-8 -*-
"""
llm.py —— 调 DeepSeek 的最小封装

为什么单独写一个文件？
因为后面每个环节（生成答案、评测、写报告）都要调模型，
把调用逻辑收在一个地方，改起来只动一处。

注意：这里没有用 openai 官方 SDK，直接用 requests 调 HTTP。
先用裸调用，你才能看清"一次对话"到底发生了什么。
"""
import os

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-chat"


def get_api_key():
    """先读环境变量，读不到就读同目录的 .env 文件。"""
    key = os.environ.get("DEEPSEEK_API_KEY")
    if key:
        return key.strip()

    env_path = os.path.join(BASE_DIR, ".env")
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("DEEPSEEK_API_KEY="):
                    return line.split("=", 1)[1].strip()

    raise RuntimeError("找不到 DEEPSEEK_API_KEY：环境变量和 .env 里都没有")


def chat(messages, temperature=0.3, max_tokens=2000, retries=3):
    """messages 是 [{"role": "user", "content": "..."}] 这样的列表。

    带了重试——网络会抽风，模型服务也会超时，不兜住就会把"网络错误"
    错记成"模型答错"，评测结果就失真了。
    """
    key = get_api_key()
    payload = {
        "model": MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }

    import time

    last_err = None
    for i in range(retries):
        try:
            # 用 json= 而不是 data=，requests 会自动按 UTF-8 编码，中文不会乱
            resp = requests.post(
                API_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
                timeout=180,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"API 返回 {resp.status_code}: {resp.text[:300]}")

            data = resp.json()
            usage = data.get("usage", {})
            print(f"    [tokens] 输入 {usage.get('prompt_tokens')} / 输出 {usage.get('completion_tokens')}")
            return data["choices"][0]["message"]["content"]

        except Exception as e:
            last_err = e
            print(f"    [重试 {i + 1}/{retries}] {type(e).__name__}: {str(e)[:80]}")
            time.sleep(3)

    raise last_err


if __name__ == "__main__":
    print(chat([{"role": "user", "content": "用一句话解释什么是 RAG"}]))
