#!/usr/bin/env python3
"""三方登记:把新库里『中科院一区且本人一作或通讯』的论文登记进三方评价待跑清单——只登记,不触发评价。
三方评价结果按论文共享(台账一篇目标论文一份,跨用户共用),所以清单只是候选;触发与否按各人一作/通讯判定,由三方评价自己的周更/新用户入口消费。"""
import datetime, json, sys
sys.dont_write_bytecode = True
sys.path.insert(0, __import__("os").path.dirname(__file__))
import 定位
定位.引入引擎()
import 库 as L

说明 = "只登记未触发;三方评价结果按论文共享(台账一篇目标论文一份,跨用户共用),已有结果的论文不必重跑;是否触发按各人一作/通讯判定"


def 合格(e):
    a = e.get("attrs") or {}
    角 = set(a.get("role") or [])
    return e.get("kind") == "papers" and a.get("zone") == "zone1" and bool(角 & {"first", "corresponding"})


def 登记(库id):
    es = L.entries(库id)
    论文 = [e for e in es if e.get("kind") == "papers"]
    项 = [{"id": e["id"], "title": e.get("title"), "doi": (e.get("attrs") or {}).get("doi"), "role": (e.get("attrs") or {}).get("role"),
           "zone": "zone1"} for e in 论文 if 合格(e)]
    待判 = sum(1 for e in 论文 if (e.get("attrs") or {}).get("zone") == "zone1" and not (e.get("attrs") or {}).get("role"))
    d = 定位.状态() / "三方评价待跑"
    d.mkdir(exist_ok=True)
    out = {"库": 库id, "登记于": datetime.datetime.now().isoformat(timespec="seconds"), "说明": 说明, "论文总数": len(论文),
           "一区且一作或通讯": len(项), "一区但角色未判": 待判, "清单": 项}
    (d / ("%s.json" % 库id)).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return {k: out[k] for k in ("论文总数", "一区且一作或通讯", "一区但角色未判")} | {"文件": str(d / ("%s.json" % 库id))}


if __name__ == "__main__":
    print(json.dumps(登记(sys.argv[1]), ensure_ascii=False))
