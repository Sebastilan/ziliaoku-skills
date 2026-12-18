#!/usr/bin/env python3
"""库 → Excel。按与查询相同的类别说明和筛选条件导出;列、中文标签、枚举中文、文件链接都来自类别说明。
用法: 导出.py --库 demo2 --类 patents --筛 "status=pending" --出 /tmp/x.xlsx [--称呼 赵敏]
筛选交给 Node 共用模块(与页面/查询同一份),本脚本不自己判断条件,只负责排版。"""
import argparse, json, os, subprocess, sys
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import tempfile
from urllib.parse import unquote

H = Path(__file__).parent
sys.path.insert(0, str(H))
import 库 as L
ap = argparse.ArgumentParser(); ap.add_argument('--库', required=True); ap.add_argument('--类', required=True); ap.add_argument('--筛', default='')
ap.add_argument('--出', required=True); ap.add_argument('--称呼', default=''); ap.add_argument('--列', default='')   # 列:逗号分隔属性键;缺省=类别说明里除文件、长文本外的全部
ap.add_argument('--带文件', action='store_true')  # 加上文件类属性(本库名下的本桶地址换 7 天签名链接,他库的不签、写原因,外站地址原样)
a = ap.parse_args()
root = Path(os.environ.get('LIB_ROOT') or (Path.home() / '.local/share/ziliaoku/资料库')) / a.库
kinds = json.load(open(root / '类别.json')); spec = next((k for k in kinds if k['kind'] == a.类), None)
if not spec: sys.exit('没有这个类别: ' + a.类)
# 命中的条目 id 由共用筛选模块给(全量,不限样例条数)
os.environ['LIB_ROOT'] = str(root.parent)                       # 条目经 库.entries_full 展开(池+瘦条目→完整条目),与查询同一份
全 = L.在库条目(a.库, 含待核=True)                            # 待核条目交给查询引擎排除,说明页单列
with tempfile.TemporaryDirectory(prefix='导出-') as td:
    tf = Path(td) / '条目.jsonl'
    tf.write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in 全), encoding='utf-8')
    r = json.loads(subprocess.run([os.environ.get('NODE_BIN') or 'node', str(H / '查询.mjs'), '--库', a.库, '--类', a.类, '--筛', a.筛, '--样例', '100000', '--称呼', a.称呼, '--条目文件', str(tf)],
                                  capture_output=True, text=True, env=dict(os.environ, LIB_ROOT=str(root.parent))).stdout)
if not r.get('ok'): sys.exit('查询失败: ' + json.dumps(r, ensure_ascii=False))
ids = [s['id'] for s in r['sample']]
E = {e['id']: e for e in 全 if e['kind'] == a.类}
rows = [E[i] for i in ids]
keys = [k for k in (a.列.split(',') if a.列 else spec['attrs']) if a.列 or a.带文件 or spec['attrs'][k]['type'] not in ('file', 'longtext')]
keys = [k for k in keys if k in spec['attrs']]
A = spec['attrs']
SIGN_SECS = 7 * 86400
_keyof = lambda u: unquote(u.split('files.example.invalid/', 1)[1].split('?')[0]) if isinstance(u, str) and 'files.example.invalid/' in u else None
_bk = []; _签缓 = {}; _未附 = []
未附话 = '未附:存放位置不属于本库'
_SUBSIGN = ("import sys,json,os,importlib.util,io,contextlib\n"
            "p=os.path.expanduser(os.environ.get('OSS_PY','~/oss.py'))\n"
            "with contextlib.redirect_stdout(io.StringIO()):\n"
            "    sp=importlib.util.spec_from_file_location('m',p);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m);b=m.get_bucket()\n"
            "print(json.dumps({k:b.sign_url('GET',k,int(sys.argv[1])) for k in json.load(sys.stdin)}))\n")
