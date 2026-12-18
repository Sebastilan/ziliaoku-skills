#!/usr/bin/env python3
"""入库(手机助手工具):新增 / 补充 / 撤销 / 换证明 / 摘证明,写进当前用户自己的资料库。
材料先由「读文件」看懂,再把抽出的字段交给这里;这里只校验、去重、落库、留痕,不判类、不编字段。
用户绑的库来自 MB_VAULT,身份来自 MB_USER;文件只认用户收件目录 MB_IN 里的文件名,不接受任意路径。"""
import json, os, sys
sys.dont_write_bytecode = True
from pathlib import Path
def _本层(名):
    """资料库层的成员目录:按位置表找「资料库」,不数层级。"""
    for p in Path(__file__).resolve().parents:
        if (p / '.zlk-locations.json').is_file(): return p / json.loads((p / '.zlk-locations.json').read_text(encoding='utf-8'))['资料库'] / 名
    raise RuntimeError('找不到位置表 .zlk-locations.json')
E = _本层('引擎')
sys.path.insert(0, str(E))
import 库 as L, 记入 as R

def val(argv, key): return next((x.split('=', 1)[1] for x in argv if x.startswith('--' + key + '=')), '')
def fail(msg): print(msg, file=sys.stderr); sys.exit(1)
def find(name):
    base = os.path.basename(str(name or ''))
    if not base: return None
    for d in (os.environ.get('MB_IN'), os.environ.get('MB_OUT')):
        if d and os.path.isfile(os.path.join(d, base)): return os.path.join(d, base)
    return None
def explain(r):
    d = r.get('details') or []
    extra = ';'.join('%s: %s%s' % (x['key'], x['why'], ' 可用:' + ','.join(map(str, x['allowed'])) if x.get('allowed') else '') for x in d)
    if r.get('已存在'): return '库里已有这一条(%s),编号 %s,没有重复入库。如果它缺证明文件、日期或别的字段,用补充条目(编号=%s)补上,把用户这份文件挂上去;不要说“查不到编号”。' % (r.get('现有', ''), r.get('id', ''), r.get('id', ''))
    return (r.get('error', '失败') + (' ' + extra if extra else '') + (' 可用类别:' + ','.join(r['allowed']) if r.get('allowed') and not d else '')).strip()

def note(r):
    """文件被判私有时的一句回执;公开不说话。不含文件内容,说明只是判定理由。"""
    if r.get('文件权限') != 'private': return ''
    n = '\n这份文件按私有保存,不上主页:%s' % r.get('文件说明', '')
    if '按私有' in (r.get('文件说明') or ''): n += '。若用户确认它不是个人证件,用「补充条目」带 证件=否 重传这份文件。'
    return n

# 顶层便捷参数 → 类别说明里的属性(按中文标签找键;枚举按中文名转代码,多值用分号)
便捷 = ['期刊', '作者', '角色', '类型', '语言', 'DOI']
def merged_attrs(argv, lid, path=None, mod=None, kind=None):
    """属性 JSON + 便捷参数 + (论文)PDF 里的 DOI。便捷参数不覆盖属性里已写的键。返回 JSON 串或空串。
    kind:补充时由条目定类别(参数里没有 类别=)。"""
    mod = mod or R
    kind = kind or val(argv, '类别')
    try: spec = mod.L.类别定义(lid, kind) if kind else None
    except Exception: spec = None
    try: raw = json.loads(val(argv, '属性') or '{}')
    except ValueError:
        raw = 键值属性(val(argv, '属性'), spec)                                    # 命令行不带引号写不了大括号:收 键=值;键=值
        if raw is None: return val(argv, '属性')                                 # 既不是 JSON 也不是键值,交引擎报错
    if not isinstance(raw, dict): return val(argv, '属性')
    if spec:
        for lab in 便捷:
            v = val(argv, lab)
            if not v: continue
            k = next((k for k, a in spec['attrs'].items() if a.get('label') == lab or k == lab.lower()), None) or next((k for k, a in spec['attrs'].items() if lab in (a.get('label') or '') and a['type'] != 'file'), None)
            if not k or raw.get(k): continue
            a = spec['attrs'][k]
            if a['type'].startswith('enum'):
                vals = a.get('values') or {}
                vs = [next((c for c, z in vals.items() if x.strip() in (c, z)), x.strip()) for x in v.replace('；', ';').replace('、', ';').split(';') if x.strip()]
                raw[k] = vs if a['type'] == 'enum[]' else vs[0]
            else: raw[k] = v
        if path and 'doi' in (spec.get('identity') or []) and not raw.get('doi'):
            d = pdf_doi(path)
            if d: raw['doi'] = d
    return json.dumps(raw, ensure_ascii=False) if raw else ''

