#!/usr/bin/env python3
"""候选作者:按姓名+单位(中英文姓名、拼音变体都试)在 OpenAlex 找作者、用 Serper 找谷歌学术主页,返回编号候选列表(同名多人全列,不替用户选)。
用法: 候选作者.py <姓名> <单位> [英文名]      输出 JSON"""
import json, os, re, subprocess, sys, urllib.parse, urllib.request
sys.dont_write_bytecode = True
sys.path.insert(0, __import__("os").path.dirname(__file__))
import 定位

OA = "https://api.openalex.org"
复姓 = ("欧阳", "司马", "上官", "诸葛", "东方", "慕容", "皇甫", "尉迟", "公孙", "令狐", "司徒", "夏侯", "轩辕", "长孙", "端木", "南宫")
最多候选 = 8


def _加密钥(url):
    """OpenAlex 无密钥时同网段共用一个很小的每日额度;设环境变量 OPENALEX_API_KEY(官网免费领)就带上。"""
    k = os.environ.get("OPENALEX_API_KEY", "").strip()
    if k and "api_key=" not in url:
        url += ("&" if "?" in url else "?") + "api_key=" + k
    return url


def _get(url, 重试=2):
    last = None
    for _ in range(重试 + 1):
        try:
            url = _加密钥(url)
            req = urllib.request.Request(url, headers={"User-Agent": "ziliaoku-skills/1.0 (mailto:you@example.com)"})
            return json.loads(urllib.request.urlopen(req, timeout=40).read().decode("utf-8"))
        except Exception as e:      # 网络抖动重试
            last = e
    raise RuntimeError("OpenAlex 请求失败: %s" % last)


def _cjk(s):
    return bool(re.search(r"[一-鿿]", s or ""))


def 拼音变体(姓名, 英文名=""):
    """中文名 → 英文写法集合(Given Family / Family Given / 分写 / 缩写);英文名原样加入。"""
    出 = []
    if 英文名.strip():
        出.append(英文名.strip())
    if _cjk(姓名):
        from pypinyin import lazy_pinyin
        姓长 = 2 if 姓名[:2] in 复姓 else 1
        姓, 名 = lazy_pinyin(姓名[:姓长]), lazy_pinyin(姓名[姓长:])
        F, G = "".join(姓).capitalize(), "".join(名).capitalize()
        if G:
            出 += ["%s %s" % (G, F), "%s %s" % (F, G), "%s %s" % (" ".join(x.capitalize() for x in 名), F)]
    elif 姓名.strip():
        出.append(姓名.strip())
    去重, 见 = [], set()
    for x in 出:
        k = _归(x)
        if k and k not in 见:
            见.add(k); 去重.append(x)
    return 去重


def _归(s):
    return re.sub(r"[^a-z一-鿿]", "", (s or "").lower())


def 机构(单位):
    """单位 → OpenAlex 机构 id 与各写法(中英文),用于判断候选单位是否相符。"""
    ids, 名们 = set(), {_归(单位)}
    try:
        for r in _get("%s/institutions?search=%s&per-page=3" % (OA, urllib.parse.quote(单位)))["results"]:
            alts = [r["display_name"]] + (r.get("display_name_alternatives") or [])
            if _归(单位) in {_归(a) for a in alts} or _归(r["display_name"]) == _归(单位):
                ids.add(r["id"]); 名们 |= {_归(a) for a in alts}
        if not ids:    # 精确没中:取首条作参考(仍须用户确认)
            rs = _get("%s/institutions?search=%s&per-page=1" % (OA, urllib.parse.quote(单位)))["results"]
            for r in rs:
                ids.add(r["id"]); 名们 |= {_归(a) for a in [r["display_name"]] + (r.get("display_name_alternatives") or [])}
    except RuntimeError:
        pass
    return ids, 名们


def _代表(作者id):
    try:
        ws = _get("%s/works?filter=author.id:%s&sort=cited_by_count:desc&per-page=3&select=title,publication_year" % (OA, 作者id.rsplit("/", 1)[-1]))["results"]
        return ["%s (%s)" % (w.get("title"), w.get("publication_year")) for w in ws]
    except RuntimeError:
        return []


