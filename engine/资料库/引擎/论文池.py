#!/usr/bin/env python3
"""论文池:把几个资料库的 papers 归并成一份池,按 DOI / 标题指纹认出同一篇。

试算模式(本步唯一模式):只读来源库,只算、只打印、只写报告——不写来源库,不写池文件。

键:有 DOI 用 doi:<小写>;否则 t:<md5(归一化标题)[:16]>,归一化 = 去标点空白转小写。
  不做标题模糊合并(宁漏勿错):归一化后不同就是两篇。
字段划分:
  客观(进池):title / date / journal / doi / abstract / zone / citations / authors / type / language / fulltext 等元数据
  个人(留库):role 与一作、通讯标记;证明类文件(index_proof、firstpage、tpe_report、x_search_proof);secret;source
冲突:同字段出现不同取值时择优——数值取最大,长文本取更全,其余按来源可信度、同分取先读到的库;
  每个取值与采用理由都记进该条的「冲突」,不丢。
文件指针:池里每篇只留一份规范路径(x_pdf_oss_key / x_md_oss_key / x_fulltext_oss_key / fulltext)。
  优先 pdf 可打开的那份(不核字节:单候选直接取,多候选按读序问 OSS,取第一份存在的,都问不到取先读到的);
  md 与 fulltext 派生成同一份;各库里的重复 OSS 副本一律不删,回写时各库都指向这份。
同题合并:无 DOI 的条目,标题(去掉 GS 尾部「: 作者 et al.」再归一)相同、作者列表归一后一致,
  并进有 DOI 的那条并补 DOI;作者不一致不并,记「疑似」待人定。
新论文文件键:papers/<年>/<slug>,不带用户名(slug 规则同服务 fields/oss_naming.py)。

用法:
  论文池.py [--库 demo2,demo1,demo3] [--报告 /tmp/论文池试算.md] [--样例 10] [--json]
  论文池.py --check        离线自测(不读库、不写盘)
"""
import argparse, hashlib, json, re, sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L
import 版本 as V

默认库 = ["demo2", "demo1", "demo3"]

# 占位值:等于没说,不参与择优也不记冲突
占位 = (None, "", [], {}, "none", "unknown", "unset")

# 个人字段:留在各库里,不进池
个人字段 = {
    "role", "secret", "source",
    "index_proof", "firstpage", "tpe_report", "x_search_proof",
    "x_is_main_author", "x_corresp_authority", "x_corresp_confidence", "x_corresp_method",
    "x_corresp_status", "x_is_co_first", "x_is_co_corr",
    "x_corresponding_source", "x_corresponding_checked", "x_role",
}

# 来源可信度(条目 source.by):人工最高,抓取次之,自动补次之,不明最低
来源可信 = {"manual": 5, "upload": 4, "import": 3, "gs": 2, "crossref": 1, "openalex": 1}


# GS 标题尾部常带「: W. Zhang et al.」这类作者后缀,归一前先去掉
_尾缀 = re.compile(r"\s*[:：]\s*[^:：]{0,100}?(?:et\s+al\.?|等)\s*$|\s*[.…]+\s*$")
def 归标题(t):
    return L.norm_title(_尾缀.sub("", (t or "").strip()))

def 标题同篇(a, b):
    """两个标题是不是同一篇。归一后相等 → 是;一方是另一方前缀且长度差 ≤ 60 → 认为是
    (GS 常把「会议名/卷期」拼在标题尾部,Crossref 的干净标题只是它的前缀)。其余一律不是。
    近似只是候选:采纳前还得作者一致,见 同步论文.py。"""
    x, y = 归标题(a), 归标题(b)
    if not x or not y:
        return False
    if x == y:
        return True
    短, 长 = (x, y) if len(x) <= len(y) else (y, x)
    return 长.startswith(短) and (len(长) - len(短)) <= 60


# 作者归一:拆成「姓+名首字母」序列,中文名整串。GS 给缩写(JW Zhang),库给全名(Wei Zhang),两头都要能对上
def 归作者(v):
    s = v if isinstance(v, str) else " ".join(v or [])
    s = re.sub(r"[，,;；、]", ",", s or "")
    名们 = []
    for x in s.split(","):
        x = re.sub(r"[^\w\u4e00-\u9fff ]", " ", x)
        w = [y for y in x.split() if y]
        if not w:
            continue
        if all(ord(c) > 127 for c in "".join(w)):          # 中文名:整串
            名们.append("".join(w))
        elif len(w) == 1:
            名们.append(w[0].lower())
        else:
            名们.append((w[-1] + w[0][0]).lower())          # 姓 + 名首字母
    return tuple(sorted(名们))

