#!/usr/bin/env python3
"""查库(手机助手工具):查/筛/导出当前用户自己的资料库。数字、缺失数、核对链接都由引擎算好,模型照原样转述。
用户绑的库由 环境变量 MB_VAULT 或 --库 参数给定;没绑就如实说没绑。本脚本不读写绑定表。
  --能力=目录                       这个库有哪些类别、能按什么筛(取值代码)
  --能力=查 --类别=patents --条件='status=pending'
  --能力=查 --类别=papers --条件='date=2022-10..2026-10&role=first'   日期可到月到日,含端点;只有年的边界条目单列"无法判断"
  --能力=按基金号查论文 --编号=61876169[,…] [--库=demo1]   → 挂了该基金号的论文 id/题名(编号经归一匹配)
  --能力=论文关联项目 --论文=paper-xxx [--库=demo1]      → 该论文基金号对应的项目(派生,不存副本)
  --能力=原文 --论文=<id|DOI|标题> [--最大字数=8000]        → 该论文全文 MD(OSS 取、本机缓存),超长截断并注明
  --能力=首页 --论文=<id|DOI|标题> [--页数=1]                → 库存 PDF 前几页文字(作者/通讯标记/单位脚注;MD 常把这些裁掉),核作者角色用
  --能力=证明 [--类别=patents] --号或标题=<id|专利号|标题> [--附件=原文|首页|检索证明…] → 该条目证明原件(attrs.proof/index_proof,或指定的文件属性)落 MB_OUT,多份全列;只取本库
  --能力=要点卡 --论文=<id|DOI|标题>                          → 该论文的要点卡(摘要之外的关键数据/方法细节/基金归属/脉络/可引原句,带出处与逐字引文)
  --能力=摘要批量 [--条件=…] [--最多=30] [--每篇字数=300]  → 筛出的论文列 id/期刊/区/角色/摘要,挑代表作用
  --能力=素材包 [--刷新=1]                                  → 该库整份 Markdown 填表素材包(按库指纹缓存,秒回;不含身份证/电话等个人敏感项)
  --能力=库名单                       本机有效库 [{id,name}] 的 JSON 数组(最后一行);上游核绑定用,不进模型工具面
  --能力=导出 --类别=papers --条件='date=2025' [--列=date,journal,zone]   → 在用户 out/ 下生成 xlsx"""
import datetime, json, os, re, subprocess, sys, tempfile
sys.dont_write_bytecode = True
from pathlib import Path
def _本层(名):
    """资料库层的成员目录:按位置表找「资料库」,不数层级。"""
    for p in Path(__file__).resolve().parents:
        if (p / '.zlk-locations.json').is_file(): return p / json.loads((p / '.zlk-locations.json').read_text(encoding='utf-8'))['资料库'] / 名
    raise RuntimeError('找不到位置表 .zlk-locations.json')
E = _本层('引擎')
sys.path.insert(0, str(E))
import 库 as L
import 基金号 as G
NODE = os.environ.get('NODE_BIN') or 'node'
DOCPY = os.path.expanduser(os.environ.get('DOC_READ_PY') or sys.executable)

def val(argv, key): return next((x.split('=', 1)[1] for x in argv if x.startswith('--' + key + '=')), '')
def fail(msg): print(msg, file=sys.stderr); sys.exit(1)
def _引擎错因(p):
    """node 崩时 stderr 末行只是版本号:取 Error 那行,去掉路径(这话会转给用户)。"""
    ls = [x.strip() for x in p.stderr.splitlines() if x.strip()]
    return re.sub(r'/\S*/', '', next((x for x in ls if re.match(r'\w*Error\b', x)), ls[-1] if ls else '未知'))[:120]
def _引擎根(lid, td):
    """给引擎一个临时库根:类别说明副本里 papers 叠加「基金号」筛选(x_grant_codes,codes 型,按归一号相等);库里的类别说明不动。"""
    ks = json.loads(json.dumps(L.kinds(lid)))
    for k in ks:
        if k['kind'] == 'papers' and 'x_grant_codes' not in k['attrs']:
            k['attrs']['x_grant_codes'] = {'label': '基金号', 'type': 'codes', 'show': 'detail', 'filter': 'more',
                'note': '基金号按归一后整号相等匹配(不是子串);「没有标注」= 这篇还没抽到基金号,不等于没挂,不能当成没挂。'}
    d = Path(td) / lid; d.mkdir(parents=True)
    (d / '类别.json').write_text(json.dumps(ks, ensure_ascii=False), encoding='utf-8')
    (d / '条目.jsonl').write_text('', encoding='utf-8')
    return str(Path(td))
def _拆编号(cond):
    """条件里的 id=编号[,…] 由本层按条取(引擎不认 id 键):返回 (编号集合或 None, 其余条件)。"""
    ids, rest = None, []
    for part in (cond or '').split('&'):
        k, eq, v = part.partition('=')
        if eq and k.strip() == 'id': ids = {x.strip() for x in v.split(',') if x.strip()}
        elif part.strip(): rest.append(part)
    return ids, '&'.join(rest)
def query(lid, kind, cond, base='', owner='', sample=5):
    ids, cond = _拆编号(cond); es = L.在库条目(lid, 含待核=True)
    if ids is not None:
        es = [e for e in es if e['id'] in ids]
        if not es: fail('条件不合法,没有给数字。库里没有编号 %s 的条目(编号是样例行行首那串,如 paper-xxx;不是专利号、DOI)。' % ','.join(sorted(ids)))
    with tempfile.TemporaryDirectory(prefix='查库-') as td:      # 条目经 库.entries_full 展开(池+瘦条目→完整条目)后交给查询引擎
        f = Path(td) / '条目.jsonl'
        f.write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in es), encoding='utf-8')   # 待核篇由引擎排除,say 单列条数
        p = subprocess.run([NODE, str(E / '查询.mjs'), '--库', lid, '--类', kind, '--筛', cond, '--base', base, '--称呼', owner, '--样例', str(sample), '--条目文件', str(f)],
                           capture_output=True, text=True, env=dict(os.environ, LIB_ROOT=_引擎根(lid, td + '/r')))
    try: return json.loads(p.stdout)
    except ValueError: fail('查询引擎没有返回结果: ' + _引擎错因(p))

