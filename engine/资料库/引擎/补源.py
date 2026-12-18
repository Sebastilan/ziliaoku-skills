#!/usr/bin/env python3
"""补源:GS 主页未收的新篇,从 OpenAlex 补。

认人:拿库内最近的 DOI 问 OpenAlex,署名对上姓名变体且出现 ≥3 篇的作者号才算本人。
收篇(宁漏勿错,重名作者号里混着大量别人):近三年、正式出版类型、DOI 不在库、同题只收另一版本(会议↔期刊),
且本人署名单位命中常用单位 **并** 有本库全名常合作者;只中单位的列「待人定」,不入库。
产出是同步论文吃的行(带 doi、_src、_已核本人),入库仍走同步论文原链路,入库即标「待核」(没人核过不计数,见 待核.py)。
"""
import collections, datetime, sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 论文池 as P
import 版本 as V

来源名 = "openalex"
认人最少篇 = 3
回看年数 = 2
收类型 = ("article", "review", "conference-paper", "proceedings-article", "book-chapter")


def _doi(v):
    return str(v or "").replace("https://doi.org/", "").strip().lower()


def _署名(work):
    """→ [(作者号, 姓名, [单位串])]"""
    出 = []
    for a in work.get("authorships") or []:
        au = a.get("author") or {}
        单位 = [i.get("display_name") for i in (a.get("institutions") or []) if i.get("display_name")]
        出.append((au.get("id") or "", (au.get("display_name") or "").strip(),
                  单位 + [str(s) for s in (a.get("raw_affiliation_strings") or [])]))
    return 出


def 认作者号(works, 变体):
    import 补全原文 as B
    计 = collections.Counter()
    for w in works:
        计.update({i for i, n, _ in _署名(w) if i and any(B.同一人(v, n) for v in 变体)})
    return [i.rsplit("/", 1)[-1] for i, c in 计.most_common() if c >= 认人最少篇]


def 核(署名, 底):
    """→ (本人单位命中?, 命中的全名常合作者列表)"""
    import 补全原文 as B
    本人 = [x for x in 署名 if any(B.同一人(v, x[1]) for v in 底["变体"])]
    中 = any(u in s.lower() for x in 本人 for s in x[2] for u in 底["常用"])
    合 = [x[1] for x in 署名 if x not in 本人 and len(x[1].split()) >= 2 and any(B.同一人(c, x[1]) for c in 底["合作者"])]
    return 中, 合


def 找(条目们, 网_, 底, 今年=None):
    """条目们 = 该库全部条目(含软删:删过的不再补回)。
    → {"行": [同步论文行], "待人定": [{标题,doi,理由}], "说明": 没跑成的原因或空}。"""
    出 = {"行": [], "待人定": [], "说明": ""}
    按doi, 按作者 = getattr(网_, "openalex按doi", None), getattr(网_, "openalex作者作品", None)
    if not (按doi and 按作者):
        return 出
    if not (底.get("变体") and 底.get("常用") and 底.get("合作者")):
        出["说明"] = "核不了本人(缺姓名变体 / 常用单位 / 常合作者),不补源"
        return 出
    es = [e for e in 条目们 if e.get("kind") == "papers"]
    库doi = {_doi((e.get("attrs") or {}).get(k)) for e in es for k in ("doi", "x_preprint_doi")} - {""}
    近 = [d for d in (_doi((e.get("attrs") or {}).get("doi")) for e in
                     sorted(es, key=lambda e: str(e.get("date") or ""), reverse=True)
                     if not (e.get("deleted") or e.get("待核")))
         if d.startswith("10.") and not any(c in d for c in "|, ")][:50]
    if len(近) < 认人最少篇:
        出["说明"] = "库内 DOI 太少,认不出本人作者号"
        return 出
    works = 按doi(近)
    号 = 认作者号(works or [], 底["变体"])
    if not 号:
        出["说明"] = "OpenAlex 取数失败" if works is None else "认不出本人作者号"
        return 出
    新 = 按作者(号, (今年 or datetime.date.today().year) - 回看年数)
    if 新 is None:
        出["说明"] = "OpenAlex 取数失败"
        return 出
    见 = set()
    for w in 新:
        doi, title = _doi(w.get("doi")), (w.get("title") or "").strip()
        源 = (w.get("primary_location") or {}).get("source") or {}
        if (not doi or not title or doi in 库doi or doi in 见 or V.是预印本DOI(doi)
                or w.get("type") not in 收类型 or 源.get("type") == "repository"):
            continue
        见.add(doi)
        署名 = _署名(w)
        行 = {"title": title, "doi": doi, "year": str(w.get("publication_year") or ""),
             "venue": 源.get("display_name") or "", "type": 源.get("type") if 源.get("type") in ("journal", "conference") else "",
             "authors": ", ".join(n for _, n, _ in 署名 if n), "_src": 来源名}
        同题 = [e for e in es if P.标题同篇(e.get("title"), title)]
        if any(not V.版本不同(V.行形(行), V.条形(e.get("attrs"))) for e in 同题):
            continue
        中, 合 = 核(署名, 底)
        if not 中:
            continue
        if not 合:
            出["待人定"].append({"标题": title, "doi": doi, "理由": "单位命中常用单位,但没有本库常合作者"})
            continue
        行["_已核本人"] = "单位命中常用单位且有常合作者:" + "、".join(合[:3])
        出["行"].append(行)
    return 出
