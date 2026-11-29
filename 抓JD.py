# -*- coding: utf-8 -*-
"""从实习僧等招聘页抓岗位 JD 正文（SSR 页面直接解析 HTML）"""
import re
import sys
import requests
from lxml import html as LH

H = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def grab(url):
    r = requests.get(url, headers=H, timeout=30)
    r.encoding = "utf-8"
    doc = LH.fromstring(r.text)
    for bad in doc.xpath("//script | //style | //noscript"):
        bad.getparent().remove(bad)
    txt = doc.text_content()
    txt = re.sub(r"[ \t\u3000]+", " ", txt)
    txt = re.sub(r"\n\s*\n+", "\n", txt)
    return txt.strip()


def cut(txt):
    for key in ("职位描述", "岗位职责", "工作职责", "岗位内容", "工作内容"):
        i = txt.find(key)
        if i > 0:
            return txt[max(0, i - 150): i + 3000]
    return txt[:3000]


if __name__ == "__main__":
    out = []
    for u in sys.argv[1:]:
        out.append("=" * 30)
        out.append("URL: " + u)
        try:
            out.append(cut(grab(u)))
        except Exception as e:
            out.append("失败: %s" % e)
    with open(r"D:\workbuddy产出\2026-11-21-南宁寒假实习\JD抓取.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    print("done")