别名 = {'文章': 'papers', '著作': 'books', '书': 'books', '讲座': 'talks', '报告': 'talks', '获奖': 'awards', '奖励': 'awards', '课题': 'projects', '基金': 'projects', '称号': 'honors', '人才称号': 'honors'}
def 归一类别(lid, kind):
    """模型常写中文(论文)或单数(paper):按 kind→大小写/单数→中文名→别名→中文名包含,唯一命中才用;认不出 fail 并带中文名列可用类别。"""
    ks = L.kinds(lid); k = (kind or '').strip(); kl = k.lower()
    hit = lambda xs: xs[0]['kind'] if len({x['kind'] for x in xs}) == 1 and xs else None
    for test in (lambda x: x['kind'] == k, lambda x: x['kind'].lower() in (kl, kl + 's') or x['kind'].lower().rstrip('s') == kl,
                 lambda x: x.get('label', '') == k, lambda x: k in (x.get('aliases') or ()), lambda x: 别名.get(k) == x['kind'],
                 lambda x: k and (k in x.get('label', '') or x.get('label', '') in k)):
        r = hit([x for x in ks if test(x)])
        if r: return r
    fail('条件不合法,没有给数字。这个库没有「%s」这一类(没收录,不是查不到):如实告诉用户库里没有,别换相近类别凑数;要入库先「新建类别」。可用类别:%s' % (k, ','.join('%s(%s)' % (x['kind'], x.get('label', '')) for x in ks)))

键别名 = {'date': ('年', '年份', '年度', '日期', '时间', '发表年', '发表年份', '出版年', 'year', 'years', 'time'),
         'citations': ('引用', '被引', '被引次数', '引用次数', '引用数', '被引数', 'citation', 'cited'),
         'zone': ('分区', '区', '中科院分区', 'jcr分区'), 'role': ('角色', '作者', '作者角色', '本人角色', 'author'),
         'journal': ('期刊', '刊物', '期刊名', '杂志', 'venue'), 'language': ('语言', 'lang'), 'type': ('类型',), 'status': ('状态',), 'level': ('级别',), 'x_grant_codes': ('grant', 'grants', 'fund', '基金', '基金号', '基金编号', '基金项目', '项目号', '项目编号')}
搜索键 = ('title', '标题', '题目', '名称', '题名', '关键词', '关键字', 'keyword', 'kw', 'name')     # 标题包含 → q(引擎按标题和各类别的搜索范围找)
编号键 = ('id', 'ids', '编号', '条目编号', '条目id')                                                     # id=编号 → 本层按条取
显示键 = ('fields', 'field', '字段', '列', 'columns', 'cols', 'limit', '详情', 'detail', 'details', 'show')   # 不是筛选条件(#960 fields=all):略去并注明
有词 = ('有', '是', '有的', '存在', '已上传', 'true', 'y', '1'); 无词 = ('无', '没有', '没', '否', '未上传', 'false', 'n', '0')   # 文件筛选 有/无 → yes/no
日期形 = re.compile(r'^(\d{4}(-\d{1,2}){0,2})?(\.\.)?(\d{4}(-\d{1,2}){0,2})?$')
略去 = []     # 归一时改写或略去的条件,查/导出/摘要批量的回话里注明,不静默
def 略去话(): return ['注意: ' + x for x in 略去]
def 读目录(lid):
    """引擎 --目录 → (目录, 错因);引擎崩或拒绝时目录为 None,不抛。"""
    with tempfile.TemporaryDirectory(prefix='查库-') as td:
        p = subprocess.run([NODE, str(E / '查询.mjs'), '--库', lid, '--目录'], capture_output=True, text=True, env=dict(os.environ, LIB_ROOT=_引擎根(lid, td)))
    try: r = json.loads(p.stdout)
    except ValueError: return None, _引擎错因(p)
    return (r['目录'], '') if '目录' in r else (None, r.get('error') or '未知')
def 筛选项(lid, kind):
    return next((c['filters'] for c in 读目录(lid)[0] or [] if c['kind'] == kind), [])
def 归一条件(lid, kind, cond):
    """模型常写中文键(年=2022、被引=..):按 key→大小写→中文标签→别名→标签包含,唯一命中改写成 key;q 与认得的原样;认不出 fail 并列 key(中文名)。"""
    if not (cond or '').strip(): return cond or ''
    fs = 筛选项(lid, kind)
    if not fs: return cond
    keys = {f['key'] for f in fs}
    def one(k):
        k0 = k.strip(); kl = k0.lower()
        if k0 == 'q' or k0 in keys: return k0
        if kl in 搜索键: return 'q'
        if kl in 编号键: return 'id'
        k1 = re.sub(r'(包含|含有|含|like|contains)$', '', k0, flags=re.I).strip()      # 标题包含= → 标题 → q
        if k1 and k1 != k0: return one(k1)
        for test in (lambda f: f['key'].lower() == kl, lambda f: f.get('label', '') == k0,
                     lambda f: kl in 键别名.get(f['key'], ()),
                     lambda f: k0 and (k0 in f.get('label', '') or f.get('label', '') in k0)):
            xs = {f['key'] for f in fs if test(f)}
            if len(xs) == 1: return xs.pop()
        fail('条件不合法,没有给数字。不支持的筛选项: %s 可用:%s。找标题里的词写 q=词;按编号取一条写 id=编号。' % (k0, ','.join('%s(%s)' % (f['key'], f.get('label', '')) for f in fs)))
    型 = {f['key']: f.get('type') for f in fs}
    def 值(key, v):
        """枚举取值写了中文标签(未分级)就换成代码(unset);逗号多选逐个换,认不出的原样交引擎去拒。文件项 有/无 换 yes/no。"""
        if 型.get(key) == 'file':
            lv = v.strip().lower()
            return 'yes' if lv in 有词 else 'no' if lv in 无词 else v
        if 型.get(key) == 'date' and ',' in v:
            fail('条件不合法,没有给数字。%s 写了逗号(%s):日期区间用 .. 连两端,如 %s=%s(含端点);逗号不是区间,也不能多选。' % (key, v, key, '..'.join(x.strip() for x in v.split(',')[:2])))
        vs = next((f.get('values') for f in fs if f['key'] == key), None)
        if not vs: return v
        反 = {}
        for c, lab in vs.items(): 反.setdefault(str(lab), set()).add(c)
        return ','.join(x if x in vs else (next(iter(反[x])) if len(反.get(x, ())) == 1 else x) for x in (y.strip() for y in v.split(',')))
    def 缺值(key):
        if key == 'q': fail('条件不合法,没有给数字。q(关键词搜索)没写词,条件要写成 q=<词>。')
        if key == 'id': fail('条件不合法,没有给数字。id 没写编号,条件要写成 id=<编号>(样例行行首那串)。')
        f = next(x for x in fs if x['key'] == key)
        fail('条件不合法,没有给数字。%s(%s) 没写取值,条件要写成 %s=<值>。%s。要看各取值分别多少,逐个查(如 %s=%s),别把没写值的条件当成全部。'
             % (key, f.get('label', ''), key, 取值说明(f), key, next(iter(f['values']), '…') if f.get('values') else '…'))
    out = []
    for part in cond.split('&'):
        if '=' not in part and '~' in part: part = part.replace('~', '=', 1)      # title~词:包含写法,当关键词搜
        if '=' not in part:
            p = part.strip()
            if p and 'date' in keys and 日期形.match(p) and p != '..':     # 只写了 2025:当 date=2025
                略去.append('条件「%s」按 date=%s 查的(写法是 键=值)' % (p, p)); out.append('date=' + p); continue
            if p: 缺值(one(p))
            continue
        k, v = part.split('=', 1)
        if k.strip().lower() in 显示键 and k.strip() not in keys:
            略去.append('%s 不是筛选条件,已略去;样例行已是全标题,要某条详情写 id=编号' % part.strip()); continue
        key = one(k)
        if not v.strip(): 缺值(key)
        out.append(key + '=' + (v.strip() if key == 'id' else 值(key, v.strip())))
    return '&'.join(out)