def 新文件键(标题, 年, 后缀=".pdf", 撞名=None):
    """新论文的文件键:papers/<年>/<slug><后缀>,不带用户名。
    slug 规则照服务 fields/oss_naming.py:保留中文/字母/数字,其余转 _,小写,截 120 字。
    撞名(同 key 已有对象)时追加 __<md5_6>,由调用方传 撞名=已有md5 或不传。"""
    t = re.sub(r"[^\w\u4e00-\u9fff]", "_", (标题 or "").strip(), flags=re.UNICODE).lower()
    t = re.sub(r"_+", "_", t).strip("_")[:120].rstrip("_")
    y = re.match(r"\d{4}", str(年 or ""))
    y = y.group(0) if y else "unknown"
    if not t:
        t = "nodoi_" + hashlib.md5((标题 or "").encode("utf-8")).hexdigest()[:8]
    key = "papers/%s/%s%s" % (y, t, 后缀)
    if 撞名:
        key = key[:-len(后缀)] + "__%s%s" % (str(撞名)[:6], 后缀)
    return key


def 键(r):
    """一条论文行的池键与问题说明。"""
    a = r["attrs"]
    doi = str(a.get("doi") or "").strip().lower()
    if doi:
        return "doi:" + doi, ""
    t = 归标题(r["title"])
    if not t:
        return "x:%s:%s" % (r["库"], r["条目"]), "无 DOI 且无标题,单独成条没并池"
    return "t:" + hashlib.md5(t.encode("utf-8")).hexdigest()[:16], ""


def 读库(lib):
    """只读一个库的 papers 行。返回 (行, 说明)。不开锁、不备份、不写。"""
    if not L.exists(lib):
        return [], ["%s:没有这个库" % lib]
    行 = []
    for e in L.entries(lib):
        if e.get("kind") != "papers":
            continue
        行.append({"库": lib, "条目": e.get("id"), "title": e.get("title") or "", "date": e.get("date") or "",
                   "attrs": e.get("attrs") or {},
                   "可信": 来源可信.get(str((e.get("source") or {}).get("by") or ""), 0),
                   "来源": e.get("source") or {}})
    return 行, []


def 行字段(r):
    d = dict(r["attrs"])
    d["title"] = r["title"]
    d["date"] = r["date"]
    return d


def 是非数值(v):
    return isinstance(v, bool) or not isinstance(v, (int, float))


def 挑值(f, 取值):
    """从同字段的多个取值里挑一个。返回 (采用值, 理由)。取值已按读入顺序排好。"""
    if all(isinstance(x["值"], (int, float)) and not isinstance(x["值"], bool) for x in 取值):
        best = max(取值, key=lambda x: (x["值"], x["可信"], -x["序"]))
        return best["值"], "数值取最大(引用类只增)"
    if all(isinstance(x["值"], str) for x in 取值):
        最长 = max(len(x["值"]) for x in 取值)
        if 最长 >= 120:
            best = max((x for x in 取值 if len(x["值"]) == 最长), key=lambda x: (x["可信"], -x["序"]))
            return best["值"], "长文本取更全"
    best = max(取值, key=lambda x: (x["可信"], -x["序"]))
    return best["值"], "来源可信度择优(可信 %d)" % best["可信"]


