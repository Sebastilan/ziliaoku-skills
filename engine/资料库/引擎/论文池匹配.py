#!/usr/bin/env python3
"""论文池匹配:池条目的作者『名单』与『匹配本人』(姓名变体+单位佐证 → 位次/一作/通讯/待人工原因)。

判人不另写:同一人 / _认人 / 常用单位 / 字段键 一律调 补全原文。本文件只做池条目取名单与结果整形,不写盘、不写库。
池条目:{"attrs": {...}} 或直接是 attrs 平铺的 dict;署名在 authorships([{name, affiliations}]),
  通讯在 corresponding_authors_extracted([姓名]),共一取署名项的 co_first/equal_contribution 标记或 co_first_authors 名单。
"""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 补全原文 as B


def _条目(池条目):
    return 池条目 if isinstance(池条目.get("attrs"), dict) else {"attrs": 池条目}


def 名单(池条目):
    """池条目 → {作者:[{位次,name,单位}], 一作:名|None, 共一:[名], 通讯:[名], 共通讯:bool}。"""
    e = _条目(池条目)
    a = e["attrs"]
    署 = a.get(B.字段键(e, "authorships")) or []
    项们 = [x for x in (署 if isinstance(署, list) else []) if isinstance(x, dict) and x.get("name")]
    作者 = [{"位次": i + 1, "name": x["name"], "单位": B._作者单位们(x)} for i, x in enumerate(项们)]
    共一 = [x["name"] for x in 项们 if x.get("co_first") or x.get("equal_contribution")]
    额 = a.get("co_first_authors")
    for n in (额 if isinstance(额, list) else []):
        if n not in 共一:
            共一.append(n)
    通 = a.get(B.字段键(e, "corresponding_authors_extracted")) or []
    通 = [n for n in (通 if isinstance(通, list) else []) if n]
    return {"作者": 作者, "一作": 作者[0]["name"] if 作者 else None, "共一": 共一, "通讯": 通, "共通讯": len(通) > 1}


def 匹配本人(池条目, 姓名变体, 常用=None, 条目们=None):
    """→ {位次:int|None, 一作:bool|None, 通讯:bool|None, 共一:bool|None, 待人工原因:[str]}。
    位次 0=本人不在署名名单;None=判不了(缩写无单位佐证)。无姓名变体或无署名 → 全 None。
    常用 不给则由 条目们(本库已有条目)统计;都没有则缩写一律待判。"""
    空 = {"位次": None, "一作": None, "通讯": None, "共一": None, "待人工原因": []}
    变体 = [v for v in (姓名变体 or []) if str(v).strip()]
    单 = 名单(池条目)
    if not 变体 or not 单["作者"]:
        空["待人工原因"].append("无姓名变体" if not 变体 else "无署名名单")
        return 空
    if 常用 is None:
        常用 = B.常用单位(条目们, 变体) if 条目们 else []
    项们 = [{"name": x["name"], "affiliations": x["单位"]} for x in 单["作者"]]
    状 = [B._认人(x["name"], x, 变体, 常用) for x in 项们]
    因 = []
    待名 = [项们[i]["name"] for i, s in enumerate(状) if s == "待判"]
    位次, 判不了 = 0, False
    for i, s in enumerate(状):
        if s == "否":
            continue
        if s == "是":
            位次 = i + 1
        else:
            判不了 = True
        break
    一作 = {"是": True, "否": False}.get(状[0])
    if B.署名序对不上(_条目(池条目)["attrs"].get("authors"), 变体, 状):
        一作, 位次, 判不了 = None, 0, True
        因.append("署名顺序与题录作者串不一致")
    通讯 = None
    if 单["通讯"]:
        通状 = []
        for n in 单["通讯"]:
            项 = next((x for x in 项们 if B.同一人(n, x["name"])), None)
            s = B._认人(项["name"] if 项 else n, 项, 变体, 常用)
            通状.append(s)
            if s == "待判":
                待名.append(n)
        通讯 = True if "是" in 通状 else (None if "待判" in 通状 else False)
    共一 = None
    if 单["共一"]:
        共状 = [B._认人(n, next((x for x in 项们 if B.同一人(n, x["name"])), None), 变体, 常用) for n in 单["共一"]]
        共一 = True if "是" in 共状 else (None if "待判" in 共状 else False)
    if 位次 == 0 and not 判不了:
        因.append("本人不在署名名单")
        位次 = 0
    if 待名:
        因.append("缩写无单位佐证:" + "/".join(sorted(set(待名))))
    return {"位次": None if 判不了 else 位次, "一作": 一作, "通讯": 通讯, "共一": 共一, "待人工原因": 因}
