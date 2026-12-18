#!/usr/bin/env python3
"""论文池存储:真实论文池 <LIB_ROOT>/_论文池/ 的读写与择优——条目键 doi:/t:,存客观字段 + x__prov(各字段来源)+ x__conflicts(落选值记录)。
所有写入经 库.save(加锁、备份、修改日志),可用「回退」恢复到上一份备份。

择优(新值 vs 旧值,先到先判):人工 > 有校验引文 > 数值取大 > 长文本更全(≥120 字取长) > 来源可信度(同分留旧)。
来源 = {"by": manual|upload|import|gs|crossref|openalex, "校验引文": true/false, "名": 说明};x__prov[字段] = 来源 + 时间。

用法:
  论文池存储.py 取 <键>
  论文池存储.py 写 <键> '<字段JSON>' --by gs [--校验引文] [--名 说明]
  论文池存储.py 名单 <键> '<{"作者":[…],"通讯":[…],"共一":[…],"共通讯":[…]}>' --by gs
  论文池存储.py 回退 [第几份=1]
"""
import contextlib, argparse, datetime, json, sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L

LID = L.POOL_ID
占位 = (None, "", [], {}, "none", "unknown", "unset")
来源可信 = {"manual": 5, "upload": 4, "import": 3, "gs": 2, "crossref": 1, "openalex": 1}
保留 = {"x__prov", "x__conflicts"}
冲突上限 = 200


def _现在():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def 查键(k):
    k = str(k or "").strip()
    if k[:4].lower() == "doi:" or k[:2].lower() == "t:":
        k = k[:k.index(":")].lower() + k[k.index(":"):]
    if k.startswith("doi:"):
        k = "doi:" + k[4:].strip().lower()
    if not (k.startswith("doi:") or k.startswith("t:")) or len(k) < 5:
        raise ValueError("键须为 doi:<小写doi> 或 t:<标题指纹>")
    return k


def _建库():
    d = L.libdir(LID)
    if not (d / "条目.jsonl").exists():
        d.mkdir(parents=True, exist_ok=True)
        (d / "条目.jsonl").write_text("", encoding="utf-8")
        (d / "类别.json").write_text("[]", encoding="utf-8")


def _全部():
    _建库()
    return L.entries(LID)


def 取(键):
    """返回池里该键的条目(dict),没有返回 None。"""
    k = 查键(键)
    for e in _全部():
        if e.get("key") == k:
            return e
    return None


def _可信(来源):
    return 来源可信.get(str((来源 or {}).get("by") or ""), 0)


def 胜(旧值, 旧源, 新值, 新源):
    """新值是否取代旧值。返回 (True/False, 理由)。"""
    人旧, 人新 = (旧源 or {}).get("by") == "manual", (新源 or {}).get("by") == "manual"
    if 人旧 or 人新:
        if 人新:
            return True, "人工(新)覆盖"
        return False, "人工(旧)最高"
    引旧, 引新 = bool((旧源 or {}).get("校验引文")), bool((新源 or {}).get("校验引文"))
    if 引旧 != 引新:
        return 引新, "有校验引文者优先"
    数 = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    if 数(旧值) and 数(新值):
        return 新值 > 旧值, "数值取大"
    if isinstance(旧值, str) and isinstance(新值, str) and max(len(旧值), len(新值)) >= 120 and len(旧值) != len(新值):
        return len(新值) > len(旧值), "长文本更全"
    return _可信(新源) > _可信(旧源), "来源可信度(%d 对 %d,同分留旧)" % (_可信(新源), _可信(旧源))


