#!/usr/bin/env python3
"""批量入库入口:分派 开始/进度/清单/修正/入库/撤销 六个子命令到 实现/ 各件,输出给助手转述的白话;库来自 MB_VAULT、用户来自 MB_USER、压缩包只认收件目录 MB_IN 里的文件名。"""
import argparse, hashlib, importlib, importlib.util, json, os, subprocess, sys
from pathlib import Path
sys.dont_write_bytecode = True
H = Path(__file__).resolve().parent / "实现"
sys.path.insert(0, str(H))
import 定位
sys.path.insert(1, str(定位.位置("个人信息") / "实现"))  # 个人信息是另一模块,按位置表找
import 身份  # 微信侧只认上游注入的用户/库,自报不同即拒

try:
    我 = 身份.用户() or "unknown"
except 身份.拒绝 as _e:
    print(str(_e)); sys.exit(1)
默认费用上限 = 10


def _说(s):
    print(s)


def _库(a):
    try:
        lid = 身份.库((getattr(a, "库", None) or "").strip()).strip()
    except 身份.拒绝 as e:
        _说(str(e)); sys.exit(1)
    if not lid:
        _说("这位用户还没有绑定资料库(或绑了多个没点名是哪个),不能批量入库;请让用户说清要入哪个库。")
        sys.exit(1)
    return lid


def _找包(名):
    base = os.path.basename(str(名 or ""))
    if base:
        for d in (os.environ.get("MB_IN"), os.environ.get("MB_OUT")):
            if d and os.path.isfile(os.path.join(d, base)):
                return os.path.join(d, base)
    return None