def 找作者(变体, 机构ids, 机构名):
    见, 出 = {}, []
    for v in 变体:
        try:
            rs = _get("%s/authors?search=%s&per-page=10" % (OA, urllib.parse.quote(v)))["results"]
        except RuntimeError:
            continue
        for a in rs:
            if a["id"] in 见:
                continue
            名们 = {_归(a["display_name"])} | {_归(x) for x in (a.get("display_name_alternatives") or [])}
            if not ({_归(x) for x in 变体} & 名们):        # 搜索是模糊的,姓名写法不在变体里的丢掉
                continue
            单位s = [i["display_name"] for i in (a.get("last_known_institutions") or [])]
            单位ids = {i["id"] for i in (a.get("last_known_institutions") or [])} | {x["institution"]["id"] for x in (a.get("affiliations") or [])}
            符 = bool(单位ids & 机构ids) or any(_归(u) in 机构名 for u in 单位s)
            见[a["id"]] = 1
            出.append({"来源": "openalex", "openalex_id": a["id"].rsplit("/", 1)[-1], "姓名": a["display_name"], "单位": 单位s,
                       "单位相符": 符, "论文数": a["works_count"], "h指数": (a.get("summary_stats") or {}).get("h_index"),
                       "被引": a["cited_by_count"], "gs_url": "", "gs_id": ""})
    出.sort(key=lambda x: (not x["单位相符"], -x["论文数"]))
    出 = 出[:最多候选]
    for x in 出:
        x["代表论文"] = _代表(x["openalex_id"])
    return 出


def 搜GS(变体, 单位):
    """Serper(经 网络搜索 卡)查 scholar.google 主页,返回 [{gs_id,gs_url,姓名,摘要}];没命中且搜索降级/失败时抛 RuntimeError 带原因(不当成「查无此人」)。"""
    出, 见, 原因 = [], set(), ""
    for v in 变体[:2]:
        q = "%s %s Google Scholar" % (v, 单位)
        r = subprocess.run([定位.ext(), "网络搜索", "搜索", q, "8"], capture_output=True, text=True, timeout=120)
        文 = r.stdout
        降 = re.search(r"Serper 兜底：(.*)）·", 文)
        if 降 or r.returncode:
            原因 = 降.group(1) if 降 else (r.stderr.strip() or 文.strip())[-150:]
        for m in re.finditer(r"\d+\. \*\*(.+?)\*\*\n\s+(\S+)\n\s+_(.*?)_(?=\n\d+\. \*\*|\n\s*\Z|\Z)", 文, re.S):
            标题, url, 摘 = m.groups()
            g = re.search(r"scholar\.google\.[a-z.]+/citations\?user=([\w-]{12})", url)
            if not g or g.group(1) in 见:
                continue
            见.add(g.group(1))
            名 = re.sub(r"[‪-‮]|\s*-\s*Google.*$", "", 标题).strip()
            出.append({"gs_id": g.group(1), "gs_url": "https://scholar.google.com/citations?user=" + g.group(1), "姓名": 名, "摘要": 摘[:120]})
    if not 出 and 原因:
        raise RuntimeError("网络搜索降级/失败: %s" % 原因)
    return 出


def 并入GS(候选, gs, 名们):
    """同名且摘要提到单位的 GS 主页,并入单位相符的 OpenAlex 候选(就地写 gs_url/gs_id/gs_并入);返回没并入的 GS 列表。
    多个相符候选时取论文数最多者(候选已按此排序);一个候选只收一个 GS 主页。并入只是合并展示,仍由用户确认。"""
    符 = [c for c in 候选 if c["单位相符"]]
    余 = []
    for g in gs:
        提单位 = any(n and n in _归(g["摘要"]) for n in 名们 if len(n) >= 4)
        空 = [c for c in 符 if not c["gs_id"]]
        if 提单位 and 空:
            空[0]["gs_url"], 空[0]["gs_id"], 空[0]["gs_并入"] = g["gs_url"], g["gs_id"], "同名同单位"
        else:
            余.append(g)
    return 余


def 找候选(姓名, 单位, 英文名=""):
    变体 = 拼音变体(姓名, 英文名)
    ids, 名们 = 机构(单位)
    候选 = 找作者(变体, ids, 名们)
    gs = []
    try:
        gs = 搜GS(变体, 单位)
    except Exception as e:       # GS 搜不到不影响 OpenAlex 候选
        gs = []
    vs = {_归(x) for x in 变体}
    gs = [g for g in gs if _归(g["姓名"]) in vs]
    仅gs = 并入GS(候选, gs, 名们)
    全 = 候选 + [{"来源": "gs", **g, "单位": [], "单位相符": None} for g in 仅gs]
    for i, c in enumerate(全, 1):
        c["编号"] = i
    候选 = 全
    return {"姓名": 姓名, "单位": 单位, "变体": 变体, "候选": 候选}


if __name__ == "__main__":
    a = sys.argv[1:]
    print(json.dumps(找候选(a[0], a[1], a[2] if len(a) > 2 else ""), ensure_ascii=False, indent=1))