def 并一条(k, rs):
    """同一键的几行并成池里一条。"""
    字段 = set()
    for r in rs:
        字段 |= set(行字段(r).keys())
    attrs, 冲突, 留库 = {}, [], {}
    for f in sorted(字段):
        if f in 个人字段:
            留库[f] = [{"库": r["库"], "条目": r["条目"], "值": r["attrs"].get(f)}
                       for r in rs if r["attrs"].get(f) not in 占位]
            continue
        取值 = []
        for i, r in enumerate(rs):
            v = 行字段(r).get(f)
            if v in 占位:
                continue
            取值.append({"库": r["库"], "条目": r["条目"], "值": v, "可信": r["可信"], "序": i})
        if not 取值:
            continue
        采用, 理由 = 挑值(f, 取值)
        if f == "citations":
            谷歌 = [r["attrs"]["x_gs_citations"] for r in rs
                    if not 是非数值(r["attrs"].get("x_gs_citations"))]
            if 谷歌:
                采用, 理由 = max(谷歌), "优先谷歌引用数 x_gs_citations(不取各源最大)"
        attrs[f] = 采用
        if len({json.dumps(x["值"], ensure_ascii=False, sort_keys=True) for x in 取值}) > 1:
            冲突.append({"字段": f, "采用": 采用, "理由": 理由, "取值": 取值})
    row = {
        "id": L.sid("pool", k),
        "key": k,
        "title": attrs.pop("title", ""),
        "date": attrs.pop("date", ""),
        "attrs": attrs,
        "来源": [{"库": r["库"], "条目": r["条目"], "来源": r["来源"]} for r in rs],
        "冲突": 冲突,
        "留库字段": sorted(留库),
        "问题": [r["键问题"] for r in rs if r["键问题"]],
        "补DOI": [{"从": r["补DOI"]["从"], "库": r["库"], "条目": r["条目"], "doi": r["补DOI"]["doi"]}
                  for r in rs if r.get("补DOI")],
    }
    row["文件"], row["文件选法"] = 选文件(row)
    return row


def 同题补DOI(行们):
    """无 DOI 的行:同归一标题下只有一个 DOI、且作者列表归一后一致 → 补上这个 DOI(并进有 DOI 那条)。
    作者不一致、同标题下有多个 DOI、或两条是会议版/期刊版 → 不补不猜,留给「疑似」。返回补了几条。"""
    有 = {}
    for r in 行们:
        doi = str(r["attrs"].get("doi") or "").strip().lower()
        if doi:
            有.setdefault(归标题(r["title"]), []).append(r)
    n = 0
    for r in 行们:
        if str(r["attrs"].get("doi") or "").strip():
            continue
        t = 归标题(r["title"])
        候选 = 有.get(t) or []
        dois = {str(x["attrs"]["doi"]).strip().lower() for x in 候选}
        if len(dois) != 1:
            continue
        我作者 = 归作者(r["attrs"].get("authors"))
        if not 我作者:
            continue
        同作者 = [x for x in 候选 if 归作者(x["attrs"].get("authors")) == 我作者
                 and not V.版本不同(V.条形(r["attrs"]), V.条形(x["attrs"]))]
        if not 同作者:
            continue
        doi = dois.pop()
        r["attrs"]["doi"] = doi
        r["补DOI"] = {"doi": doi, "依据": "同标题+作者一致", "从": "%s/%s" % (同作者[0]["库"], 同作者[0]["条目"])}
        n += 1
    return n


def 并池(行们):
    补数 = 同题补DOI(行们)
    组 = {}
    for r in 行们:
        k, 问题 = 键(r)
        r["键问题"] = 问题
        组.setdefault(k, []).append(r)
    池 = [并一条(k, rs) for k, rs in 组.items()]
    return 池


# 文件指针字段:池里只留一份规范路径;md / fulltext 派生成同一份
指针字段 = ("x_pdf_oss_key", "x_fulltext_oss_key", "fulltext", "x_md_oss_key")


def _像pdf(v):
    return isinstance(v, str) and v.lower().split("?")[0].endswith(".pdf")


def 选文件(p):
    """给池里一条挑规范文件指针。返回 (文件dict, 说明)。
    单候选直接取(不核字节);多候选按读序问 OSS,取第一份存在的,都问不到取先读到的非空。
    只读:不删任何已有副本。"""
    # 候选来自该条各库的原始 attrs(已并进 p["attrs"],多个取值在「冲突」里)
    取值 = []
    for f in 指针字段:
        v = p["attrs"].get(f)
        if isinstance(v, str) and v.strip():
            取值.append({"字段": f, "值": v.strip(), "序": len(取值)})
        for c in p["冲突"]:
            if c["字段"] != f:
                continue
            for x in c["取值"]:
                vv = x["值"]
                if isinstance(vv, str) and vv.strip() and vv.strip() != v:
                    取值.append({"字段": f, "值": vv.strip(), "序": len(取值)})
    def 是pdf(x):
        return _像pdf(x["值"]) or x["字段"] == "x_pdf_oss_key"
    pdf = [x for x in 取值 if 是pdf(x)]
    用 = pdf or 取值
    if not 用:
        return {}, "没有文件指针"
    用 = sorted(用, key=lambda x: (指针字段.index(x["字段"]), x["序"]))
    选 = 用[0]
    说明 = "单候选直接取"
    if len(用) > 1:
        b = _桶()
        选 = None
        for x in 用:
            k = _键(x["值"])
            try:
                if b and k and b.object_exists(k):
                    选 = x
                    说明 = "多候选查 OSS,取第一份存在的"
                    break
            except Exception:
                continue
        if 选 is None:
            选, 说明 = 用[0], "多候选都问不到,取先读到的"
    值 = 选["值"]
    k = _键(值)
    文件 = {"选用": 值, "字段": 选["字段"], "选法": 说明, "存在": None}
    if k:
        文件["oss_key"] = k
    base = re.sub(r"\.(pdf|md|txt)$", "", k) if k else ""
    if base:
        文件["pdf_key"] = base + ".pdf"
        文件["md_key"] = base + ".md"
        文件["fulltext_url"] = L.oss_url(base + ".pdf")
    return 文件, 说明