def _md5(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _最近任务(库):
    """本用户在本库最近一个任务 id(按任务.json 修改时间)。"""
    import 定位
    根 = 定位.状态目录()
    候 = []
    for f in Path(根).glob("*/任务.json"):
        try:
            t = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if t.get("库") == 库 and (t.get("用户") == 我 or 我 == "unknown"):
            候.append((f.stat().st_mtime, f.parent.name))
    return max(候)[1] if 候 else None


def _取任务(a, 库):
    import 暂存
    tid = getattr(a, "任务", None) or getattr(a, "任务id", None) or _最近任务(库)
    if not tid:
        _说("还没有批量入库的任务。先把压缩包发来,再说「开始批量入库」。")
        sys.exit(1)
    try:
        t = 暂存.读任务(tid)
    except Exception:
        t = None
    if not t or t.get("库") != 库 or (我 != "unknown" and t.get("用户") not in (我, None)):
        _说("没找到任务 %s(或不是你的)。" % tid)
        sys.exit(1)
    return tid, t


def _刷新页面(库):
    if os.environ.get("LIB_PUBLISH") == "0":
        return
    try:
        import 定位
        subprocess.Popen([sys.executable, str(Path(定位.引擎()) / "发布页.py"), 库], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


def 开始(a):
    库 = _库(a)
    包 = _找包(a.文件名)
    if not 包:
        _说("在收件目录里没找到「%s」;请确认压缩包文件名与用户发来的一致。" % a.文件名)
        return 1
    import 暂存, 任务
    md5 = _md5(包)
    旧 = 暂存.已处理(库, md5)
    if 旧:
        t = 暂存.读任务(旧)
        _说("这个压缩包已经处理过(任务 %s,当前状态:%s)。没有重新跑,也不会重复入库。想看结果用「批量入库进度/清单」;想重来先撤销。" % (旧, t.get("状态")))
        return 0
    try:
        上限 = float(a.费用上限) if a.费用上限 else 默认费用上限
    except ValueError:
        _说("费用上限要写数字(元)。")
        return 1
    tid = 任务.启动(库, 我, 包, a.密码 or None, 上限)
    _说("已开始处理压缩包「%s」(任务 %s),后台运行,通常几分钟;模型费用上限 %s 元。处理完会微信通知待确认清单,期间可问进度。" % (
        os.path.basename(包), tid, 上限))
    return 0


def 进度(a):
    库 = _库(a)
    tid, t = _取任务(a, 库)
    p = t.get("进度") or {}
    行 = ["任务 %s:%s,步骤:%s" % (tid, t.get("状态"), t.get("步骤") or "-"),
          "已处理 %s / %s,已花 %s 元(上限 %s 元)" % (p.get("已处理", 0), p.get("总数", "?"), t.get("费用", 0), t.get("费用上限", "-"))]
    if t.get("状态") == "需密码":
        行.append("压缩包加密,需要用户给密码;我不会猜。拿到后用 开始 带密码重新处理。")
    if t.get("报告"):
        行.append(str(t["报告"]))
    _说("\n".join(行))
    return 0


def 清单(a):
    库 = _库(a)
    tid, t = _取任务(a, 库)
    import 暂存
    _说(暂存.清单文本(tid))
    return 0


def 修正(a):
    库 = _库(a)
    tid, t = _取任务(a, 库)
    if t.get("状态") != "待确认":
        _说("任务 %s 当前是「%s」,只有「待确认」阶段能修正。" % (tid, t.get("状态")))
        return 1
    if "=" not in a.改:
        _说("改法写成 字段=值,如 类别=awards 或 标题=某某奖。")
        return 1
    字段, 值 = a.改.split("=", 1)
    import 暂存
    r = 暂存.修正(tid, int(a.序号), 字段.strip(), 值.strip())
    _说("已改第 %s 条的「%s」。%s" % (a.序号, 字段.strip(), r if isinstance(r, str) else "可再看清单确认。"))
    return 0


def 入库(a):
    库 = _库(a)
    tid, t = _取任务(a, 库)
    if t.get("状态") != "待确认" and not (t.get("状态") == "已入库" and t.get("未写成")):      # 上次有没写成的可重试
        _说("任务 %s 当前是「%s」,%s" % (tid, t.get("状态"), "已经入过库了,不会重复写。" if t.get("状态") == "已入库" else "还不能入库。"))
        return 1
    序号 = None
    if a.序号:
        try:
            序号 = [int(x) for x in a.序号.replace(",", ",").split(",") if x.strip()]
        except ValueError:
            _说("序号写成 1,2,5 这样。")
            return 1
    import 写入, 暂存
    r = 写入.入库(tid, 序号)
    if r.get("error"):
        _说(r["error"])
        return 1
    新, 补, 跳, 败 = r["写入"], r["补证明"], r["跳过"], r["失败"]
    if 新 or 补:
        _刷新页面(库)
    if 败:
        明细 = ";".join("第%s条 %s:%s" % (x["序号"], x.get("文件") or "", x["原因"]) for x in 败[:5]) + ("…" if len(败) > 5 else "")
        _说("入库没做完:新增 %d 条,补证明 %d 条,跳过 %d 条,失败 %d 条(%s)。失败的没进库,可再说一次「入库」重试%s。%s" % (
            len(新), len(补), len(跳), len(败), 明细, ";程序错误重试多半无用,要报修" if any(x.get("程序错误") for x in 败) else "",
            "已写的批次号 %s,可说「撤销这批」整批还原。" % r.get("批次号") if 新 or 补 else "库没有变化。") + 写入.私有说明(新 + 补))
        return 1
    if not 新 and not 补:
        _说("没有可入库的条目(跳过 %d 条),库没有变化。" % len(跳))
        return 0
    _说("已入库:新增 %d 条,补证明 %d 条,跳过 %d 条;批次号 %s。录错了可以说「撤销这批」整批还原。" % (
        len(新), len(补), len(跳), r.get("批次号")) + 写入.私有说明(新 + 补))
    return 0


def 撤销(a):
    库 = _库(a)
    tid, t = _取任务(a, 库)
    if t.get("状态") != "已入库":
        _说("任务 %s 当前是「%s」,%s" % (tid, t.get("状态"), "已经撤销过了。" if t.get("状态") == "已撤销" else "没有入过库,无需撤销。"))
        return 1
    import 写入, 暂存
    r = 写入.撤销批次(tid)
    if r.get("error"):
        _说(r["error"])
        return 1
    _刷新页面(库)
    if not r.get("ok"):
        未 = r.get("未还原") or []
        _说("这批没撤完:还原 %s 条,%d 条没还原(%s)。任务仍算已入库,处理后可再说一次「撤销」。" % (
            r.get("还原条数"), len(未), ";".join("%s:%s" % (x.get("标题") or x.get("编号"), x.get("原因")) for x in 未[:5]) + ("…" if len(未) > 5 else "")))
        return 1
    _说("已整批撤销(批次 %s),还原 %s 条,%s" % (t.get("批次号"), r.get("还原条数"),
        "库回到入库前的样子。" if r.get("字节一致") else "入库后库里另有改动,其他改动保留。"))
    return 0


# 子命令 → 依赖的 (模块, 函数名),--check 用
依赖 = {"定位": ["状态目录", "引擎"], "暂存": ["已处理", "读任务", "写任务", "清单文本", "修正"],
        "任务": ["启动"], "写入": ["入库", "撤销批次"]}


def 自测():
    """入口自身离线自测:六个子命令齐、空串参数当未给、定位可用;各件缺失只作提示(不拦)。"""
    子 = [开始, 进度, 清单, 修正, 入库, 撤销]
    问题 = []
    if not all(callable(f) for f in 子):
        问题.append("子命令不全")
    p = _解析器()
    for argv in (["开始", "x.zip", "--密码=", "--库="], ["进度", "", "--任务="], ["清单"], ["修正", "1", "类别=awards", "--任务="],
                 ["入库", "--序号=", "--任务="], ["撤销", ""]):
        try:
            p.parse_args(argv)
        except SystemExit:
            问题.append("解析失败:" + " ".join(argv))
    try:
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            os.environ["ZLK_STATE"] = t
            import 定位
            定位.状态目录("selftest")
    except Exception as e:
        问题.append("定位不可用:%s" % type(e).__name__)
    缺 = [m for m in 依赖 if importlib.util.find_spec(m) is None]
    ok = not 问题
    print(json.dumps({"ok": ok, "问题": 问题, "各件缺": 缺, "note": "批量入库入口在位:六个子命令齐,空串参数当未给(离线自测,临时目录,不碰真库)"}, ensure_ascii=False))
    return 0 if ok else 1


def _解析器():
    p = argparse.ArgumentParser(prog="批量入库")
    s = p.add_subparsers(dest="cmd", required=True)
    x = s.add_parser("开始"); x.add_argument("文件名"); x.add_argument("--密码"); x.add_argument("--库"); x.add_argument("--费用上限")
    for n in ("进度", "清单", "撤销"):
        x = s.add_parser(n); x.add_argument("任务id", nargs="?"); x.add_argument("--任务"); x.add_argument("--库")
    x = s.add_parser("修正"); x.add_argument("序号"); x.add_argument("改"); x.add_argument("--任务"); x.add_argument("--库")
    x = s.add_parser("入库"); x.add_argument("--序号"); x.add_argument("--任务"); x.add_argument("--库")
    return p


def main():
    if "--check" in sys.argv[1:]:
        return 自测()
    p = _解析器()
    a = p.parse_args()
    return {"开始": 开始, "进度": 进度, "清单": 清单, "修正": 修正, "入库": 入库, "撤销": 撤销}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main() or 0)
