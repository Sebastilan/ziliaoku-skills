#!/usr/bin/env python3
"""跨库复制条目:字段连证明文件一起带;仅终端可调
落库、去重、判权限都走引擎 记入 的 add/amend,这里只负责取文件和编排。文件先全取到才写库,取不到整条不动。
公开判定的文件留在文件属性(页面按签名链接显示),对象 ACL 收成私有;源侧私有的进 x_私有文件,不上页。
引擎只能写每类的主文件属性且单值:非主文件属性、多值的其余项不带,回执逐项说。回执不打印对象 key(可能带证件号)。"""
import json, os, subprocess, sys, tempfile
sys.dont_write_bytecode = True
from pathlib import Path
def _本层(名):
    """资料库层的成员目录:按位置表找「资料库」,不数层级。"""
    for p in Path(__file__).resolve().parents:
        if (p / '.zlk-locations.json').is_file(): return p / json.loads((p / '.zlk-locations.json').read_text(encoding='utf-8'))['资料库'] / 名
    raise RuntimeError('找不到位置表 .zlk-locations.json')
E = _本层('引擎')
sys.path.insert(0, str(E))
import 库 as L, 记入 as R, 私有对象 as P

class 失败(Exception): pass
def _类别(lid, kind): return next((k for k in L.kinds(lid) if k['kind'] == kind), None)
def _值们(v): return [x for x in (v if isinstance(v, list) else [v]) if x]
def _条目(lid, eid): return next((e for e in L.entries(lid) if e['id'] == eid), None)

def _收紧(lid, eid, fa):
    """引擎按公开传的对象收成私有 ACL;属性里的地址不变,页面照常签名显示。"""
    e = _条目(lid, eid)
    for u in _值们(e['attrs'].get(fa)): L.bucket().put_object_acl(P.对象key(u), 'private')

def _取文件(b, 值们, 目录):
    """[(地址或key, 证件)] → [(本地路径, 证件)];任一取不到抛 失败。"""
    out = []
    for i, (u, z) in enumerate(值们):
        d = os.path.join(目录, str(i)); os.mkdir(d)
        p = os.path.join(d, os.path.basename(P.对象key(u)) or 'file')
        try: b.get_object_to_file(P.对象key(u), p)
        except Exception as ex: raise 失败('源文件取不到(%s),这条没动' % type(ex).__name__)
        out.append((p, z))
    return out

def 复制一条(源库, eid, 目标库, who, 证件=None):
    """→ dict(id, title, 动作, 文件数, 未带)。失败抛 失败,目标库这条不留半截。"""
    e = next((x for x in L.在库条目(源库) if x['id'] == eid), None)
    if not e: raise 失败('源库没有这个编号')
    if e.get('secret'): raise 失败('源条目标了保密,不复制')
    源类, 目标类 = _类别(源库, e['kind']), _类别(目标库, e['kind'])
    if not 目标类: raise 失败('目标库没有类别 %s' % e['kind'])
    a = e['attrs']; 目标属性 = 目标类['attrs']; fa = R.file_attr(目标类); 未带 = []
    字段 = {}
    for k, v in a.items():
        if v in (None, '', [], {}): continue
        t = (源类['attrs'].get(k) or {}).get('type')
        if t == 'file':
            if k != fa: 未带.append(k)                                       # 引擎只写主文件属性
        elif k.startswith('x_'):
            if k != 'x_私有文件': 未带.append(k)
        elif k in 目标属性: 字段[k] = v
        else: 未带.append(k)
    登记单 = P.读登记(); 主 = _值们(a.get(fa)) if fa else []
    if len(主) > 1: 未带.append('%s 的其余 %d 个文件' % (fa, len(主) - 1))
    私有 = _值们(a.get('x_私有文件'))
    if 私有 and not fa: raise 失败('目标类别没有文件属性,带不了证明')
    清单 = [(u, '是' if P.依据(u, 登记单) else 证件) for u in 主[:1]] + [(u, '是') for u in 私有]   # 证件=否 放不开登记单和源侧私有
    来自 = '%s/%s' % (源库, eid)
    b = L.bucket()
    if 清单 and not b: raise 失败('OSS 连不上,这条没动')
    with tempfile.TemporaryDirectory() as tmp:
        文件们 = _取文件(b, 清单, tmp)
        p0, z0 = 文件们[0] if 文件们 else (None, None)
        r = R.add(目标库, who, e['kind'], e['title'], e.get('date') or '', json.dumps(dict(字段, x_复制自=来自), ensure_ascii=False), p0, (e.get('source') or {}).get('pending'), 证件=z0)
        if r.get('已存在'):
            现 = _条目(目标库, r['id'])['attrs']; 动作 = '已存在'
            有 = 现.get(fa) or (现.get('x_私有文件') and 证件 != '否')           # 目标已有证明不动它;只有私有件时,确认非证件可再挂到属性
            剩 = [] if 有 else 文件们
        elif r['ok']:
            动作 = '新增'; 剩 = 文件们[1:]
            if r.get('文件权限') == 'public': _收紧(目标库, r['id'], fa)
        else:
            raise 失败((r.get('error') or '入库失败') + ' ' + ';'.join('%s: %s' % (x['key'], x['why']) for x in r.get('details') or []))
        for p, z in 剩:
            m = R.amend(目标库, who, r['id'], json.dumps({'x_复制自': 来自}, ensure_ascii=False), p, 证件=z)
            if not m['ok']: raise 失败('条目 %s 文件没挂全: %s' % (r['id'], m.get('error')))
            if m.get('文件权限') == 'public': _收紧(目标库, r['id'], fa)
    现 = _条目(目标库, r['id'])['attrs']; 带 = len(文件们) if 动作 == '新增' else len(剩)
    return dict(id=r['id'], title=e['title'], 动作=动作, 文件数=带, 未上页=bool(文件们 and not 现.get(fa)), 未带=未带)

