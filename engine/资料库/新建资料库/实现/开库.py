#!/usr/bin/env python3
"""开库:为确认过的候选作者建一个空资料库目录(库 id、类别.json、档案.json),不覆盖已有库,每个微信号建库数有上限。"""
import datetime, json, os, re, shutil, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(__file__))
import 定位
定位.引入引擎()
import 库 as L

模板库 = ("_模板",)      # 类别.json 的模板来源(取第一个存在的)
每号上限 = int(os.environ.get("VAULT_BUILD_LIMIT", "3"))


class 建库拒绝(Exception):
    pass


def _拼音(姓名):
    if re.search(r"[一-鿿]", 姓名):
        from pypinyin import lazy_pinyin
        return re.sub(r"[^a-z0-9]", "", "".join(lazy_pinyin(姓名)).lower())
    return re.sub(r"[^a-z0-9]", "", 姓名.lower())


def 取库id(姓名, 指定=""):
    """指定 id 必须合法且空闲(不覆盖);否则按姓名拼音,冲突加序号。"""
    if 指定:
        if not L.ID_RE.match(指定):
            raise 建库拒绝("库 id 只许字母数字下划线连字符")
        if (定位.库根() / 指定).exists():
            raise 建库拒绝("库 %s 已存在,不覆盖" % 指定)
        return 指定
    base = _拼音(姓名)[:30] or "lib"
    n, cand = 1, base
    while (定位.库根() / cand).exists():
        n += 1; cand = "%s%d" % (base, n)
    return cand


def _登记表():
    return 定位.状态() / "建库数.json"


def 建库数(wxid):
    try:
        return len(json.loads(_登记表().read_text(encoding="utf-8")).get(wxid, []))
    except (OSError, ValueError):
        return 0


def _记一笔(wxid, 库id):
    p = _登记表()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d.setdefault(wxid, []).append(库id)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def 姓名变体(中文名, 英文变体):
    出 = [中文名] if 中文名 else []
    for i, e in enumerate(英文变体):
        出.append(e)
        w = e.split()
        if i == 0 and len(w) == 2:      # 只对第一个(Given Family)写法做缩写;Family Given 不缩 → S Zhang / S. Zhang / SS Zhang(缩写只能配单位当本人证据)
            for x in ("%s %s" % (w[0][0], w[1]), "%s. %s" % (w[0][0], w[1]), "%s %s" % (w[0][0] + w[0][0], w[1])):
                出.append(x)
    return list(dict.fromkeys(x for x in 出 if x))


def 建(姓名, 单位, 候选, 英文变体, wxid="", 指定id=""):
    """候选=用户确认的那个候选(含 openalex_id、gs_id)。返回库 id。"""
    if wxid and 建库数(wxid) >= 每号上限:
        raise 建库拒绝("这个微信号已建 %d 个库,达到上限 %d" % (建库数(wxid), 每号上限))
    库id = 取库id(姓名, 指定id)
    模 = next((定位.库根() / t / "类别.json" for t in 模板库 if (定位.库根() / t / "类别.json").exists()), None)
    if not 模:
        raise 建库拒绝("找不到类别模板(现有库的 类别.json)")
    d = 定位.库根() / 库id
    d.mkdir(parents=True)
    try:
        默认类别 = [k for k in json.loads(模.read_text(encoding="utf-8")) if k.get("kind") in ("papers", "patents")]   # 初始只带 论文+专利;其它类别有数据时由 库.save 自动补
        (d / "类别.json").write_text(json.dumps(默认类别, ensure_ascii=False, indent=1), encoding="utf-8")
        (d / "条目.jsonl").write_text("", encoding="utf-8")
        档案 = {"name": 姓名, "单位": [单位], "scholar_id": 候选.get("gs_id") or "", "openalex_id": 候选.get("openalex_id") or "",
                "姓名变体": 姓名变体(姓名, 英文变体),
                "建库": {"by": wxid or "终端", "at": datetime.datetime.now().isoformat(timespec="seconds"), "来源": "新建资料库",
                       "候选": {k: 候选.get(k) for k in ("编号", "来源", "openalex_id", "gs_id", "论文数", "单位")}}}
        (d / "档案.json").write_text(json.dumps(档案, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        shutil.rmtree(d, ignore_errors=True)       # 刚建的半成品目录,清掉(不动任何已有库)
        raise
    if wxid:
        _记一笔(wxid, 库id)
    return 库id


if __name__ == "__main__":
    print(json.dumps({"取库id": 取库id(sys.argv[1])}, ensure_ascii=False))