def 取值说明(f):
    """一个筛选项该怎么写值:枚举列 代码(中文),区间/日期/文件给写法。报错与缺值共用。"""
    if f.get('values'): return '可用:' + ','.join('%s(%s)' % (c, lab) for c, lab in f['values'].items())
    return {'date': '日期区间,如 2022-10..2026-10、2025', 'number': '数字区间,如 2020..2024、..2022', 'file': '有无文件:yes 或 no', 'codes': '基金号不能为空,写编号如 61876169'}.get(f.get('type'), '包含的文字')

def cmd_catalog(lid):
    cat, 错因 = 读目录(lid)
    if cat is None: fail('库目录这次没读出来: %s。别猜类别和条件,如实告诉用户稍后再试。' % 错因)
    es = L.在库条目(lid); n = {}
    for e in es: n[e['kind']] = n.get(e['kind'], 0) + 1
    out = ['这个库有这些类别(条数)和可筛选项。条件写法: 键=值,多个条件用 & 连接;值一律用下面括号里的代码,多选用逗号;数字用 2020..2024、..2022、2025 这种区间;日期到月到日:2022年10月到2026年10月 → date=2022-10..2026-10(含端点)。']
    for c in cat:
        待 = L.待核话(len(L.待核条目(lid, c['kind'])), c['unit'])
        out.append('\n■ %s  kind=%s  共 %d %s%s' % (c['label'], c['kind'], n.get(c['kind'], 0), c['unit'], '(%s)' % 待 if 待 else ''))
        for f in c['filters']:
            vs = '  取值: ' + '; '.join('%s=%s' % (k, v) for k, v in f['values'].items()) if f.get('values') else ('  (日期区间) ' + f['format'] if f['type'] == 'date' and f.get('format') else '  (区间)' if f['type'] in ('date', 'number') else '  (yes/no 有无文件)' if f['type'] == 'file' else '  (包含的文字)')
            out.append('  - %s  键=%s%s%s' % (f['label'], f['key'], vs, '  注意:' + f['note'] if f.get('note') else ''))
        if c['search']: out.append('  - 搜索范围(条件里用 q=词): 标题、' + '、'.join(c['search']))
        spec = next((k for k in L.kinds(lid) if k['kind'] == c['kind']), None)
        if spec:                                           # 其余可写字段(不能筛选、也不是文件):入库/补充时可以填,别说"没有字段"
            fk = {f['key'] for f in c['filters']}
            rest = ['%s=%s(%s)' % (k, a['label'], {'text': '文字', 'longtext': '长文字', 'number': '数字', 'date': '日期', 'id': '编号', 'ids': '多个编号', 'people': '人名,分号隔开', 'dates': '多个日期', 'enum': '取值见类别说明', 'enum[]': '多选'}.get(a['type'], a['type']))
                    for k, a in spec['attrs'].items() if k not in fk and a['type'] != 'file' and not k.startswith('x_')]
            if rest: out.append('  - 入库时还可填(不能用来筛选): ' + '; '.join(rest))
    有 = {c['kind'] for c in cat}; 模 = [k for k in L.模板类别(lid) if k['kind'] not in 有]
    if 模: out.append('\n这个库还没有、可以直接入库的类别(第一条入库时自动开;括号里是 kind 和可填属性):' + ';'.join('%s(kind=%s:%s)' % (k.get('label', ''), k['kind'], ','.join(a for a, s in k['attrs'].items() if s['type'] != 'file')) for k in 模))
    out.append('\n材料不属于上面任何类别时别塞进相近的类别,用「新建类别」建好再入库。')
    print('\n'.join(out))

