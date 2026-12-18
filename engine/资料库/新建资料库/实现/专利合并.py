#!/usr/bin/env python3
"""专利合并:把「现有各库里发明人含本人的专利」和「谷歌专利候选」按归一申请号/公开号认同件、合成本人的专利条目(复用优先,新的从谷歌补),校验发明人/申请人、重算本人排名、列同名风险;默认试算,--写 才经 库.save 落盘。
用法: 专利合并.py <库id> <谷歌候选.json> [--写]"""
import argparse, copy, datetime, json, re, sys
sys.dont_write_bytecode = True
sys.path.insert(0, __import__("os").path.dirname(__file__))
import 定位
定位.引入引擎()
import 库 as L
from 身份号 import 归一, 公开键, 专利拆号, 专利同件     # 比号与专利判同件全资料库一处定(引擎),不自带副本

来源库们 = ()


def _名(s):
    return re.sub(r"[\s.·]", "", str(s)).lower()


def 排名(发明人们, 变体):
    """本人在发明人名单的位次(1 起,多次命中取第一);同名命中次数一并返回。"""
    vs = {_名(v) for v in 变体}
    位 = [i + 1 for i, x in enumerate(发明人们 or []) if _名(x) in vs]
    return (位[0] if 位 else None), len(位)


def _类型(号):
    return {"U": "utility", "S": "design"}.get(re.sub(r"\d", "", 号)[-1:], "invention") if 号 else "invention"


def _号形(号):
    """申请号展示写法:有 CN 前缀与点就原样;否则原样返回(不臆造校验位)。"""
    return 号


def 从库复用(源库, e, 变体, 单位):
    a = copy.deepcopy(e["attrs"])
    位, 次 = 排名(a.get("inventors"), 变体)
    a.pop("my_rank", None); a.pop("x_id", None)
    公开 = list(a.get("publication_no") or [])
    老 = a.pop("patent_no", None)           # 旧库里 patent_no 常填的是公开号(CN…A);专利号只留 ZL 授权号
    if 老 and not re.match(r"^ZL", str(老), re.I):
        if 老 not in 公开: 公开.append(老)
    else:
        if 老: a["patent_no"] = 老
    if 公开: a["publication_no"] = 公开
    if 位: a["my_rank"] = 位
    a["holder"] = "own" if any(单位 in x for x in a.get("applicant") or []) else a.get("holder") or "unknown"
    今 = datetime.date.today().isoformat()
    a["x_source"] = "复用:%s/%s" % (源库, e["id"])
    prov = {"my_rank": {"src": "derived", "at": 今, "ev": "发明人名单=%s,姓名变体匹配,第%s位" % (a.get("inventors"), 位)}}
    if a.get("x_source") and e["attrs"].get("x_source"):
        prov["application_no"] = {"src": e["attrs"]["x_source"], "at": 今, "ev": "复用自 %s/%s" % (源库, e["id"])}
    a["x__prov"] = prov
    return {"title": e["title"], "date": e.get("date") or "", "attrs": a,
            "source": {"by": "import", "from": "复用:%s/%s" % (源库, e["id"]), "at": 今}, "同名次数": 次}


def _本单位(申请人们, 单位, 别名):
    """申请人是本人单位(中文名或其英文别名)→ 返回规整成中文单位名的申请人列表,否则 None。"""
    名们 = [x.lower().replace(" ", "") for x in [单位, *别名] if x]
    if any(n in x.lower().replace(" ", "") for x in 申请人们 for n in 名们):
        return [单位 if any(n in x.lower().replace(" ", "") for n in 名们) else x for x in 申请人们]
    return None


def 从谷歌(p, 变体, 单位, 别名=()):
    规整 = _本单位(p["申请人"], 单位, 别名)
    a = {"status": p.get("状态") or "unknown", "kind_type": _类型(p["公开号"]), "application_no": p["申请号"],
         "publication_no": p["公开号们"], "inventors": p["发明人"], "applicant": 规整 or p["申请人"], "abstract": p.get("摘要") or "",
         "x_source": "谷歌专利·待用户确认", "x_source_url": p["链接"],
         "holder": "own" if 规整 else "unknown"}
    位, 次 = 排名(p["发明人"], 变体)
    if 位: a["my_rank"] = 位
    if p.get("公开日"): a["publication_date"] = [p["公开日"]]
    if p.get("授权日"): a["grant_date"] = p["授权日"]
    zl = next((x for x in p["公开号们"] if re.search(r"B$|C$", x)), None)     # 专利号(ZL…)取不到时留空,不拿公开号顶
    今 = datetime.date.today().isoformat()
    prov = {k: {"src": "google_patents", "at": 今, "ev": p["链接"]} for k in ("application_no", "inventors", "applicant", "status", "publication_no")}
    prov["my_rank"] = {"src": "derived", "at": 今, "ev": "发明人名单=%s,姓名变体匹配,第%s位" % (p["发明人"], 位)}
    a["x__prov"] = prov
    return {"title": p["标题"], "date": p.get("申请日") or "", "attrs": {k: v for k, v in a.items() if v not in (None, "", [])},
            "source": {"by": "import", "from": "谷歌专利·待用户确认", "src": "google_patents", "at": 今, "url": p["链接"]}, "同名次数": 次}