def _认键(spec, k):
    """键写代码或中文名:代码相等 → 中文名相等 → 中文名包含(唯一命中);认不出原样返回,交引擎报「没有这个键」并列可用。"""
    at = spec['attrs']
    if k in at: return k
    if k in ('title', '标题') and not any(a.get('label') == k for a in at.values()): return k   # 条目顶层标题,不许被「中文名包含」认成 报告标题 之类
    for f in (lambda a: (a.get('label') or '') == k, lambda a: k in (a.get('label') or '')):
        hit = [c for c, a in at.items() if f(a)]
        if len(hit) == 1: return hit[0]
    return k
def 键值属性(s, spec):
    """「年级=2026级;学生类别=在读博士」→ dict。分号/中文分号/换行分隔,值里可有等号与逗号;键认中文名,枚举认中文取值,enum[] 用 、 或 | 分多值。
    不是这种写法返回 None。"""
    片 = [x.strip() for x in str(s or '').replace('；', ';').replace('\n', ';').split(';') if x.strip()]
    if not 片 or not all('=' in x and x.split('=', 1)[0].strip() for x in 片): return None
    out = {}
    for x in 片:
        k, v = (y.strip() for y in x.split('=', 1))
        k = _认键(spec, k) if spec else k
        a = (spec or {}).get('attrs', {}).get(k) or {}
        if str(a.get('type', '')).startswith('enum'):
            vals = a.get('values') or {}
            vs = [next((c for c, z in vals.items() if t.strip() in (c, z)), t.strip()) for t in v.replace('、', '|').replace(',', '|').split('|') if t.strip()]
            v = vs if a['type'] == 'enum[]' else (vs[0] if vs else '')
        out[k] = v
    return out

def pdf_doi(path):
    """只取 PDF 前两页里 'Digital Object Identifier' / 'DOI:' 紧跟的 DOI;认不准不填(正文引用的 DOI 不算)。"""
    import re, subprocess
    if not str(path).lower().endswith('.pdf'): return ''
    try: t = subprocess.run(['pdftotext', '-l', '2', str(path), '-'], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError): return ''
    m = re.search(r'(?:digital object identifier|doi)\s*[:：]?\s*(?:https?://(?:dx\.)?doi\.org/)?\s*(10\.\d{4,9}/[^\s,;]+)', t, re.I)
    return m.group(1).rstrip('.)') if m else ''

def do_add(argv, lid, who, path, mod=None):
    mod = mod or R
    return mod.add(lid, who, val(argv, '类别'), val(argv, '标题'), val(argv, '日期') or val(argv, '年份'), merged_attrs(argv, lid, path, mod), path, val(argv, '待确认'), 证件=val(argv, '证件') or None, 补缺=True)

def entry_kind(lid, eid, mod=None):
    mod = mod or R
    try: return next((e['kind'] for e in mod.L.entries(lid) if e['id'] == eid), None)
    except Exception: return None

def do_amend(argv, lid, who, path, mod=None):
    """补充同新增:属性 JSON + 便捷参数(角色=参加 等),类别取条目自己的。"""
    mod = mod or R
    eid = val(argv, '编号')
    return mod.amend(lid, who, eid, merged_attrs(argv, lid, None, mod, entry_kind(lid, eid, mod)), path, 证件=val(argv, '证件') or None, 标题=val(argv, '标题') or None)

def amend_usage(lid, eid):
    """补充没给任何要改的东西时:说清怎么带、这一类能改哪些字段。"""
    try: spec = L.类别定义(lid, entry_kind(lid, eid))
    except Exception: spec = None
    fs = '、'.join('%s(%s)' % (k, a.get('label') or k) for k, a in (spec or {}).get('attrs', {}).items()) if spec else ''
    return ('没有要改的内容:补充条目至少带一项——标题=<新标题>、属性(写 键=值;键=值,键可写中文名,如 年级=2026级;或 JSON)、便捷参数(%s,如 角色=参加),或 文件=<收件目录里的文件名>。' % '/'.join(便捷)
            + ('这一类可改字段:' + fs + '。' if fs else ''))

