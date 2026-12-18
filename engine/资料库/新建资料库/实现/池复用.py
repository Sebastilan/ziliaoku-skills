#!/usr/bin/env python3
"""池复用:论文先查池(现有各库归并)——命中的把客观字段、提取结果和溯源整条复制进新库、清掉个人字段、直接派生本人一作/通讯位次;没命中的原样交回(由同步论文去新做)。
用法(测试用): 池复用.py <新库id> <论文行.json>      默认试算,--写 才落盘"""
import datetime, json, sys
sys.dont_write_bytecode = True
sys.path.insert(0, __import__("os").path.dirname(__file__))
import 定位
定位.引入引擎()
import 库 as L
import 论文池 as P
import 类型判断, 署名清洗
import 同步论文 as S
import 补全原文 as B

# 复制进新库时再清掉的 GS 主页相关键:它们属于「某位作者的 GS 主页」,不属于论文本身
主页相关 = ("x_gs_citation_id", "x_gs_is_first_author", "x_gs_citations")


def 读池(排除库):
    """唯一的读池入口,返回 (池条们, 各库论文行们)。现状:池 = 其它所有库的论文临时归并(下划线开头的目录不是库);
    论文池阶段2落地(_论文池 有数据)后,只改这一个函数,改成读真池。"""
    行 = []
    for d in sorted(定位.库根().iterdir()):
        if d.name.startswith("_") or d.name == 排除库 or not (d / "条目.jsonl").exists():
            continue
        r, _ = P.读库(d.name)
        行 += 类型判断.过滤(r, lambda x: (x["title"], x["attrs"]))[0]        # 只收有期刊/DOI 的论文,专利/软著不当论文进池
    return P.并池(行), 行


def 统一引用数(源attrs, a):
    """复制时引用数统一取谷歌:源有 x_gs_citations 则 citations 取它(并去掉非谷歌标记);没有则沿用原 citations 并标 x_cit_src=非谷歌。OpenAlex 数只存 x_citations_openalex,不进 citations。就地改 a。"""
    gs = 源attrs.get("x_gs_citations")
    if isinstance(gs, (int, float)) and not isinstance(gs, bool):
        a["citations"] = int(gs)
        a.pop("x_cit_src", None)
    elif a.get("citations") is not None:
        a["x_cit_src"] = "非谷歌"
    return a


def _选源(p, 行们):
    """池条的来源里挑一条做复制底本:来源可信度高、属性多者优先。"""
    最好 = None
    for s in p["来源"]:
        e = next((x for x in 行们 if x["库"] == s["库"] and x["条目"] == s["条目"]), None)
        if e:
            k = (e["可信"], len(e["attrs"]))
            if 最好 is None or k > 最好[0]:
                最好 = (k, e)
    return 最好[1] if 最好 else None


_缓存 = {}
def 源库条目(库):
    if 库 not in _缓存:
        _缓存[库] = L.entries(库)
    return _缓存[库]


def 复用(新库, 论文行们, 写=False, 日志=print):
    """返回 {复用:[{标题,源库,源条目,命中}], 未命中:[论文行], 派生:n}。写=True 才改新库。"""
    池, 所有行 = 读池(新库)
    按标题, 按doi, _ = S.建索引(池)
    now = datetime.date.today().isoformat()
    新条, 复, 未, 已有键 = [], [], [], set()
    现条 = L.entries(新库) if L.exists(新库) else []
    for e in 现条:
        已有键.add(P.键({"attrs": e.get("attrs") or {}, "title": e.get("title") or "", "库": 新库, "条目": e["id"]})[0])
    网_ = None

    def 复制(g, p, 依据):
        if p["key"] in 已有键:
            return True
        底 = _选源(p, 所有行)
        if not 底:
            return False
        源条 = next(e for e in 源库条目(底["库"]) if e["id"] == 底["条目"])
        a = {k: v for k, v in (源条.get("attrs") or {}).items() if k not in P.个人字段 and k not in 主页相关}
        统一引用数(源条.get("attrs") or {}, a)
        if 署名清洗.污染(a.get("x_authorships"), a.get("authors")):      # 整份署名名单被污染(只剩「X School」之类):不带进新库,交补全原文重提
            for k in ("x_authorships", "x_author_count", "x_author_rank", "x_is_first_author", "x_is_main_author", "x_is_collaboration", "x_is_corresponding", "x_affiliations_unique"):
                a.pop(k, None)
            for k in ("authorships", "author_rank", "is_first_author", "is_main_author", "is_collaboration", "is_corresponding"):
                (a.get("x__prov") or {}).pop(k, None)
        if isinstance(a.get("x_authorships"), list):        # 池里署名名单混进的职称词(Senior 等)不带进新库,免得位次错位
            a["x_authorships"], 删 = 署名清洗.清(a["x_authorships"])
            if 删:
                a["x_author_count"] = len(a["x_authorships"])
        标识 = str(a.get("doi") or 源条.get("title") or "").lower()
        新条.append({"id": L.sid("paper", 标识), "kind": "papers", "title": 源条.get("title"), "date": 源条.get("date"), "attrs": a,
                   "source": {"by": "pool", "from": "池复用:%s/%s" % (底["库"], 底["条目"]), "at": now, "命中依据": 依据}, "secret": False})
        已有键.add(p["key"])
        复.append({"标题": 源条.get("title"), "源库": 底["库"], "源条目": 底["条目"], "命中": 依据})
        return True

    for g in 论文行们:
        p, 依据 = S.查池(按标题, 按doi, g)
        if p and not S.条对(g, p):          # 作者对不上不复用(防同名异文),交同步论文走原有核对
            p = None
        if p and 复制(g, p, 依据):
            continue
        if not p and not g.get("doi"):      # 标题没中也没 DOI:和同步论文同一条成本规则——Crossref 解析 DOI 后复查全池一次
            网_ = 网_ or S.网()
            try:
                cs = 网_.crossref标题(g["title"])
                doi = next((c["doi"] for c in cs if S.可采纳(g, c)), None)
            except Exception:
                doi = None
            if doi:
                g["doi"] = doi
                if doi in 按doi and 复制(g, 按doi[doi][0], "crossref解析doi"):
                    continue
        未.append(g)
    派生数 = 0
    if 写 and 新条:
        全部 = 现条 + 新条
        档案 = L.profile(新库)
        变体 = B.姓名们(None, 档案)
        规范 = B.A.载入规范()
        常用 = B.常用单位(全部, 变体)
        记录, 待人工 = [], []
        for e in 新条:
            B.派生(e, 规范, 变体, 记录, 全部, 常用=常用, 待人工们=待人工)
        派生数 = sum(1 for r in 记录 if r["动作"] == "派生")
        L.save(新库, 全部, who="新建资料库", note="池复用 %d 篇" % len(新条))
    return {"复用": 复, "未命中": 未, "派生": 派生数, "待人工": len(待人工) if 写 and 新条 else 0}


if __name__ == "__main__":
    库 = sys.argv[1]
    行 = json.load(open(sys.argv[2], encoding="utf-8"))
    行 = 行.get("papers") if isinstance(行, dict) else 行
    r = 复用(库, 行, 写="--写" in sys.argv)
    print(json.dumps({"复用": len(r["复用"]), "未命中": len(r["未命中"]), "派生": r["派生"], "未命中标题": [g["title"] for g in r["未命中"]]}, ensure_ascii=False, indent=1))
