#!/usr/bin/env python3
"""来源审计(只读):每个库每篇论文的每个字段,值从哪来、可不可信。

回答四问:
  1. 有值多少条?
  2. 有溯源(attrs.x__prov)多少条?
  3. 来源(src)与置信度(conf)分布如何?
  4. 多少条是 legacy / 缺来源 / 降级来源(不是该字段的第一可信源)?

**单一来源,不另造表**:
  - 允许来源 = `服务/config/paper_fields.json` 的 fields.<字段>.allowed_src(机器可读白名单)
  - 第一可信源 / 降级源 = `服务/config/可信源规范.md` 的「字段 → 第一可信源 / 降级」表(运行时解析)
  - 两张表都没有的字段 = 规范未列,只计数、不判好坏(不冒充有依据)

**字段名怎么对齐**(条目 attrs 与规范里的老名不一致,故有下面两条机械规则 + 一张别名表):
  - 规则1(依据 `导入旧库.py` 的 keep()):老库没声明的字段导入时加了 `x_` 前缀,
    所以 `x_cas_zone` 就是规范里的 `cas_zone`——去掉前缀即可对齐。
  - 规则2:`x__prov`(双下划线)是本工具读的溯源本体,不是字段。
  - 别名表(依据逐条注在 别名依据 里):概念相同、但条目与规范用了两个名字的少数几个。

用法:
  来源审计.py [--库 demo2,demo1,demo3] [--报告 out.md] [--json out.json]
  来源审计.py --check          离线自测(临时夹具,不碰真库)
"""
import argparse, collections, json, os, re, sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import 库 as L

def _服务目录():
    """外部服务目录:模块内往上找资料库根下的 服务/,不按根目录拼路径(模块挪到哪都对)。"""
    for up in HERE.parents:                      # 模块内往上找:资料库根(含 服务/pipelines)
        if (up / "服务" / "pipelines").is_dir():
            return up / "服务"
    raise RuntimeError("找不到资料库的 服务/ 目录")

# —— 规范里的「老字段名」→ 条目 attrs 里实际用的名字(仅列真的对不上的) ——
# 依据:每条都写清楚为什么是同一个东西;宁可不映射(记「规范未列」)也不错配。
别名 = {
    "authors":       ("authors_full", "老库 authors 是作者串,规范里作者列表叫 authors_full(见 可信源规范.md D 段「authors(有序作者列表)」)"),
    "zone":          ("cas_zone",     "老库条目用 zone 存中科院分区(导入旧库.py paper():attrs['zone']=ZONE[...]),规范与 _prov 用 cas_zone"),
    "type":          ("paper_type",   "老库条目 type 是期刊/会议/预印本类型(导入旧库.py paper()),规范与 _prov 用 paper_type"),
    "venue":         ("journal",      "老库 venue 是「期刊 卷(期),页,年」串,同步论文._venue期刊() 即取首段当期刊名"),
    "fulltext":      ("pdf_url",      "老库 fulltext 存 PDF 地址(OSS 链接或 pdf_url),规范里该概念叫 pdf_url / pdf_oss_key"),
    "grants":        ("grant_codes",  "老库 grants 与 _prov 的 grant_codes 是同一件东西(基金号)"),
    "openalex_grants": ("grant_codes", "OpenAlex 的 grants 落地字段,概念同 grant_codes(二手源,规范里列在降级)"),
}

# 规范里「第一可信源」列的自然语言 → allowed_src 里的机器名(顺序即匹配优先级)
来源词表 = [
    ("crossref", ["crossref"]),
    ("openalex", ["openalex"]),
    ("scopus", ["scopus"]),
    ("elsevier", ["elsevier", "publisher_web", "publisher_pdf", "scopus", "s2"]),   # 「Elsevier/出版商 API」
    ("出版商", ["publisher_web", "publisher_pdf", "elsevier"]),
    ("pdf", ["pdf_extract", "publisher_pdf"]),                                      # 「PDF 原文」
    ("letpub", ["cas_table", "letpub"]),                                            # 分区/IF:本地缓存表 cas_table
    ("wos", ["wos"]),                                                               # ESI / 检索标记
    ("gs", ["gs"]),
    ("derived", ["derived"]),
    ("派生", ["derived"]),
    ("人工", ["manual"]),
    ("用户", ["manual"]),
    ("manual", ["manual"]),
]


