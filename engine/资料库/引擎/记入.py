"""增库:新增 / 补充 / 撤销。模型先用「读文件」看懂材料,再把抽出的字段交给这里;这里只做校验、去重、落库、留痕。
  记入(库, 谁, 类别, 标题, 日期, 属性JSON, 文件名(可多份), 待确认, 文件属性)   补充(库, 谁, 编号, 属性JSON, 文件名(可多份), 文件属性)   撤销(库, 谁, 编号)   新建类别(库, 谁, 类别, 中文名, 字段JSON, 身份字段, …)
返回 dict;ok=False 时带 error 与 allowed(可用取值),不落库。"""
import datetime, hashlib, json, os, re, shutil, sys
sys.dont_write_bytecode = True
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L
import 版本 as V
import 身份号 as H

DATE_RE = re.compile(r'^\d{4}(-\d{2}(-\d{2})?)?$')
def _err(msg, **kw): return dict(ok=False, error=msg, **kw)
def _spec(lid, kind):
    s = next((k for k in L.kinds(lid) if k['kind'] == kind), None)
    return s
def _split(v): return [x.strip() for x in re.split(r'[;；、,，\n]', v) if x.strip()] if isinstance(v, str) else list(v)

def clean_attrs(spec, raw):
    """按类别说明校验并规整属性。返回 (attrs, 错误列表)。文件类属性不走这里(由「文件」参数处理)。"""
    out, errs = {}, []
    for k, v in (raw or {}).items():
        if v in (None, '', [], {}): continue
        a = spec['attrs'].get(k)
        if k.startswith('x_'): out[k] = v; continue                                  # 自由附加项,标明未声明
        if not a: errs.append(dict(key=k, why='类别说明里没有这个属性', allowed=[x for x in spec['attrs'] if spec['attrs'][x]['type'] != 'file'])); continue
        t = a['type']
        if t == 'file': errs.append(dict(key=k, why='文件请用「文件」参数,不要放在属性里')); continue
        if t == 'enum':
            if v not in a.get('values', {}): errs.append(dict(key=k, why='不认识的取值 %s' % v, allowed=list(a['values']))); continue
            out[k] = v
        elif t == 'enum[]':
            vs = _split(v); bad = [x for x in vs if x not in a.get('values', {})]
            if bad: errs.append(dict(key=k, why='不认识的取值 %s' % ','.join(bad), allowed=list(a['values']))); continue
            out[k] = vs
        elif t == 'date':
            if not DATE_RE.match(str(v)): errs.append(dict(key=k, why='日期应为 2025 或 2025-06 或 2025-06-11')); continue
            out[k] = str(v)
        elif t == 'number':
            try: out[k] = float(v) if '.' in str(v) else int(v)
            except (ValueError, TypeError): errs.append(dict(key=k, why="应为数字")); continue
        elif t in ('people', 'ids', 'dates'): out[k] = _split(v)
        else: out[k] = str(v).strip()
    return out, errs

def _区分值(spec, attrs, k):
    """「区分」字段的可比值:枚举取整值;文字按分号、顿号、换行拆成名称集合,归一。没填或 unset → 空集。"""
    v = attrs.get(k)
    if v in (None, '', [], 'unset'): return set()
    枚举 = ((spec.get('attrs') or {}).get(k) or {}).get('type', '').startswith('enum')
    vs = v if isinstance(v, list) else [v] if 枚举 else re.split(r'[;；、\n]', str(v))
    return {n for n in (L.norm_title(str(x)) for x in vs) if n}

_汉 = re.compile(r'[一-鿿]')
def _名单不相交(a, b):
    """两份获奖人名单完全不相交:任一边的某个名字出现在对方整串里就算重合;任一方没填、一方含中文另一方全西文(没法比)不算。"""
    def 拆(v):
        串 = '、'.join(map(str, v)) if isinstance(v, list) else str(v or '')
        名 = []
        for 段 in re.split(r'[;；、,，\n]', 串):
            词 = 段.split()
            名 += 词 if 词 and all(re.fullmatch(r'[一-鿿·]{2,}', w) for w in 词) else [段]      # 空格分开的中文名逐个算;「张 三」、西文名整段算
        return [n for n in map(L.norm_title, 名) if n], L.norm_title(串)
    (x, xs), (y, ys) = 拆(a), 拆(b)
    if not x or not y or bool(_汉.search(xs)) != bool(_汉.search(ys)): return False
    return not (any(n in ys for n in x) or any(n in xs for n in y))

