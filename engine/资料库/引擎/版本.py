#!/usr/bin/env python3
"""论文版本口径:类型归一、版本判别、预印本升级。

type 只写类别枚举(journal/conference/chapter/thesis/preprint/editorial/unknown),Crossref 原值存 x_crossref_type;
中科院分区只认 `zlk-ext 分区`(2025 表,按 ISSN / 刊名)。分区/收录能确定的写定值:非期刊类型分区写 none;期刊 ISSN 与刊名都明确查无写 none;
刊名是技术报告/竞赛/学位论文写 none。无 ISSN 只按刊名查无、调不动分区表 → 留空;暂停收录、或查无但旧记录标 SCI → 收录留空并记待核提示。
会议版与期刊版是两篇;预印本与正式版是一篇,找到正式版就原条升级,人工值不动、旧值进 edits。
"""
import html, re, sys, time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 撤DOI派生

类型枚举 = ("journal", "conference", "chapter", "thesis", "preprint", "editorial", "unknown")
_类型表 = {"journal-article": "journal", "proceedings-article": "conference", "book-chapter": "chapter",
        "book-section": "chapter", "book-part": "chapter", "book-track": "chapter", "reference-entry": "chapter",
        "dissertation": "thesis", "posted-content": "preprint"}
正式类型 = ("journal-article", "proceedings-article", "book-chapter")      # 按优先序
_预印本DOI = ("10.2139/ssrn", "10.48550/", "10.21203/rs", "10.36227/", "10.20944/preprints", "10.1101/", "10.22541/au")
_预印本词 = ("ssrn", "arxiv", "biorxiv", "medrxiv", "research square", "preprints", "techrxiv")
_会议词 = re.compile(r"conference|symposium|congress|workshop|\bconf\.|会议|研讨会", re.I)
_刊词 = re.compile(r"journal|transactions|magazine|letters|\btrans\.|学报|期刊|杂志", re.I)
_卷期 = re.compile(r"[A-Za-z)]\s+\d{1,4}(\s*\([^)]*\))?\s*,\s*[\w\-–]*\d")      # 「刊名 94, 101875」「刊名 22 (5), 805-817」
非期刊类型 = ("conference", "chapter", "preprint", "thesis", "editorial")      # 中科院分区只对期刊论文成立
查无话 = "中科院2025表(JCR2025 全量)查无"
# 刊名栏里填的其实不是刊:技术报告、竞赛报告、学位论文、实验室署名(「… Laboratory, X University」)
_非刊名 = re.compile(r"technical\s*report|tech\.\s*rep|技术报告|ph\.?\s?d\.?\s+(thesis|dissertation)|(doctoral|master'?s)\s+(thesis|dissertation)|学位论文|"
                  r"\b(cec|wcci|gecco)\s*(\d{4})?\s+competition|\bspecial\s+session\b|laborator(y|ies),[^,]*\buniversity\b", re.I)


def 归一类型(raw):
    """Crossref type(或已是枚举值)→ 类别枚举;空 → 空;认不得 → unknown。"""
    t = str(raw or "").strip().lower()
    if not t:
        return ""
    return t if t in 类型枚举 else _类型表.get(t, "unknown")


def 语言(raw, title=""):
    """→ en / zh / 空。有声明按声明(枚举外的语言留空);没声明按标题文字。"""
    r = str(raw or "").strip().lower()
    if r:
        return r[:2] if r[:2] in ("en", "zh") else ""
    if re.search(r"[一-鿿]", title or ""):
        return "zh"
    return "en" if re.search(r"[A-Za-z]", title or "") else ""


def 是预印本DOI(doi):
    return str(doi or "").strip().lower().startswith(_预印本DOI)


def 是预印本(attrs):
    """预印本库的 DOI 一定算;否则类型已定为期刊/会议/章节/学位论文的不算(学位论文在 Crossref 也标 posted-content)。"""
    a = attrs or {}
    if 是预印本DOI(a.get("doi")):
        return True
    if a.get("type") not in (None, "", "preprint", "unknown", "posted-content"):
        return False
    if str(a.get("x_crossref_type") or "").lower() == "posted-content":
        return True
    return a.get("type") == "preprint" and not a.get("doi")


def 刊型(venue="", type="", doi=""):
    """→ journal / conference / preprint / 空(章节、学位论文、判不出)。先看 DOI 与类型,都没有再看刊名串。"""
    if 是预印本DOI(doi):
        return "preprint"
    t = str(type or "").strip().lower()
    if t not in ("", "unknown", "article"):
        t = 归一类型(t) if t != "conference-paper" else "conference"
        if t in ("journal", "conference", "preprint"):
            return t
        if t != "unknown":
            return ""
    v = str(venue or "")
    if any(x in v.lower() for x in _预印本词):
        return "preprint"
    if _会议词.search(v):
        return "conference"
    return "journal" if _刊词.search(v) or _卷期.search(v) else ""


