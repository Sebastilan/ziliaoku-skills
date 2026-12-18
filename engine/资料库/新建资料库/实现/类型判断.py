#!/usr/bin/env python3
"""类型判断:一条「论文候选」到底是不是论文——有 DOI 或期刊/会议名才算,带申请号或「专利/软著」特征的不算(专利另走专利合并)。"""
import re, sys
sys.dont_write_bytecode = True

_专利题 = re.compile(r"^(一种|一个|基于|识别|用于|面向)[一-鿿]|(方法|装置|系统|设备)$")
_软著题 = re.compile(r"软件V?[\d.]*$|著作权")


def 是论文(标题, attrs=None, venue="", 严=True):
    """→ (是否论文, 原因)。attrs 取 doi/journal/venue/application_no。严=False 只剔除有专利/软著特征的(GS 行常缺期刊,不因此误删)。"""
    a = attrs or {}
    if a.get("application_no") or a.get("patent_no"):
        return False, "带申请号/专利号,是专利"
    有源 = a.get("doi") or a.get("journal") or a.get("venue") or venue
    if 有源:
        return True, "有 DOI 或期刊/会议名"
    if re.search(r"[一-鿿]", 标题 or "") and (_专利题.search(标题) or _软著题.search(标题)):
        return False, "中文标题带专利/软著特征且无 DOI/期刊"
    return (not 严), ("无 DOI 也无期刊/会议名" if 严 else "无专利特征,放行")


def 过滤(行们, 取=lambda r: (r.get("title"), r), 严=True):
    """→ (留下, 剔除[{标题,原因}])。行们 里每行按 取(r)->(标题, attrs字典) 取值。"""
    留, 剔 = [], []
    for r in 行们:
        t, a = 取(r)
        ok, why = 是论文(t, a, 严=严)
        (留 if ok else 剔).append(r if ok else {"标题": (t or "")[:50], "原因": why})
    return 留, 剔
