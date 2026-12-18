#!/usr/bin/env python3
"""论文来源:取确认作者的论文行(同步论文吃的 GS 行格式)。有 GS 主页就抓(先核对与 OpenAlex 题名重合才信),没有就用 OpenAlex 作者论文列表+DOI;每行带 _src 如实记来源。"""
import json, os, re, sys, tempfile, urllib.request
sys.dont_write_bytecode = True
sys.path.insert(0, __import__("os").path.dirname(__file__))
import 定位
import 类型判断
定位.引入引擎()
import 论文池 as P

OA = "https://api.openalex.org"
排除类型 = {"peer-review", "paratext", "erratum", "retraction", "editorial", "letter", "dataset"}


def _加密钥(url):
    """OpenAlex 无密钥时同网段共用一个很小的每日额度;设环境变量 OPENALEX_API_KEY(官网免费领)就带上。"""
    k = os.environ.get("OPENALEX_API_KEY", "").strip()
    if k and "api_key=" not in url:
        url += ("&" if "?" in url else "?") + "api_key=" + k
    return url


def _get(url):
    last = None
    for _ in range(3):
        try:
            url = _加密钥(url)
            return json.loads(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ziliaoku-skills/1.0 (mailto:you@example.com)"}), timeout=60).read().decode("utf-8"))
        except Exception as e:
            last = e
    raise RuntimeError("OpenAlex 请求失败: %s" % last)


def _只留论文(行们, 严=True):
    """OpenAlex/GS 行里不是论文的(无 DOI/期刊的专利、软著等)剔掉。"""
    留, _ = 类型判断.过滤(行们, lambda r: (r.get("title"), {"doi": r.get("doi"), "venue": r.get("venue") or r.get("journal")}), 严)
    return 留


def openalex论文(oa_id):
    行, cursor = [], "*"
    while cursor:
        d = _get("%s/works?filter=author.id:%s&per-page=100&cursor=%s&select=id,doi,title,publication_year,cited_by_count,type,authorships,primary_location" % (OA, oa_id, cursor))
        for w in d["results"]:
            if not w.get("title") or (w.get("type") or "") in 排除类型:
                continue
            作 = w.get("authorships") or []
            行.append({"title": w["title"], "authors": ", ".join((a.get("author") or {}).get("display_name", "") for a in 作),
                       "year": str(w.get("publication_year") or ""), "citations": w.get("cited_by_count"), "x_citations_openalex": w.get("cited_by_count"),
                       "is_first_author": bool(作) and ((作[0].get("author") or {}).get("id") or "").endswith(oa_id),
                       "doi": re.sub(r"^https?://(dx\.)?doi\.org/", "", (w.get("doi") or "")).lower() or None,
                       "venue": (((w.get("primary_location") or {}).get("source") or {}).get("display_name") or ""),
                       "citation_id": None, "_src": "openalex"})
        cursor = (d.get("meta") or {}).get("next_cursor")
    return _只留论文(行)


def gs论文(gs_id, 姓名):
    """现抓 GS 主页(走同步论文的 gs_cli 入口)。失败抛异常由调用方降级。"""
    import 同步论文 as S
    out = tempfile.mktemp(suffix=".json", prefix="gs-")
    产物, _ = S.抓主页("https://scholar.google.com/citations?user=%s&hl=en" % gs_id, 姓名, out)
    return _只留论文([dict(p, _src="gs") for p in 产物["papers"] if P.归标题(p.get("title"))], 严=False)


def 重合率(a, b):
    ka, kb = {P.归标题(x["title"]) for x in a}, {P.归标题(x["title"]) for x in b}
    return len(ka & kb) / max(1, min(len(ka), len(kb)))


def 取(oa_id, gs_id="", 姓名=""):
    """返回 (论文行们, 说明列表)。GS 与 OpenAlex 题名重合 ≥50% 才采 GS 为主,再按题名把 OpenAlex 的 DOI 补上、OpenAlex 独有的补进去。"""
    说 = []
    oa = openalex论文(oa_id) if oa_id else []
    说.append("OpenAlex %d 篇" % len(oa))
    if not gs_id:
        return oa, 说 + ["无谷歌学术主页,论文来源=OpenAlex 作者论文列表(带 DOI)"]
    try:
        gs = gs论文(gs_id, 姓名)
    except Exception as e:
        return oa, 说 + ["谷歌学术抓取失败(%s),降级用 OpenAlex" % str(e)[:120]]
    说.append("谷歌学术 %d 篇" % len(gs))
    if oa and 重合率(gs, oa) < 0.5:
        return oa, 说 + ["谷歌学术页与 OpenAlex 作者题名重合 %.0f%% <50%%,疑似不是同一人,不采用 GS" % (100 * 重合率(gs, oa))]
    按题 = {P.归标题(x["title"]): x for x in oa}
    for g in gs:
        o = 按题.get(P.归标题(g["title"]))
        if o and o.get("doi"):
            g["doi"] = o["doi"]
        if o and isinstance(o.get("x_citations_openalex"), int):
            g["x_citations_openalex"] = o["x_citations_openalex"]   # GS 行 citations 仍是 GS 数,OpenAlex 数另记
    独有 = [o for o in oa if P.归标题(o["title"]) not in {P.归标题(g["title"]) for g in gs}]
    return gs + 独有, 说 + ["采用谷歌学术为主(%d 篇)+ OpenAlex 独有 %d 篇" % (len(gs), len(独有))]


if __name__ == "__main__":
    行, 说 = 取(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "", sys.argv[3] if len(sys.argv) > 3 else "")
    print(json.dumps({"说明": 说, "篇数": len(行), "样例": 行[:2]}, ensure_ascii=False, indent=1))