def 条形(attrs):
    a = attrs or {}
    return 刊型(a.get("journal") or a.get("x_venue"), a.get("type"), a.get("doi"))


def 行形(g):
    """GS 行 / 检索候选的刊型。"""
    return 刊型(g.get("venue") or g.get("journal"), g.get("type"), g.get("doi"))


def 版本不同(a, b):
    """两个刊型是不是两个独立的正式版本(会议版 ↔ 期刊版)。"""
    return {a, b} == {"journal", "conference"}


def 收录值(wos):
    """分区表 wos 原值(SCIE / ESCI / SSCI;SCIE / SCIEOnHold …)→ 收录代码。暂停/剔除状态不算;
    只有 SSCI、AHCI 或空 → [](不写;表里没有不等于「无」,不写 none)。"""
    return [码 for 词, 码 in (("SCIE", "sci"), ("ESCI", "esci")) if re.search(词 + r"(?!OnHold|Suppressed)", str(wos or ""))]


def 收录取值(kinds):
    """库的 papers 类别定义了「收录」index(enum[])→ 允许的取值集合;没定义 → 空集(该库不写)。"""
    for k in kinds if isinstance(kinds, list) else []:
        if isinstance(k, dict) and k.get("kind") == "papers":
            d = (k.get("attrs") or {}).get("index") or {}
            return set(d.get("values") or {}) if d.get("type") == "enum[]" else set()
    return set()


def 非期刊刊名(刊):
    return bool(_非刊名.search(str(刊 or "")))


def 分区块(网_, 信息):
    """按 ISSN、刊名问分区表。命中 → {"attrs": zone 与 x_cas_*, "prov": 溯源, "收录": 代码列表, "wos": 原值};
    有 ISSN,且每个 ISSN 与刊名都明确回 miss → {"查无": True, "issn", "刊", "依据"};其余(没 ISSN、调不动、说不清)→ None。
    信息["_issn依据"] = 表外核实 ISSN 的出处(链接),随查无结果写进溯源。"""
    查 = getattr(网_, "分区", None)
    if not 查:
        return None
    issns = [x for x in 信息.get("_issn") or [] if x]
    刊 = html.unescape(str(信息.get("journal") or "")).strip()
    全查无 = bool(issns and 刊)
    for 标识 in issns + [刊]:
        r = 查(标识) if 标识 else None
        v = (r or {}).get("value") or {}
        m = re.fullmatch(r"([1-4])区", str(v.get("cas_zone") or ""))
        if not m:
            全查无 = 全查无 and (r or {}).get("miss") == "source_missing"
            continue
        attrs = {"zone": "zone" + m.group(1), "x_cas_version": "2025"}
        for 源, 键 in (("cas_zone_top", "x_cas_zone_top"), ("cas_if", "x_cas_if"), ("cas_jcr_zone", "x_cas_jcr_zone")):
            if v.get(源) not in (None, ""):
                attrs[键] = v[源]
        p = r.get("prov") or {}
        return {"attrs": attrs, "prov": {"src": p.get("src") or "cas_table", "at": p.get("at") or time.strftime("%Y-%m-%d"),
                                         "ev": p.get("ev") or str(标识)},
                "收录": 收录值(v.get("cas_wos")), "wos": v.get("cas_wos") or ""}
    return {"查无": True, "issn": issns, "刊": 刊, "依据": 信息.get("_issn依据") or ""} if 全查无 else None


def 归类(信息, 标题, 网_):
    """就地把补到的信息归到库口径:type 枚举 + x_crossref_type、language、期刊分区(放 _分区)。空信息不动。"""
    if not 信息:
        return 信息
    原 = 信息.get("_crossref_type") or 信息.get("type")
    if 原:
        信息["type"] = 归一类型(原)
    if 信息.get("_crossref_type"):
        信息["x_crossref_type"] = 信息["_crossref_type"]
    言 = 语言(信息.pop("language", ""), 信息.get("title") or 标题)
    if 言:
        信息["language"] = 言
    if 信息.get("type") == "journal":
        块 = 分区块(网_, 信息)
        if 块:
            信息["_分区"] = 块
    return 信息


def _人工(条, k):
    pv = (条.get("attrs") or {}).get("x__prov") or {}
    p = pv.get(k) or (pv.get(k[2:]) if k.startswith("x_") else None)
    return isinstance(p, dict) and str(p.get("src") or "").strip() in ("人工", "人", "manual")


