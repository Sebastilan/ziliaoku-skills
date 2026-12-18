#!/usr/bin/env python3
"""新引擎只读口:论文清单(文本,同旧服务 execute_list_titles)与查论文(按标题/DOI 定位一篇)。
数据经 池视图.展开库(补空);只看 kind=papers,跳 secret 与 deleted;待核条目不进列表与计数,只单列条数。库不存在抛 ValueError。
匹配逻辑与旧服务 服务/query/derive.py 的 norm_paper_key/norm_doi/title_similarity/lookup_paper 同源(照搬,不跨层 import)。
用法: 读口.py 论文清单 <库> [role=all] [sci=1区] [year_from=2020] [year_to=2024]
      读口.py 查论文 <库> <标题或DOI>
"""
import json, re, sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L

阈值 = 0.72   # 同旧服务 PAPER_LOOKUP_THRESHOLD:低于此不认命中,宁可说没找到也不认错篇
_DOI_RE = re.compile(r"10\.\d{4,9}/\S+")


def _论文(库, 待核=False):
    if not L.exists(库):
        raise ValueError("库不存在: %s" % 库)
    es = L.entries(库)
    if any((e.get("attrs") or {}).get("x_pool_key") for e in es):
        import 池视图
        es = 池视图.展开库(库)
    return [e for e in es if e.get("kind") == "papers" and not e.get("secret") and not e.get("deleted")
            and bool(e.get("待核")) == 待核]


def _待核话(n):    # 不调 库.待核话:编辑服务常驻进程可能还缓存着旧 库
    return "另有 %d 篇待核未计入" % n if n else ""


def _年(e):
    m = re.match(r"\s*(\d{4})", str(e.get("date") or ""))
    return int(m.group(1)) if m else None


def _区(e):
    m = re.fullmatch(r"zone([1-4])", str((e.get("attrs") or {}).get("zone") or ""))
    return m.group(1) + "区" if m else ""


def _真(v):
    return v is True or v in ("true", "True", "是", 1, "1")


def _角色(e):
    """(一作, 通讯)。role 列表优先(人工/同步角色写的);没有再看 x_is_* 标记。"""
    a = e.get("attrs") or {}
    r = a.get("role")
    if isinstance(r, str):
        r = [r]
    if r:
        return "first" in r, "corresponding" in r
    return _真(a.get("x_is_first_author")), _真(a.get("x_is_corresponding"))


def _被引(e):
    return (e.get("attrs") or {}).get("citations") or 0


def _整年(v, 名):
    if v in (None, ""):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValueError("%s 须为年份: %r" % (名, v))


def _标签(yf, yt, sci, role):
    """同旧服务 _build_label("论文", params) 中论文用得到的部分。"""
    parts = []
    if yf and yt and yf == yt:
        parts.append("%s年" % yf)
    elif yf and yt:
        parts.append("%s-%s年" % (yf, yt))
    elif yf:
        parts.append("%s年以来" % yf)
    elif yt:
        parts.append("%s年及以前" % yt)
    if sci:
        parts.append(sci.upper())
    parts.append({"first": "一作", "corresponding": "通讯", "first_or_corresponding": "一作/通讯"}.get(role, ""))
    s = "".join(parts)
    return (s + "论文") if s else "全部论文"


def _名(s):
    return re.sub(r"[^a-z0-9一-鿿]+", "", str(s or "").lower())


