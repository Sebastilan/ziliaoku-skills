"""定位:给新建资料库各件找到资料库引擎目录、状态目录、库根、外部命令(只回答「在哪」,不做事)。"""
import json, os, shutil, sys
from pathlib import Path
sys.dont_write_bytecode = True

def 根目录():
    """$ZLK_ROOT;没有就从本文件上溯到带 .zlk-locations.json 的那层。"""
    r = os.environ.get("ZLK_ROOT")
    if r:
        return Path(r)
    for p in Path(__file__).resolve().parents:
        if (p / ".zlk-locations.json").is_file():
            return p
    raise RuntimeError("找不到根目录(设 $ZLK_ROOT)")

def 位置(名):
    """按位置表取逻辑名所在目录;模块外的东西只从这里找,不数层级(挪动测试 #56)。"""
    根 = 根目录(); t = 根 / ".zlk-locations.json"
    try:
        rel = json.loads(t.read_text(encoding="utf-8"))[名]
    except (OSError, ValueError, KeyError) as e:
        raise RuntimeError("位置表 %s 查不到「%s」(%s)" % (t, 名, e))
    return Path(rel) if os.path.isabs(rel) else 根 / rel

def 引擎():
    """资料库引擎目录(含 库.py)。"""
    c = 位置("资料库") / "引擎"
    if not (c / "库.py").exists():
        raise RuntimeError("资料库引擎不在 %s" % c)
    return c

def 库根():
    return Path(os.environ.get("LIB_ROOT") or (Path(os.environ.get("ZLK_DATA") or (Path.home() / ".local/share/ziliaoku")) / "资料库"))

def 状态():
    """建库的候选、任务、进度都放库根下 _建库/(终端和上游看到同一份);下划线开头不算库。"""
    d = 库根() / "_建库"
    d.mkdir(parents=True, exist_ok=True)
    return d

def ext():
    f = shutil.which("zlk-ext") or str(Path.home() / "bin" / "zlk-ext")
    if not Path(f).exists():
        raise RuntimeError("找不到外部命令")
    return f

def 引入引擎():
    """把引擎目录放进 sys.path,返回它。"""
    e = str(引擎())
    if e not in sys.path:
        sys.path.insert(0, e)
    return e