def cmd_query(lid, kind, cond):
    owner = L.profile(lid).get('name', '')
    base = ''; note = ''
    if os.environ.get('LIB_SITE') and os.environ.get('LIB_PUBLISH') != '0':     # 开源版缺省不发布页面;自己有站点才设 LIB_SITE
        try:
            from 发布页 import ensure_page
            base = ensure_page(lid)
        except Exception as e:
            base = ''; note = '(核对页面这次没能生成: %s)' % str(e)[:60]
    r = query(lid, kind, cond, base, owner)
    if not r.get('ok'):
        d = r.get('details') or []; 标 = {f['key']: f.get('values') or {} for f in 筛选项(lid, kind)}
        fail('条件不合法,没有给数字。%s %s' % (r.get('error', ''), ';'.join('%s: %s%s' % (x['key'], x['why'], ' 可用:' + ','.join('%s(%s)' % (c, 标[x['key']][c]) if c in 标.get(x['key'], {}) else str(c) for c in x['allowed']) if x.get('allowed') else '') for x in d) or ('可用类别:' + ','.join(r.get('allowed') or []))))
    out = [r['say'], '核对链接: ' + (r['link'] if base else '(暂无)') + note]
    if r['sample']: out.append('最近的几条(编号 日期 标题;改条目、取证明用编号): ' + ';'.join('%s %s %s' % (s.get('id', ''), s['date'] or '无日期', s['title']) for s in r['sample']))
    if _拆编号(cond)[0] is not None:                        # 按编号取:补期刊、DOI,省得另开网页;不是计数,不给「共 N 篇」和全库链接
        out[:2] = ['按编号取到 %d 条(只是指定的这几条,不是库里总数,别当篇数转述)。' % r['count']]
        m = {e['id']: e for e in L.在库条目(lid)}
        out += ['  %s 期刊/出处: %s;doi: %s' % (s['id'], m[s['id']]['attrs'].get('journal') or '无', m[s['id']]['attrs'].get('doi') or '无') for s in r['sample'] if s.get('id') in m]
    out += ['注意: ' + n for n in r['notes']] + 略去话()
    out.append('(以上数字由系统算好,请原样转述并附核对链接;不要自己重新数。)')
    print('\n'.join(out))

def cmd_export(lid, kind, cond, cols):
    out_dir = os.environ.get('MB_OUT') or fail('没有输出目录')
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    owner = L.profile(lid).get('name', lid)
    spec = next((k for k in L.kinds(lid) if k['kind'] == kind), None)
    if not spec: fail('没有这个类别: ' + kind)
    name = '%s_%s_%s.xlsx' % (owner, spec['label'], datetime.datetime.now().strftime('%Y%m%d-%H%M'))
    cmd = [DOCPY, str(E / '导出.py'), '--库', lid, '--类', kind, '--筛', cond, '--出', os.path.join(out_dir, name), '--称呼', owner] + (['--列', cols] if cols else [])
    p = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, LIB_ROOT=str(L.root()), NODE_BIN=NODE))
    if p.returncode: fail('导出失败: ' + (p.stderr.strip().splitlines() or p.stdout.strip().splitlines() or ['未知'])[-1][:160])
    r = json.loads(p.stdout)
    print('已生成表格「%s」(%d 行)。请用发消息工具把这个文件发给用户。\n%s\n(表格里有一页「说明」,写着筛选条件和没标注的情况。)' % (name, r['行数'], r['摘要']) + ''.join('\n' + x for x in 略去话()))

def run_check():
    """真路径自检:临时库(不碰真库、不发布页、不发微信)里走一遍 目录→查(数对)→非法条件被拒→导出 xlsx;失败写哪一步。"""
    import contextlib, io
    steps = []
    def done(ok, step, why=''):
        steps.append(step)
        if not ok:
            print(json.dumps({'ok': False, 'failed_step': step, 'error': why[:200], 'passed': steps[:-1]}, ensure_ascii=False)); return False
        return True
    if not (subprocess.run([NODE, '--version'], capture_output=True).returncode == 0): return 1 if not done(False, '0 node 在位', 'node 不可用') else 0
    if not os.path.exists(DOCPY): return 1 if not done(False, '0 doc-read 环境在位', DOCPY + ' 不存在') else 0
    with tempfile.TemporaryDirectory(prefix='查库check-') as td:
        td = Path(td); d = td / 'lib' / 'chk'; d.mkdir(parents=True)
        es = [{'id': 'pap-%03d' % i, 'kind': 'papers', 'title': 'Check paper %d' % i, 'date': str(2020 + i % 3),
               'attrs': {'journal': 'J%d' % i, 'zone': 'zone%d' % (1 + i % 3), 'authors': 'A. B', 'doi': '10.1/chk%d' % i}, 'source': {'by': 'check'}, 'secret': False} for i in range(6)]
        es.append({'id': 'pap-del', 'kind': 'papers', 'title': 'Soft deleted', 'date': '2020', 'deleted': True, 'attrs': {'journal': 'J0', 'zone': 'zone1'}, 'source': {'by': 'check'}, 'secret': False})   # 软删:下面「zone1 应为2篇」数进来就红
        (d / '条目.jsonl').write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in es), encoding='utf-8')
        (d / '类别.json').write_text((E / '快照' / '查询导出_类别.json').read_text(encoding='utf-8'), encoding='utf-8')
        (d / '档案.json').write_text('{}', encoding='utf-8')
        old = {k: os.environ.get(k) for k in ('LIB_ROOT', 'MB_OUT')}
        os.environ['LIB_ROOT'] = str(td / 'lib'); os.environ['MB_OUT'] = str(td / 'out')
        try:
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf): cmd_catalog('chk')
                if 'papers' not in buf.getvalue(): return 1 if not done(False, '1 库目录', '目录里没有 papers 类别') else 0
            except BaseException as e: return 1 if not done(False, '1 库目录', repr(e)) else 0
            done(True, '1 库目录')
            try: r = query('chk', 'papers', 'zone=zone1', sample=5)
            except BaseException as e: return 1 if not done(False, '2 查库数数', repr(e)) else 0
            if not r.get('ok') or r.get('count') != 2: return 1 if not done(False, '2 查库数数', '期望 zone1 共 2 篇,得到 %s' % json.dumps(r, ensure_ascii=False)[:150]) else 0
            done(True, '2 查库数数')
            try: bad = query('chk', 'papers', 'zone=不存在的取值')
            except BaseException as e: bad = {'ok': False}
            if bad.get('ok'): return 1 if not done(False, '3 非法条件拒绝', '非法取值没被拒绝,给出了数字') else 0
            done(True, '3 非法条件拒绝')
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf): cmd_export('chk', 'papers', 'zone=zone1', '')
            except BaseException as e: return 1 if not done(False, '4 导出表格', repr(e)) else 0
            xs = list((td / 'out').glob('*.xlsx'))
            if not xs or not xs[0].stat().st_size: return 1 if not done(False, '4 导出表格', '没生成 xlsx') else 0
            done(True, '4 导出表格')
            try: got = [归一类别('chk', x) for x in ('论文', 'paper', 'Papers', '专著')]
            except BaseException as e: return 1 if not done(False, '5 中文类别归一', repr(e)) else 0
            if got != ['papers', 'papers', 'papers', 'books']: return 1 if not done(False, '5 中文类别归一', '论文/paper/Papers/专著 → %s' % got) else 0
            done(True, '5 中文类别归一')
            try:
                c = 归一条件('chk', 'papers', '年=2021&被引=..100&Zone=zone1&作者角色=first')
                r = query('chk', 'papers', 归一条件('chk', 'papers', '年份=2021'))
                buf = io.StringIO()
                with contextlib.redirect_stderr(buf):
                    try: 归一条件('chk', 'papers', '影响因子=5'); rej = ''
                    except SystemExit: rej = buf.getvalue()
            except BaseException as e: return 1 if not done(False, '6 中文筛选键归一', repr(e)) else 0
            if c != 'date=2021&citations=..100&zone=zone1&role=first' or not r.get('ok') or r.get('count') != 2 or 'date(年份)' not in rej:
                return 1 if not done(False, '6 中文筛选键归一', '改写=%s 年份=2021 计数=%s 拒绝=%s' % (c, r.get('count'), rej[:80])) else 0
            done(True, '6 中文筛选键归一')
        finally:
            for k, v in old.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v
    print(json.dumps({'ok': True, 'note': '真路径通:临时库 目录→查(zone1=2篇)→非法条件被拒→导出xlsx→中文类别归一→中文筛选键归一', 'passed': steps}, ensure_ascii=False)); return 0