def 区分不同(spec, a, b):
    """类别定义「区分」列的字段,任一个两边都填了且对不上 → 另一件。对不上:获奖人(winner)是名单完全不相交,其余是没有一个名称相同。"""
    for k in spec.get('区分') or []:
        if k == 'winner':
            if _名单不相交(a.get(k), b.get(k)): return True
            continue
        x, y = _区分值(spec, a, k), _区分值(spec, b, k)
        if x and y and not x & y: return True
    return False

def identity_key(spec, title, date, attrs):
    for k in spec.get('identity') or []:
        if attrs.get(k):
            g = attrs.get('group') if k == 'certificate_no' else None            # 指导老师的奖与学生的奖共证书号,编号要分开
            return '%s:%s%s' % (k, str(attrs[k]).lower(), ('|' + g) if g else '')
    尾 = ''.join('|%s=%s' % (k, '+'.join(sorted(v))) for k in spec.get('区分') or [] for v in [_区分值(spec, attrs, k)] if v)
    return 'title:%s|%s%s' % (L.norm_title(title), (date or '')[:4], 尾)
def file_attr(spec):
    fs = [k for k, a in spec['attrs'].items() if a['type'] == 'file']
    return next((k for k in fs if spec['attrs'][k].get('show') == 'file'), fs[0] if fs else None)

_判 = None
def _判定件():
    """按路径加载 服务/fields/证件判定.py(模块内往上找 服务/,不复制)。"""
    global _判
    if _判: return _判
    import importlib.util
    for up in Path(__file__).resolve().parents:
        f = up / '服务' / 'fields' / '证件判定.py'
        if f.is_file():
            sp = importlib.util.spec_from_file_location('证件判定', f); m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m); _判 = m; return m
    raise RuntimeError('找不到 服务/fields/证件判定.py')

def _md8(path):
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for c in iter(lambda: f.read(1 << 20), b''): h.update(c)
    return h.hexdigest()[:8]

def _传公开(lid, kind, path, h):
    """proofs 前缀,公开读;同 key 已存在不动它(含 ACL)。返回 URL。"""
    b = L.bucket()
    key = '库/%s/proofs/%s/%s-%s' % (lid, kind, h, os.path.basename(path))
    if not b.object_exists(key): b.put_object_from_file(key, path, headers={'x-oss-object-acl': 'public-read'})
    return L.oss_url(key)

def _传私有(lid, kind, path, h):
    """private 前缀(key 不含原文件名),一次设私有;proofs 下同内容旧 key 若在,只收紧。返回 key。"""
    b = L.bucket()
    old = '库/%s/proofs/%s/%s-%s' % (lid, kind, h, os.path.basename(path))
    if b.object_exists(old): b.put_object_acl(old, 'private')
    key = '库/%s/private/%s/%s%s' % (lid, kind, h, os.path.splitext(path)[1].lower())
    if not b.object_exists(key): b.put_object_from_file(key, path, headers={'x-oss-object-acl': 'private'})
    else: b.put_object_acl(key, 'private')
    return key

def _存(lid, kind, path, 证件=None):
    """判权限并上传。返回 dict(权限, 说明, url|key)。OSS 不可用报 RuntimeError。"""
    b = L.bucket()
    if not b: raise RuntimeError('OSS 暂时连不上,文件没存,条目也没写')
    j = _判定件().判定(path, None, 证件 if 证件 in ('是', '否') else None)
    h = _md8(path)
    if j['权限'] == 'public': return dict(权限='public', 说明=j.get('说明', ''), url=_传公开(lid, kind, path, h))
    return dict(权限='private', 说明=j.get('说明', ''), key=_传私有(lid, kind, path, h))

def put_file(lid, kind, path, 证件=None):
    """材料文件 → OSS。返回公开 URL(导入三方评价用);判私有时抛 RuntimeError(它的调用要带文件属性,不能挂私有文件)。"""
    r = _存(lid, kind, path, 证件)
    if r['权限'] == 'private': raise RuntimeError('这份文件含个人私密信息,已存为私有,不能作为公开文件属性挂上')
    return r['url']