def 词转源(text):
    """把规范里的来源描述转成 allowed_src 机器名集合(按上表),认不出就空集。"""
    出 = []
    t = (text or "").lower()
    for 词, 源们 in 来源词表:
        if 词 in t:
            for s in 源们:
                if s not in 出:
                    出.append(s)
    return 出


def 解析规范md(path):
    """解析 可信源规范.md 的字段表 → {字段: {"第一": [src...], "降级": [src...], "第一原": 文本}}。
    4 列行 = | 字段 | 第一可信源 | 降级 | 管线 |;2 列行出现在 E(派生)/F(用户提供)段。"""
    节, 出 = "", {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            节 = line
            continue
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not cells or cells[0] in ("字段", "---"):
            continue
        名字们 = re.findall(r"`([^`]+)`", cells[0])
        if not 名字们:
            continue
        if len(cells) >= 3:
            第一原, 降级原 = cells[1], cells[2]
        else:                                    # E/F 段两列表:派生 / 用户提供
            第一原 = "derived" if "派生" in 节 else ("manual" if "用户" in 节 else cells[1] if len(cells) > 1 else "")
            降级原 = ""
        for n in 名字们:
            if n.endswith("[0]"):                # `authors[0]` 是算法说明,不是字段名
                continue
            出.setdefault(n, {"第一": 词转源(第一原), "降级": 词转源(降级原), "第一原": 第一原})
    return 出


def 载入规范():
    svc = _服务目录()
    pf = json.loads((svc / "config" / "paper_fields.json").read_text(encoding="utf-8"))["fields"]
    md = 解析规范md(svc / "config" / "可信源规范.md")
    return {"pf": pf, "md": md}


def 规范名(k):
    """条目里的键 → 规范字段名。返回 (名字, 依据 或 None)。"""
    if k == "x__prov":
        return None, None
    n = k[2:] if k.startswith("x_") else k
    if n in 别名:
        目标, 依据 = 别名[n]
        return 目标, 依据
    return n, None


def 判定(规范, field, src):
    """一个来源值对该字段算第一/降级/legacy/其它。返回 (类别, 依据文本)。"""
    if not src:
        return "缺来源", "有值但 x__prov 里没有字段"
    if str(src).strip().lower() == "legacy":
        return "legacy", "来源不明(legacy)"
    第一 = set((规范["md"].get(field) or {}).get("第一") or [])
    if 第一 and src in 第一:
        return "第一可信源", (规范["md"].get(field) or {}).get("第一原") or ""
    降 = set((规范["md"].get(field) or {}).get("降级") or [])
    allowed = set((规范["pf"].get(field) or {}).get("allowed_src") or [])
    if not 第一:
        # 规范没给这个字段定「第一可信源」(只在 paper_fields.json 白名单里,或两表都没有)
        if not allowed:
            return "规范未列", "规范里没有这个字段,无法判"
        if src in allowed:
            return "白名单内(规范未定第一)", "allowed_src 里有它,但规范未指定哪一个是第一"
        return "不在白名单", "规范未定第一,且 src 不在 allowed_src"
    if src in 降:
        return "降级", "规范「降级」列"
    return "降级", ("不在第一可信源之列" + ("(在白名单 allowed_src)" if src in allowed else "(也不在白名单)"))


def 有值(v):
    return v not in (None, "", [], {})


def 审计一库(lib, 规范):
    es = [e for e in L.entries(lib) if (e.get("kind") or "") == "papers"]
    字段 = {}
    for e in es:
        a = e.get("attrs") or {}
        prov = a.get("x__prov") if isinstance(a.get("x__prov"), dict) else {}
        键们 = set(k for k in a if k != "x__prov")
        键们 |= set(prov)
        for k in 键们:
            name, 依据 = 规范名(k)
            if not name:
                continue
            项 = 字段.setdefault(name, {"有值": 0, "_prov值": collections.Counter(), "conf": collections.Counter(),
                                      "类别": collections.Counter(), "来源": collections.Counter(),
                                     "别名依据": 依据, "原键": collections.Counter()})
            项["原键"][k] += 1
            if k in a and 有值(a.get(k)):
                项["有值"] += 1
            pe = prov.get(k) or (prov.get(name) if name != k else None)
            if isinstance(pe, dict) and pe:
                if pe.get("miss"):
                    项["类别"]["查过无(miss)"] += 1
                    continue
                src = pe.get("src") or ""
                if src:
                    项["_prov值"][src] += 1
                    if pe.get("conf"):
                        项["conf"][str(pe["conf"])] += 1
                    类, _依据 = 判定(规范, name, src)
                    项["类别"][类] += 1
                    项["来源"][src] += 1
                else:
                    项["类别"]["缺来源"] += 1
            elif k in a and 有值(a.get(k)):
                项["类别"]["缺来源"] += 1
    出 = {"库": lib, "论文数": len(es),
         "有prov论文": sum(1 for e in es if isinstance(((e.get("attrs") or {}).get("x__prov")), dict)
                          and (e.get("attrs") or {}).get("x__prov")), "字段": {}}
    for name, 项 in 字段.items():
        第一 = (规范["md"].get(name) or {}).get("第一") or []
        出["字段"][name] = {
            "有值": 项["有值"],
            "有prov": sum(项["_prov值"].values()),
            "src分布": dict(项["来源"].most_common()),
            "conf分布": dict(项["conf"].most_common()),
            "legacy": 项["类别"].get("legacy", 0),
            "白名单内未定第一": 项["类别"].get("白名单内(规范未定第一)", 0),
            "不在白名单": 项["类别"].get("不在白名单", 0),
            "缺来源": 项["类别"].get("缺来源", 0),
            "降级": 项["类别"].get("降级", 0),
            "第一可信源": 项["类别"].get("第一可信源", 0),
            "查过无": 项["类别"].get("查过无(miss)", 0),
            "规范未列": 项["类别"].get("规范未列", 0) + (项["类别"].get("规范未列", 0) > 0) * 0,
            "第一来源规范": 第一,
            "规范有": bool(第一 or (规范["pf"].get(name) or {}).get("allowed_src")),
            "别名依据": 项["别名依据"],
            "原键": dict(项["原键"].most_common(4)),
        }
    # 汇总
    总 = collections.Counter()
    for name, v in 出["字段"].items():
        总["字段数"] += 1
        总["有值字段次"] += v["有值"]
        总["有prov字段次"] += v["有prov"]
        总["legacy"] += v["legacy"]
        总["缺来源"] += v["缺来源"]
        总["降级"] += v["降级"]
        总["白名单内未定第一"] += v["白名单内未定第一"]
        总["不在白名单"] += v["不在白名单"]
        总["第一可信源"] += v["第一可信源"]
        总["查过无"] += v["查过无"]
        if not v["规范有"]:
            总["规范未列字段数"] += 1
    出["汇总"] = dict(总)
    return 出


def 报告md(结们):
    Ls = ["# 来源审计(只读)", "",
          "判据单一来源:`服务/config/paper_fields.json`(allowed_src 白名单)+ `服务/config/可信源规范.md`"
          "(第一可信源 / 降级)。两表都没有的字段记「规范未列」,只计数不判好坏。", ""]
    Ls += ["## 三库汇总", "", "| 库 | 论文数 | 有 x__prov 论文 | 字段数 | 有值字段次 | 有溯源字段次 | 第一可信源 | 降级 | 白名单内未定第一 | 不在白名单 | legacy | 缺来源 | 查过无 | 规范未列字段 |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for 库 in 结们:
        s = 库["汇总"]
        Ls.append("| %s | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d |" % (
            库["库"], 库["论文数"], 库["有prov论文"], s.get("字段数", 0), s.get("有值字段次", 0),
            s.get("有prov字段次", 0), s.get("第一可信源", 0), s.get("降级", 0),
            s.get("白名单内未定第一", 0), s.get("不在白名单", 0), s.get("legacy", 0),
            s.get("缺来源", 0), s.get("查过无", 0), s.get("规范未列字段数", 0)))
    Ls.append("")
    for 库 in 结们:
        Ls += ["## %s(论文 %d 篇)" % (库["库"], 库["论文数"]), ""]
        if not 库["有prov论文"]:
            Ls += ["> 这个库整库没有 attrs.x__prov(全库缺来源那一列就是全部有值字段)。",
                   "> 补回办法:`补溯源.py --库 %s`(试算看匹配率,再 --写)。" % 库["库"], ""]
        Ls += [
               "| 字段 | 有值 | 有 x__prov | src 分布 | conf 分布 | 第一 | 降级 | 白名单未定第一 | 不在白名单 | legacy | 缺来源 | 查过无 | 规范 |",
               "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        排 = sorted(库["字段"].items(), key=lambda kv: -kv[1]["有值"])
        for name, v in 排:
            if not v["有值"] and not v["有prov"]:
                continue
            src = ", ".join("%s:%d" % (k, n2) for k, n2 in list(v["src分布"].items())[:4]) or "-"
            conf = ", ".join("%s:%d" % (k, n2) for k, n2 in list(v["conf分布"].items())[:3]) or "-"
            Ls.append("| %s | %d | %d | %s | %s | %d | %d | %d | %d | %d | %d | %d | %s |" % (
                name, v["有值"], v["有prov"], src, conf, v["第一可信源"], v["降级"],
                v["白名单内未定第一"], v["不在白名单"], v["legacy"],
                v["缺来源"], v["查过无"], "有" if v["规范有"] else "未列"))
        Ls.append("")
        # 降级明细(最该看的)
        降 = [(k, v) for k, v in 排 if v["降级"]]
        if 降:
            Ls += ["降级来源最多的字段:"]
            for k, v in 降[:8]:
                Ls.append("- %s:%d 条降级(第一可信源应为 %s)" % (k, v["降级"], "/".join(v["第一来源规范"]) or "规范未给"))
            Ls.append("")
    # 派生字段(E 段):规范要求 _prov.src=derived,但库里常记的是「证据从哪来」(PDF 原文/LLM 抽)——
    # 按字面口径会算进降级。这里单列,免得把这条口径当成真缺陷去追。
    派生但记证据 = []
    for 库 in 结们:
        for k, v in 库["字段"].items():
            if (v["第一来源规范"] or []) == ["derived"] and v["降级"]:
                非派生 = [s2 for s2 in v["src分布"] if s2 != "derived"]
                if 非派生:
                    派生但记证据.append((库["库"], k, v["降级"], 非派生[:4]))
    if 派生但记证据:
        Ls += ["## 口径说明:派生字段的 _prov 记的是「证据来源」", "",
               "这些字段在规范 E 段是派生(要求 src=derived),但库里记录的是原文/抽取环节的来源,",
               "按「不在第一可信源之列」的字面口径会落进降级。看数时按下面这张表理解,不当缺陷追:", ""]
        for lib, k, n, srcs in 派生但记证据[:15]:
            Ls.append("- %s · %s:%d 条(实际 src:%s)" % (lib, k, n, "/".join(srcs)))
        Ls.append("")
    别名用过 = [(k, v["别名依据"], v["原键"]) for 库 in 结们 for k, v in 库["字段"].items() if v["别名依据"]]
    if 别名用过:
        seen = {}
        for k, 依据, 原键 in 别名用过:
            seen.setdefault(k, (依据, 原键))
        Ls += ["## 名字对齐(逐条依据)", ""]
        for k, (依据, 原键) in sorted(seen.items()):
            Ls.append("- `%s` ← %s | %s" % (k, ", ".join(sorted(原键)), 依据))
        Ls.append("")
    return "\n".join(Ls)


def 自测():
    ok = True
    def 一(n, c, e=""):
        nonlocal ok
        ok = ok and bool(c)
        print(("✓ " if c else "✗ ") + n + (("  " + str(e)) if e and not c else ""))

    with __import__("tempfile").TemporaryDirectory() as root:
        old = os.environ.get("LIB_ROOT")
        os.environ["LIB_ROOT"] = root
        try:
            d = Path(root) / "fixt"
            d.mkdir(parents=True)
            (d / "类别.json").write_text(json.dumps([{"kind": "papers"}], ensure_ascii=False), encoding="utf-8")
            rows = [
                {"id": "f1", "kind": "papers", "title": "P1", "date": "2020", "attrs": {
                    "doi": "10.1/a", "citations": 3, "journal": "J",
                    "x_cas_zone": "zone2",
                    "x__prov": {"doi": {"src": "crossref", "at": "2026"},
                                "citations": {"src": "gs", "at": "2026", "conf": "high"},
                                "journal": {"src": "legacy", "at": "2026"},
                                "grant_codes": {"miss": "source_missing", "at": "2026", "why": "PDF 无基金"}}}},
                {"id": "f2", "kind": "papers", "title": "P2", "date": "2021", "attrs": {
                    "doi": "10.1/b", "citations": 0, "x_weird_field": "v"}},       # 无 x__prov
                {"id": "n1", "kind": "notes", "title": "非论文", "attrs": {}},
            ]
            (d / "条目.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
            规范 = 载入规范()
            结 = 审计一库("fixt", 规范)
            一("只数论文条目(3 条目里 2 篇)", 结["论文数"] == 2, 结["论文数"])
            一("有 x__prov 论文 1 篇", 结["有prov论文"] == 1, 结["有prov论文"])
            doi = 结["字段"]["doi"]
            一("doi:有值 2、有 prov 1", doi["有值"] == 2 and doi["有prov"] == 1, doi)
            一("doi:crossref 判第一可信源", doi["第一可信源"] == 1, doi)
            一("doi:缺来源 1(无 x__prov 那条)", doi["缺来源"] == 1, doi)
            cit = 结["字段"]["citations"]
            一("citations:gs 判降级(第一是 openalex)", cit["降级"] == 1, cit)
            一("citations:conf 分布记 high", cit["conf分布"].get("high") == 1, cit)
            一("journal:legacy 计入 legacy", 结["字段"]["journal"]["legacy"] == 1, 结["字段"]["journal"])
            一("grant_codes:miss 记「查过无」不算缺来源", 结["字段"]["grant_codes"]["查过无"] == 1
              and 结["字段"]["grant_codes"]["缺来源"] == 0, 结["字段"]["grant_codes"])
            一("x_cas_zone 对齐到 cas_zone", "cas_zone" in 结["字段"], list(结["字段"]))
            一("未列字段仍出现且标规范未列", 结["字段"]["weird_field"]["规范有"] is False)
            cz = 结["字段"]["cas_zone"]
            一("cas_zone:规范未定第一 → 记白名单内,不算降级", cz["降级"] == 0, cz)
            md = 报告md([结])
            一("报告含三库汇总与判据来源", "来源审计" in md and "allowed_src" in md, md[:200])
        finally:
            if old is None: os.environ.pop("LIB_ROOT", None)
            else: os.environ["LIB_ROOT"] = old
    print(json.dumps({"ok": ok, "note": "来源审计 离线自测"}, ensure_ascii=False))
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--库", default="", help="逗号分隔;省略=库根下全部库")
    ap.add_argument("--报告", default="", help="人读报告 md 路径")
    ap.add_argument("--json", default="", help="机器可读 JSON 路径")
    ap.add_argument("--check", action="store_true", help="离线自测")
    a = ap.parse_args()
    if a.check:
        return 自测()
    if a.库:
        库们 = [x.strip() for x in a.库.split(",") if x.strip()]
    else:
        r = L.root()
        库们 = [x.name for x in sorted(r.iterdir())
               if x.is_dir() and not x.name.startswith("_") and (x / "条目.jsonl").exists()] if r.exists() else []
    if not 库们:
        sys.exit("库根下没有库")
    规范 = 载入规范()
    结们 = []
    for lib in 库们:
        try:
            结 = 审计一库(lib, 规范)
        except Exception as e:
            print("  [跳过] %s:%s" % (lib, e))
            continue
        结们.append(结)
        s = 结["汇总"]
        print("  %s:论文 %d,有溯源 %d,字段 %d,第一 %d,降级 %d,legacy %d,缺来源 %d"
              % (lib, 结["论文数"], 结["有prov论文"], s.get("字段数", 0), s.get("第一可信源", 0),
                 s.get("降级", 0), s.get("legacy", 0), s.get("缺来源", 0)))
    md = 报告md(结们)
    if a.报告:
        Path(a.报告).parent.mkdir(parents=True, exist_ok=True)
        Path(a.报告).write_text(md, encoding="utf-8")
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps({"库": 结们}, ensure_ascii=False, indent=1), encoding="utf-8")
    if not a.报告:
        print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