def auto_file(argv):
    """没传文件时:用 标题/属性 里的编号(证书号、申请号等)在收件目录按文件名匹配;只有唯一命中才用。
    聊天记录附件取回后文件名常带证书号,上游漏传 文件= 时靠它补挂。
    编号 = 字母混至少 6 位数字,或 8 位以上纯数字且不是日期:ICML2026、20261014 也在文件名里出现,认它们会挂错;宁可不挂,回执会提示补挂。"""
    import re
    d = os.environ.get('MB_IN')
    if not d or not os.path.isdir(d): return None
    date = r'(19|20)\d\d(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])'
    toks = {t for t in re.findall(r'[A-Za-z0-9][A-Za-z0-9\-_/.]{5,}', val(argv, '标题') + ' ' + val(argv, '属性')) if len(re.findall(r'\d', t)) >= 6 and re.search(r'[A-Za-z]', t) or re.fullmatch(r'\d{8,}', t) and not re.fullmatch(date, t)}
    hit = [f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)) and any(t in f for t in toks)]
    return os.path.join(d, hit[0]) if len(hit) == 1 else None

def refresh_page_later(lid):
    """库变了:后台重发一次页面(不等它,不影响回复)。LIB_PUBLISH=0 时不发。"""
    if os.environ.get('LIB_PUBLISH') == '0': return
    import subprocess
    try: subprocess.Popen([sys.executable, str(E / '发布页.py'), lid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError: pass

def run_check():
    """真路径自测:临时库里以子进程走完整入口 新增→重复→补充(JSON/键值)→非法被拒→撤销→摘证明;不碰真库、不传 OSS、不发布页。"""
    import tempfile, subprocess, re
    cat = [{'kind': 'talks', 'id_prefix': 'talk', 'label': '报告', 'unit': '场', 'identity': [], 'attrs': {'venue': {'label': '场合', 'type': 'text', 'show': 'sub'}, 'role': {'label': '角色', 'type': 'enum', 'values': {'attended': '参加', 'speaker': '报告人'}}, 'proof': {'label': '证明文件', 'type': 'file', 'show': 'file'}}}]
    steps = []
    def go(name, args, want_ok, must):
        p = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve())] + args, capture_output=True, text=True, env=env, timeout=40)
        out = (p.stdout + p.stderr).strip()
        good = (p.returncode == 0) == want_ok and must in out
        steps.append(name + (' ✓' if good else ' ✗'))
        if not good:
            print(json.dumps({'ok': False, 'failed_step': name, 'error': '期望%s且含「%s」,实际退出码 %s: %s' % ('成功' if want_ok else '被拒', must, p.returncode, out[:300]), 'steps': steps}, ensure_ascii=False)); return None
        return out
    with tempfile.TemporaryDirectory() as t:
        (Path(t) / 'x').mkdir(); (Path(t) / 'x/类别.json').write_text(json.dumps(cat))
        (Path(t) / 'x/条目.jsonl').write_text(json.dumps(dict(id='talk-pf', kind='talks', title='探针挂三份证明', date='2026', attrs=dict(proof=['https://o/a1.pdf', 'https://o/a2.pdf', 'https://o/a3.pdf']), source=dict(by='test')), ensure_ascii=False) + '\n')
        env = dict(os.environ, LIB_ROOT=t, MB_VAULT='x', MB_USER='probe', LIB_PUBLISH='0')
        for k in ('MB_IN', 'MB_OUT', 'PI_TEST_BRAIN_PID'): env.pop(k, None)
        add = ['--类别=talks', '--标题=巡检探针报告', '--日期=2026', '--属性={"venue":"某会"}']
        o = go('新增', add, True, '已入库')
        if o is None: return 1
        m = re.search(r'编号 (\S+?)[。,]', o)
        if not m: print(json.dumps({'ok': False, 'failed_step': '新增', 'error': '回执里没有编号: ' + o[:200], 'steps': steps}, ensure_ascii=False)); return 1
        eid = m.group(1)
        if go('重复不重入', add, True, '库里已有这一条') is None: return 1
        if go('补充', ['--操作=补充', '--编号=' + eid, '--属性={"venue":"另一会"}'], True, '已补充') is None: return 1
        if go('补充认便捷参数', ['--操作=补充', '--编号=' + eid, '--角色=参加'], True, 'role') is None: return 1
        if go('空补充报用法', ['--操作=补充', '--编号=' + eid], False, '可改字段') is None: return 1
        if go('非法属性被拒', ['--类别=talks', '--标题=坏', '--日期=2026', '--属性={"nokey":"1"}'], False, 'nokey') is None: return 1
        if go('属性收键值(中文键、枚举中文)', ['--操作=补充', '--编号=' + eid, '--属性=场合=第三会;角色=报告人'], True, '改了 venue、role') is None: return 1
        if go('属性非JSON非键值被拒', ['--操作=补充', '--编号=' + eid, '--属性=随便写'], False, 'JSON') is None: return 1
        for 写法, 参 in (('参数', '--标题=改名探针'), ('属性键title', '--属性={"title":"改名探针"}'), ('属性键标题', '--属性=标题=改名探针')):
            if go('补充改标题(%s)' % 写法, ['--操作=补充', '--编号=' + eid, 参], True, '已补充「改名探针」: 改了 标题') is None: return 1
            if go('撤销还原标题(%s)' % 写法, ['--操作=撤销', '--编号=' + eid], True, '还原了最近一次补充:「巡检探针报告」') is None: return 1
        if go('撤销', ['--操作=撤销', '--编号=' + eid], True, '巡检探针报告') is None: return 1
        if go('摘证明不带序号只列', ['--操作=摘证明', '--编号=talk-pf'], True, '3. a3.pdf') is None: return 1
        if go('摘证明序号越界被拒', ['--操作=摘证明', '--编号=talk-pf', '--序号=5'], False, '现有 3 份') is None: return 1
        if go('摘证明按序号', ['--操作=摘证明', '--编号=talk-pf', '--序号=2,3'], True, '摘下 2 份:a2.pdf、a3.pdf;还剩 1 份') is None: return 1
        if go('摘下后列表剩1份', ['--操作=摘证明', '--编号=talk-pf'], True, '共 1 份') is None: return 1
        if go('撤销还原摘证明', ['--操作=撤销', '--编号=talk-pf'], True, '还原了最近一次补充') is None: return 1
        if go('还原后又是3份', ['--操作=摘证明', '--编号=talk-pf'], True, '共 3 份') is None: return 1
        if go('没有的类别被拒且说清怎么办', ['--类别=探针类', '--标题=坏', '--日期=2026'], False, '新建类别') is None: return 1
        新建 = ['--操作=新建类别', '--类别=probe_kind', '--中文名=探针类', '--字段={"reg_no":"登记号"}', '--身份字段=reg_no']
        if go('新建类别', 新建, True, '已建好') is None: return 1
        if go('已有类别不重建', 新建, False, '已有这个类别') is None: return 1
        if go('按中文名入库到新类别', ['--类别=探针类', '--标题=探针', '--日期=2026', '--属性={"reg_no":"R1"}'], True, '已入库') is None: return 1
    # 漏传文件名时按编号自动匹配收件目录
    with tempfile.TemporaryDirectory() as t2:
        for f in ('某赛-Y2609T9999999-证书.pdf', 'CN2026101234567-受理.pdf', '无关.pdf', 'ICML2026-poster.pdf', 'IMG_20261014_093011.jpg'): (Path(t2) / f).write_bytes(b'x')
        old = os.environ.get('MB_IN'); os.environ['MB_IN'] = t2
        h1 = auto_file(['--标题=某赛 一等奖 编号Y2609T9999999']); h2 = auto_file(['--标题=某赛 一等奖 编号Y2609T0000000'])
        h3 = auto_file(['--标题=某专利', '--属性={"application_no":"CN2026101234567"}'])
        h4 = auto_file(['--标题=ICML2026 最佳论文']); h5 = auto_file(['--标题=某奖', '--属性={"award_date":"20261014"}'])   # 会议名年份、日期不是编号,挂上就是挂错
        if old is None: os.environ.pop('MB_IN')
        else: os.environ['MB_IN'] = old
        if not (h1 and h1.endswith('证书.pdf') and h2 is None and h3 and h3.endswith('受理.pdf') and h4 is None and h5 is None):
            print(json.dumps({'ok': False, 'failed_step': '漏传文件名按编号自动挂', 'error': '命中 %s %s / 未命中 %s / 不该挂 %s %s' % (h1, h3, h2, h4, h5), 'steps': steps}, ensure_ascii=False)); return 1
        steps.append('漏传文件名按编号自动挂 ✓')
    # 壳透传与私有回执:桩引擎,不碰真库/OSS
    seen = {}
    class Fake:
        @staticmethod
        def add(*a, **k): seen['add'] = k.get('证件'); return {}
        @staticmethod
        def amend(*a, **k): seen['amend'] = k.get('证件'); return {}
    do_add(['--证件=是'], 'x', 'u', None, Fake); y0 = seen['add']; do_amend(['--证件=否'], 'x', 'u', None, Fake)
    do_add([], 'x', 'u', None, Fake); n0 = seen['add']
    a = note({'文件权限': 'private', '文件说明': '文本命中个人私密特征'}); b = note({'文件权限': 'private', '文件说明': '内容判不了:x;按私有'})
    ok = (y0 == '是' and seen['amend'] == '否' and n0 is None and '按私有保存,不上主页' in a and '证件=否' not in a and '证件=否' in b and note({'文件权限': 'public'}) == '')
    steps.append('壳透传证件与私有回执' + (' ✓' if ok else ' ✗'))
    if not ok: print(json.dumps({'ok': False, 'failed_step': '壳透传证件与私有回执', 'error': '透传或回执文案不符', 'steps': steps}, ensure_ascii=False)); return 1
    print(json.dumps({'ok': True, 'steps': steps, 'note': '真路径:临时库子进程走完 新增→重复→补充(JSON/键值)→非法被拒→撤销→摘证明(列/越界/摘/撤销还原)→新建类别→入新类别;未碰真库/OSS'}, ensure_ascii=False)); return 0

