#!/usr/bin/env python3
"""页取文字:把 PDF 按页抽成文字,并标出致谢/基金/通讯命中的页(CLI 与进程内 抽页(doc) 两用)。

为什么要单独一个模块:补全原文用系统 python3(没有 pymupdf),pymupdf 只在
`LITERATURE_PDF_PY 指向的` 那个环境里。所以这里用那个解释器跑,
补全原文通过子进程调用,拿回 JSON。

用法:
  页取文字.py <pdf> [--上限页 8]
输出(一行 JSON):
  {"ok":true,"pages":[{"page":1,"text":"..."}],"hits":[1,5],"n_pages":11,
   "has_text":true,"why":""}
失败: {"ok":false,"why":"..."}
"""
import json
import re
import sys

# 命中词:致谢/基金/通讯。宁可多抓,后面送模型时按页合并且限页数。
HIT = re.compile(
    r"(acknowledg|funding|financ|financial\s+support|致\s*谢|基金|基金项目|资助|"
    r"support(?:ed)?\s+(?:in\s+part\s+)?by|grant\s+(?:no|nos|number)|"
    r"通信作者|通讯作者|corresponding\s+author|correspondence)", re.I)


def 抽页(doc):
    """已打开的 pymupdf 文档 → {"ok","pages","hits","n_pages","has_text","总字数","why"}(进程内可直接调)。"""
    pages, hits = [], []
    for i in range(doc.page_count):
        t = doc[i].get_text() or ""
        pages.append({"page": i + 1, "text": t})
        if HIT.search(t):
            hits.append(i + 1)
    总字 = sum(len(p["text"]) for p in pages)
    有文字 = 总字 >= 200 and any(len(p["text"]) > 60 for p in pages)
    return {"ok": True, "pages": pages, "hits": hits, "n_pages": len(pages),
            "has_text": 有文字, "总字数": 总字,
            "why": "" if 有文字 else "文字层几乎为空(疑似扫描版)"}


def main():
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "why": "用法: 页取文字.py <pdf>"}, ensure_ascii=False))
        return 2
    pdf = sys.argv[1]
    上限 = 8
    if "--上限页" in sys.argv:
        try:
            上限 = int(sys.argv[sys.argv.index("--上限页") + 1])
        except (ValueError, IndexError):
            上限 = 8
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError:
            print(json.dumps({"ok": False, "why": "该解释器没有 pymupdf"}, ensure_ascii=False))
            return 3
    try:
        doc = pymupdf.open(pdf)
    except Exception as e:
        print(json.dumps({"ok": False, "why": "打不开 PDF:%s" % type(e).__name__}, ensure_ascii=False))
        return 4
    try:
        出 = 抽页(doc)
    finally:
        doc.close()
    print(json.dumps(出, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