def _详情(e):
    """作者/通讯作者/各作者单位/赵敏排位/IF·TOP·区/卷期页:库里有的原样给,没有的键不出(不编、不推第一单位结论)。"""
    a = e.get("attrs") or {}
    au = [x for x in (a.get("x_authorships") or []) if isinstance(x, dict) and x.get("name")]
    names = [x["name"] for x in au] or [n.strip() for n in re.split(r"[,;，；]", str(a.get("authors") or "")) if n.strip()]
    corr = [c for c in (a.get("x_corresponding_authors_extracted") or []) if c]
    ck = {_名(c) for c in corr}
    d = {}
    if names:
        d["authors"] = names
        d["authors_marked"] = ", ".join(n + ("*" if _名(n) in ck else "") for n in names)
    d["corresponding_authors"] = corr
    if not corr:
        d["corresponding_note"] = {"no_marking_in_pdf": "原文首页未标通讯", "": "库里还没抽到通讯作者"}.get(str(a.get("x_corresp_status") or ""), "库里没有通讯作者(状态 %s)" % a.get("x_corresp_status"))
    if a.get("x_corresp_evidence"):
        d["corresponding_evidence"] = a["x_corresp_evidence"]
    for k, 键 in (("bi_rank", "x_bi_rank"), ("author_rank", "x_author_rank"), ("author_count", "x_author_count")):
        v = a.get(键)
        if v not in (None, ""):
            d[k] = v
    if au:
        d["affiliations"] = [{"name": x["name"], "affiliations": x.get("affiliations") or []} for x in au]
        d["first_author_affiliations"] = au[0].get("affiliations") or []
        d["corresponding_affiliations"] = [{"name": x["name"], "affiliations": x.get("affiliations") or []} for x in au if _名(x["name"]) in ck]
    for k, 键 in (("cas_if", "x_cas_if"), ("cas_top", "x_cas_zone_top"), ("cas_major", "x_cas_major"), ("cas_version", "x_cas_version"),
                  ("jcr_zone", "x_cas_jcr_zone"), ("jcr_rank", "x_cas_rank"), ("volume", "x_volume"), ("issue", "x_issue"),
                  ("pages", "x_pages"), ("publish_date", "x_publish_date"), ("fund", "x_fund"), ("type", "type")):
        v = a.get(键)
        if v not in (None, "", "无"):
            d[k] = v
    return d


def 论文清单(库, args=None):
    """args 认 role(缺省 first_or_corresponding;all=全部;first/corresponding)、sci(1区~4区)、year_from、year_to;详细=1 每篇后附 作者(通讯加*)/刊/IF/TOP。"""
    args = args or {}
    role = args.get("role") or "first_or_corresponding"
    sci = str(args.get("sci") or "")
    yf, yt = _整年(args.get("year_from"), "year_from"), _整年(args.get("year_to"), "year_to")
    def 筛(r):
        if yf:
            r = [e for e in r if (_年(e) or 0) >= yf]
        if yt:
            r = [e for e in r if (_年(e) or 0) <= yt]
        if role == "first":
            r = [e for e in r if _角色(e)[0]]
        elif role == "corresponding":
            r = [e for e in r if _角色(e)[1]]
        elif role == "first_or_corresponding":
            r = [e for e in r if any(_角色(e))]
        if sci:
            m = re.fullmatch(r"(?:zone)?([1-4])\s*区?", sci.strip(), re.I)   # 只认中科院几区;JCR Q 值不换算(同旧服务)
            r = [e for e in r if m and _区(e) == m.group(1) + "区"]
        return r
    r = 筛(_论文(库))
    待 = _待核话(len(筛(_论文(库, 待核=True))))
    r.sort(key=lambda e: _年(e) or 0, reverse=True)   # 稳定排序:同年保库内顺序
    lines = ["%s共%d篇：" % (_标签(yf, yt, sci, role if role != "all" else None), len(r))]
    for i, e in enumerate(r):
        一, 通 = _角色(e)
        roles = [n for n, b in (("一作", 一), ("通讯", 通)) if b]
        行 = "[%d] (%s, %s, %s, 被引%s) %s" % (
            i + 1, _年(e) or "?", _区(e) or "-", "/".join(roles) or "-", _被引(e), e.get("title") or "")
        if str(args.get("详细") or args.get("detail") or "") in ("1", "true", "是"):
            d, a = _详情(e), e.get("attrs") or {}
            行 += "\n    作者:%s | 刊:%s | IF:%s | TOP:%s | 赵敏第%s作者" % (
                d.get("authors_marked", "库里无作者"), a.get("journal") or "-", d.get("cas_if", "-"),
                {True: "是", False: "否"}.get(d.get("cas_top"), "-"), d.get("author_rank", d.get("bi_rank", "?")))
        lines.append(行)
    if 待:
        lines.append(待 + "(公开源补入、还没核过是不是本人)。")
    return "\n".join(lines)


