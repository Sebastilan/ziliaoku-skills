#!/usr/bin/env python3
"""新建资料库入口:分派 找(候选)/建(确认后后台建库)/状态/专利(列候选)/专利确认 五个子命令,输出给助手转述的白话;候选按调用者隔离,没确认不建库。"""
import argparse, json, os, sys, time
from pathlib import Path
sys.dont_write_bytecode = True
H = Path(__file__).resolve().parent / "实现"
sys.path.insert(0, str(H))
import 定位
sys.path.append(str(定位.位置("个人信息") / "实现"))   # 个人信息是另一模块,按位置表找
import 身份

我 = ""          # 微信号:main 里经 身份.用户() 取(调用链上只认上游注入的,自设不同拒;终端为空)
候选有效 = 7200


def _候选文件():
    d = 定位.状态() / "候选"
    d.mkdir(exist_ok=True)
    return d / ("%s.json" % (我 or "终端"))


def _说(s):
    print(s)


def 找(a):
    import 候选作者
    r = 候选作者.找候选(a.姓名, a.单位, a.英文名 or "")
    r["时间"] = time.time()
    _候选文件().write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    if not r["候选"]:
        _说("没找到叫「%s」、在「%s」的作者(试过写法:%s)。可以让用户补英文名拼写或换个单位写法再找。" % (a.姓名, a.单位, "、".join(r["变体"])))
        return 0
    _说("找到 %d 位候选(试过写法:%s)。同名的人可能不止一个,请用户对着单位、论文数和代表论文核对,回复「第N个」确认;没确认前不会建任何库。\n" % (len(r["候选"]), "、".join(r["变体"])))
    for c in r["候选"]:
        行 = ["第%d个:%s" % (c["编号"], c["姓名"])]
        if c["来源"] == "openalex":
            行.append("单位:%s%s" % ("、".join(c["单位"]) or "未知", "" if c["单位相符"] else "(和你说的单位不一致,注意)"))
            行.append("论文 %s 篇,h 指数 %s,被引 %s" % (c["论文数"], c["h指数"], c["被引"]))
            if c["代表论文"]:
                行.append("代表论文:" + ";".join(c["代表论文"]))
        else:
            行.append("只在谷歌学术找到主页,没有对应的 OpenAlex 作者;摘要:%s" % c.get("摘要", ""))
        行.append("谷歌学术主页:%s" % (c["gs_url"] or "未找到"))
        _说("\n   ".join(行))
    return 0


