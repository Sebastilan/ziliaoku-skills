"""修改日志:库的防破坏层——追加式修改日志(永不改写)、整库快照、每日快照传 OSS 异地、按时间/修改号回退、单条撤销、软删/恢复。
记录 {rev,at,ip,who,op,id,字段,旧值,新值,note,of}:op=edit|auto|softdel|restore|undo|add|remove|batch(大批量:一行摘要+明细文件 修改明细/…json,回退/撤销时按明细展开);字段可为 'a.b' 路径或字段列表(此时旧/新值为 {字段:值});缺失用 缺 表示。
追加/快照 不取库锁(供持锁的编辑调用);软删/恢复/回退/撤销/恢复快照 自取库锁,先快照再改。"""
import datetime, fcntl, json, os, re, tarfile, tempfile, functools
from pathlib import Path
import 库 as L

缺 = {'$缺': True}
LOG, SNAPDIR, KEEP, DETAIL, 小批 = '修改日志.jsonl', '快照', 200, '修改明细', 20
成员 = ('条目.jsonl', '类别.json', '档案.json')

def _now(): return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
def _dir(lid): return L.libdir(lid)
def _safe(f):
    @functools.wraps(f)
    def w(*a, **k):
        try: return f(*a, **k)
        except (ValueError, OSError, KeyError, tarfile.TarError) as e: return dict(ok=False, error='%s: %s' % (type(e).__name__, e))
    return w

# ---------- 追加式日志 ----------
def _last_rev(p):
    if not p.exists(): return 0
    with open(p, 'rb') as f:
        f.seek(0, 2); size = f.tell(); n = 262144
        while True:
            f.seek(max(0, size - n)); chunk = f.read().decode('utf-8', 'ignore'); lines = chunk.splitlines()
            if size > n and len(lines) > 1: lines = lines[1:]            # 首行可能被截断
            for l in reversed(lines):
                try: return int(json.loads(l)['rev'])
                except (ValueError, KeyError, TypeError): continue
            if size <= n: return 0
            n *= 4
