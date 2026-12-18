#!/usr/bin/env python3
"""判对象私有:全局登记单加 key 规则,供发布前兜底。
登记单 $LIB_ROOT/_私有对象/登记.jsonl,一行一个对象 {key, 库, 原因, at};不进树(key 可能带证件号)。
不看对象 ACL:线上普通证明与论文多数也是显式 private,ACL 分不出证件。
不在发布时跑内容判定:要下载加 OCR,判不了按私有会挡普通证明;内容判定在上传口(记入._存)。
出错一律抛异常,调用方不发布:宁可页面停在旧版,也不放出私有对象。输出只报数量,不打印 key。"""
import csv, datetime, json, os, sys
sys.dont_write_bytecode = True
from pathlib import Path
from urllib.parse import unquote, urlparse
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L
目录段 = {'private', '证件证书'}                            # key 路径含这些段即私有
_无此文件 = '/不存在/只判文件名'                             # 判定件先判文件名;文件读不到再落到「异常」,只认文件名依据
def 单路径(): return L.root() / '_私有对象' / '登记.jsonl'
def 读登记():
    """返回已登记 key 的集合;单不存在=空,有坏行抛 ValueError。"""
    p = 单路径()
    if not p.exists(): return set()
    return {json.loads(x)['key'] for x in p.read_text(encoding='utf-8').splitlines() if x.strip()}
def 登记(rows, who=''):
    """rows=[(key, 库, 原因)];已登记的跳过,返回新增条数。"""
    有 = 读登记(); now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M'); p = 单路径(); n = 0
    p.parent.mkdir(parents=True, exist_ok=True); os.chmod(p.parent, 0o700)      # 登记单含 key,可能带证件号:只本账号可读,重建也不放宽
    fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600); os.fchmod(fd, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as f:
        for key, lib, why in rows:
            if key in 有: continue
            有.add(key); n += 1
            f.write(json.dumps({'key': key, '库': lib, '原因': why, 'at': now, 'who': who}, ensure_ascii=False) + '\n')
    return n
def 对象key(u):
    """URL(任何域名)或裸 key → 解码后的 key;不像对象路径的返回空串。"""
    u = str(u or '').strip()
    if u.startswith(('http://', 'https://')): return unquote(urlparse(u).path).lstrip('/')
    return unquote(u.split('?')[0]).lstrip('/')
def _文件名含证件词(key):
    from 记入 import _判定件
    return _判定件().判定(_无此文件, os.path.basename(key)).get('依据') == '文件名含证件词'
def 依据(u, 登记单=()):
    """对象私有返回依据,否则 None。依次:登记单、目录段、文件名证件词(判定件的同一条规则)。"""
    k = 对象key(u)
    if not k: return None
    if k in 登记单: return '登记单'
    if 目录段 & set(k.split('/')[:-1]): return '目录'
    return '文件名' if _文件名含证件词(k) else None
def 残留数(text, keys):
    """页面文本(解码后)里还出现几个私有 key:文件属性以外的字段也算。"""
    t = unquote(text.replace('\\/', '/'))
    return sum(1 for k in keys if k and k in t)
if __name__ == '__main__':
    if len(sys.argv) >= 4 and sys.argv[1] == '登记':     # 私有对象.py 登记 <csv:key,原因> <库>
        rows = [(r['key'], sys.argv[3], r['原因']) for r in csv.DictReader(open(sys.argv[2], encoding='utf-8-sig'))]
        print('清单 %d 个,新增 %d 个,登记单共 %d 个' % (len(rows), 登记(rows, who='命令行'), len(读登记())))
    else: print('用法:私有对象.py 登记 <csv:key,原因> <库>'); sys.exit(2)