def 写客观(键, 字段, 来源, es=None):
    """把客观字段并进池条目(没有则新建)。返回 {"采用":[…], "落选":[…], "新条目":bool}。
    title/date 放条目顶层,其余在 attrs;同值不动,不同值按 胜() 择优,落选/被换下的值进 x__conflicts。"""
    k = 查键(键)
    if not isinstance(字段, dict):
        raise ValueError("字段须为 dict")
    来源 = dict(来源 or {})
    if not 来源.get("by"):
        raise ValueError("来源须带 by")
    _建库()
    采用, 落选 = [], []
    批 = es is not None
    锁 = contextlib.nullcontext() if 批 else L.locked(LID)
    with 锁:
        if not 批:
            es = L.entries(LID)
        e = next((x for x in es if x.get("key") == k), None)
        新 = e is None
        if 新:
            e = {"id": L.sid("pool", k), "key": k, "kind": "papers", "title": "", "date": "", "attrs": {}}
            es.append(e)
        a = e.setdefault("attrs", {})
        prov = a.setdefault("x__prov", {})
        冲 = a.setdefault("x__conflicts", [])
        for f, v in 字段.items():
            if f in 保留 or v in 占位:
                continue
            顶 = f in ("title", "date")
            旧 = e.get(f) if 顶 else a.get(f)
            if 旧 in 占位:
                换, 理由 = True, "首值"
            elif json.dumps(旧, ensure_ascii=False, sort_keys=True) == json.dumps(v, ensure_ascii=False, sort_keys=True):
                continue
            else:
                换, 理由 = 胜(旧, (prov.get(f) or {}).get("来源"), v, 来源)
            记 = {"at": _现在(), "来源": 来源}
            if 换:
                if 旧 not in 占位:
                    冲.append({"字段": f, "采用": v, "落选": 旧, "落选来源": (prov.get(f) or {}).get("来源"), "理由": 理由, "at": 记["at"]})
                (e.__setitem__(f, v) if 顶 else a.__setitem__(f, v))
                prov[f] = 记
                采用.append(f)
            else:
                冲.append({"字段": f, "采用": 旧, "落选": v, "落选来源": 来源, "理由": 理由, "at": 记["at"]})
                落选.append(f)
        seen, 去 = set(), []
        for c in 冲:                       # 同字段同采用同落选的重复记录只留一条
            sig = json.dumps([c.get("字段"), c.get("采用"), c.get("落选"), c.get("理由")], ensure_ascii=False, sort_keys=True)
            if sig not in seen:
                seen.add(sig); 去.append(c)
        冲[:] = 去[-冲突上限:]

        if not 批 and (采用 or 落选 or 新):
            L.save(LID, es, who=str(来源.get("名") or 来源["by"]), note="论文池写客观 %s" % k)
    return {"键": k, "新条目": 新, "采用": 采用, "落选": 落选}


# 名单字段(与 论文池匹配.py 对齐):池 attrs 里的字段名
名单字段 = {
    "作者": "x_authorships",                      # [{name, affiliations, co_first?, equal_contribution?}]
    "通讯": "x_corresponding_authors_extracted",
    "共一": "x_co_first_authors",
    "共通讯": "x_co_corresponding_authors",
}


def 写名单(键, 来源, **名单):
    """写名单入口:参数名 作者/通讯/共一/共通讯,值为列表,落到对应 x_* 字段(择优同 写客观)。"""
    bad = set(名单) - set(名单字段)
    if bad:
        raise ValueError("未知名单 %s;可用 %s" % (sorted(bad), "/".join(名单字段)))
    return 写客观(键, {名单字段[n]: v for n, v in 名单.items()}, 来源)


def 回退(第几份=1):
    """恢复到倒数第 N 份备份(当前状态先被 库.save 再备份一份,可再回退)。"""
    _建库()
    备 = sorted((L.libdir(LID) / "备份").glob("条目-*.jsonl"))
    if len(备) < 第几份:
        raise ValueError("备份只有 %d 份" % len(备))
    p = 备[-第几份]
    es = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    with L.locked(LID):
        L.save(LID, es, who="回退", note="回退到 %s" % p.name)
    return {"恢复自": p.name, "条数": len(es)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("取").add_argument("键")
    w = sp.add_parser("写")
    w.add_argument("键"); w.add_argument("字段"); w.add_argument("--by", required=True)
    w.add_argument("--校验引文", action="store_true"); w.add_argument("--名", default="")
    n = sp.add_parser("名单")
    n.add_argument("键"); n.add_argument("名单JSON"); n.add_argument("--by", required=True)
    n.add_argument("--校验引文", action="store_true"); n.add_argument("--名", default="")
    sp.add_parser("回退").add_argument("第几份", nargs="?", type=int, default=1)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "取":
            r = 取(a.键)
        elif a.cmd == "写":
            r = 写客观(a.键, json.loads(a.字段), {"by": a.by, "校验引文": a.校验引文, "名": a.名})
        elif a.cmd == "名单":
            r = 写名单(a.键, {"by": a.by, "校验引文": a.校验引文, "名": a.名}, **json.loads(a.名单JSON))
        else:
            r = 回退(a.第几份)
    except (ValueError, OSError) as e:
        print("错误:", e, file=sys.stderr); return 2
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
