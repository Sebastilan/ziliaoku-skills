#!/usr/bin/env python3
"""建库任务:后台独立进程里按步跑完一个新库——论文来源→池复用→同步论文→补全原文→同步角色→三方评价登记→专利候选→发布+开通→微信通知;
每步落进度文件,费用有上限,失败显性不假装成功。启动(库id)=另起后台单元(不挂调用者的终端/对话),运行(库id)=真正干活。"""
import datetime, json, os, subprocess, sys, tempfile, time
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(__file__))
import 定位
定位.引入引擎()
import 库 as L
import 候选专利, 池复用, 论文来源, 三方登记, 交付, 专利合并

默认费用上限 = float(os.environ.get("VAULT_BUILD_COST_CAP", "10"))     # 元,补全原文的模型费用


def 任务文件(库id):
    d = 定位.状态() / "任务"
    d.mkdir(exist_ok=True)
    return d / ("%s.json" % 库id)


def 读(库id):
    try:
        return json.loads(任务文件(库id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def 存(t):
    p = 任务文件(t["库"])
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(t, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def 新任务(库id, 姓名, 单位, 候选, wxid, 上限=None):
    t = {"库": 库id, "姓名": 姓名, "单位": 单位, "候选": 候选, "wxid": wxid, "状态": "排队", "费用上限": 上限 or 默认费用上限,
         "创建": time.strftime("%Y-%m-%dT%H:%M:%S"), "步骤": [], "统计": {}, "说明": []}
    存(t)
    return t


def 启动(库id):
    """另起后台单元跑 运行(库id);systemd --user 不可用时退回脱离会话的子进程。返回启动方式。"""
    入口 = Path(__file__).resolve().parent.parent / "入口.py"
    日志 = 定位.状态() / "任务" / ("%s.log" % 库id)
    命令 = [sys.executable, "-B", str(入口), "_运行", 库id]
    环 = [k for k in ("ZLK_ROOT", "ZLK_DATA", "LIB_ROOT", "PATH", "HOME", "GLUE_CODES_FILE", "GLUE_BINDINGS_FILE", "NEWLIB_NO_SEND", "NEWLIB_SEND_LOG") if os.environ.get(k)]
    try:
        r = subprocess.run(["systemd-run", "--user", "--collect", "--quiet", "--unit=建库-%s-%d" % (库id, int(time.time()))]
                           + ["--setenv=%s=%s" % (k, os.environ[k]) for k in 环] + ["--property=StandardOutput=append:%s" % 日志, "--property=StandardError=append:%s" % 日志]
                           + 命令, capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            return "systemd 单元"
    except (OSError, subprocess.SubprocessError):
        pass
    subprocess.Popen(命令, stdout=open(日志, "a"), stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
    return "脱离会话子进程"


def _跑(t, 名, 命令, 超时=7200):
    """跑一个外部步骤命令,记进度;返回 (rc, stdout)。"""
    s = {"名": 名, "状态": "运行中", "开始": time.strftime("%H:%M:%S")}
    t["步骤"].append(s); t["当前"] = 名; 存(t)
    r = subprocess.run(命令, capture_output=True, text=True, timeout=超时, env=dict(os.environ, LIB_ROOT=str(定位.库根())))
    s.update(状态="完成" if r.returncode == 0 else "失败", 结束=time.strftime("%H:%M:%S"), rc=r.returncode)
    if r.returncode != 0:
        s["错误"] = (r.stderr or r.stdout)[-400:]
    存(t)
    return r.returncode, r.stdout


def _步(t, 名, 函数):
    """跑一个进程内步骤;异常记入步骤并向上抛。"""
    s = {"名": 名, "状态": "运行中", "开始": time.strftime("%H:%M:%S")}
    t["步骤"].append(s); t["当前"] = 名; 存(t)
    try:
        r = 函数()
        s.update(状态="完成", 结束=time.strftime("%H:%M:%S"))
        存(t)
        return r
    except Exception as e:
        s.update(状态="失败", 结束=time.strftime("%H:%M:%S"), 错误=str(e)[:400])
        存(t)
        raise


def 统计库(库id):
    es = [e for e in L.entries(库id) if e.get("kind") == "papers"]
    有原文 = sum(1 for e in es if (e.get("attrs") or {}).get("x_pdf_oss_key") or (e.get("attrs") or {}).get("fulltext"))
    角色 = {"一作": 0, "通讯": 0}
    for e in es:
        r = (e.get("attrs") or {}).get("role") or []
        角色["一作"] += "first" in r; 角色["通讯"] += "corresponding" in r
    return {"论文数": len(es), "有原文数": 有原文, "待原文": len(es) - 有原文, **角色}


def 运行(库id):
    t0 = time.time()
    t = 读(库id)
    t.update(状态="运行中", 开始=time.strftime("%Y-%m-%dT%H:%M:%S"))
    存(t)
    候选, 姓名, 单位, wxid = t["候选"], t["姓名"], t["单位"], t.get("wxid") or ""
    py, E = sys.executable, 定位.引擎()
    try:
        行, 说 = _步(t, "取论文来源", lambda: 论文来源.取(候选.get("openalex_id"), 候选.get("gs_id"), 姓名))
        t["说明"] += 说
        if not 行:
            t["说明"].append("没找到论文(OpenAlex/谷歌学术都空):不建论文,只建专利/空库;有论文后可再同步。")
            t["统计"].update(论文数=0, 有原文数=0, 待原文=0, 一作=0, 通讯=0, 复用=0, 同步论文新增=0)
        else:
            f = tempfile.mktemp(suffix=".json", prefix="建库论文-")
            Path(f).write_text(json.dumps({"papers": 行}, ensure_ascii=False), encoding="utf-8")
            池 = _步(t, "池复用", lambda: 池复用.复用(库id, 行, 写=True))
            t["统计"].update(复用=len(池["复用"]), 复用来源={x["源库"] for x in 池["复用"]} and sorted({x["源库"] for x in 池["复用"]}), 未命中=len(池["未命中"]))
            t["统计"]["复用来源"] = sorted({x["源库"] for x in 池["复用"]})
            存(t)
            sj = tempfile.mktemp(suffix=".json", prefix="同步摘要-")
            rc, _ = _跑(t, "同步论文(新增/个人记录)", [py, "-B", str(E / "同步论文.py"), "--gs", f, "--库", 库id, "--写", "1", "--摘要", sj])
            if rc != 0:
                raise RuntimeError("同步论文失败,见步骤错误")
            try:
                s = json.loads(Path(sj).read_text(encoding="utf-8"))
                s = s[0] if isinstance(s, list) else s
                t["统计"]["同步论文新增"] = s.get("新增")
            except (OSError, ValueError):
                pass
            bj = tempfile.mktemp(suffix=".json", prefix="补全摘要-")
            rc, out = _跑(t, "补全原文", [py, "-B", str(E / "补全原文.py"), "--库", 库id, "--提取", "llm", "--库费用上限", str(t["费用上限"]), "--写", "1", "--json", bj])
            try:
                b = json.loads(Path(bj).read_text(encoding="utf-8"))["摘要"][0]
                t["统计"].update(补全选中=b.get("选中"), 补全费用=b.get("llm费用"), 费用超限=b.get("费用超限"), 补全待人工=b.get("待人工"), 取不到原文=b.get("取不到原文"))
                if b.get("费用超限"):
                    t["说明"].append("补全原文费用达上限 %s 元,后续篇停止,已做部分已保存" % t["费用上限"])
            except (OSError, ValueError, KeyError, IndexError):
                if rc != 0:
                    raise RuntimeError("补全原文失败,见步骤错误")
            _跑(t, "同步角色", [py, "-B", str(E / "同步角色.py"), "--库", 库id, "--写"])
            t["统计"].update(统计库(库id))
            t["统计"]["三方评价登记"] = _步(t, "三方评价登记", lambda: 三方登记.登记(库id))
        存(t)
        try:
            ps = _步(t, "专利候选", lambda: 候选专利.找候选(姓名, 单位, (候选 or {}).get("单位") or ()))["候选"]
            t["专利候选"] = ps
            t["统计"]["专利候选数"] = len(ps); t["统计"]["专利校验通过"] = sum(1 for p in ps if p["校验通过"])
            t["统计"]["专利合并"] = _步(t, "专利合并写入", lambda: {k: (len(v) if isinstance(v, list) else v) for k, v in 专利合并.合并(库id, {"候选": ps}, 写=True).items()})
        except Exception as e:
            t["专利候选"] = []
            t["说明"].append("专利候选没取到(Google Patents 限流/不通):%s;稍后调 专利候选 重试" % str(e)[:100])
        t["链接"] = _步(t, "发布页面", lambda: 交付.发布(库id))
        t["交付"] = _步(t, "开通", lambda: 交付.开通(库id, wxid, "新建资料库·%s" % 姓名))
        t["状态"] = "完成待专利确认" if t.get("专利候选") else "完成"
    except Exception as e:
        t["状态"] = "失败"
        t["失败原因"] = str(e)[:400]
    t["耗时秒"] = round(time.time() - t0)
    t["结束"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    存(t)
    通知(t)
    return t


def 通知(t):
    if not t.get("wxid"):
        return False
    s = t["统计"]
    if t["状态"] == "失败":
        文 = "「%s」的资料库没建成:%s。已做的步骤保留,可让我重试。" % (t["姓名"], t.get("失败原因", ""))
    else:
        文 = "「%s」的资料库建好了:论文 %s 篇(复用已有 %s 篇、新做 %s 篇),有原文 %s 篇、待原文 %s 篇。页面:%s" % (
            t["姓名"], s.get("论文数"), s.get("复用"), s.get("同步论文新增") or 0, s.get("有原文数"), s.get("待原文"), t.get("链接", ""))
        if t.get("专利候选"):
            文 += "\n另外按发明人+单位在谷歌专利找到 %d 件可能是你的专利,已先放进库里并标「待用户确认」,请回复我「看专利候选」逐件核对。" % len(t["专利候选"])
        文 += "\n奖项、项目、荣誉没法自动查,有证书或照片直接发我入库。"
    return 交付.通知(t["wxid"], 文)
