# -*- coding: utf-8 -*-
"""
step3_ask.py —— 笨办法：把整份财报直接塞给模型问问题

这是 RAG 之前的"暴力版"：
    全文 -> 模型 -> 回答

它有三个明显问题（第 2 周你就会亲手感受到）：
    1. 长文档塞不进去（上下文有上限）
    2. 每问一次都要重新付费读全文
    3. 模型可能"看漏"关键段落，而且你无从验证

用法：
    D:\\python\\python.exe step3_ask.py 600519 "2026年前三季度营业收入是多少"
"""
import glob
import os
import sys

from llm import chat

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")


def find_report_text(code):
    """在 data/ 里找这个公司最新的一份 txt。"""
    files = sorted(glob.glob(os.path.join(DATA_DIR, f"{code}_*.txt")))
    if not files:
        print(f"[!] data/ 里没有 {code} 的文本，先跑 step2_fetch.py")
        return None
    return files[-1]


def main():
    # 带参数就跑一批；不带参数就现场问你
    if len(sys.argv) >= 3:
        code, question = sys.argv[1], sys.argv[2]
    else:
        code = input("股票代码（如 600519）：").strip()
        question = input("你的问题：").strip()

    if not code or not question:
        print("代码或问题为空，退出。")
        return

    path = find_report_text(code)
    if not path:
        return

    with open(path, encoding="utf-8") as f:
        report = f.read()

    print(f"[*] 报告：{os.path.basename(path)}（{len(report):,} 字）")
    print(f"[*] 问题：{question}")

    prompt = f"""你是一个严谨的财务分析助手。

下面是一家上市公司的定期报告原文。请**只根据原文**回答问题，不要用你自己的知识补充。
如果原文里没有答案，就明确说"报告中没有披露"，不要编。

【报告原文】
{report}

【问题】
{question}

请按这个格式回答：
1. 答案（数字请保留原文单位）
2. 依据（引用原文中的那一句话）
"""

    print("[*] 正在调用模型...")
    answer = chat([{"role": "user", "content": prompt}], temperature=0.1)

    print("\n=== 模型回答 ===")
    print(answer)


if __name__ == "__main__":
    main()