def _键(v):
    """指针值 → OSS key:去掉 URL 前缀。"""
    if not isinstance(v, str):
        return ""
    s = v.strip()
    for pre in ("https://files.example.invalid/", "http://files.example.invalid/"):
        if s.startswith(pre):
            s = s[len(pre):]
    return "" if s.startswith("http") else s


_桶们 = {}


def _桶():
    if "b" not in _桶们:
        try:
            _桶们["b"] = L.bucket()
        except Exception:
            _桶们["b"] = None
    return _桶们["b"]


def 疑似同篇(池):
    """归一标题相同、键却不同的条(作者不一致或多 DOI,按规则没并)。只报,不并——要不要并给维护者看。"""
    组 = {}
    for p in 池:
        t = 归标题(p["title"])
        if t:
            组.setdefault(t, []).append(p)
    return {t: v for t, v in 组.items() if len(v) > 1}


def 统计(池, 行们, 库们):
    from collections import Counter
    字段冲突 = Counter(f["字段"] for p in 池 for f in p["冲突"])
    同题 = 疑似同篇(池)
    各库 = {}
    for lib in 库们:
        mine = [p for p in 池 if any(s["库"] == lib for s in p["来源"])]
        独占 = [p for p in mine if len(p["来源"]) == 1]
        各库[lib] = {"行": sum(1 for r in 行们 if r["库"] == lib), "命中": len(mine), "独占": len(独占),
                     "并进别人": len(mine) - len(独占)}
    return {
        "池条数": len(池),
        "输入行数": len(行们),
        "多源条": sum(1 for p in 池 if len(p["来源"]) > 1),
        "有冲突条": sum(1 for p in 池 if p["冲突"]),
        "冲突条次": sum(len(p["冲突"]) for p in 池),
        "按字段": 字段冲突.most_common(),
        "各库": 各库,
        "无键条": sum(1 for p in 池 if p["问题"]),
        "同题补DOI条": sum(1 for p in 池 if p.get("补DOI")),
        "有文件条": sum(1 for p in 池 if p.get("文件", {}).get("选用")),
        "有多份候选条": sum(1 for p in 池 if any(c["字段"] in 指针字段 for c in p["冲突"])),
        "疑似同篇组": len(同题),
        "疑似同篇条": sum(len(v) for v in 同题.values()),
        "疑似同篇样例": ["%s ← %s" % (摘(v[0]["title"], 50), " / ".join(p["key"] for p in v)) for v in list(同题.values())[:5]],
    }


def 摘(v, n=60):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[:n] + "…"


def 样例(池, n):
    多源有冲突 = [p for p in 池 if len(p["来源"]) > 1 and p["冲突"]]
    多源 = [p for p in 池 if len(p["来源"]) > 1 and not p["冲突"]]
    单源 = [p for p in 池 if len(p["来源"]) == 1]
    挑 = (多源有冲突 + 多源 + 单源)[:n]
    out = []
    for p in 挑:
        out.append("### %s  %s\n- 键 %s · 来源 %s\n- 池里: journal=%s zone=%s citations=%s date=%s\n- 冲突 %d 处%s\n- 留库字段 %s"
                   % (p["id"], 摘(p["title"], 70), p["key"],
                      "、".join("%s(%s)" % (s["库"], s["条目"]) for s in p["来源"]),
                      摘(p["attrs"].get("journal"), 40), p["attrs"].get("zone"), p["attrs"].get("citations"), p["date"] or "无",
                      len(p["冲突"]),
                      (":" + ";".join("%s 采用 %s(%s)" % (f["字段"], 摘(f["采用"], 24), f["理由"]) for f in p["冲突"][:4])) if p["冲突"] else "",
                      "、".join(p["留库字段"]) or "无"))
    return out