def duplicate_of(es, kind, spec, title, date, attrs):
    """同一件事是否已在库:先比身份属性的值(按 身份号.归一,专利三栏号跨栏比),两边号不同即另一件;否则「区分」对不上即另一件,再比 标题归一+年份。与编号怎么算无关。"""
    for e in es:
        if e['kind'] != kind: continue
        ids = spec.get('identity') or []
        if kind == 'patents':
            if H.专利同件(attrs, e['attrs']): return e
            if H.专利号冲突(attrs, e['attrs']): continue
            ids = [k for k in ids if k not in H.专利号栏]
        for k in ids:
            a, b = attrs.get(k), e['attrs'].get(k)
            if k == 'certificate_no' and a and b and attrs.get('group') != e['attrs'].get('group') and attrs.get('group') and e['attrs'].get('group'): continue    # 指导老师的奖与学生的奖共用一张证书,不算重复
            if H.同号(a, b): return e
        if kind != 'papers' and any(H.号不同(attrs.get(k), e['attrs'].get(k)) for k in ids): continue   # 身份号两边都有且不同:另一件;论文走下面的版本规则
        if 区分不同(spec, attrs, e['attrs']): continue
        d1, d2 = attrs.get('doi'), e['attrs'].get('doi')
        if kind == 'papers' and d1 and d2 and str(d1).lower() != str(d2).lower() and V.版本不同(V.条形(attrs), V.条形(e['attrs'])): continue   # 同题的会议版与期刊版是两篇
        ya, yb = (e['date'] or '')[:4], (date or '')[:4]
        if L.norm_title(e['title']) == L.norm_title(title) and (ya == yb or not ya or not yb or 'doi' in (spec.get('identity') or [])): return e   # 论文以 DOI 为身份,同题不论年份;其余类别一方没写年份也算同一条
    return None
def _find(es, eid): return next((e for e in es if e['id'] == eid), None)
def _brief(e): return '%s·%s·%s' % (e['kind'], e['date'] or '无日期', e['title'][:30])

def _挂文件(lid, kind, spec, cur, filepath, 证件, 属性=None):
    """一份或多份文件 → (新属性增量, 回执列表, 错误)。属性缺省=类别主文件属性;公开文件追加进该属性(已有则成列表,不覆盖),私有进 x_私有文件。"""
    paths = [filepath] if isinstance(filepath, str) else list(filepath)
    fa = 属性 or file_attr(spec)
    if 属性 and (属性 not in spec['attrs'] or spec['attrs'][属性]['type'] != 'file'):
        return None, None, _err('文件属性不对', allowed=[k for k, a in spec['attrs'].items() if a['type'] == 'file'])
    if not fa: return None, None, None if not paths else _err('这个类别没有文件属性')
    for p in paths:
        if not os.path.isfile(p): return None, None, _err('找不到这份文件')
    inc, frs = {}, []
    pub = list(_split_urls(cur.get(fa))); priv = list(cur.get('x_私有文件') or [])
    for p in paths:
        try: fr = _存(lid, kind, p, 证件)
        except RuntimeError as ex: return None, None, _err(str(ex))
        fr['name'] = os.path.basename(p); frs.append(fr)
        if fr['权限'] == 'public':
            if fr['url'] not in pub: pub.append(fr['url'])
            inc[fa] = pub[0] if len(pub) == 1 else pub
        elif fr['key'] not in priv: priv.append(fr['key']); inc['x_私有文件'] = priv
    return inc, frs, None
def _split_urls(v): return [] if not v else ([v] if isinstance(v, str) else list(v))
def _回执(frs):
    if not frs: return {}
    r = dict(文件权限=frs[-1]['权限'], 文件说明=frs[-1]['说明'])
    if len(frs) > 1: r['各文件'] = [dict(文件=f['name'], 文件权限=f['权限'], 文件说明=f['说明']) for f in frs]
    return r

def _补缺(lid, kind, spec, old, attrs, date, filepath, 证件, 文件属性):
    """已有条目只补空字段、挂新文件,不覆盖已有值。返回 dict(改了, frs)。"""
    新 = {k: v for k, v in attrs.items() if v not in (None, '', []) and old['attrs'].get(k) in (None, '', [])}
    改 = []
    frs = []
    if filepath:
        inc, frs, er = _挂文件(lid, kind, spec, old['attrs'], filepath, 证件, 文件属性)
        if er: return er
        新.update({k: v for k, v in inc.items() if old['attrs'].get(k) != v})
    for k, v in 新.items(): old['attrs'][k] = v; 改.append('私有文件' if k == 'x_私有文件' else k)
    if date and not old.get('date'): old['date'] = date; 改.append('date')
    return dict(改了=改, frs=frs)