def 合并(库id, 候选, 写=False):
    档 = json.loads((定位.库根() / 库id / "档案.json").read_text(encoding="utf-8"))
    变体, 单位 = 档["姓名变体"], (档.get("单位") or [""])[0]
    别名 = ((档.get("建库") or {}).get("候选") or {}).get("单位") or []
    中文 = [v for v in 变体 if re.search(r"[一-鿿]", v)]
    现 = L.entries(库id)
    已有 = [e["attrs"] for e in 现 if e["kind"] == "patents"]
    源们 = [(库, e) for 库 in 来源库们 for e in L.entries(库) if e["kind"] == "patents"]
    源们.sort(key=lambda x: not 专利拆号(x[1]["attrs"])[0])     # 同件取先到者:有申请号的排前
    公开到申请, 申请到公开 = {}, {}

    def 记对应(申请号, 公开号们):
        申 = 归一(申请号)
        if not 申 or 公开键(申请号): return
        for g in 公开号们:
            if 公开键(g):
                公开到申请[公开键(g)] = 申
                申请到公开.setdefault(申, []).append(g)
    for _, e in 源们:
        记对应(e["attrs"].get("application_no"), (e["attrs"].get("publication_no") or []) + [e["attrs"].get("patent_no")])
    for p in 候选["候选"]:
        记对应(p["申请号"], p["公开号们"])

    def 键(号):
        k = 公开键(号)
        return 公开到申请.get(k, 归一(号)) if k else 归一(号)

    def 在库(k, a):
        """本库已有这件:拿本条自己的号,和归一键连同它对得上的公开号,去逐条比。三号全无的比不了,库里有无号条目就算已有。"""
        if not k: return any(not 专利拆号(x)[1] for x in 已有)
        们 = [a, {"application_no": k, "publication_no": 申请到公开.get(k, [])}]
        return any(专利同件(x, q) for x in 已有 for q in 们)
    新, 报 = {}, {"复用": [], "谷歌新增": [], "谷歌已被复用": [], "已在库跳过": [], "拒绝": [], "同名风险": [], "谷歌与库不一致": []}
    for 库, e in 源们:
        位, 次 = 排名(e["attrs"].get("inventors"), 中文)
        if not 位: continue
        k = 键(next(iter(专利拆号(e["attrs"])[1]), None))       # 申请号优先,没有就用专利号/公开号
        if 在库(k, e["attrs"]): 报["已在库跳过"].append(k); continue
        if k in 新:
            报["复用"].append({"申请号": e["attrs"].get("application_no"), "源": 库, "备注": "与已复用同号,取先到者"}); continue
        新[k] = 从库复用(库, e, 变体, 单位)
        报["复用"].append({"申请号": e["attrs"].get("application_no"), "源": "%s/%s" % (库, e["id"]), "归一键": k, "标题": e["title"][:30], "排名": 位})
        if any(单位 not in x for x in e["attrs"].get("applicant") or [单位]) or not (e["attrs"].get("applicant")):
            报["同名风险"].append({"申请号": k, "原因": "申请人不是「%s」:%s" % (单位, e["attrs"].get("applicant"))})
    for p in 候选["候选"]:
        k = 键(p["申请号"] or p["公开号"])
        if not p["校验通过"]:
            报["拒绝"].append({"公开号": p["公开号"], "标题": p["标题"][:30], "原因": p["不通过原因"]}); continue
        if 在库(k, {"application_no": p["申请号"], "publication_no": p["公开号们"]}): 报["已在库跳过"].append(k); continue
        if k in 新:                                       # 复用已有:用谷歌补缺(公开号/授权日/状态),不覆盖
            a = 新[k]["attrs"]
            pn = list(dict.fromkeys((a.get("publication_no") or []) + p["公开号们"]))
            a["publication_no"] = pn
            if p.get("授权日") and not a.get("grant_date"): a["grant_date"] = p["授权日"]
            if p.get("状态") == "granted": a["status"] = "granted"
            if sorted(p["发明人"]) != sorted(a.get("inventors") or []):
                报["谷歌与库不一致"].append({"申请号": k, "库发明人": a.get("inventors"), "谷歌发明人": p["发明人"]})
            a.setdefault("x_source_url", p["链接"])
            报["谷歌已被复用"].append(k); continue
        新[k] = 从谷歌(p, 变体, 单位, 别名)
        报["谷歌新增"].append({"申请号": p["申请号"], "标题": p["标题"][:30], "排名": 新[k]["attrs"].get("my_rank"), "公开号": p["公开号们"]})
    for k, x in 新.items():
        if x["同名次数"] > 1: 报["同名风险"].append({"申请号": k, "原因": "发明人名单里本人姓名出现 %d 次" % x["同名次数"]})
    条们 = []
    for k, x in 新.items():
        x.pop("同名次数")
        条们.append({"id": L.sid("patent", k), "kind": "patents", "title": x["title"], "date": x["date"], "attrs": x["attrs"], "source": x["source"], "secret": False})
    报["将写入"] = len(条们)
    if 写 and 条们:
        L.save(库id, 现 + 条们, who="新建资料库", note="专利合并写入 %d 项(复用%d/谷歌新增%d)" % (len(条们), len(报["复用"]), len(报["谷歌新增"])))
    return 报


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("库id"); ap.add_argument("候选"); ap.add_argument("--写", action="store_true")
    a = ap.parse_args()
    print(json.dumps(合并(a.库id, json.load(open(a.候选, encoding="utf-8")), a.写), ensure_ascii=False, indent=1))