def 报告(池, 行们, 库们, n=10):
    统 = 统计(池, 行们, 库们)
    L_ = ["# 论文池试算报告", "",
          "只读试算:来源库一个字节没动,池文件没写。键 = DOI 小写,或 md5(去标点小写标题)[:16];不做标题模糊合并。", "",
          "## 总量", "",
          "- 输入 %d 行 → 池 %d 条(多源 %d 条,有冲突 %d 条、冲突 %d 处)"
          % (统["输入行数"], 统["池条数"], 统["多源条"], 统["有冲突条"], 统["冲突条次"]),
          "- 同标题+作者一致补 DOI:%d 条;有规范文件指针:%d 条;多份候选需查 OSS:%d 条"
          % (统["同题补DOI条"], 统["有文件条"], 统["有多份候选条"]), "",
          "## 各库命中", "", "| 库 | 论文行 | 命中条 | 独占 | 并进别人 |", "|---|---|---|---|---|"]
    for lib, v in 统["各库"].items():
        L_.append("| %s | %d | %d | %d | %d |" % (lib, v["行"], v["命中"], v["独占"], v["并进别人"]))
    if 统["疑似同篇组"]:
        L_ += ["", "## 同标题但未合并(作者不一致或多 DOI,不猜)", "",
               "- %d 组 / %d 条,要不要并请维护者定:" % (统["疑似同篇组"], 统["疑似同篇条"])]
        L_ += ["- " + x for x in 统["疑似同篇样例"]]
    L_ += ["", "## 冲突按字段分布", ""]
    for f, c in 统["按字段"][:20]:
        L_.append("- %s:%d" % (f, c))
    L_ += ["", "## 10 条样例", ""] + 样例(池, n)
    L_ += ["", "## 规则", "",
           "- 客观字段进池,个人字段留库:%s。" % "、".join(sorted(个人字段)),
           "- 择优:数值取最大(citations 例外:有 x_gs_citations 优先用它);长文本(≥120 字)取更全;其余按来源可信度(manual 5 / upload 4 / import 3 / gs 2 / crossref、openalex 1),同分取先读到的库。",
           "- 冲突不丢:每个取值连库名、条目编号、可信度、采用理由都记在该条「冲突」里。"]
    return "\n".join(L_) + "\n"