def 入口(argv, val, 身份探, who):
    """命令行:--源库= --编号=a,b --目标库= [--证件=否]。→ (退出码, 回执, 有无写入)。"""
    if 身份探() is not None: return 1, '跨库复制只给本地终端用;微信里不能读别人的库。', False
    源库, 目标库 = val(argv, '源库').strip(), val(argv, '目标库').strip()
    编号们 = [x.strip() for x in val(argv, '编号').split(',') if x.strip()]
    if not (源库 and 目标库 and 编号们): return 1, '要给 源库、编号(逗号隔开)、目标库。', False
    if 源库 == 目标库: return 1, '源库和目标库相同,不用复制。', False
    for x in (源库, 目标库):
        if not L.exists(x): return 1, '没有这个库: %s' % x, False
    证件 = val(argv, '证件').strip() or None
    if 证件 not in (None, '是', '否'): return 1, '证件只能填 是 或 否。', False
    行, 坏, 写 = [], 0, False
    for eid in 编号们:
        try: r = 复制一条(源库, eid, 目标库, who, 证件)
        except 失败 as ex: 坏 += 1; 行.append('✗ %s: %s' % (eid, ex)); continue
        写 = 写 or r['动作'] == '新增' or r['文件数'] > 0
        s = '✓ %s → %s「%s」%s,带文件 %d 个' % (eid, r['id'], r['title'], r['动作'], r['文件数'])
        if r['动作'] == '已存在' and not r['文件数']: s += '(目标已有证明或源库没有)'
        if r['未上页']: s += ';证明判私有、不上页(看过确认不是证件,带 证件=否 重跑)'
        if r['未带']: s += ';没带: ' + '、'.join(r['未带'])
        行.append(s)
    行.append('共 %d 条,失败 %d 条。公开判定的文件留在属性里、对象已置私有;判私有的进 x_私有文件,不上页。' % (len(编号们), 坏))
    return (1 if 坏 else 0), '\n'.join(行), 写

