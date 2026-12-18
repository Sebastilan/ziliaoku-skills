#!/usr/bin/env python3
"""池视图:把『指向池键(attrs.x_pool_key)+个人字段』的库条目还原成与迁移前同形的完整条目(只读,不写盘不写库)。
客观字段取池、个人字段取库(库里有的一律压过池);一作/位次/通讯/主导/合作/共一/共通讯/role 由池署名名单+档案姓名变体
经 论文池匹配 现算,x__prov 标 src=derived;库里 prov 为 manual 的值不覆盖;判不了(缩写无单位佐证、无名单、本人不在名单)保留库里原值。
没有 x_pool_key 的条目(未瘦身/非论文)原样返回副本。
证明:库里的证明字段若是指向({对象键,类型,md5,oss_key})→还原成 OSS 链接(与迁移前同形:字符串/列表);库条目没有某类论文级证明、
而池里该论文(对象键=x_pool_key)已登记同类证明 → 自动补出(复用别库论文时证明跟着来;任何派生模式都做)。
派生模式(展开/展开库 的 模式 参数):补空(默认)=库里已有值的派生字段不动、只给库里没有的现算;覆盖=一律以现算为准(manual 除外);无=不现算,严格等于迁移前。
用法: 池视图.py 展开库 <库id> [条目id…]   → 打印展开后的 JSON 行
      池视图.py 自测
"""
import copy, datetime, json, sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L
import 补全原文 as B
import 论文池匹配 as M
import 同步角色 as R
import 论文池存储 as S

池键字段 = "x_pool_key"
证明字段 = ("index_proof", "firstpage", "tpe_report", "x_search_proof")
_列表型 = ("index_proof",)       # 迁移前这类证明字段是链接列表,其余是单个链接字符串
派生字段 = ("x_is_first_author", "x_author_rank", "x_is_corresponding", "x_is_main_author", "x_is_collaboration", "x_is_co_first", "x_is_co_corr", "role")
_中文 = ("x_is_main_author", "x_is_collaboration", "x_is_co_first", "x_is_co_corr")  # 库里历来写 是/否;其余布尔/整数


def _人工(attrs, 字段):
    p = (attrs.get("x__prov") or {}).get(字段.replace("x_", "", 1)) or (attrs.get("x__prov") or {}).get(字段) or {}
    return isinstance(p, dict) and p.get("src") in ("manual", "人工")


def _形(字段, 值):
    return ("是" if 值 else "否") if 字段 in _中文 else 值


def _合并(条目, 池条目, 模式="补空"):
    """客观取池、个人取库(库有则压池);返回新条目(深拷贝),去掉 x_pool_key。
    库里的占位值(zone=none 等):模式'无'逐字保留(严格等于迁移前);其它模式让位给池里的真值。"""
    新 = copy.deepcopy(条目)
    a = 新.setdefault("attrs", {})
    池 = copy.deepcopy(池条目 or {})
    池a = {k: v for k, v in (池.get("attrs") or {}).items() if k not in ("x__prov", "x__conflicts")}
    for k in ("title", "date"):
        if not 新.get(k) and 池.get(k):
            新[k] = 池[k]
    prov = copy.deepcopy((池.get("attrs") or {}).get("x__prov") or {})
    prov.update(a.get("x__prov") or {})
    库a = {k: v for k, v in a.items() if k not in (池键字段, "x__prov")}
    if 模式 != "无":
        库a = {k: v for k, v in 库a.items() if not (v in S.占位 and 池a.get(k) not in S.占位)}
    a.clear()
    a.update(池a)
    a.update(库a)
    if 条目.get("attrs", {}).get("x__prov") is not None or prov:
        a["x__prov"] = prov
    return 新


def 证明表(池们):
    """池条目 → {对象键: {类型: [oss_key…(按登记序)]}}"""
    t = {}
    for p in 池们 or []:
        a = p.get("attrs") or {}
        if p.get("kind") == "proof" and a.get("对象键") and a.get("类型") and a.get("oss_key"):
            t.setdefault(a["对象键"], {}).setdefault(a["类型"], []).append(a["oss_key"])
    return t