def _简(es, ids):
    m = {e['id']: e for e in es}
    return [{'id': i, 'title': m[i].get('title', ''), 'date': m[i].get('date', '')} for i in ids if i in m]

def cmd_grant_papers(lid, 编号):
    ids = G.按基金号查论文(lid, 编号); es = L.在库条目(lid)
    print(json.dumps({'ok': True, '库': lid, '编号': 编号, '论文数': len(ids), '论文': _简(es, ids)}, ensure_ascii=False))

def cmd_paper_projects(lid, 论文):
    ids = G.论文关联项目(lid, 论文); es = L.在库条目(lid)
    print(json.dumps({'ok': True, '库': lid, '论文': 论文, '项目数': len(ids), '项目': _简(es, ids)}, ensure_ascii=False))

def _缓存目录():
    d = Path(os.environ.get('ZLK_DATA') or (Path.home() / '.local' / 'share' / 'ling')) / '资料库' / '_原文缓存'
    d.mkdir(parents=True, exist_ok=True); return d

def _定位论文(lid, 键):
    """按 id / DOI / 标题(精确→包含)找论文;返回 (条目, 错误话)。多重命中不猜,列出来让调用方再指定。"""
    键 = (键 or '').strip()
    if not 键: return None, '缺少论文(写 id、DOI 或标题)'
    ps = [e for e in L.在库条目(lid) if e['kind'] == 'papers']
    k = 键.lower().replace('https://doi.org/', '')
    for f in (lambda e: e['id'] == 键, lambda e: (e['attrs'].get('doi') or '').lower() == k,
              lambda e: (e.get('title') or '').strip().lower() == k, lambda e: k in (e.get('title') or '').lower()):
        hit = [e for e in ps if f(e)]
        if len(hit) == 1: return hit[0], ''
        if len(hit) > 1:
            return None, '「%s」命中 %d 篇,请改用 id 再取:\n%s' % (键, len(hit), '\n'.join('  %s  %s(%s)' % (e['id'], e['title'][:70], e.get('date', '')) for e in hit[:10]))
    return None, '库里没有「%s」这篇论文(这不等于没发表,可能只是没入库)。' % 键

def _缓存名(键): return ''.join(c if c.isalnum() or c in '._-' else '_' for c in 键)

def _取件(lid, 键, out=None):
    """只取本库名下的 OSS 键(库.本库键:<库id>/… 或 库/<库id>/…,键来自库条目,不收调用方传的);内部取时去掉 ZLK_CALLER(对外闸挡的是微信侧直调 OSS,不是查库代读自己库的原文)。"""
    if not L.本库键(lid, 键): return None, '这份文件的存放位置不属于这个库,不取'
    out = Path(out) if out else _缓存目录() / _缓存名(键)
    if out.is_file() and out.stat().st_size: return out, ''
    p = subprocess.run(['zlk-ext', 'OSS', 'get', 键, str(out)], capture_output=True, text=True, timeout=120, env={k: v for k, v in os.environ.items() if k != 'ZLK_CALLER'})
    if out.is_file() and out.stat().st_size: return out, ''
    out.unlink(missing_ok=True)
    return None, ((p.stdout + p.stderr).strip().splitlines() or ['未知'])[-1][:120]

def cmd_fulltext(lid, 论文, 最大字数):
    e, err = _定位论文(lid, 论文)
    if not e: fail(err)
    a = e['attrs']; 头 = '【%s】%s %s,%s;doi=%s;id=%s' % ('论文', e.get('title', ''), e.get('date', ''), a.get('journal', ''), a.get('doi', ''), e['id'])
    键 = a.get('x_md_oss_key') or a.get('md_oss_key')
    if not 键:
        print(头 + '\n这篇没有原文(库里没存原文 MD),只有摘要,请如实告诉用户,别编正文:\n' + (a.get('abstract') or '(摘要也没有)')); return
    f, err = _取件(lid, 键)
    if not f: fail('原文取不到(%s),请如实说,别编。' % err)
    t = f.read_text(encoding='utf-8', errors='replace'); n = len(t)
    cut = n > 最大字数 > 0
    if cut: t = t[:最大字数]
    print('%s\n原文共 %d 字,%s。\n----\n%s' % (头, n, '这里只给前 %d 字(要更多调大 最大字数)' % 最大字数 if cut else '全文如下', t))
    if a.get('x_pdf_oss_key'): print('----\n(原文 MD 可能裁掉了首页作者脚注;要核通讯作者/单位,用「首页」取库存 PDF 首页,不必重下论文。)')