def main():
    argv = sys.argv[1:]
    if '--check' in argv or argv == ['自测']: return run_check()
    sys.path.insert(0, str(_本层('个人信息') / '实现'))
    import 身份   # 微信侧隔离:调用链上库/用户只取上游注入的,自设别库拒;终端照旧
    try: lid = 身份.库(); who = 身份.用户() or 'unknown'
    except 身份.拒绝 as e: fail(str(e))
    if not lid: fail('这位用户还没有绑定资料库,不能入库;请告诉他需要管理员开通。')
    op = val(argv, '操作') or '新增'
    fname = val(argv, '文件'); path = find(fname) if fname else None
    if fname and not path: fail('在收件目录里没找到文件「%s」;请确认文件名与用户发来的一致。' % fname)
    auto = False
    if op == '新增' and not path:
        path = auto_file(argv); auto = bool(path)
    if op == '新增':
        r = do_add(argv, lid, who, path)
        if not r['ok']: fail(explain(r))
        if r.get('已有'):
            refresh_page_later(lid) if r['补了'] else None
            print('库里已有这一条(%s),编号 %s,没有重复入库。%s%s' % (r['现有'], r['id'], ('已按这次给的内容补上缺的字段:%s。' % '、'.join(r['补了'])) if r['补了'] else '这次没有可补的新内容。', note(r))); return 0
        msg = '已入库:%s「%s」%s,编号 %s。该类现有 %d 条。' % (r['label'], r['title'], ('(' + r['date'] + ')') if r['date'] else '', r['id'], r['该类现有'])
        if r['待确认']: msg += '\n以下字段我没有把握,已标为待确认,请向用户核实后用「补充条目」改: ' + ';'.join(r['待确认'])
        if auto: msg += '\n(没传文件名,已按编号在收件目录自动匹配并挂上「%s」。)' % os.path.basename(path)
        if not r['带文件']: msg += '\n【这一条没有挂证明文件】用户若发过原件(含从聊天记录取回的附件),现在就用「补充条目」带 文件=<收件目录里的文件名> 补挂,别说已存好。'
        refresh_page_later(lid)
        msg += note(r)
        print(msg + '\n如果用户说录错了,用「撤销入库」并给这个编号。'); return 0
    if op == '补充':
        r = do_amend(argv, lid, who, path)
        if not r['ok']: fail(amend_usage(lid, val(argv, '编号')) if r.get('error') == '没有要改的内容' else explain(r))
        if not r.get('无变化'): refresh_page_later(lid)
        print(('没有变化,库里已经是这样。' if r.get('无变化') else '已补充「%s」: 改了 %s。改前的值已留痕,可撤销。' % (r['title'], '、'.join('标题' if k == 'title' else k for k in r['改了']))) + note(r)); return 0
    if op == '新建类别':
        r = R.new_kind(lid, who, val(argv, '类别'), val(argv, '中文名'), val(argv, '字段'), val(argv, '身份字段'), val(argv, '单位') or '项', val(argv, '别名'))
        if not r['ok']: fail(explain(r))
        print('已建好类别「%s」(kind=%s,%s),字段:%s。现在用它入库;里面没有条目时主页不显示这一栏。改前快照 %s,建错了请作者回退。' % (r['label'], r['kind'], '用模板定义' if r['来源'] == '模板' else '新建', '、'.join(r['字段']), r['快照'])); return 0
    if op == '撤销':
        r = R.undo(lid, who, val(argv, '编号'))
        if not r['ok']: fail(explain(r))
        refresh_page_later(lid)
        print('%s:「%s」。' % (r['动作'], r['title'])); return 0
    if op in ('删除', '恢复', '回收站', '换证明', '摘证明'):
        import 回收站 as T
        eid = val(argv, '编号')
        if op == '摘证明':
            序 = val(argv, '序号').strip()
            if not 序:
                r = T.证明列表(lid, eid, val(argv, '属性') or None)
                if not r['ok']: fail(r['error'])
                if not r['文件']: print('「%s」(%s)上没有挂%s。可选文件属性:%s。' % (r['标题'], eid, r['标签'], r['可选属性'])); return 0
                print('「%s」(%s)的%s共 %d 份(只列,没改):\n%s\n要摘哪几份,再调一次带 序号=<号>(多个用逗号,如 2,3);别的文件属性用 属性=<中文名>,可选:%s。' % (r['标题'], eid, r['标签'], len(r['文件']), '\n'.join('  %d. %s%s' % (f['序号'], f['名'], '(私有)' if f['私有'] else '') for f in r['文件']), r['可选属性'])); return 0
            r = T.摘证明(lid, eid, 序, val(argv, '属性') or None, ip='wechat', who=who)
            if not r['ok']: fail(r['error'])
            refresh_page_later(lid)
            print('已从「%s」的%s上摘下 %d 份:%s;还剩 %d 份。文件本身没删,用「撤销入库」给这个编号可还原。' % (r['标题'], r['标签'], len(r['摘']), '、'.join(r['摘']), r['剩'])); return 0
        if op == '回收站':
            r = T.清单(lid); 行 = ['%s「%s」%s,%s删,还能恢复%s天' % (x['类别'], x['标题'], x['日期'], x['删除时间'] or '?', x['剩余天数']) for x in r['items']]
            print(('回收站里 %d 条(编号-标题):\n' % len(行)) + '\n'.join('%s %s' % (x['id'], h) for x, h in zip(r['items'], 行)) if 行 else '回收站是空的。'); return 0
        if op == '换证明':
            if not path: fail('没有证明文件:先让用户把新文件发来,文件=收件目录里的文件名')
            r = T.传证明(lid, eid, path, os.path.basename(path), 替换=val(argv, '替换') != '否', ip='wechat', who='微信·' + who, 证件=val(argv, '证件') or None, 属性=val(argv, '属性') or None)
            if not r['ok']: fail(r['error'])
            refresh_page_later(lid); print('已%s证明文件(挂在 %s;%s)。旧文件只从条目上摘下,有留痕,可撤销。%s' % ('替换' if r['替换'] else '补传', r['属性'], '公开' if r['权限'] == 'public' else '按私有保存,不上主页', r.get('说明', ''))); return 0
        if op == '恢复':
            r = T.恢复(lid, eid, ip='wechat', who='微信·' + who)
            if not r['ok']: fail(r['error'])
            refresh_page_later(lid); print('已恢复「%s」(%s)。' % (r['标题'], r['日期'])); return 0
        if val(argv, '确认') == '是':
            r = T.微信确认删除(lid, eid, who)
            if not r['ok']: fail(r['error'])
            refresh_page_later(lid); print('已删除「%s」(%s)。它在回收站里,%d 天内可以说「恢复」找回。' % (r['标题'], r['日期'], r.get('可恢复天数', 30))); return 0
        r = T.微信预览删除(lid, eid, who)
        if not r['ok']: fail(r['error'])
        if r['已在回收站']: print('这条已经在回收站里了。'); return 0
        print('待确认,还没删:%s「%s」(%s)%s,编号 %s。把这一条原样念给用户,问「确认删除这条吗」;他明确说确认/是后,再调一次并带 确认=是。他没说确认就别删。' % (r['类别'], r['标题'], r['日期'], ',带证明文件' if r['有证明'] else '', r['id'])); return 0
    fail('操作只能是 新增 / 补充 / 撤销 / 新建类别 / 删除 / 恢复 / 回收站 / 换证明 / 摘证明')
sys.exit(main() or 0)