def _url(v):
    return L.oss_url(v["oss_key"]) if isinstance(v, dict) and v.get("oss_key") else v


def _证明(新, 表, 键=None):
    """就地:指向→链接;缺的论文级证明从池补。返回补入的字段名列表。"""
    a = 新.get("attrs") or {}
    for f in 证明字段:
        v = a.get(f)
        if isinstance(v, list):
            a[f] = [_url(x) for x in v]
        elif isinstance(v, dict):
            a[f] = _url(v)
    补 = []
    键 = 键 or a.get(池键字段)
    if 新.get("kind") != "papers" or not 键:
        return 补
    for f in 证明字段:
        if a.get(f) in S.占位:
            ks = (表 or {}).get(键, {}).get(f)
            if ks:
                a[f] = [L.oss_url(k) for k in ks] if f in _列表型 else L.oss_url(ks[0])
                补.append(f)
    return 补


def _派生(新, 变体, 常用, 模式="补空"):
    """在已合并条目上现算派生字段(就地改)。返回算出的字段名列表。"""
    a = 新["attrs"]
    if 模式 == "无" or 新.get("kind") != "papers" or 新.get("deleted") or not 变体:
        return []
    r = M.匹配本人(新, 变体, 常用=常用)
    if r["位次"] == 0:   # 本人不在署名名单:多半署名残缺,不据此派生
        return []
    值 = {}
    if r["一作"] is not None:
        值["x_is_first_author"] = r["一作"]
    if r["位次"]:
        值["x_author_rank"] = r["位次"]
    if r["通讯"] is not None:
        值["x_is_corresponding"] = r["通讯"]
    if r["通讯"] is not None and r["一作"] is not None:
        值["x_is_main_author"] = bool(r["一作"] or r["通讯"])
        值["x_is_collaboration"] = not (r["一作"] or r["通讯"])
    elif r["通讯"] is True:
        值["x_is_main_author"], 值["x_is_collaboration"] = True, False
    if r["共一"] is not None:
        值["x_is_co_first"] = r["共一"]
    if r["通讯"] is not None:
        值["x_is_co_corr"] = bool(r["通讯"] and M.名单(新)["共通讯"])
    算了 = []
    ev = "池署名名单+档案姓名变体现算(论文池匹配);常用单位:%s" % ("/".join(常用) or "无")
    for f, v in 值.items():
        if _人工(a, f) or (模式 == "补空" and B.有值(a.get(f))):
            continue
        a[f] = _形(f, v)
        a.setdefault("x__prov", {})[f.replace("x_", "", 1)] = {"src": "derived", "at": str(datetime.date.today()), "ev": ev}
        算了.append(f)
    if (模式 == "覆盖" or not B.有值(a.get("role"))) and R.应用(新):
        算了.append("role")
    return 算了


def 展开(条目, 池条目, 档案=None, 常用=None, 模式="补空", 证明们=None):
    """库条目 + 对应池条目 → 与迁移前同形的完整条目(新对象)。
    池条目 None 或条目无 x_pool_key → 原样副本。档案 给姓名变体(dict 含 姓名变体);常用 给本人常用单位(不给则不用单位佐证)。"""
    a = 条目.get("attrs") or {}
    if not a.get(池键字段) or 池条目 is None:
        新 = copy.deepcopy(条目)
        _证明(新, 证明们)
        return 新
    新 = _合并(条目, 池条目, 模式)
    _证明(新, 证明们, a.get(池键字段))
    _派生(新, (档案 or {}).get("姓名变体") or [], 常用 or [], 模式)
    return 新