def _链接键(v):
    """文件属性值(链接、链接列表、'[..]' 形字符串)→ [(链接, OSS 键)]。"""
    from urllib.parse import urlparse, unquote
    v = v or []
    if isinstance(v, str):
        try: v = json.loads(v.replace("'", '"')) if v.strip().startswith('[') else [v]
        except ValueError: v = re.findall(r'https?://[^\s\'",\]]+', v)
    return [(u, unquote(urlparse(u).path.lstrip('/'))) for u in v if isinstance(u, str) and u.strip()]

def _首页键(lid, a):
    """首页读哪份:fulltext 里本库最后一份 库内 PDF,没有才用 x_pdf_oss_key(换原文只改 fulltext,x_pdf_oss_key 会停在旧件)。"""
    from urllib.parse import urlparse
    ks = [k for u, k in _链接键(a.get('fulltext')) if (urlparse(u).hostname or '').startswith('files.') and L.本库键(lid, k) and k.lower().endswith('.pdf')]
    return ks[-1] if ks else (a.get('x_pdf_oss_key') or '')

def cmd_firstpage(lid, 论文, 页数):
    """库存 PDF(_首页键 选)的前几页文字:MD 转换常丢首页脚注(通讯 *、Correspondence、单位),核作者角色看这里。只缓存抽出的前 3 页文字,PDF 用完即删。"""
    e, err = _定位论文(lid, 论文)
    if not e: fail(err)
    a = e['attrs']; 头 = '【首页】%s %s,%s;doi=%s;id=%s' % (e.get('title', ''), e.get('date', ''), a.get('journal', ''), a.get('doi', ''), e['id'])
    键 = _首页键(lid, a)
    if not 键: print(头 + '\n这篇库里没存 PDF,首页取不到;作者信息只能看「原文」开头或「摘要批量」的作者列。请如实说,别猜通讯作者。'); return
    if not L.本库键(lid, 键): fail('这篇 PDF 的存放位置不属于这个库,不取')
    缓 = _缓存目录() / (_缓存名(键) + '.前3页.txt')
    if not (缓.is_file() and 缓.stat().st_size):
        with tempfile.TemporaryDirectory() as td:
            f, err = _取件(lid, 键, Path(td) / 'a.pdf')
            if not f: fail('PDF 取不到(%s),请如实说,别猜。' % err)
            with open(f, 'rb') as fh:
                if fh.read(4) != b'%PDF': fail('库里存的原文不是 PDF,首页取不到,请如实说,别猜通讯作者。')
            try: p = subprocess.run(['pdftotext', '-f', '1', '-l', '3', '-layout', str(f), '-'], capture_output=True, text=True, timeout=60)
            except FileNotFoundError: fail('本机缺 pdftotext(poppler-utils),首页抽不了,请如实说。')
            if p.returncode: fail('PDF 抽字失败(%s),请如实说,别猜。' % (p.stderr.strip().splitlines() or ['未知'])[-1][:120])
        缓.write_text(p.stdout, encoding='utf-8')
    页 = 缓.read_text(encoding='utf-8', errors='replace').split('\f')
    t = '\n\f\n'.join(x.rstrip() for x in 页[:max(1, min(页数, 3))]).strip()
    if not t: print(头 + '\n这篇 PDF 首页抽不出文字(可能是扫描件),请如实说,别猜通讯作者。'); return
    print(头 + '\n以下是库存 PDF 前 %d 页文字(排版原样;通讯标记:作者后的 * / ✉(Elsevier 的星号常抽成 n、nn)与 Correspondence、Corresponding author、CONTACT 行;单位在脚注;首页是期刊封面、没见作者脚注就加 页数=2)。据此核作者角色,原样引用,别补。\n----\n%s' % (max(1, min(页数, 3)), t))

def _证明键(a):
    """条目 attrs.proof(论文是 index_proof)里的 OSS 链接 → [(链接, 键)];字符串、列表、'[..]' 形字符串都认。"""
    from urllib.parse import urlparse, unquote
    v = a.get('proof') or a.get('index_proof') or []
    if isinstance(v, str):
        try: v = json.loads(v.replace("'", '"')) if v.strip().startswith('[') else [v]
        except ValueError: v = re.findall(r'https?://[^\s\'",\]]+', v)
    return [(u, unquote(urlparse(u).path.lstrip('/'))) for u in v if isinstance(u, str) and u.strip()]

def _附件键(lid, e, 附件):
    """指定附件(文件属性的键或中文名,如 检索证明/原文/首页/证书)→ (标签, [(链接, 键)]);论文 原文 另带 x_pdf_oss_key,且首页读的那份排第一。认不出 fail 并列可选。"""
    spec = next((k for k in L.kinds(lid) if k['kind'] == e['kind']), {'attrs': {}})
    fs = [k for k, a in spec['attrs'].items() if a.get('type') == 'file']
    z = 附件.strip(); 标 = lambda k: spec['attrs'][k].get('label') or k
    hit = [k for k in fs if z in (k, 标(k))] or [k for k in fs if z in 标(k)]
    if len(hit) != 1: fail('「%s」这类条目没有叫「%s」的附件%s。可选:%s' % (e['kind'], z, '(命中多个)' if hit else '', '、'.join('%s(%s)' % (标(k), k) for k in fs) or '无'))
    k = hit[0]; ps = _链接键(e['attrs'].get(k))
    if k == 'fulltext':
        x = e['attrs'].get('x_pdf_oss_key')
        if x and x not in [b for _, b in ps]: ps = [('', x)] + ps
        首 = _首页键(lid, e['attrs'])
        i = next((n for n, (_, b) in enumerate(ps) if b == 首), 0)
        if i: ps = [('', 首)] + ps[:i] + ps[i + 1:]   # 链接置空 = 序号已与属性不同,cmd_proof 据此不说「同摘证明序号」
    return 标(k), ps

def _号形(s):
    """专利/申请号归一:大写、去 ZL/CN 与非字母数字;返回 (全, 去校验位)。"""
    t = re.sub(r'[^0-9A-Z]', '', str(s).upper())
    t = re.sub(r'^(ZL|CN)', '', t)
    return t, (t[:-1] if len(t) >= 10 else t)