def add(lid, who, kind, title, date, attrs_json, filepath=None, pending=None, dry=False, 证件=None, 文件属性=None, 补缺=False):
    if not L.exists(lid): return _err('这个人还没有资料库')
    spec = L.类别定义(lid, kind)
    if not spec: return _err('没有「%s」这个类别,没有入库。别塞进相近的类别:确实属于现有类别就改用它;是库里没有的新东西,先用「新建类别」建好再入库' % kind, allowed=[k['kind'] for k in L.kinds(lid)])
    kind = spec['kind']                                                          # 中文名、别名都归到 kind;模板来的类别,首条落库时由 save 写进本库
    if not (title or '').strip(): return _err('缺少标题')
    if date and not DATE_RE.match(date): return _err('日期应为 2025 或 2025-06 或 2025-06-11', key='date')
    try: raw = json.loads(attrs_json) if attrs_json else {}
    except ValueError: return _err('属性不是合法 JSON')
    if not isinstance(raw, dict): return _err('属性应是一个 JSON 对象')
    attrs, errs = clean_attrs(spec, raw)
    if errs: return _err('属性不合规,没有入库', details=errs)
    if 'date' in attrs: date = date or attrs['date']; del attrs['date']          # 日期只存顶层 date,属性里写 date 当作日期
    if date and not DATE_RE.match(date): return _err('日期应为 2025 或 2025-06 或 2025-06-11', key='date')
    eid = L.sid(spec['id_prefix'], identity_key(spec, title, date, attrs))
    with L.locked(lid):
        es = L.entries(lid); old = _find(es, eid) or duplicate_of(es, kind, spec, title, date, attrs)
        待 = {'待核': True, '提示': '库里这条是公开源补入、还没核过的「待核」记录,查数和列表都不含它;确认是本人的要先核过:zlk-ext 资料库引擎 待核 %s 核过 值=%s' % (lid, old['id'])} if old and old.get('待核') else {}
        if old and 补缺 and (attrs or filepath or date):
            补 = _补缺(lid, kind, spec, old, attrs, date, filepath, 证件, 文件属性)
            if 补.get('error'): return 补
            if 补['改了']: L.save(lid, es); L.log(lid, op='amend', id=old['id'], who=who, changed=补['改了'], via='入库查重补缺')
            return dict(ok=True, 已有=True, id=old['id'], kind=kind, label=spec['label'], title=old['title'], 现有=_brief(old), 补了=补['改了'], **待, **_回执(补['frs']))
        if old: return _err('库里已经有这一条了,没有重复入库', 已存在=True, id=old['id'], 现有=_brief(old), **(待 or {'提示': '要补字段请用补充条目'}))
        if dry: return dict(ok=True, dry=True, id=eid)
        frs = []
        if filepath:
            inc, frs, er = _挂文件(lid, kind, spec, attrs, filepath, 证件, 文件属性)
            if er: return er
            attrs.update(inc)
        src = dict(by='upload', **{'from': '微信·' + who}, at=datetime.date.today().isoformat())
        pubn = [f['name'] for f in frs if f['权限'] == 'public']
        if pubn: src['file'] = pubn[0] if len(pubn) == 1 else '、'.join(pubn)
        pend = [x for x in (pending if isinstance(pending, list) else _split(pending or '')) if x]
        if pend: src['pending'] = pend
        e = dict(id=eid, kind=kind, title=title.strip(), date=date or '', attrs=attrs, source=src, secret=False)
        es.append(e); L.save(lid, es); L.log(lid, op='add', id=eid, who=who, kind=kind, title=title.strip(), file=src.get('file'))
    n = sum(1 for x in L.在库条目(lid) if x['kind'] == kind)                       # 与查库同口径:不含软删,池里展开后的
    return dict(ok=True, id=eid, kind=kind, label=spec['label'], title=e['title'], date=e['date'], 待确认=pend, 该类现有=n, 带文件=bool(filepath), **_回执(frs))