def 展开库(库id, 池们=None, 档案=None, 模式="补空"):
    """整库展开 → 条目列表(顺序同库)。池们 不给则读 _论文池;常用单位由本库合并后的署名统计。"""
    es = L.entries(库id)
    if 池们 is None:
        池们 = L.entries(L.POOL_ID) if L.exists(L.POOL_ID) else []
    按键 = {p.get("key"): p for p in 池们}
    档 = 档案 if 档案 is not None else L.profile(库id)
    变体 = 档.get("姓名变体") or []
    表 = 证明表(池们)
    合 = [_合并(e, 按键[e["attrs"][池键字段]], 模式) if (e.get("attrs") or {}).get(池键字段) in 按键 else copy.deepcopy(e) for e in es]
    for 新, 原 in zip(合, es):
        _证明(新, 表, (原.get("attrs") or {}).get(池键字段))
    常用 = B.常用单位(合, 变体) if 变体 else []
    for 新, 原 in zip(合, es):
        if (原.get("attrs") or {}).get(池键字段) in 按键:
            _派生(新, 变体, 常用, 模式)
    return 合


def 现算差异(条目, 池条目, 档案=None, 常用=None):
    """库条目里已有的派生字段 与 现算值 不一致的清单 [(字段, 库值, 现算值)],供对账;库里没有的不算差异。"""
    严 = 展开(条目, 池条目, 档案, 常用, "无")
    算 = 展开(条目, 池条目, 档案, 常用, "覆盖")
    return [(f, 严["attrs"].get(f), 算["attrs"].get(f)) for f in 派生字段 if B.有值(严["attrs"].get(f)) and 严["attrs"].get(f) != 算["attrs"].get(f)]


def 自测():
    池 = {"id": "pool-x", "key": "doi:10.1/x", "kind": "papers", "title": "T", "date": "2024",
          "attrs": {"x_journal": "J", "x_authorships": [{"name": "Wei Zhang", "affiliations": ["Zhengzhou University"]}, {"name": "A B"}],
                    "x_corresponding_authors_extracted": ["A B"], "x__prov": {"journal": {"来源": {"by": "gs"}}}, "x__conflicts": [1]}}
    库条 = {"id": "paper-1", "kind": "papers", "title": "T", "date": "2024", "secret": False,
            "attrs": {"x_pool_key": "doi:10.1/x", "x_index_proof": ["u"], "x_is_main_author": "否"}}
    档 = {"姓名变体": ["Wei Zhang", "张伟"]}
    r = 展开(库条, 池, 档, ["Zhengzhou University"], "覆盖")
    a = r["attrs"]
    ok = (a["x_journal"] == "J" and a["x_index_proof"] == ["u"] and "x_pool_key" not in a and "x__conflicts" not in a
          and a["x_is_first_author"] is True and a["x_author_rank"] == 1 and a["x_is_corresponding"] is False
          and a["x_is_main_author"] == "是" and a["x_is_collaboration"] == "否" and a["role"] == ["first"]
          and a["x__prov"]["is_main_author"]["src"] == "derived" and a["x__prov"]["journal"]["来源"]["by"] == "gs")
    库条2 = copy.deepcopy(库条)
    库条2["attrs"]["x__prov"] = {"is_main_author": {"src": "manual"}}
    ok2 = 展开(库条2, 池, 档, None, "覆盖")["attrs"]["x_is_main_author"] == "否"          # 人工值覆盖模式也不动
    ok3 = 展开({"id": "p", "kind": "papers", "attrs": {"x_journal": "K"}}, 池, 档)["attrs"] == {"x_journal": "K"}   # 无池键原样
    ok4 = "x_is_first_author" not in 展开(库条, 池, {})["attrs"]                                     # 无变体不派生
    ok5 = 展开(库条, 池, 档, None, "补空")["attrs"]["x_is_main_author"] == "否" and 展开(库条, 池, 档, None, "无")["attrs"].get("x_is_first_author") is None
    ok6 = 现算差异(库条, 池, 档) == [("x_is_main_author", "否", "是")]
    ok4 = ok4 and ok5 and ok6
    print("自测", "通过" if ok and ok2 and ok3 and ok4 else "失败 %s" % [ok, ok2, ok3, ok4])
    return 0 if ok and ok2 and ok3 and ok4 else 1


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if a[:1] == ["自测"]:
        return 自测()
    if len(a) >= 2 and a[0] == "展开库":
        for e in 展开库(a[1]):
            if len(a) == 2 or e.get("id") in a[2:]:
                print(json.dumps(e, ensure_ascii=False))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
