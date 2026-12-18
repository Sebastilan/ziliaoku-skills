#!/usr/bin/env python3
"""回退入口(命令行):把某个库按时间点或某次修改号回退,或撤销单条目的一次修改;先快照再动,全部委托引擎 修改日志。
用法: 回退.py <库> 时间 "2026-10-21 08:00:00" | 回退.py <库> 修改 <rev> | 回退.py <库> 撤销 <rev> | 回退.py <库> 历史 [条目id] | 回退.py <库> 快照列表 | 回退.py <库> 快照 <快照文件名>(整库逐字节还原,恢复前先留快照)"""
import json, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
def main(a):
    if len(a) < 2: print(__doc__); return 2
    import 修改日志 as M
    lib, op, arg = a[0], a[1], (a[2] if len(a) > 2 else None)
    if op == '时间' and arg: r = M.回退到时间(lib, arg)
    elif op == '修改' and arg: r = M.回退到修改(lib, int(arg))
    elif op == '撤销' and arg: r = M.撤销条目修改(lib, int(arg), ip='cli')
    elif op == '历史': r = M.历史(lib, arg)
    elif op == '快照列表':
        from 库 import libdir
        r = dict(ok=True, 快照=sorted(p.name for p in (libdir(lib) / M.SNAPDIR).glob('*.tgz'))[-30:])
    elif op == '快照' and arg: r = M.恢复快照(lib, arg, ip='cli', who='命令行')
    else: print(__doc__); return 2
    print(json.dumps(r, ensure_ascii=False, indent=1)); return 0 if not isinstance(r, dict) or r.get('ok', True) else 1
if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