def _子进程签(keys):
    """本解释器没有 oss2(如 doc-read)时,交给装了 oss2 的系统 python3 一次批量签(SIGN_PY 可改解释器)。"""
    r = subprocess.run([os.environ.get('SIGN_PY') or 'python3', '-c', _SUBSIGN, str(SIGN_SECS)], input=json.dumps(sorted(keys)), capture_output=True, text=True)
    if r.returncode: sys.exit('签名失败: ' + (r.stderr.strip().splitlines() or ['子进程失败'])[-1] + '(不写裸链)')
    return json.loads(r.stdout.strip().splitlines()[-1])
def 预签(urls):
    """把要写的本库名下本桶地址一次签好(库.本库键,与查库取原文同一判定);他库的不签,外站不动。签不了直接退出,不把裸链写进表。"""
    keys = {k for k in map(_keyof, urls) if k and L.本库键(a.库, k)}
    if not keys: return
    if not _bk: _bk.append(L.bucket())
    if _bk[0]:
        try: _签缓.update({k: _bk[0].sign_url('GET', k, SIGN_SECS) for k in keys})
        except Exception as ex: sys.exit('签名失败: %s(不写裸链)' % ex)
    else: _签缓.update(_子进程签(keys))
def 签(u):
    key = _keyof(u)
    if not key: return u
    if not L.本库键(a.库, key): _未附.append(key); return 未附话
    if key not in _签缓: sys.exit('签名失败: 无签名结果(不写裸链)')
    return _签缓[key]
def cell(e, k):
    v = e['date'] if k == 'date' else e['attrs'].get(k)
    t = A[k]['type']
    if v in (None, '', []): return ''
    if t == 'enum': return A[k]['values'].get(v, v)
    if t == 'enum[]': return '、'.join(A[k]['values'].get(x, x) for x in v)
    if t in ('people', 'ids', 'dates'): return '、'.join(v) if isinstance(v, list) else v
    if t == 'file': return '\n'.join(签(u) for u in v) if isinstance(v, list) else 签(v)   # 文件:本库本桶地址换 7 天签名链接(裸链匿名 403),他库写原因,外站原样
    if A[k].get('fmt'): return A[k]['fmt'].replace('{}', str(v))
    return v
预签(u for e in rows for k in keys if A[k]['type'] == 'file' for u in (e['attrs'].get(k) if isinstance(e['attrs'].get(k), list) else [e['attrs'].get(k)]))
wb = Workbook(); ws = wb.active; ws.title = spec['label']
head = ['序号', '标题'] + [A[k]['label'] for k in keys]
ws.append(head)
for i, e in enumerate(rows, 1): ws.append([i, e['title']] + [cell(e, k) for k in keys])
fill = PatternFill('solid', fgColor='DCE6F7')
for c in ws[1]: c.font = Font(bold=True); c.fill = fill; c.alignment = Alignment(vertical='center', wrap_text=True)
ws.freeze_panes = 'C2'
for ci, col in enumerate(ws.columns, 1):
    w = max((len(str(c.value or '').split('\n')[0]) * (1.7 if any(ord(ch) > 255 for ch in str(c.value or '')[:8]) else 1.0) for c in col), default=8)
    ws.column_dimensions[get_column_letter(ci)].width = min(max(8, w + 2), 60)
for row in ws.iter_rows(min_row=2):
    for c in row: c.alignment = Alignment(vertical='top', wrap_text=True)
# 第二页:说明(筛选条件、数字、缺失,与回复同源)
s2 = wb.create_sheet('说明'); s2.column_dimensions['A'].width = 16; s2.column_dimensions['B'].width = 80
for k, v in [('导出内容', r['summary']), ('条数', '%d %s(库内该类共 %d)' % (r['count'], spec['unit'], r['total'])), ('说明', r['say'])] + [('注意', n) for n in r['notes']] + ([('未附文件', '%d 个文件存放位置不属于本库,未附链接(单元格写「%s」)' % (len(_未附), 未附话))] if _未附 else []):
    s2.append([k, v])
for c in s2['A']: c.font = Font(bold=True)
wb.save(a.出); print(json.dumps({'ok': True, '文件': a.出, '行数': len(rows), '列': head, '摘要': r['say'], '未附文件': len(_未附)}, ensure_ascii=False))