def _旧标SCI(a):
    return str(a.get("x_is_sci")).strip().lower() in ("true", "1", "是", "yes")


def _查无依据(块):
    return "%s(issn=%s name=%s)%s" % (查无话, ",".join(块["issn"]), 块["刊"], ";ISSN 依据 " + 块["依据"] if 块.get("依据") else "")


def _记待核(条, why, 提示):
    """收录定不了:不写值,x__prov.index 记原因;提示 = 查库时给用户看的短话(筛选.js 按它分句)。同样的原因不重写。"""
    pv = 条["attrs"].setdefault("x__prov", {})
    旧 = pv.get("index") or {}
    if (旧.get("miss"), 旧.get("why"), 旧.get("提示")) == ("pending", why, 提示):
        return False
    pv["index"] = {"miss": "pending", "why": why, "提示": 提示, "at": time.strftime("%Y-%m-%d")}
    return True


def 写收录(条, 块, 取值, 覆盖=False):
    """期刊条目写「收录」index。取值 = 收录取值(库类别),空集就不写;缺省只补空,人工值不动。
    表里命中写 sci/esci,暂停状态记待核;刊名非期刊写 none;明确查无:旧记录标 SCI 记待核,否则写 none。
    none 与待核只落在空着的条目上。返回动了没有。"""
    a = 条.setdefault("attrs", {})
    if not 取值 or a.get("type") != "journal" or _人工(条, "index") or (a.get("index") and not 覆盖):
        return False
    块 = 块 or {}
    值 = [x for x in 块.get("收录") or [] if x in 取值]
    if 值:
        来 = dict(块["prov"], ev="中科院2025表 wos=%s;%s" % (块.get("wos"), 块["prov"].get("ev") or ""))
    elif a.get("index"):
        return False
    elif "attrs" in 块:                       # 表里命中但没有可写的收录代码
        停 = re.search(r"(?:SCIE|ESCI)(OnHold|Suppressed)", str(块.get("wos") or ""))
        return bool(停) and _记待核(条, "中科院2025表 wos=%s,暂停状态不算收录,也不能写「无」;%s" % (块.get("wos"), 块["prov"].get("ev") or ""),
                                 "期刊在分区表里的收录状态标为 %s,需另行核实" % 停.group(1))
    elif 非期刊刊名(a.get("journal")):
        值 = ["none"]
        来 = {"src": "derived", "at": time.strftime("%Y-%m-%d"), "ev": "非期刊:刊名「%s」是技术报告/竞赛/学位论文" % a.get("journal")}
    elif not 块.get("查无"):
        return False
    elif _旧标SCI(a):
        return _记待核(条, _查无依据(块) + ";旧字段 x_is_sci 标为 SCI,发表时可能收录", "期刊现不在分区表,旧记录标为 SCI,需按发表年份核实")
    else:
        值, 来 = ["none"], {"src": "cas_table", "at": time.strftime("%Y-%m-%d"), "ev": _查无依据(块)}
    if any(x not in 取值 for x in 值) or a.get("index") == 值:
        return False
    a["index"] = 值
    a.setdefault("x__prov", {})["index"] = 来
    return True


def _写无分区(条, miss, why):
    a = 条["attrs"]
    a["zone"] = "none"
    a.setdefault("x__prov", {})["cas_zone"] = {"miss": miss, "at": time.strftime("%Y-%m-%d"), "why": why}
    return True


def 写分区(条, 块, 覆盖=False, 收录=()):
    """条目写分区(块 = 分区块 的结果,可为 None)。缺省只补空;覆盖=True(版本升级)用命中值顶掉旧值;人工值任何时候不动。
    非期刊类型空分区写 none;期刊:命中写分区,刊名非期刊或明确查无写 none(旧记录标 SCI 的查无不写)。
    收录 = 该库允许的 index 取值,给了就一并写(分区已有、收录还空也补)。返回动了没有。"""
    a = 条.setdefault("attrs", {})
    类 = a.get("type")
    人 = _人工(条, "zone") or _人工(条, "cas_zone")
    空 = not 人 and not a.get("zone")
    if 类 in 非期刊类型:
        原 = a.get("x_crossref_type")
        return 空 and _写无分区(条, "not_applicable", "%s：中科院分区只对期刊论文成立" % (原 if 归一类型(原) == 类 else 类))
    if 类 != "journal":
        return False
    写 = False
    if 块 and "attrs" in 块:
        if not 人 and (覆盖 or not a.get("zone")):
            for k, v in 块["attrs"].items():
                if not _人工(条, k):
                    a[k] = v
            pv = a.setdefault("x__prov", {})
            pv["zone"] = dict(块["prov"])
            if (pv.get("cas_zone") or {}).get("miss"):       # 旧的「没分区」原因作废
                del pv["cas_zone"]
            写 = True
    elif 空 and 非期刊刊名(a.get("journal")):
        写 = _写无分区(条, "not_applicable", "刊名「%s」是技术报告/竞赛/学位论文,非期刊" % a.get("journal"))
    elif 空 and 块 and 块.get("查无") and not _旧标SCI(a):
        写 = _写无分区(条, "source_missing", _查无依据(块))
    return 写收录(条, 块, 收录, 覆盖) or 写