def _号值(e):
    out = [e['id']]
    for k, v in e['attrs'].items():
        if k.startswith('x_') or k in ('abstract', 'proof', 'index_proof'): continue
        for x in (v if isinstance(v, list) else [v]):
            if isinstance(x, (str, int)) and len(str(x)) <= 80: out.append(str(x))
    return out

def _定位条目(lid, kind, 键):
    """按 id / 号(专利号容忍 ZL、CN、点、校验位写法)/ 标题(精确→包含)找条目;只在本库在库条目里找。"""
    键 = (键 or '').strip()
    if not 键: return [], '缺少号或标题(写 id、专利号/DOI、或标题)'
    es = [e for e in L.在库条目(lid) if (not kind or e['kind'] == kind)]
    k = 键.lower(); 全, 短 = _号形(键)
    def 号合(e):
        if len(全) < 8: return False
        for x in _号值(e):
            a, b = _号形(x)
            if len(a) >= 8 and (a == 全 or b == 短 or b == 全 or a == 短): return True
        return False
    for f in (lambda e: e['id'] == 键, 号合, lambda e: (e.get('title') or '').strip().lower() == k, lambda e: k in (e.get('title') or '').lower()):
        hit = [e for e in es if f(e)]
        if hit: return hit, ''
    return [], '库里没有「%s」(这不等于没有这件事,可能只是没入库)。' % 键

def cmd_proof(lid, kind, 键, 附件=''):
    """取本库条目的证明原件落 MB_OUT(out/):只取本库名下的键,不对外发送;一条多份全取全列。附件=别的文件属性(原文/首页/检索证明…)时取那一项。"""
    out_dir = os.environ.get('MB_OUT') or fail('没有输出目录(终端直跑写 MB_OUT=<目录>;经助手调用会自动落输出目录)')
    hit, err = _定位条目(lid, kind, 键)
    if not hit: fail(err)
    if len(hit) > 1:
        fail('「%s」命中 %d 条,请改用 id 再取:\n%s' % (键, len(hit), '\n'.join('  %s  %s(%s;证明 %d 份)' % (e['id'], (e.get('title') or '')[:60], e.get('date', ''), len(_证明键(e['attrs']))) for e in hit[:10])))
    e = hit[0]
    标, ps = _附件键(lid, e, 附件) if 附件.strip() else ('证明', _证明键(e['attrs']))
    头 = '【%s】%s;id=%s;类别=%s' % (标, e.get('title', ''), e['id'], e['kind'])
    if not ps: print(头 + '\n这条库里没有存%s附件,请如实告诉用户,别编;需要的话请用户自己发原件。' % 标); return
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    行 = []
    for i, (u, 键_) in enumerate(ps, 1):
        名 = _缓存名(os.path.basename(键_))[-80:]
        f, er = _取件(lid, 键_, Path(out_dir) / ('%s-%s%d-%s' % (e['id'], _缓存名(标), i, 名)))
        行.append('  %d. %s' % (i, f) if f else '  %d. 取不到(%s)' % (i, er))
    同序 = '' if any(not u for u, _ in ps) else ';序号即「入库 摘证明」的序号'   # 原文前插的库存 PDF 不在附件属性上,序号对不上就不说
    print('%s\n共 %d 份%s原件,已落本机(只在本机,没有发给任何人;要插进材料用路径,要发给用户须另行用发消息工具%s):\n%s' % (头, len(ps), 标, 同序, '\n'.join(行)))

def _要点卡模块():
    try:
        import 要点卡 as K
        return K
    except Exception:
        return None

def cmd_keypoints(lid, 论文):
    e, err = _定位论文(lid, 论文)
    if not e: fail(err)
    a = e['attrs']; 头 = '【要点卡】%s %s,%s;doi=%s;id=%s' % (e.get('title', ''), e.get('date', ''), a.get('journal', ''), a.get('doi', ''), e['id'])
    K = _要点卡模块()
    卡 = K.取要点卡(K.去重键(e)) if K and hasattr(K, '取要点卡') else None
    if not 卡:
        print(头 + '\n这篇暂时没有要点卡(只做了中科院一区且本人一作/通讯的论文)。请如实告诉用户,改用「摘要批量」或「原文」,别编内容。'); return
    print(头 + '\n以下要点卡由模型据原文整理,每条附出处与原文逐字引文(已校验);带【推断】的是据同库论文的推断,引用时须注明。\n' + (卡 if isinstance(卡, str) else json.dumps(卡, ensure_ascii=False, indent=1)))

def cmd_abstracts(lid, 条件, 最多, 每篇字数):
    r = query(lid, 'papers', 条件, sample=100000)
    if not r.get('ok'): fail('条件不合法,没有给结果。%s' % r.get('error', ''))
    m = {e['id']: e for e in L.在库条目(lid)}; rows = []
    K = _要点卡模块(); 有 = (lambda e: bool(K and hasattr(K, '有要点卡') and K.有要点卡(K.去重键(e)))) if K else (lambda e: False)
    for s in r['sample'][:最多]:
        a = m[s['id']]['attrs']; ab = (a.get('abstract') or '').strip()
        ck = {re.sub(r'[^a-z0-9一-鿿]+', '', str(c).lower()) for c in (a.get('x_corresponding_authors_extracted') or [])}
        作者 = ', '.join(n + ('*' if re.sub(r'[^a-z0-9一-鿿]+', '', n.lower()) in ck else '') for n in [x.get('name', '') for x in (a.get('x_authorships') or []) if isinstance(x, dict)] or [t.strip() for t in re.split(r'[,;，；]', str(a.get('authors') or '')) if t.strip()])
        rows.append('%s | %s | %s | %s | 区%s | %s | 被引%s | 作者(通讯加*): %s | IF%s%s | %s' % (s['id'], s['date'], s['title'][:90], a.get('journal', ''), a.get('zone', '?'), '/'.join(a.get('role') or []) or '-', a.get('citations', a.get('x_gs_citations', '?')), 作者 or '库里无作者', a.get('x_cas_if', '?'), ' TOP' if a.get('x_cas_zone_top') is True else '',
                    ('摘要: ' + ab[:每篇字数] + ('…' if len(ab) > 每篇字数 else '')) if ab else '(无摘要)' ) + ('' if a.get('x_md_oss_key') else ' [无原文]') + (' [有要点卡]' if 有(m[s['id']]) else ''))
    待 = L.待核话(r.get('待核'))
    print('满足条件共 %d 篇%s,下列 %d 篇(条件为空即全部):\n%s\n要读全文用「原文」,传上面的 id;标 [有要点卡] 的先用「要点卡」(比摘要和原文更省、带出处)。' % (r['count'], '(%s)' % 待 if 待 else '', len(rows), '\n'.join(rows)) + ''.join('\n' + x for x in 略去话()))