def 追加(lib, rec):
    """追加一条记录,返回 rev。永不改写已有行。"""
    d = _dir(lib); d.mkdir(parents=True, exist_ok=True); p = d / LOG
    rec = dict(rec); rec.setdefault('at', _now()); rec.setdefault('ip', ''); rec.setdefault('who', '')
    with open(d / '.log.lock', 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        rec['rev'] = _last_rev(p) + 1
        line = json.dumps(dict(rev=rec.pop('rev'), **rec), ensure_ascii=False) + '\n'
        fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try: os.write(fd, line.encode('utf-8')); os.fsync(fd)
        finally: os.close(fd)
        fcntl.flock(lk, fcntl.LOCK_UN)
    return json.loads(line)['rev']
def _records(lib):
    p = _dir(lib) / LOG
    if not p.exists(): return []
    out = []
    for l in p.read_text(encoding='utf-8').splitlines():
        try: out.append(json.loads(l))
        except ValueError: pass
    return out
@_safe
def 历史(lib, id=None, n=50):
    rs = [r for r in _records(lib) if id is None or r.get('id') == id]
    return dict(ok=True, 记录=list(reversed(rs[-int(n):])), 共=len(rs))

# ---------- 记账(库.save 自动调用) ----------
def _diff(旧, 新):
    """按条目 id 对比,返回子记录列表(无 rev):add/remove/auto(字段=变动的顶层键)。无 id 的条目不记。"""
    o = {e['id']: e for e in 旧 if isinstance(e, dict) and e.get('id') is not None}
    n = {e['id']: e for e in 新 if isinstance(e, dict) and e.get('id') is not None}
    out = []
    for i, e in n.items():
        if i not in o: out.append(dict(op='add', id=i, 字段=None, 旧值=缺, 新值=e))
        elif o[i] != e:
            ks = [k for k in list(e) + [k for k in o[i] if k not in e] if e.get(k, 缺) != o[i].get(k, 缺)]
            ks = list(dict.fromkeys(ks))
            out.append(dict(op='auto', id=i, 字段=ks, 旧值={k: o[i].get(k, 缺) for k in ks}, 新值={k: e.get(k, 缺) for k in ks}))
    for i, e in o.items():
        if i not in n: out.append(dict(op='remove', id=i, 字段=None, 旧值=e, 新值=缺))
    return out
def 记账(lib, 旧, 新, ip='', who='', note=''):
    """对比保存前后的条目列表并写日志:≤小批 条各写一条;更多的写一行 batch + 修改明细文件。调用方须已持库锁(不取锁)。"""
    ds = _diff(旧, 新)
    if not ds: return dict(ok=True, 条数=0, revs=[])
    if len(ds) <= 小批:
        return dict(ok=True, 条数=len(ds), revs=[追加(lib, dict(d, note=note, ip=ip, who=who)) for d in ds])
    dd = _dir(lib) / DETAIL; dd.mkdir(parents=True, exist_ok=True)
    name = '%s-%s.json' % (datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'), os.getpid())
    tmp = dd / (name + '.part'); tmp.write_text(json.dumps(ds, ensure_ascii=False), encoding='utf-8'); os.replace(tmp, dd / name)
    cnt = {k: sum(1 for d in ds if d['op'] == k) for k in ('add', 'remove', 'auto')}
    rev = 追加(lib, dict(op='batch', id=None, 字段=None, 明细=DETAIL + '/' + name, 条数=len(ds), 摘要=cnt, note=note, ip=ip, who=who))
    return dict(ok=True, 条数=len(ds), revs=[rev], 明细=name)
def _expand(lib, r):
    """批次记录展开成子记录(带原 rev);其它记录原样返回一条。"""
    if r.get('op') != 'batch': return [r]
    ds = json.loads((_dir(lib) / r['明细']).read_text(encoding='utf-8'))
    return [dict(d, rev=r['rev']) for d in ds]
def _save(lib, es):
    """回退/撤销/软删自己写日志,存库时跳过自动记账。"""
    try: L.save(lib, es, 记=False)
    except TypeError: L.save(lib, es)            # 旧版库.save 无自动记账

# ---------- 快照 ----------
def 快照(lib, why='手动'):
    """整库快照 → <库>/快照/<时间>-<why>.tgz(条目/类别/档案),返回路径。按 KEEP 份轮转(名含「每日」除外),要长留的备份另放 <库>/备份/。"""
    d = _dir(lib); sd = d / SNAPDIR; sd.mkdir(exist_ok=True)
    why = re.sub(r'[^\w一-鿿-]+', '_', str(why))[:20] or '手动'
    p = sd / ('%s-%s.tgz' % (datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'), why))
    tmp = p.with_suffix('.part')
    with tarfile.open(tmp, 'w:gz') as t:
        for m in 成员:
            if (d / m).exists(): t.add(d / m, arcname=m)
    os.replace(tmp, p)
    for old in sorted(x for x in sd.glob('*.tgz') if '每日' not in x.name)[:-KEEP]: old.unlink()
    return str(p)
def _snap_path(lib, s):
    p = Path(s)
    if not p.is_absolute() and not p.exists(): p = _dir(lib) / SNAPDIR / s
    return p
@_safe
def 恢复快照(lib, 快照文件, ip='', who='系统'):
    """把快照里的条目/类别/档案原样(逐字节)放回;库目录没了也能建。恢复前先给现状留快照。"""
    sp = _snap_path(lib, 快照文件)
    if not sp.exists(): return dict(ok=False, error='找不到快照 %s' % 快照文件)
    d = _dir(lib); d.mkdir(parents=True, exist_ok=True)
    with L.locked(lib):
        pre = 快照(lib, '恢复前') if (d / '条目.jsonl').exists() else None
        with tempfile.TemporaryDirectory(dir=d) as td, tarfile.open(sp) as t:
            names = [m.name for m in t.getmembers()]
            if any(n not in 成员 for n in names): return dict(ok=False, error='快照内容异常')
            kw = {'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}
            for m in t.getmembers(): t.extract(m, td, **kw)
            for n in names: os.replace(Path(td) / n, d / n)
        rev = 追加(lib, dict(op='snap', id=None, note='恢复快照 ' + sp.name, ip=ip, who=who))
    return dict(ok=True, 恢复=names, 恢复前快照=pre, rev=rev)

# ---------- 异地 ----------
@_safe
def 每日快照异地(lib):
    """今日没有每日快照就做一个,连同修改日志传 OSS(资料库快照/<库>/<日期>…);已传过则跳过。"""
    d = _dir(lib); today = datetime.date.today().strftime('%Y%m%d'); sd = d / SNAPDIR
    have = sorted(sd.glob(today + '-*-每日.tgz')) if sd.exists() else []
    path = str(have[-1]) if have else 快照(lib, '每日')
    b = L.bucket()
    if not b: return dict(ok=False, error='OSS 不可用,每日快照仅留本地', 本地=path)
    k = '资料库快照/%s/%s.tgz' % (lib, today); up = []
    if not b.object_exists(k): b.put_object_from_file(k, path); up.append(k)
    lp = d / LOG
    if lp.exists():
        k2 = '资料库快照/%s/%s-修改日志.jsonl' % (lib, today)
        b.put_object_from_file(k2, str(lp)); up.append(k2)            # 日志只增,同日覆盖为最新
    return dict(ok=True, 本地=path, 上传=up, 已传过=not up)
@_safe
def 异地取回(lib, 日期):
    """从 OSS 取回某日(YYYYmmdd)快照到 <库>/快照/,返回路径(再用 恢复快照)。"""
    b = L.bucket()
    if not b: return dict(ok=False, error='OSS 不可用')
    sd = _dir(lib) / SNAPDIR; sd.mkdir(parents=True, exist_ok=True); dst = sd / ('异地-%s.tgz' % 日期)
    b.get_object_to_file('资料库快照/%s/%s.tgz' % (lib, 日期), str(dst)); return dict(ok=True, 路径=str(dst))

# ---------- 反向应用 ----------
def _get(e, path):
    cur = e
    for k in path.split('.'):
        if not isinstance(cur, dict) or k not in cur: return 缺
        cur = cur[k]
    return cur
def _set(e, path, v):
    ks = path.split('.'); cur = e
    for k in ks[:-1]:
        if not isinstance(cur.get(k), dict):
            if v == 缺: return
            cur[k] = {}
        cur = cur[k]
    if v == 缺: cur.pop(ks[-1], None)
    else: cur[ks[-1]] = v
def _fields(r):
    f = r.get('字段')
    if f is None: return {}
    if isinstance(f, list):
        if not isinstance(r.get('旧值'), dict) or not isinstance(r.get('新值'), dict): return {}   # 历史上写坏的记录(旧值/新值不是字典):无法还原,跳过
        return {x: (r.get('旧值', {}).get(x, 缺), r.get('新值', {}).get(x, 缺)) for x in f}
    return {f: (r.get('旧值', 缺), r.get('新值', 缺))}
def _find(es, eid): return next((e for e in es if e.get('id') == eid), None)
def _inverse(r):
    """r 的逆记录(写进日志用)。"""
    inv = dict(op='undo', id=r.get('id'), of=r['rev'])
    if r['op'] == 'batch': inv.update(字段=None, 明细=r['明细'], 条数=r.get('条数')); return inv
    if r['op'] == 'add': inv.update(旧值=r.get('新值'), 新值=缺, 字段=None)
    elif r['op'] == 'remove': inv.update(旧值=缺, 新值=r.get('旧值'), 字段=None)
    else:
        inv.update(字段=r.get('字段'), 旧值=r.get('新值', 缺), 新值=r.get('旧值', 缺))
    return inv
def _conflicts(es, r):
    e = _find(es, r.get('id'))
    if r['op'] == 'add': return [] if e is not None else ['整条已不存在']
    if r['op'] == 'remove': return [] if e is None else ['整条已存在']
    if e is None: return ['条目已不存在']
    return [f for f, (_, new) in _fields(r).items() if _get(e, f) != new]
def _apply_undo(es, r):
    eid = r.get('id')
    if r['op'] == 'add': es[:] = [e for e in es if e.get('id') != eid]
    elif r['op'] == 'remove':
        if _find(es, eid) is None: es.append(r['旧值'])
    else:
        e = _find(es, eid)
        if e is None: return
        for f, (old, _) in _fields(r).items(): _set(e, f, old)

def _undo_many(lib, pick, note, ip, who):
    """pick(records)->要撤销的记录;按 rev 倒序逐条反向应用,每条各写一条 undo 日志。"""
    d = _dir(lib)
    if not (d / '条目.jsonl').exists(): return dict(ok=False, error='库不存在')
    with L.locked(lib):
        rs = sorted(pick(_records(lib)), key=lambda r: -r['rev'])
        if not rs: return dict(ok=True, 撤销=0, note='没有需要回退的修改')
        es = L.entries(lib); snap = 快照(lib, '回退前')
        for r in rs:
            for sub in _expand(lib, r): _apply_undo(es, sub)
        _save(lib, es)
        for r in rs: 追加(lib, dict(_inverse(r), note=note, ip=ip, who=who))
    return dict(ok=True, 撤销=len(rs), 回退前快照=snap, revs=[r['rev'] for r in rs])

@_safe
def 回退到时间(lib, 时间, ip='', who='系统'):
    """回到 时间 那一刻的状态(撤销 at>时间 的修改;只写日期按当日 23:59:59)。只管有日志的修改;整库毁坏用 恢复快照。"""
    t = str(时间).strip()
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', t): t += ' 23:59:59'
    datetime.datetime.strptime(t, '%Y-%m-%d %H:%M:%S')
    out = _undo_many(lib, lambda rs: _pick(rs, lambda r: r.get('at', '') > t), '回退到时间 ' + t, ip, who)
    out['到'] = t; return out
@_safe
def 回退到修改(lib, rev, ip='', who='系统'):
    """回到第 rev 号修改刚做完时的状态(撤销 rev 号之后的所有修改)。"""
    rev = int(rev)
    out = _undo_many(lib, lambda rs: _pick(rs, lambda r: r['rev'] > rev), '回退到修改 %d' % rev, ip, who)
    out['到'] = rev; return out
def _pick(rs, after):
    """区间内要反向处理的记录:区间里「被撤销的修改」与「撤销它的 undo」成对抵消;无字段的记录(如恢复快照)不处理。"""
    sel = [r for r in rs if after(r) and r.get('op') != 'snap']
    ids = {r['rev'] for r in sel}; of = {r.get('of') for r in sel if r.get('op') == 'undo'}
    return [r for r in sel if r['rev'] not in of and not (r.get('op') == 'undo' and r.get('of') in ids)]
@_safe
def 撤销条目修改(lib, rev, ip='', who='系统'):
    """撤销某一号修改;条目已被后来者改过(现值≠该修改的新值)则冲突,不覆盖。"""
    rev = int(rev); d = _dir(lib)
    with L.locked(lib):
        rs = _records(lib); r = next((x for x in rs if x['rev'] == rev), None)
        if not r: return dict(ok=False, error='没有 %d 号修改' % rev)
        if r.get('op') == 'snap': return dict(ok=False, error='恢复快照不能按条撤销')
        if any(x.get('op') == 'undo' and x.get('of') == rev for x in rs): return dict(ok=False, error='%d 号修改已撤销过' % rev)
        es = L.entries(lib); bad = [f for sub in _expand(lib, r) for f in _conflicts(es, sub)]
        if bad: return dict(ok=False, conflict=True, error='这条之后又被改过,不能直接撤销', 冲突字段=bad)
        snap = 快照(lib, '撤销前')
        for sub in _expand(lib, r): _apply_undo(es, sub)
        _save(lib, es)
        nr = 追加(lib, dict(_inverse(r), note='撤销 %d 号修改' % rev, ip=ip, who=who))
    return dict(ok=True, rev=nr, 撤销了=rev, 撤销前快照=snap)

# ---------- 软删/恢复 ----------
def _flag(lib, eid, on, ip, who):
    with L.locked(lib):
        es = L.entries(lib); e = _find(es, eid)
        if e is None: return dict(ok=False, error='没有条目 %s' % eid)
        if bool(e.get('deleted')) == on: return dict(ok=True, 已是=True, id=eid)
        snap = 快照(lib, '软删前' if on else '恢复前')
        old = e.get('deleted', 缺)
        if on: e['deleted'] = True
        else: e.pop('deleted', None)
        _save(lib, es)
        rev = 追加(lib, dict(op='softdel' if on else 'restore', id=eid, 字段='deleted', 旧值=old, 新值=True if on else 缺, ip=ip, who=who))
    return dict(ok=True, rev=rev, id=eid, 快照=snap)
@_safe
def 软删(lib, id, ip='', who=''): return _flag(lib, id, True, ip, who)
@_safe
def 恢复(lib, id, ip='', who=''): return _flag(lib, id, False, ip, who)

# ---------- 待核:公开源补入条目的核过/撤回/退回(翻标记同软删:先快照、逐条留日志、可按修改号撤销) ----------
公开源 = ('openalex',)                      # source.by 在此的才是自动补入,才能退回待核
def _待核查(lib, ids, 查):
    """整批先查后改:有一个 id 不合条件就一条都不动。→ (去重后的 ids, 拒绝结果|None)"""
    ids = list(dict.fromkeys(i for i in ids if i))
    if not L.exists(lib): return ids, dict(ok=False, error='没有这个库')
    if not ids: return ids, dict(ok=False, error='没给条目 id')
    es = L.entries(lib)
    错 = {i: ('没有这个编号' if _find(es, i) is None else 查(_find(es, i))) for i in ids}
    错 = {i: m for i, m in 错.items() if m}
    return ids, dict(ok=False, error='有条目不能这样改,一条都没动', 明细=错) if 错 else None
def _待核翻(lib, ids, 查, 新值, 动作, ip, who):
    with L.locked(lib):
        ids, 拒 = _待核查(lib, ids, 查)
        if 拒: return 拒
        es = L.entries(lib); snap = 快照(lib, '待核前'); recs = []
        for i in ids:
            e = _find(es, i); old = e.get('待核', 缺); new = 新值(e)
            if new == 缺: e.pop('待核', None)
            else: e['待核'] = new
            recs.append(dict(op='edit', id=i, 字段='待核', 旧值=old, 新值=new, note=动作, ip=ip, who=who))
        _save(lib, es)
        revs = [追加(lib, r) for r in recs]
    return dict(ok=True, 库=lib, 动作=动作, ids=ids, revs=revs, 快照=snap, 剩余待核=len(L.待核条目(lib)))
@_safe
def 待核清单(lib):
    if not L.exists(lib): return dict(ok=False, error='没有这个库')
    项 = L.待核清单(lib)
    return dict(ok=True, 库=lib, 待核数=len(项), items=项)
@_safe
def 核过(lib, ids, ip='', who=''):
    """是本人的:去掉待核记号,从此计入。"""
    查 = lambda e: '在回收站里,先恢复' if e.get('deleted') else '' if e.get('待核') else '不是待核条目'
    return _待核翻(lib, ids, 查, lambda e: 缺, '核过转正', ip, who)
@_safe
def 标待核(lib, ids, ip='', who=''):
    """公开源补入的条目(退回)标成待核:核错了,或打标功能上线前已补入的。"""
    def 查(e):
        if e.get('deleted'): return '在回收站里'
        if (e.get('source') or {}).get('by') not in 公开源: return '不是公开源自动补入的条目'
        return '已经是待核' if e.get('待核') else ''
    return _待核翻(lib, ids, 查, lambda e: L.待核记号((e.get('source') or {}).get('note')), '标为待核', ip, who)
@_safe
def 撤回待核(lib, ids, ip='', who=''):
    """不是本人的:进回收站(待核记号留着,恢复后仍是待核);补源认得库里有过它,不再补回。"""
    ids, 拒 = _待核查(lib, ids, lambda e: '' if e.get('待核') else '不是待核条目(已转正的要删走回收站删除)')
    if 拒: return 拒
    for i in ids:
        r = 软删(lib, i, ip=ip, who=who)
        if not r.get('ok'): return dict(ok=False, error='撤回 %s 失败:%s' % (i, r.get('error')))
    return dict(ok=True, 库=lib, 动作='撤回', ids=ids, 剩余待核=len(L.待核条目(lib)))

if __name__ == '__main__':
    import sys
    a = sys.argv[1:]
    fs = dict(历史=历史, 快照=快照, 每日快照异地=每日快照异地, 回退到时间=回退到时间, 回退到修改=回退到修改, 撤销条目修改=撤销条目修改, 软删=软删, 恢复=恢复, 恢复快照=恢复快照)
    if not a or a[0] not in fs: sys.exit('用法: 修改日志.py <%s> <库> [参数…]' % '|'.join(fs))
    r = fs[a[0]](*a[1:]); print(json.dumps(r, ensure_ascii=False, indent=1) if not isinstance(r, str) else r)