def 挑正式版(标题, 旧doi, 候选们, 核):
    """检索候选里挑预印本的正式版:同题、非预印本、过 核(候选)(年份与作者)。期刊 > 会议 > 章节。
    返回 (候选|None, 理由);同一档有两个不同 DOI → 不猜,理由给人看。"""
    import 论文池 as P
    题 = P.归标题(标题)
    好 = [c for c in 候选们 if c.get("doi") and c["doi"].lower() != str(旧doi or "").lower()
         and not 是预印本DOI(c["doi"]) and str(c.get("type") or "").lower() in 正式类型
         and P.归标题(c.get("title")) == 题 and 核(c)]
    for 类 in 正式类型:
        档 = {c["doi"].lower(): c for c in 好 if str(c.get("type")).lower() == 类}
        if len(档) == 1:
            return next(iter(档.values())), ""
        if 档:
            return None, "同题有多个正式版候选:" + "、".join(sorted(档))
    return None, ""


def 升级(条, 信息, 库条目们, 收录=()):
    """预印本条目原地升级为正式版:改挂 DOI/刊名/类型/年份/分区,撤旧 DOI 派生元数据,旧值记 edits。
    返回 (改了?, 说明)。不写库(调用方持锁写)。"""
    a = 条.get("attrs") or {}
    新 = str(信息.get("doi") or "").lower()
    if 条.get("deleted") or not 新 or not 是预印本(a):
        return False, ""
    if _人工(条, "doi"):
        return False, "DOI 是人工值,不升级(正式版 %s)" % 新
    撞 = next((e for e in 库条目们 if e is not 条 and e.get("kind") == "papers" and not e.get("deleted")
              and str((e.get("attrs") or {}).get("doi") or "").lower() == 新), None)
    if 撞:
        return False, "正式版 %s 已另有条目 %s,疑重复待人定" % (新, 撞.get("id"))
    旧attrs, 旧prov, 旧date = dict(a), dict(a.get("x__prov") or {}), 条.get("date")
    撤DOI派生.撤(条, 新)
    for k, v in 旧attrs.items():            # 人工值连同溯源放回去(撤派生不认人工)
        if k != "x__prov" and k not in a and _人工({"attrs": {"x__prov": 旧prov}}, k):
            a[k] = v
            名 = k if k in 旧prov else k[2:]
            a.setdefault("x__prov", {})[名] = 旧prov[名]
    今 = time.strftime("%Y-%m-%d")
    a["x_preprint_doi"] = 旧attrs.get("doi") or a.get("x_preprint_doi") or ""
    for k in ("doi", "journal", "type", "x_crossref_type"):
        v = 信息.get(k)
        if v and not _人工(条, k):
            a[k] = v
            if k != "x_crossref_type":
                a.setdefault("x__prov", {})[k] = {"src": "crossref", "at": 今, "ev": "预印本升级为正式版 " + 新}
    年 = str(信息.get("date") or "")
    if 年 and 年[:4] != str(旧date or "")[:4] and not _人工(条, "date"):
        条["date"] = 年
        if a.get("date"):
            a["date"] = 年
    if ((a.get("x__prov") or {}).get("cas_zone") or {}).get("miss") == "not_applicable" and not _人工(条, "zone"):
        a.pop("zone", None)                  # 预印本时写的「非期刊无分区」随升级作废,按新类型重定
        del a["x__prov"]["cas_zone"]
    写分区(条, 信息.get("_分区"), 覆盖=True, 收录=收录)
    变 = [k for k in ("doi", "journal", "type", "zone", "index") if 旧attrs.get(k) != a.get(k)]     # 撤掉的派生元数据旧值走修改日志
    旧值, 新值 = {k: 旧attrs.get(k) for k in 变}, {k: a.get(k) for k in 变}
    if 条.get("date") != 旧date:
        旧值["date"], 新值["date"] = 旧date, 条.get("date")
    条.setdefault("edits", []).append({"at": time.strftime("%Y-%m-%d %H:%M"), "by": "同步论文",
                                      "why": "预印本升级为正式版(同题同作者,Crossref %s)" % (信息.get("x_crossref_type") or ""),
                                      "from": 旧值, "to": 新值})
    return True, "升级为正式版 " + 新