def cmd_pack(lid, 刷新):
    import 素材包 as P
    文本, 信 = P.生成(lid, 刷新=刷新)
    print('【素材包】%s(%d 字节,%s)。以下是该库已整理好的事实,写表/写材料直接取用;缺失项在每节末尾,如实说,别编。\n----\n%s' % (L.profile(lid).get('name', lid), 信['大小'], '缓存命中' if 信['命中缓存'] else '刚重新生成', 文本))

def cmd_vaults():
    """库名单:本机有效库 [{id,name}](库目录不以 _ 开头且有 条目.jsonl);上游据此核开通码绑定,不进模型工具面。"""
    try:
        r = L.root(); v = []
        for d in sorted(r.iterdir() if r.is_dir() else []):
            if d.is_dir() and not d.name.startswith('_') and (d / '条目.jsonl').is_file():
                v.append({'id': d.name, 'name': str(L.profile(d.name).get('name') or '')})
    except Exception as e: fail('库名单取不到: %s' % str(e)[:120])
    print(json.dumps(v, ensure_ascii=False))

def main():
    argv = sys.argv[1:]
    if '--check' in argv: return run_check()
    if val(argv, '能力') == '库名单': return cmd_vaults()
    # 微信侧隔离:调用来自上游进程链 → 库只取上游注入的 MB_VAULT(判法复用 个人信息/实现/身份.探);
    # 自设 MB_VAULT/MB_USER 不同或 --库 指到别的库一律拒。不在链上(本地终端)照旧可看全部库。
    sys.path.insert(0, str(_本层('个人信息') / '实现'))
    import 身份
    try: 链 = 身份.探()
    except 身份.拒绝 as e: fail(str(e))
    if 链 is not None:
        lid = (链[1] or '').strip()
        自报 = val(argv, '库').strip()
        if 自报 and 自报 != lid: fail('微信里只能查上游为这位用户绑定的库;--库 指到别的库不认。')
    else:
        自报 = val(argv, '库') or next((x.split('=', 1)[1] for x in argv if x.startswith('库=')), '')   # 直跑脚本兼认裸 库=
        lid = (os.environ.get('MB_VAULT') or 自报 or '').strip()   # 终端:绑定优先,没绑才认 --库
        if not lid:   # 终端没库:不转多余参数,给出能用的写法与库 id
            try: ids = ' '.join(d.name for d in sorted(L.root().iterdir()) if d.is_dir() and not d.name.startswith('_') and (d / '条目.jsonl').is_file())
            except Exception: ids = '(库名单取不到)'
            fail('调用要指明库:\n  MB_VAULT=<库id> python3 %s <函数> <参数…>\n  或直跑 python3 %s --能力=<能力> --库=<库id>\n可用库 id:%s' % (os.path.abspath(__file__), os.path.abspath(__file__), ids))
    if not lid: fail('这位用户还没有绑定资料库,先别查;请告诉他需要管理员开通。')
    if not L.exists(lid): fail('绑定的资料库(%s)还没有数据,请告诉他资料库还在建设中。' % lid)
    try: L.kinds(lid)
    except (OSError, ValueError): fail('绑定的资料库(%s)不完整:类别说明缺失或损坏,现在查不了,没有数字。请如实告诉用户,需要管理员修复。' % lid)
    cap = val(argv, '能力') or '查'
    if cap == '目录': return cmd_catalog(lid)
    if cap == '查':
        if val(argv, '类别').strip() in ('', '?', '？', '*', 'all', '全部', '所有', '目录'):    # 没写类别或写 ?:直接给目录,一步到位
            print('(类别没写或写了「%s」:下面是库目录,按里面的 kind 再查。)' % val(argv, '类别').strip()); return cmd_catalog(lid)
        kind = 归一类别(lid, val(argv, '类别'))
        return cmd_query(lid, kind, 归一条件(lid, kind, val(argv, '条件')))
    if cap == '导出':
        kind = 归一类别(lid, val(argv, '类别') or fail('缺少类别'))
        return cmd_export(lid, kind, 归一条件(lid, kind, val(argv, '条件')), val(argv, '列'))
    if cap == '按基金号查论文': return cmd_grant_papers(lid, val(argv, '编号') or fail('缺少编号'))
    if cap == '论文关联项目': return cmd_paper_projects(lid, val(argv, '论文') or fail('缺少论文 id'))
    if cap == '素材包': return cmd_pack(lid, val(argv, '刷新') in ('1', 'yes', 'true'))
    if cap == '原文': return cmd_fulltext(lid, val(argv, '论文'), int(val(argv, '最大字数') or 8000))
    if cap == '首页': return cmd_firstpage(lid, val(argv, '论文'), int(val(argv, '页数') or 1))
    if cap == '证明':
        kind = 归一类别(lid, val(argv, '类别')) if val(argv, '类别') else ''
        return cmd_proof(lid, kind, val(argv, '号或标题'), val(argv, '附件'))
    if cap == '要点卡': return cmd_keypoints(lid, val(argv, '论文'))
    if cap == '摘要批量': return cmd_abstracts(lid, 归一条件(lid, 'papers', val(argv, '条件')), int(val(argv, '最多') or 30), int(val(argv, '每篇字数') or 300))
    fail('能力只能是 目录 / 查 / 导出 / 素材包 / 按基金号查论文 / 论文关联项目 / 原文 / 首页 / 证明 / 要点卡 / 摘要批量')
sys.exit(main() or 0)