代码式 = re.compile(r'^[a-z][a-z0-9_]{0,30}$')
字段类型 = {'text', 'longtext', 'number', 'date', 'dates', 'id', 'ids', 'people', 'enum', 'enum[]', 'file'}
def _字段说明(字段, 身份):
    """{代码: 中文名 或 完整说明} → (attrs, 错误)。简写按 text;身份字段按 id 显示在副行;日期、证明文件没写就补。"""
    attrs = {'date': dict(label='日期', type='date', show='sub', order=1, filter='main')}; 序 = 1
    for k, v in 字段.items():
        a = dict(label=v) if isinstance(v, str) else dict(v) if isinstance(v, dict) else None
        if a is None or not 代码式.match(k) or not a.get('label'): return None, '字段 %s 要写成 代码(小写英文):中文名' % k
        if k == 'date': a = {**attrs['date'], **a}
        a.setdefault('type', 'id' if k in 身份 else 'text')
        if a['type'] not in 字段类型: return None, '字段 %s 的类型 %s 不认识,可用:%s' % (k, a['type'], '、'.join(sorted(字段类型)))
        if a['type'].startswith('enum') and not (isinstance(a.get('values'), dict) and a['values']): return None, '枚举字段 %s 要写 values' % k
        a.setdefault('show', 'file' if a['type'] == 'file' else 'sub' if k in 身份 else 'detail')
        if a['show'] == 'sub' and 'order' not in a: 序 += 1; a['order'] = 序
        if a['type'] in ('text', 'id', 'ids', 'people'): a.setdefault('search', True)
        attrs[k] = a
    if not any(a['type'] == 'file' for a in attrs.values()): attrs['proof'] = dict(label='证明文件', type='file', show='file', filter='more')
    return attrs, None
def new_kind(lid, who, kind, label, fields_json, identity='', unit='项', aliases=''):
    """给库新建一个类别(写 类别.json,先快照)。模板里已有同名的直接用模板定义,各库字段才一致。已有的不重建。"""
    if not L.exists(lid): return _err('这个人还没有资料库')
    kind, label = str(kind or '').strip(), str(label or '').strip(); 别 = _split(aliases or '')
    if not 代码式.match(kind): return _err('类别代码要小写英文,如 software')
    if not label: return _err('缺少中文名')
    with L.locked(lid):
        ks = L.kinds(lid)
        if not isinstance(ks, list): return _err('这个库的类别说明不是标准格式,不能新建')
        for n in [kind, label] + 别:
            有 = L.按名找类别(ks, n)
            if 有: return _err('库里已有这个类别:%s(%s),直接用它入库' % (有['kind'], 有.get('label', '')), kind=有['kind'])
        模 = next((m for m in (L.按名找类别(L.模板类别(lid), n) for n in [kind, label] + 别) if m), None)
        if 模: spec, 来源 = 模, '模板'
        else:
            try: 字段 = json.loads(fields_json) if isinstance(fields_json, str) and fields_json else (fields_json or {})
            except ValueError: return _err('字段不是合法 JSON')
            if not isinstance(字段, dict) or not 字段: return _err('要写字段,如 {"registration_no":"登记号","version":"版本"};日期和证明文件会自动带上')
            身份 = _split(identity or '')
            attrs, 错 = _字段说明(字段, 身份)
            if 错: return _err(错)
            缺 = [k for k in 身份 if k not in attrs]
            if 缺: return _err('身份字段 %s 不在字段里' % '、'.join(缺))
            前缀 = kind.replace('_', ''); 已用 = {k.get('id_prefix') for k in ks}
            if 前缀 in 已用: return _err('编号前缀 %s 已被别的类别占用,换个类别代码' % 前缀)
            spec, 来源 = dict(kind=kind, id_prefix=前缀, label=label, unit=str(unit or '项'), attrs=attrs, identity=身份), '新建'
            if 别: spec['aliases'] = 别
        import 修改日志 as M
        快照 = M.快照(lid, '新建类别')
        L.写类别(lid, ks + [spec]); L.log(lid, op='new_kind', who=who, kind=spec['kind'], label=spec.get('label'), 来源=来源, 快照=os.path.basename(快照))
    return dict(ok=True, kind=spec['kind'], label=spec.get('label'), 来源=来源, 快照=os.path.basename(快照), 字段=[k for k, a in spec['attrs'].items() if a['type'] != 'file'], identity=spec.get('identity') or [])