def 自测():
    """离线自测:不读真库、不写盘。"""
    ok = True

    def 一(name, cond):
        nonlocal ok
        ok = ok and bool(cond)
        print(("✓ " if cond else "✗ ") + name)

    行们 = [
        {"库": "a", "条目": "e1", "title": "Foo Bar", "date": "2024", "可信": 3,
         "attrs": {"doi": "10.1/ABC ", "journal": "J1", "citations": 5, "abstract": "短", "zone": "zone1",
                   "role": ["first"], "index_proof": ["u"], "secret": False}, "来源": {"by": "import"}},
        {"库": "b", "条目": "e2", "title": "Foo Bar", "date": "2024", "可信": 1,
         "attrs": {"doi": "10.1/abc", "journal": "J2", "citations": 9, "abstract": "长" * 200, "zone": "zone2",
                   "role": ["corresponding"], "secret": True}, "来源": {"by": "crossref"}},
        {"库": "a", "条目": "e3", "title": "Baz  Qux!", "date": "2022", "可信": 3, "attrs": {"citations": 0}, "来源": {"by": "import"}},
        {"库": "b", "条目": "e4", "title": "baz qux", "date": "2022", "可信": 3, "attrs": {"journal": "J3"}, "来源": {"by": "import"}},
        {"库": "b", "条目": "e5", "title": "", "date": "", "可信": 3, "attrs": {}, "来源": {"by": "import"}},
    ]
    池 = {p["key"]: p for p in 并池(行们)}
    一("DOI 大小写与空白归一后并成一条", "doi:10.1/abc" in 池)
    p = 池.get("doi:10.1/abc", {})
    一("同 DOI 两行并成一条,来源两条", p and len(p["来源"]) == 2)
    一("个人字段 role/secret/index_proof 不进池", p and not ({"role", "secret", "index_proof"} & set(p["attrs"])))
    一("个人字段记在留库字段里", p and {"role", "secret", "index_proof"} <= set(p["留库字段"]))
    一("citations 取最大 9", p and p["attrs"].get("citations") == 9)
    g = {q["key"]: q for q in 并池([
        {"库": "a", "条目": "g1", "title": "G", "date": "2024", "可信": 1, "attrs": {"doi": "10.2/g", "citations": 99, "x_gs_citations": 7}, "来源": {"by": "openalex"}},
        {"库": "b", "条目": "g2", "title": "G", "date": "2024", "可信": 1, "attrs": {"doi": "10.2/g", "citations": 50}, "来源": {"by": "crossref"}}])}
    一("有 x_gs_citations 时 citations 采用谷歌数 7 而非最大 99", g["doi:10.2/g"]["attrs"].get("citations") == 7)
    一("abstract 取更全长文本", p and len(p["attrs"].get("abstract", "")) == 200)
    一("journal 按可信度取(import 3 > crossref 1)", p and p["attrs"].get("journal") == "J1")
    一("zone 同分取先读到的库并记冲突", p and p["attrs"].get("zone") == "zone1"
      and any(f["字段"] == "zone" and len(f["取值"]) == 2 for f in p["冲突"]))
    一("冲突条目带采用理由", p and all(f.get("理由") for f in p["冲突"]))
    一("标题去标点空白后不同写法的两行并成一条", sum(1 for k in 池 if k.startswith("t:")) == 1)
    一("无标题无 DOI 单独成条并记问题", any(k.startswith("x:b:") and 池[k]["问题"] for k in 池))
    一("池条数 3(DOI、标题、无键各一)", len(池) == 3)
    一("键不掺库,只按 doi/标题", L.sid("pool", "doi:10.1/abc") == 并一条("doi:10.1/abc", [行们[0]])["id"])
    一("新文件键不带用户名:papers/<年>/<slug>.pdf",
      新文件键("A Survey on Evolutionary Machine Learning", "2019") ==
      "papers/2019/a_survey_on_evolutionary_machine_learning.pdf")
    一("中文标题保留、年份缺失写 unknown",
      新文件键("基于竞争与合作多任务的约束多目标进化算法", "") ==
      "papers/unknown/基于竞争与合作多任务的约束多目标进化算法.pdf")
    一("撞名追加 md5 后缀", 新文件键("T", "2024", 撞名="abcdef123") == "papers/2024/t__abcdef.pdf")
    print(json.dumps({"ok": ok, "note": "论文池 归并与择优离线自测"}, ensure_ascii=False))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--库", default=",".join(默认库))
    ap.add_argument("--报告", default="")
    ap.add_argument("--样例", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.check:
        return 自测()
    库们 = [x.strip() for x in a.库.split(",") if x.strip()]
    行们, 说明 = [], []
    for lib in 库们:
        rs, notes = 读库(lib)
        行们 += rs
        说明 += notes
    if not 行们:
        sys.exit("没有读到任何论文条目:" + ";".join(说明))
    池 = 并池(行们)
    统 = 统计(池, 行们, 库们)
    md = 报告(池, 行们, 库们, a.样例)
    if a.报告:
        p = Path(a.报告)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, encoding="utf-8")
    if a.json:
        print(json.dumps({"统计": 统, "报告": a.报告 or None}, ensure_ascii=False, indent=1))
    else:
        print("输入 %d 行 → 池 %d 条(多源 %d,有冲突 %d 条 / %d 处)"
              % (统["输入行数"], 统["池条数"], 统["多源条"], 统["有冲突条"], 统["冲突条次"]))
        for lib, v in 统["各库"].items():
            print("  %s: 行 %d 命中 %d 独占 %d 并进 %d" % (lib, v["行"], v["命中"], v["独占"], v["并进别人"]))
        print("  冲突字段:" + ", ".join("%s %d" % (f, c) for f, c in 统["按字段"][:12]))
        if 统["疑似同篇组"]:
            print("  同标题未合并:%d 组 / %d 条(一方无 DOI,按规则不并)" % (统["疑似同篇组"], 统["疑似同篇条"]))
        if a.报告:
            print("报告:" + a.报告)
    return 0


if __name__ == "__main__":
    sys.exit(main())