"""基金号:唯一的编号归一/拆分函数,及按基金号查论文、论文↔项目关联(现算只读);另有 回填项目编号:把项目 x_full_text 里拆得准的编号写进 project_no+溯源(默认试算,幂等)。"""
import re
import unicodedata

_前缀 = re.compile(r"^\s*(?:grants?|number|no\b)\s*[.:：]?\s*(?:no\b\s*[.:：]?\s*|number\s*[.:：]?\s*)?", re.I)
_括注 = re.compile(r"[(\[【][^()\[\]【】\d]*[)\]】]")        # 不含数字的括注;(2025) 这类含数字的括号是编号一部分
_尾注 = re.compile(r"(?:结项|结题|验收)编号\s*$")
_分隔 = re.compile(r"[,;、/]+|\s+|\band\b|和|及", re.I)
_全文号 = re.compile(
    r"\b(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9]{2,}(?:-[A-Za-z0-9]+){1,4}\b"   # BDIC-2023-A-007
    r"|\b(?=[A-Za-z0-9]*[A-Za-z])(?=(?:[A-Za-z0-9]*\d){3})[A-Za-z0-9]{6,}\b"                  # 23IRTSTHN010 / 2021M692920
    r"|\b\d{6,}\b")                                                                            # 纯数字 >=6 位


def _串(x):
    if isinstance(x, bool) or x is None:
        return ""
    if isinstance(x, float) and x == int(x):
        x = int(x)
    return str(x)


def 规整(串):
    """NFKC + 去首尾空白(显示形,保留连字符与大小写,供入库存储)。"""
    return unicodedata.normalize("NFKC", _串(串)).strip()


def 归一(串):
    """比较键:规整 → 去 No./Grant/Number 前缀 → 去全部空白与 - – — _ → 大写。"""
    s = 规整(串)
    while True:
        t = _前缀.sub("", s, count=1)
        if t == s:
            break
        s = t
    return re.sub(r"[\s\-–—_]+", "", s).upper()


def 拆分(串或数):
    """一串/一个数/一个列表 → [原号];按 , ， ; ； 、 / 空白 与 and/和/及 拆,去无数字括注与「结项编号」类后缀,只留含数字的片段,保序按归一键去重。"""
    if isinstance(串或数, (list, tuple)):
        原 = [x for v in 串或数 for x in 拆分(v)]
    else:
        s = _括注.sub(" ", 规整(串或数))
        原 = []
        for 片 in _分隔.split(s):
            片 = _前缀.sub("", _尾注.sub("", 片), count=1).strip(" .,:;，；。")
            if 片 and re.search(r"\d", 片):
                原.append(片)
    出, 见 = [], set()
    for x in 原:
        k = 归一(x)
        if k and k not in 见:
            见.add(k)
            出.append(x)
    return 出


def _全文派生(文):
    if not isinstance(文, str) or re.match(r"\s*https?://", 文):
        return []
    return 拆分([m.group(0) for m in _全文号.finditer(unicodedata.normalize("NFKC", 文))])


def 项目编号们(项目条目):
    """项目条目 → [原号]:attrs.project_no 优先;无则从 attrs.x_full_text 派生(只读,不回写)。"""
    a = (项目条目 or {}).get("attrs") or {}
    号 = 拆分(a.get("project_no"))
    return 号 or _全文派生(a.get("x_full_text"))


def 论文基金号们(论文条目):
    """论文条目 → [原号]:x_grant_codes 里 str 项,及 dict 项的 code/award_id/id。"""
    a = (论文条目 or {}).get("attrs") or {}
    出 = []
    for x in a.get("x_grant_codes") or []:
        if isinstance(x, dict):
            x = next((x[k] for k in ("code", "award_id", "id") if x.get(k)), None)
        if isinstance(x, (str, int)) and 规整(x):
            出.append(规整(x))
    return 出


def _键集(号们):
    return {k for k in (归一(x) for x in 号们) if k}


def _条目(lib, kind):
    import 库 as L
    return [e for e in L.entries(lib) if e.get("kind") == kind and not (e.get("deleted") or e.get("待核"))]


def 按基金号查论文(lib, 编号):
    """编号(可含多个)先拆分再归一,与论文侧归一键匹配,多编号取并集 → [论文id],保序去重。"""
    键 = _键集(拆分(编号))
    return [e["id"] for e in _条目(lib, "papers") if 键 & _键集(论文基金号们(e))]


def 论文关联项目(lib, 论文id):
    """论文基金号 ∩ 项目编号们 → [项目id]。"""
    论 = next((e for e in _条目(lib, "papers") if e["id"] == 论文id), None)
    键 = _键集(论文基金号们(论)) if 论 else set()
    return [p["id"] for p in _条目(lib, "projects") if 键 & _键集(项目编号们(p))]


