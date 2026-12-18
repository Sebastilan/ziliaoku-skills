"""批量入库的路径定位:引擎目录、库根、状态目录、zlk-ext 可执行路径;其余各件只从这里取,不各自拼路径。"""
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True
_HERE = Path(__file__).resolve().parent            # 批量入库/实现


def 位置(名) -> Path:
    """按位置表取逻辑名所在目录(资料库、个人信息…);模块外的东西只从这里找,不数层级(挪动测试 #56)。"""
    根 = 根目录定位(); 表路径 = 根 / '.zlk-locations.json'
    try:
        rel = json.loads(表路径.read_text(encoding='utf-8'))[名]
    except (OSError, ValueError, KeyError) as e:
        raise RuntimeError('位置表 %s 查不到「%s」(%s)' % (表路径, 名, e))
    return Path(rel) if os.path.isabs(rel) else 根 / rel


def 引擎() -> Path:
    """资料库引擎目录(库.py、记入.py、证明归类.py 所在)。"""
    return 位置('资料库') / '引擎'


def 引入引擎() -> Path:
    """把引擎目录放进 sys.path 头部(幂等),返回该目录。"""
    p = str(引擎())
    if p not in sys.path:
        sys.path.insert(0, p)
    return 引擎()


def 库根() -> Path:
    """资料库根:LIB_ROOT → $ZLK_DATA/资料库 → ~/.local/share/ziliaoku/资料库(与 引擎/库.root 同口径)。"""
    r = os.environ.get('LIB_ROOT')
    if r:
        return Path(r)
    return Path(os.environ.get('ZLK_DATA') or (Path.home() / '.local/share/ziliaoku')) / '资料库'


def ext() -> str:
    """zlk-ext 可执行文件路径;PATH 里找不到时退到 ~/bin/zlk-ext。"""
    return shutil.which('zlk-ext') or str(Path.home() / 'bin' / 'zlk-ext')


def 根目录定位() -> Path:
    """根目录:ZLK_ROOT;没有就从本文件上溯,找到带 .zlk-locations.json 的那层。找不到抛错。"""
    r = os.environ.get('ZLK_ROOT')
    if r:
        return Path(r)
    for p in _HERE.parents:
        if (p / '.zlk-locations.json').is_file():
            return p
    raise RuntimeError('找不到根目录:没设 ZLK_ROOT,且从 %s 往上没有 .zlk-locations.json' % _HERE)


def 解压模块():
    """按位置表取逻辑名「文档底层」(读文件 层的共用件),加载它的 实现/解压.py(批量入库不留副本)。查不到抛错写明原因。"""
    根 = 根目录定位()
    表路径 = 根 / '.zlk-locations.json'
    try:
        表 = json.loads(表路径.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise RuntimeError('位置表不存在:%s' % 表路径)
    except ValueError as e:
        raise RuntimeError('位置表读不了(%s):%s' % (e, 表路径))
    rel = 表.get('文档底层')
    if not rel:
        raise RuntimeError('位置表 %s 里没有逻辑名「文档底层」' % 表路径)
    文件 = 根 / rel / '实现' / '解压.py'
    if not 文件.is_file():
        raise RuntimeError('「文档底层」在 %s,但那里没有 实现/解压.py' % (根 / rel))
    spec = importlib.util.spec_from_file_location('文档底层_解压', 文件)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def 状态目录(任务id=None) -> Path:
    """$ZLK_STATE/批量入库[/<任务id>](无 ZLK_STATE 则 ~/.local/state/ziliaoku/…);建好并返回。"""
    base = Path(os.environ.get('ZLK_STATE') or (Path.home() / '.local/state/ziliaoku')) / '批量入库'
    d = base / str(任务id) if 任务id else base
    d.mkdir(parents=True, exist_ok=True)
    return d