def _载候选():
    try:
        r = json.loads(_候选文件().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return r if time.time() - r.get("时间", 0) < 候选有效 else None


def 建(a):
    import 开库, 建库任务
    r = _载候选()
    if not r:
        _说("没有待确认的候选(或已超过 2 小时)。请先按姓名+单位「找」一次,让用户确认后再建。")
        return 1
    if not a.编号 and len(r["候选"]) == 1:
        a.编号 = str(r["候选"][0]["编号"])
    if not a.编号:
        _说("有 %d 位候选,请用户回复「第N个」后带上编号再建。" % len(r["候选"]))
        return 1
    c = next((x for x in r["候选"] if str(x["编号"]) == str(a.编号).strip()), None)
    if not c:
        _说("没有第 %s 个候选。" % a.编号)
        return 1
    if 我:
        for f in (定位.状态() / "任务").glob("*.json") if (定位.状态() / "任务").exists() else []:
            t = json.loads(f.read_text(encoding="utf-8"))
            if t.get("wxid") == 我 and t.get("状态") in ("排队", "运行中"):
                _说("你已有一个库在建(%s),等它建完再建下一个。" % t["库"])
                return 1
    try:
        库id = 开库.建(r["姓名"], r["单位"], c, r["变体"], wxid=我, 指定id=a.库id or "")
    except 开库.建库拒绝 as e:
        _说("没建:%s" % e)
        return 1
    建库任务.新任务(库id, r["姓名"], r["单位"], c, 我, float(a.费用上限) if a.费用上限 else None)
    方式 = 建库任务.启动(库id)
    _说("已开始建库「%s」(库 id:%s,后台%s运行,通常几分钟到几十分钟)。建好会微信通知;随时可问进度。补全原文的模型费用上限 %s 元。" % (
        r["姓名"], 库id, 方式, a.费用上限 or 建库任务.默认费用上限))
    return 0


def _任务们():
    import 建库任务
    d = 定位.状态() / "任务"
    出 = []
    for f in sorted(d.glob("*.json")) if d.exists() else []:
        t = json.loads(f.read_text(encoding="utf-8"))
        if not 我 or t.get("wxid") == 我:
            出.append(t)
    return 出


def 状态(a):
    ts = [t for t in _任务们() if not a.库id or t["库"] == a.库id]
    if not ts:
        _说("没有建库任务。")
        return 0
    for t in ts:
        行 = ["库 %s(%s):%s" % (t["库"], t["姓名"], t["状态"])]
        if t["状态"] == "运行中":
            行.append("当前步骤:%s(已完成 %d 步)" % (t.get("当前"), sum(1 for s in t["步骤"] if s["状态"] == "完成")))
        s = t.get("统计") or {}
        if s.get("论文数") is not None:
            行.append("论文 %s 篇(复用 %s、新做 %s),有原文 %s、待原文 %s;一作 %s、通讯 %s" % (
                s.get("论文数"), s.get("复用"), s.get("同步论文新增") or 0, s.get("有原文数"), s.get("待原文"), s.get("一作"), s.get("通讯")))
        if t.get("链接"):
            行.append("页面:" + t["链接"])
        if t.get("失败原因"):
            行.append("失败原因:" + t["失败原因"])
        行 += t.get("说明", [])
        if t.get("专利候选"):
            行.append("专利候选 %d 件,待用户确认(调 专利)" % len(t["专利候选"]))
        _说("\n".join(行))
    return 0


def _取任务(库id):
    import 建库任务
    t = 建库任务.读(库id)
    if not t or (我 and t.get("wxid") != 我):
        _说("没有你的建库任务「%s」。" % 库id)
        return None
    return t


def 专利(a):
    import 建库任务, 候选专利
    t = _取任务(a.库id)
    if not t:
        return 1
    if not t.get("专利候选"):
        try:
            t["专利候选"] = 候选专利.找候选(t["姓名"], t["单位"], (t.get("候选") or {}).get("单位") or ())["候选"]
            建库任务.存(t)
        except Exception as e:
            _说("专利候选暂时取不到(%s)。过一会儿再试。" % str(e)[:120])
            return 1
    ps = t["专利候选"]
    if not ps:
        _说("没找到「%s」在「%s」名下的专利。" % (t["姓名"], t["单位"]))
        return 0
    _说("共 %d 件候选专利(来源:谷歌专利),已先放进库里并标「待用户确认」,请用户逐件确认。回复要写入的编号(如「1,3,5」)或「全部校验通过的」:" % len(ps))
    import 专利合并
    for p in ps:
        规整 = 专利合并._本单位(p["申请人"], t["单位"], (t.get("候选") or {}).get("单位") or ())
        _说("第%d件:%s｜申请号 %s｜公开号 %s｜申请日 %s｜发明人 %s(本人排第 %s)｜申请人 %s｜%s%s" % (
            p["编号"], p["标题"], p["申请号"], "/".join(p["公开号们"]), p["申请日"], "、".join(p["发明人"]), p["本人排名"] or "?",
            "、".join(规整 or p["申请人"]), p["链接"], "" if p["校验通过"] else "｜校验不通过:" + ";".join(p["不通过原因"])))
    return 0


def 专利确认(a):
    import 专利落库
    t = _取任务(a.库id)
    if not t:
        return 1
    ps = t.get("专利候选") or []
    if a.编号.startswith("全部"):
        选 = [p for p in ps if p["校验通过"]]
    else:
        要 = {int(x) for x in a.编号.replace("，", ",").split(",") if x.strip().isdigit()}
        选 = [p for p in ps if p["编号"] in 要]
    if not 选:
        _说("没选中任何专利候选。")
        return 1
    r = 专利落库.写入(a.库id, 选, t["单位"], 我)
    try:
        import 交付
        交付.发布(a.库id)
    except Exception as e:
        r["页面刷新失败"] = str(e)[:100]
    _说("已确认 %d 件专利(原「待用户确认」改标「谷歌专利·用户确认」),新写入 %d,已有跳过 %d,拒绝 %d(校验不通过不写)。%s" % (
        len(r["已确认"]), len(r["写入"]), len(r["已有跳过"]), len(r["拒绝"]), "页面已刷新:" + (t.get("链接") or "") if "页面刷新失败" not in r else "页面刷新失败,稍后再发布"))
    return 0


def 运行(a):
    import 建库任务
    t = 建库任务.运行(a.库id)
    print(json.dumps({"库": t["库"], "状态": t["状态"]}, ensure_ascii=False))
    return 0


def 自测():
    import 开库
    ok = True
    import 交付 as _交
    for 名, v in (("建库人绑owner", '"owner"' in open(_交.__file__, encoding="utf-8").read() and '"editor", list_vaults' not in open(_交.__file__, encoding="utf-8").read().split("_子 =")[1].split("def 开通")[0]),
                  ("建的编号可省", sp_ok()),
                  ("拼音库id", 开库.取库id("张三") in ("zhangsan",) or 开库.取库id("张三").startswith("zhangsan")),
                  ("非法id拒收", _拒(lambda: 开库.取库id("x", "a b"))),
                  ("已有库不覆盖", _拒(lambda: 开库.取库id("x", "demo1") if (定位.库根() / "demo1").exists() else (_ for _ in ()).throw(开库.建库拒绝("skip")))),
                  ("变体不缩Family-Given", "Z San" not in 开库.姓名变体("张三", ["San Zhang", "Zhang San"]))):
        print(("✓ " if v else "✗ ") + 名); ok = ok and v
    print(json.dumps({"ok": ok}))
    return 0 if ok else 1


def sp_ok():
    import inspect
    return 'nargs="?"' in inspect.getsource(main).split('add_parser("建")')[1].split("\n")[0]


def _拒(f):
    import 开库
    try:
        f()
    except 开库.建库拒绝:
        return True
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("找"); p.add_argument("姓名"); p.add_argument("单位"); p.add_argument("--英文名", default="")
    p = sp.add_parser("建"); p.add_argument("编号", nargs="?", default=""); p.add_argument("--库id", default=""); p.add_argument("--费用上限", default="")
    p = sp.add_parser("状态"); p.add_argument("--库id", default="")
    p = sp.add_parser("专利"); p.add_argument("库id")
    p = sp.add_parser("专利确认"); p.add_argument("库id"); p.add_argument("编号")
    p = sp.add_parser("_运行"); p.add_argument("库id")
    sp.add_parser("--check")
    if len(sys.argv) > 1 and sys.argv[1] == "--check":
        return 自测()
    a = ap.parse_args()
    global 我
    try:
        我 = 身份.用户()
    except 身份.拒绝 as e:
        print("不能这样用:%s" % e)
        return 1
    return {"找": 找, "建": 建, "状态": 状态, "专利": 专利, "专利确认": 专利确认, "_运行": 运行}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