def 项目关联论文(lib, 项目id):
    """项目编号们 ∩ 论文基金号 → [论文id](论文关联项目的反向)。"""
    项 = next((e for e in _条目(lib, "projects") if e["id"] == 项目id), None)
    键 = _键集(项目编号们(项)) if 项 else set()
    return [e["id"] for e in _条目(lib, "papers") if 键 & _键集(论文基金号们(e))]


_片界 = re.compile(r"[,，;；。、\s（）()【】\[\]:：]+")
_标签 = re.compile(r"^(?:项目批准号|批准号|项目编号|项目号|计划编号|立项编号|立项号|合同编号|课题编号|编号|grant\s*no\.?)[:：]?", re.I)
_日期8 = re.compile(r"^(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$")


def 全文候选(文):
    """x_full_text → [编号]:逐片(去标签前缀)须整片是编号形态且非 8 位日期,按归一键去重保序。"""
    if not isinstance(文, str) or re.match(r"\s*https?://", 文):
        return []
    候, 见 = [], set()
    for 片 in _片界.split(unicodedata.normalize("NFKC", 文)):
        片 = _标签.sub("", 片).strip(" .")
        if 片 and _全文号.fullmatch(片) and not _日期8.match(片) and 归一(片) not in 见:
            见.add(归一(片)); 候.append(片)
    return 候


def 回填项目编号(lib, 写=False):
    """项目条目 project_no 为空且 x_full_text 恰拆出一个编号 → 拆出;0 个='无候选'、多个='多候选'留空;已有 project_no 不动。
    返回 {'库','试算','拆出':[{id,title,project_no,ev,候选}],'留空':[{id,原因,候选}],'已有':n}。
    写=True:设 attrs.project_no、attrs.x__prov['project_no']={src:导入原文整行,at,ev,note}、edits 追加一条,按库锁 库写-<库> 内 L.save 一次;幂等(再跑全为已有)。"""
    import datetime
    import 库 as L
    出 = {"库": lib, "试算": not 写, "拆出": [], "留空": [], "已有": 0}
    for e in _条目(lib, "projects"):
        a = e.get("attrs") or {}
        if 规整(a.get("project_no")):
            出["已有"] += 1; continue
        候 = 全文候选(a.get("x_full_text"))
        if len(候) == 1:
            出["拆出"].append({"id": e["id"], "title": a.get("title") or e.get("title"), "project_no": 候[0], "ev": a.get("x_full_text"), "候选": 候})
        else:
            出["留空"].append({"id": e["id"], "原因": "无候选" if not 候 else "多候选", "候选": 候})
    if 写 and 出["拆出"]:
        import 同步论文 as S
        with S.进程锁("库写-" + lib), L.locked(lib):
            es = L.entries(lib); 改 = {x["id"]: x for x in 出["拆出"]}; 今 = datetime.date.today().isoformat()
            for e in es:
                x = 改.get(e["id"])
                if not x or e.get("kind") != "projects" or 规整((e.get("attrs") or {}).get("project_no")):
                    continue
                a = e.setdefault("attrs", {}); a["project_no"] = x["project_no"]
                pv = a["x__prov"] if isinstance(a.get("x__prov"), dict) else {}
                pv["project_no"] = {"src": "导入原文整行", "at": 今, "ev": x["ev"], "note": "从 x_full_text 拆出"}
                a["x__prov"] = pv
                e.setdefault("edits", []).append({"at": 今, "by": "基金号", "why": "回填 project_no"})
            L.save(lib, es)
    return 出


if __name__ == "__main__":
    import argparse, sys
    sys.dont_write_bytecode = True
    ap = argparse.ArgumentParser(description="回填项目编号:从 x_full_text 拆编号写 project_no+溯源;默认试算,--写 1 才落盘")
    ap.add_argument("--库", required=True, help="库 id,逗号分隔多个"); ap.add_argument("--写", default="0")
    a = ap.parse_args(); 写 = a.写 not in ("0", "", "false")
    for lib in [x for x in a.库.split(",") if x]:
        r = 回填项目编号(lib, 写=写)
        print("%s %s: 拆出 %d · 留空 %d · 已有 %d" % (lib, "已写" if 写 else "试算", len(r["拆出"]), len(r["留空"]), r["已有"]))
        for x in r["拆出"]: print("  拆出", x["id"], x["project_no"])
        for x in r["留空"]: print("  留空", x["id"], x["原因"], "|".join(x["候选"]))