def norm_paper_key(s):
    return re.sub(r"[^a-z0-9一-鿿]+", "", (s or "").lower())


def norm_doi(s):
    t = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", (s or "").strip().lower())
    return t.rstrip(".,;)】")


def title_similarity(a, b):
    """字符二元组 Dice ∈ [0,1](与旧服务前后端同一判定)。"""
    x, y = norm_paper_key(a), norm_paper_key(b)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    ba, pool = [x[i:i + 2] for i in range(len(x) - 1)], [y[i:i + 2] for i in range(len(y) - 1)]
    if not ba or not pool:
        return 0.0
    n = len(pool)
    hit = 0
    for g in ba:
        if g in pool:
            pool.remove(g)
            hit += 1
    return 2.0 * hit / (len(ba) + n)


def _定位(ps, q):
    if _DOI_RE.search(q):
        qd = norm_doi(_DOI_RE.search(q).group(0))
        for e in ps:
            if norm_doi((e.get("attrs") or {}).get("doi")) == qd:
                return e, "doi", 1.0, [], 1
    qk = norm_paper_key(q)
    keys = [norm_paper_key(e.get("title")) for e in ps]
    scored = []
    for i, tk in enumerate(keys):
        if not tk:
            continue
        if tk == qk:
            return ps[i], "title_exact", 1.0, [], keys.count(tk)
        scored.append((title_similarity(qk, tk), i))
    scored.sort(key=lambda x: (-x[0], x[1]))
    cands = [{"id": ps[i].get("id"), "title": ps[i].get("title"), "score": round(s, 3)} for s, i in scored[:3]]
    含 = [i for i, tk in enumerate(keys) if tk and len(qk) >= 15 and qk in tk]   # 只给了标题开头/一段:唯一包含才认
    if len(含) == 1:
        return ps[含[0]], "title_contains", 1.0, [], 1
    if scored and scored[0][0] >= 阈值:
        best = scored[0][1]
        return ps[best], "title_fuzzy", round(scored[0][0], 3), cands, keys.count(keys[best])
    return None, None, round(scored[0][0], 3) if scored else 0.0, cands, 0


def 查论文(库, args=None):
    """args 认 query|title|doi。命中 {found:True,title,doi,citations,year,…};未命中 {found:False,query,candidates:[{id,title,score}]}。"""
    args = args or {}
    q = str(args.get("query") or args.get("title") or args.get("doi") or "").strip()
    if not q:
        raise ValueError("查论文 需要 query(论文标题或 DOI)")
    e, 法, 分, cands, 同名 = _定位(_论文(库), q)
    if e is None:
        出 = {"found": False, "query": q, "candidates": cands}
        if _定位(_论文(库, 待核=True), q)[0] is not None:
            出["待核提示"] = _待核话(1) + ":库里有公开源补入的同题或同 DOI 记录,还没核过是不是本人。"
        return 出
    a = e.get("attrs") or {}
    一, 通 = _角色(e)
    return {"found": True, "query": q, "id": e.get("id"), "title": e.get("title") or "", "doi": a.get("doi") or "",
            "citations": _被引(e), "year": _年(e), "journal": a.get("journal") or "", "zone": _区(e),
            "role": "一作" if 一 else "通讯" if 通 else "参与",
            "match_method": 法, "match_score": 分, "same_title_count": 同名, "candidates": cands, **_详情(e)}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 2 and argv[0] == "论文清单":
        print(论文清单(argv[1], dict(x.split("=", 1) for x in argv[2:] if "=" in x)))
    elif len(argv) >= 3 and argv[0] == "查论文":
        print(json.dumps(查论文(argv[1], {"query": " ".join(argv[2:])}), ensure_ascii=False, indent=1))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
