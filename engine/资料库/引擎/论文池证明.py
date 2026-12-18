#!/usr/bin/env python3
"""论文池证明:证明文件入池共享——键=对象键(论文池键 doi:/t:、专利号 patent:、奖项 award:、项目 project:)+文件 md5。
同对象同 md5 只存一份;各库只存指向(oss_key+md5);重复登记自动合并(记来源,不增条目)。
OSS 副本一律不删:合并时若 oss_key 不同,保留最早登记的为主指向,其余记入「其他副本」。
证明条目放在 _论文池 库(kind=proof),写入全经 库.save(备份、修改日志)。是否该入池由 证明归类.py 判,本模块不判。

用法:
  论文池证明.py 登记 <对象键> <类型> <oss_key> <md5> --by upload [--库 demo1] [--名 说明]
  论文池证明.py 取 <对象键>
"""
import contextlib, argparse, datetime, json, re, sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L
import 论文池存储 as S

LID = L.POOL_ID
_MD5 = re.compile(r"^[0-9a-f]{32}$")


def 对象键(k):
    k = str(k or "").strip()
    if ":" not in k or len(k) < 4:
        raise ValueError("对象键须形如 doi:… / t:… / patent:… / award:… / project:…")
    头, 尾 = k.split(":", 1)
    尾 = 尾.strip().lower() if 头.lower() in ("doi", "patent") else 尾.strip()
    if not 尾:
        raise ValueError("对象键为空")
    return 头.lower() + ":" + 尾


def _指向(e):
    a = e["attrs"]
    return {"对象键": a["对象键"], "类型": a["类型"], "oss_key": a["oss_key"], "md5": a["md5"],
            "其他副本": a.get("其他副本", []), "来源数": len(a.get("来源", []))}


def 登记证明(对象键_, 类型, oss_key, md5, 来源, es=None):
    """返回 {"结果": "新增"|"合并到已有", "指向": {...}}。各库只存「指向」,不再存文件副本。"""
    ok = 对象键(对象键_)
    md5 = str(md5 or "").strip().lower()
    if not _MD5.match(md5):
        raise ValueError("md5 须为 32 位十六进制")
    if not oss_key or not 类型:
        raise ValueError("类型与 oss_key 不能空")
    来源 = dict(来源 or {})
    if not 来源.get("by"):
        raise ValueError("来源须带 by")
    记 = dict(来源, at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    k = "proof:%s|%s" % (ok, md5)
    S._建库()
    批 = es is not None
    with (contextlib.nullcontext() if 批 else L.locked(LID)):
        if not 批:
            es = L.entries(LID)
        e = next((x for x in es if x.get("key") == k), None)
        if e is None:
            e = {"id": L.sid("proof", k), "key": k, "kind": "proof", "title": "%s·%s" % (ok, 类型), "date": "",
                 "attrs": {"对象键": ok, "类型": 类型, "oss_key": oss_key, "md5": md5, "来源": [记], "其他副本": []}}
            es.append(e); 结果 = "新增"
        else:
            a = e["attrs"]
            if oss_key != a["oss_key"] and oss_key not in a["其他副本"]:
                a["其他副本"].append(oss_key)
            if not any(s.get("by") == 记["by"] and s.get("库") == 记.get("库") and s.get("名") == 记.get("名") for s in a["来源"]):
                a["来源"].append(记)
            结果 = "合并到已有"
        if not 批:
            L.save(LID, es, who=str(来源.get("名") or 来源["by"]), note="登记证明 %s" % k)
    return {"结果": 结果, "指向": _指向(e)}


def 取证明(对象键_):
    """该对象下所有证明的指向列表(不同 md5 各一条)。"""
    ok = 对象键(对象键_)
    return [_指向(e) for e in S._全部() if e.get("kind") == "proof" and e["attrs"].get("对象键") == ok]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    g = sp.add_parser("登记")
    for x in ("对象键", "类型", "oss_key", "md5"):
        g.add_argument(x)
    g.add_argument("--by", required=True); g.add_argument("--库", default=""); g.add_argument("--名", default="")
    sp.add_parser("取").add_argument("对象键")
    a = ap.parse_args(argv)
    try:
        r = (登记证明(a.对象键, a.类型, a.oss_key, a.md5, {"by": a.by, "库": a.库, "名": a.名})
             if a.cmd == "登记" else 取证明(a.对象键))
    except (ValueError, OSError) as e:
        print("错误:", e, file=sys.stderr); return 2
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