def _取标题(spec, raw, 标题):
    """属性里的 title/标题 当作顶层标题(类别自己声明了同名属性的除外)。显式参数优先。返回 (新标题|None, 错误|None)。"""
    for k in ('title', '标题'):
        if k not in raw or k in spec['attrs'] or any(a.get('label') == k for a in spec['attrs'].values()): continue
        v = raw.pop(k); 标题 = 标题 or v
    if 标题 is None or 标题 == '': return None, None
    if not isinstance(标题, str) or not 0 < len(标题.strip()) <= 500: return None, _err('标题应为 1 到 500 字的文本')
    return 标题.strip(), None

def amend(lid, who, eid, attrs_json, filepath=None, 证件=None, 文件属性=None, 标题=None):
    if not L.exists(lid): return _err('这个人还没有资料库')
    try: raw = json.loads(attrs_json) if attrs_json else {}
    except ValueError: return _err('属性不是合法 JSON')
    with L.locked(lid):
        es = L.entries(lid); e = _find(es, eid)
        if not e: return _err('没有这个编号')
        spec = _spec(lid, e['kind'])
        if isinstance(raw, dict):
            标题, er = _取标题(spec, raw, 标题)
            if er: return er
        attrs, errs = clean_attrs(spec, raw)
        if errs: return _err('属性不合规,没有改', details=errs)
        frs = []
        if filepath:
            inc, frs, er = _挂文件(lid, e['kind'], spec, e['attrs'], filepath, 证件, 文件属性)
            if er: return er
            attrs.update(inc)
        if not attrs and not 标题: return _err('没有要改的内容')
        old = {k: (e.get('date') if k == 'date' else e['attrs'].get(k)) for k in attrs}; changed = {k: v for k, v in attrs.items() if old[k] != v}
        顶 = {'title': 标题} if 标题 and 标题 != e.get('title') else {}
        if not changed and not 顶: return dict(ok=True, 无变化=True, id=eid, **_回执(frs))
        e['attrs'].update({k: v for k, v in changed.items() if k != 'date'})
        if 'date' in changed: e['date'] = changed['date']                       # 日期只存顶层 date(显示与筛选读它)
        旧 = {k: old[k] for k in changed}
        标记 = {}
        if 顶:                                                                  # 「顶层」记下 from 里哪些键是条目顶层字段:类别可能有同名属性,撤销不能按键名猜
            旧['title'] = e.get('title'); e['title'] = 标题; changed['title'] = 标题; 标记 = {'顶层': ['title']}
        e.setdefault('edits', []).append(dict(at=datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), by='微信·' + who, file=('、'.join(f['name'] for f in frs if f['权限'] == 'public') or None),
                                              **标记, **{'from': 旧, 'to': changed}))
        L.save(lid, es); L.log(lid, op='amend', id=eid, who=who, changed=['私有文件' if k == 'x_私有文件' else k for k in changed])
    return dict(ok=True, id=eid, kind=e['kind'], title=e['title'], 改了=['私有文件' if k == 'x_私有文件' else k for k in changed],
                **_回执(frs))

def undo(lid, who, eid):
    """撤销:本人新增的条目 → 删除;本人最近一次补充 → 还原。别人的、导入的一律不动。"""
    if not L.exists(lid): return _err('这个人还没有资料库')
    me = '微信·' + who
    with L.locked(lid):
        es = L.entries(lid); e = _find(es, eid)
        if not e: return _err('没有这个编号')
        ed = e.get('edits') or []
        if ed and ed[-1]['by'] == me:                                   # 先还原最近一次补充
            last = ed.pop()
            for k, v in last['from'].items():
                if k == 'date' or k in last.get('顶层', ()): e[k] = v or ''
                elif v is None: e['attrs'].pop(k, None)
                else: e['attrs'][k] = v
            if not ed: e.pop('edits')
            L.save(lid, es); L.log(lid, op='undo_amend', id=eid, who=who); return dict(ok=True, 动作='还原了最近一次补充', id=eid, title=e['title'])
        if e['source'].get('by') == 'upload' and e['source'].get('from') == me:
            if ed: return _err('这条在您新增之后被别人改过(%s),不能直接撤销,以免连别人的修改一起删掉;请让对方先还原他的修改,或用「补充条目」改回去' % '、'.join(sorted({x['by'].replace('微信·', '') for x in ed})))
            es.remove(e); L.save(lid, es); L.log(lid, op='undo_add', id=eid, who=who, title=e['title']); return dict(ok=True, 动作='删除了这条新增', id=eid, title=e['title'])
        return _err('这条不是您这次入库的,不能撤销(导入的或别人加的条目不能从这里动)')
