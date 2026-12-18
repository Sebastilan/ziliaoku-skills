#!/usr/bin/env python3
"""专利落库:把用户确认过的专利候选写进库(库里已有同件的不重复写),溯源标「谷歌专利·用户确认」;不确认的一条不写。"""
import datetime, re, sys
sys.dont_write_bytecode = True
sys.path.insert(0, __import__("os").path.dirname(__file__))
import 定位
定位.引入引擎()
import 库 as L
from 身份号 import 专利同件


def _类型(号):
    return {"U": "utility", "S": "design"}.get(re.sub(r"\d", "", 号)[-1:], "invention") if 号 else "invention"


def 条目(p, 单位, 确认人):
    a = {"status": p.get("状态") or "unknown", "kind_type": _类型(p["公开号"]), "application_no": p["申请号"],
         "publication_no": p["公开号们"], "inventors": p["发明人"], "my_rank": p.get("本人排名"), "applicant": p["申请人"],
         "abstract": p.get("摘要") or "", "x_source": "谷歌专利·用户确认", "x_source_url": p["链接"],
         "holder": "own" if 单位 and any(单位 in x for x in p["申请人"]) else "unknown"}
    if p.get("公开日"):
        a["publication_date"] = [p["公开日"]]
    if p.get("授权日"):
        a["grant_date"] = p["授权日"]
    return {"id": L.sid("patent", p["申请号"] or p["公开号"]), "kind": "patents", "title": p["标题"], "date": p.get("申请日") or "",
            "attrs": {k: v for k, v in a.items() if v not in (None, "", [])},
            "source": {"by": "import", "from": "谷歌专利·用户确认", "confirmed_by": 确认人 or "终端", "at": datetime.date.today().isoformat(), "url": p["链接"]},
            "secret": False}


def 写入(库id, 选中们, 单位, 确认人=""):
    """选中们=用户确认的候选专利(须校验通过)。库里已有且标「待用户确认」的翻成「用户确认」(专利合并建库时已先放进来);没有的才新写。
    返回 {写入, 已确认(待确认→已确认), 已有跳过, 拒绝}。"""
    现 = L.entries(库id)
    已有 = [e for e in 现 if e.get("kind") == "patents"]
    新, 翻, 跳, 拒 = [], [], [], []
    今 = datetime.date.today().isoformat()
    for p in 选中们:
        if not p.get("校验通过"):
            拒.append({"公开号": p["公开号"], "原因": p.get("不通过原因")}); continue
        a = {"application_no": p["申请号"], "publication_no": p["公开号们"]}
        同 = [x for x in 已有 if 专利同件(x.get("attrs") or {}, a)]
        if 同:
            e = next((x for x in 同 if (x.get("attrs") or {}).get("x_source") == "谷歌专利·待用户确认"), 同[0])   # 库里同件不止一条时先翻待确认的
            if (e.get("attrs") or {}).get("x_source") == "谷歌专利·待用户确认":
                e["attrs"]["x_source"] = "谷歌专利·用户确认"
                e["source"] = dict(e.get("source") or {}, **{"from": "谷歌专利·用户确认", "confirmed_by": 确认人 or "终端", "confirmed_at": 今})
                翻.append(e["title"])
            else:
                跳.append(p["公开号"])
            continue
        新.append(条目(p, 单位, 确认人)); 已有.append(新[-1])
    if 新 or 翻:
        L.save(库id, 现 + 新, who="新建资料库", note="专利确认:新写 %d 项、待确认转已确认 %d 项" % (len(新), len(翻)))
    return {"写入": [e["title"] for e in 新], "已确认": 翻, "已有跳过": 跳, "拒绝": 拒}