def 自测():
    """临时库 + 桩 OSS + 桩判定走真 add/amend:带文件、幂等、补缺、私有不上页、取不到不留半条、微信拒。不碰真库/OSS。→ 错误或 None。"""
    class 桶:
        def __init__(s): s.存 = {'src/a.pdf': b'A', 'src/b.pdf': b'B', 'src/m.pdf': b'M', 'src/c.pdf': b'C', 'src/r.pdf': b'R'}; s.私 = set()
        def object_exists(s, k): return k in s.存
        def put_object_from_file(s, k, p, headers=None): s.存[k] = open(p, 'rb').read()
        def put_object_acl(s, k, acl): s.私.add(k) if acl == 'private' else s.私.discard(k)
        def get_object_to_file(s, k, p):
            if k not in s.存: raise KeyError(k)
            open(p, 'wb').write(s.存[k])
    class 判:
        @staticmethod
        def 判定(path, name=None, 证件=None): return dict(权限='public' if 证件 == '否' or (证件 is None and 'a.pdf' in path) else 'private', 说明='桩')
    cat = [{'kind': 'patents', 'id_prefix': 'patent', 'label': '专利', 'unit': '项', 'identity': ['application_no'], 'attrs': {
        'application_no': {'label': '申请号', 'type': 'text'}, 'proof': {'label': '证明', 'type': 'file', 'show': 'file'}, 'firstpage': {'label': '首页', 'type': 'file'}}}]
    旧 = os.environ.get('LIB_ROOT'); 旧桶, 旧判 = L._bucket, R._判
    def 写库(root, lid, es):
        d = os.path.join(root, lid); os.mkdir(d)
        open(os.path.join(d, '条目.jsonl'), 'w').write(''.join(json.dumps(x) + '\n' for x in es)); open(os.path.join(d, '类别.json'), 'w').write(json.dumps(cat))
    def 条(i, no, **a): return dict(id=i, kind='patents', title='专利' + no, date='2024', attrs=dict(application_no=no, **a), source={}, secret=False)
    无 = lambda: None
    def 跑(ids): return 入口(['--源库=s', '--目标库=t', '--编号=' + ids], val, 无, 'probe')
    try:
        with tempfile.TemporaryDirectory() as root:
            os.environ['LIB_ROOT'] = root; L._bucket = b = 桶(); R._判 = 判
            写库(root, 's', [条('p1', 'CN1', proof=L.oss_url('src/a.pdf'), firstpage=L.oss_url('src/m.pdf')), 条('p2', 'CN2', proof=L.oss_url('src/a.pdf')), 条('p3', 'CN3', x_私有文件=['src/b.pdf']), 条('p4', 'CN4', proof=L.oss_url('src/none.pdf')), 条('p5', 'CN5', proof=L.oss_url('src/c.pdf')), 条('p6', 'CN6', proof=L.oss_url('src/r.pdf'))])
            写库(root, 't', [条('old', 'CN2')]); 查 = lambda no: next((e for e in L.entries('t') if e['attrs']['application_no'] == no), None)
            rc, msg, _ = 跑('p1')
            e = 查('CN1')
            if rc or not e or '库/t/proofs/patents/' not in str(e['attrs'].get('proof')): return '带证明失败: ' + msg
            if P.对象key(e['attrs']['proof']) not in b.私: return '对象没置私有'
            if e['attrs'].get('x_复制自') != 's/p1' or 'firstpage' not in msg: return '来源或未带回执不对: ' + msg
            n = len(L.entries('t')); pv = e['attrs']['proof']; rc, msg, 写 = 跑('p1')
            if rc or 写 or len(L.entries('t')) != n or 查('CN1')['attrs']['proof'] != pv: return '重复复制不幂等: ' + msg
            rc, msg, _ = 跑('p2')
            if rc or not 查('CN2')['attrs'].get('proof') or len(L.entries('t')) != n: return '已存在条目没补上证明: ' + msg
            rc, msg, _ = 跑('p3'); e = 查('CN3')
            if rc or e['attrs'].get('proof') or len(e['attrs'].get('x_私有文件') or []) != 1 or not e['attrs']['x_私有文件'][0].startswith('库/t/private/'): return '源私有文件没按私有带: ' + msg
            n = len(L.entries('t')); rc, msg, _ = 跑('p4')
            if rc != 1 or 查('CN4') or len(L.entries('t')) != n: return '取不到文件应整条不动: ' + msg
            rc, msg, _ = 跑('p5')
            if rc or 查('CN5')['attrs'].get('proof') or '证件=否' not in msg: return '判私有应不上页并提示: ' + msg
            rc, msg, _ = 入口(['--源库=s', '--目标库=t', '--编号=p5', '--证件=否'], val, 无, 'probe')
            if rc or not 查('CN5')['attrs'].get('proof') or P.对象key(查('CN5')['attrs']['proof']) not in b.私: return '证件=否 应挂到属性且对象私有: ' + msg
            P.登记([('src/r.pdf', 's', '测试')], who='probe'); rc, msg, _ = 入口(['--源库=s', '--目标库=t', '--编号=p6', '--证件=否'], val, 无, 'probe')
            if rc or 查('CN6')['attrs'].get('proof') or not 查('CN6')['attrs'].get('x_私有文件'): return '证件=否 不该放开登记单: ' + msg
            if 入口(['--源库=s', '--目标库=t', '--编号=p1'], val, lambda: ('wx', 't'), 'probe')[0] != 1: return '微信链应被拒'
            if any(e['id'] == 'p1' and e['attrs'].get('x_复制自') for e in L.entries('s')): return '源库被改了'
    finally:
        L._bucket, R._判 = 旧桶, 旧判
        if 旧 is None: os.environ.pop('LIB_ROOT', None)
        else: os.environ['LIB_ROOT'] = 旧
    return None

def val(argv, key): return next((x.split('=', 1)[1] for x in argv if x.startswith('--' + key + '=')), '')
def _重发页面(lid):
    """库变了:后台重发一次页面(不等它)。LIB_PUBLISH=0 时不发。"""
    if os.environ.get('LIB_PUBLISH') == '0': return
    try: subprocess.Popen([sys.executable, str(E / '发布页.py'), lid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError: pass

def main():
    argv = sys.argv[1:]
    if '--check' in argv:
        err = 自测(); print(json.dumps(dict(ok=not err, **({'error': err} if err else {'note': '桩 OSS + 临时库走真 add/amend'})), ensure_ascii=False)); return 1 if err else 0
    sys.path.insert(0, str(_本层('个人信息') / '实现'))
    import 身份
    try: rc, msg, 写了 = 入口(argv, val, 身份.探, 身份.用户() or 'unknown')
    except 身份.拒绝 as e: print(str(e), file=sys.stderr); return 1
    if 写了: _重发页面(val(argv, '目标库').strip())
    print(msg, file=sys.stderr if rc else sys.stdout); return rc

if __name__ == '__main__': sys.exit(main() or 0)
