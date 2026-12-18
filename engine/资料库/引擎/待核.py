#!/usr/bin/env python3
"""待核命令行:清单、核过、撤回、退回
公开源补入、没人核过是不是本人的论文(不进任何计数与列表);实现全在 修改日志。
用法: 待核.py <库> [清单]            列出还没核的
      待核.py <库> 核过 <id,id…>     是本人的:转正,从此计入
      待核.py <库> 撤回 <id,id…>     不是本人的:进回收站,以后补源不再补回(30 天内可从回收站恢复,恢复后仍是待核)
      待核.py <库> 标 <id,id…>       把公开源补入的条目(退回)标成待核:核错了,或本功能上线前已补入的
清单里没有「全部」:逐条给 id,免得没看就整批放行。"""
import json, re, sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 修改日志 as M


def main(argv=None):
    a = sys.argv[1:] if argv is None else argv
    动作 = (a[1] if len(a) > 1 else "") or "清单"
    做 = {"核过": M.核过, "撤回": M.撤回待核, "标": M.标待核}
    if not a or (动作 != "清单" and 动作 not in 做):
        print(__doc__)
        return 2
    r = M.待核清单(a[0]) if 动作 == "清单" else 做[动作](a[0], re.split(r"[,,\s]+", " ".join(a[2:]).strip()), ip="cli", who="命令行")
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
