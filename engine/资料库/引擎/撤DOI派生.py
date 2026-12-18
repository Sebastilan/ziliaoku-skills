#!/usr/bin/env python3
"""撤DOI派生:DOI 被拒/改挂时,连带撤掉旧 DOI 派生出的书目元数据,并清『原文补过』标记让下轮周更重试。
撤(条目, 新doi=None) 原地改条目,返回 {"撤":[attrs 键...], "清标记":bool, "旧值":{条目内路径: 旧值}};不写库、不记日志——调用方持库锁、
用返回的 旧值 写修改日志(旧值进日志,不进 edits)。保留 x_doi_rejected、x_venue、x_gs_*。新 DOI 与 x_bibtex 内 DOI 相同则不撤。"""
import re

撤键 = ("x_bibtex", "x_citations_openalex", "x_is_open_access", "x_oa_url", "x_fwci", "x_citation_percentile",
        "x_referenced_works_count", "x_publish_date", "x_issn", "x_publisher", "x_crossref_type", "x_vip_source",
        "x_latest_is_sci", "x_latest_is_ei", "x_volume", "x_issue", "x_pages", "x_year_online", "x_year_print",
        "x_citation_gb7714", "x_citation_apa", "x_citation_ieee", "x_citation_bibtex")
撤前缀 = ("x_openalex_",)
标记词 = "原文补过"

def 是派生键(k):
    return k in 撤键 or any(k.startswith(p) for p in 撤前缀)

def _规(d): return str(d or "").strip().lower().replace("https://doi.org/", "")

def bibtex内DOI(e):
    m = re.search(r"\bdoi\s*=\s*[{\"]\s*([^}\",]+)", str((e.get("attrs") or {}).get("x_bibtex") or ""), re.I)
    return _规(m.group(1)) if m else ""

def 撤(e, 新doi=None):
    a = e.get("attrs") or {}
    新 = _规(新doi)
    if 新 and 新 == bibtex内DOI(e): return {"撤": [], "清标记": False, "旧值": {}}
    旧值, 撤们 = {}, []
    for k in [k for k in list(a) if 是派生键(k)]:
        旧值["attrs." + k] = a.pop(k); 撤们.append(k)
    pv = a.get("x__prov")
    if isinstance(pv, dict):                       # 溯源里对应字段名不带 x_ 前缀
        for k in 撤们:
            n = k[2:]
            if n in pv: 旧值["attrs.x__prov." + n] = pv.pop(n)
    note = (e.get("source") or {}).get("note") or ""
    新note = re.sub(标记词 + r"@\d{4}-\d{2}-\d{2}\s*;?\s*", "", note).strip("; ")
    清 = 新note != note
    if 清:
        旧值["source.note"] = note
        if 新note: e["source"]["note"] = 新note
        else: e["source"].pop("note", None)
    return {"撤": 撤们, "清标记": 清, "旧值": 旧值}
