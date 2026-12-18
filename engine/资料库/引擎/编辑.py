"""手动编辑:字段白名单/类型/长度校验、库锁+条目 rev 防并发丢更新、人工值写 x__prov{src=人工,at,ip,旧值}与 edits。
对外:schema(库,编号)→可编辑字段说明;保存(库,编号,改动dict,ip,基rev,who)→{ok,rev,条目}|{ok:False,conflict/error};是人工值(条目,字段)。
改动值 None/''/[] = 清空该字段。落点唯一在 _落点/_写字段:客观字段将来进池、个人字段留库(现在一律先写库,池回写位已预留)。"""
import datetime, json, re, sys
sys.dont_write_bytecode = True
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L
import 记入 as R
import 撤DOI派生 as D
from 论文池 import 个人字段

顶层字段 = ('title', 'date')                                   # 条目顶层可改项,其余在 attrs
不可改 = {'id', 'kind', 'source', 'secret', 'edits', 'rev', 'deleted', '待核', 'x__prov'}
长文本 = {'abstract', 'fulltext', 'notes'}                      # 这些放宽到 20000 字
MAXLEN, MAXLONG, MAXTITLE, MAXJSON = 5000, 20000, 500, 60000
X_RE = re.compile(r'^x_[A-Za-z0-9_]{1,40}$')

def 是人工值(e, 字段):
    p = (e.get('attrs') or {}).get('x__prov')
    p = p.get(字段) if isinstance(p, dict) else None
    return isinstance(p, dict) and p.get('src') in ('人工', 'manual')

def _spec(lid, e): return R._spec(lid, e['kind'])
def _可改(spec):
    return {k: a for k, a in spec['attrs'].items() if a['type'] != 'file' and not k.startswith('x__')}

def schema(lid, eid):
    if not L.exists(lid): return dict(ok=False, error='没有这个库')
    e = R._find(L.entries(lid), eid)
    if not e: return dict(ok=False, error='没有这个编号')
    spec = _spec(lid, e); fs = {k: dict(type='text', label='标题', max=MAXTITLE) for k in ('title',)}
    fs['date'] = dict(type='date', label='日期')
    for k, a in _可改(spec).items():
        d = dict(type=a['type'], label=a.get('label', k), max=MAXLONG if k in 长文本 else MAXLEN)
        if a.get('values'): d['values'] = a['values']
        fs[k] = d
    for k in e['attrs']:
        if k not in fs and X_RE.match(k): fs[k] = dict(type='text', label=k, max=MAXLEN)
    for k, d in fs.items():
        d['人工'] = 是人工值(e, k) if k not in 顶层字段 else False; d['落点'] = _落点(k)
    return dict(ok=True, id=eid, kind=e['kind'], rev=e.get('rev', 0), fields=fs, 允许新增自由项='x_ 开头')

def _落点(字段):
    """唯一落点判定:个人字段留库;客观字段应进池(池回写尚未接,先写库)。"""
    return '库' if 字段 in 个人字段 else '池(暂写库)'

def _写字段(lid, e, 字段, 新, ip, 时间):
    """唯一写入点。返回旧值。"""
    a = e['attrs']
    旧 = e.get(字段) if 字段 in 顶层字段 else a.get(字段)
    if 字段 in 顶层字段: e[字段] = 新
    elif 新 is None: a.pop(字段, None)
    else: a[字段] = 新
    a.setdefault('x__prov', {})[字段] = {'src': 'manual', 'by': '人工', 'at': 时间, 'ip': ip, '旧值': 旧}
    return 旧

def _校验(lid, e, raw):
    spec = _spec(lid, e); ok = _可改(spec); 清, 设, errs = [], {}, []
    for k, v in raw.items():
        if k in 不可改 or k.startswith('x__'): errs.append(dict(key=k, why='这个字段不允许手动改')); continue
        if k not in 顶层字段 and k not in ok and not X_RE.match(k): errs.append(dict(key=k, why='不在可编辑字段里', allowed=sorted(ok))); continue
        if v in (None, '', [], {}):
            if k == 'title': errs.append(dict(key=k, why='标题不能为空')); continue
            清.append(k); continue
        if k == 'title':
            if not isinstance(v, str) or len(v.strip()) > MAXTITLE: errs.append(dict(key=k, why='标题应为不超过 %d 字的文本' % MAXTITLE)); continue
            if not v.strip(): errs.append(dict(key=k, why='标题不能为空')); continue
            设[k] = v.strip(); continue
        if k == 'date':
            if not R.DATE_RE.match(str(v)): errs.append(dict(key=k, why='日期应为 2025 或 2025-06 或 2025-06-11')); continue
            设[k] = str(v); continue
        if k in ok:
            out, er = R.clean_attrs(spec, {k: v})
            if er: errs.extend(er); continue
            v = out.get(k)
            if v is None: errs.append(dict(key=k, why='取值无效')); continue
        elif isinstance(v, (dict,)) or (isinstance(v, list) and any(isinstance(x, (dict, list)) for x in v)): errs.append(dict(key=k, why='自由项只收文本/数字/文本列表')); continue
        lim = MAXLONG if k in 长文本 else MAXLEN
        for s in (v if isinstance(v, list) else [v]):
            if isinstance(s, str) and len(s) > lim: errs.append(dict(key=k, why='太长(上限 %d 字)' % lim)); break
        else:
            if len(json.dumps(v, ensure_ascii=False)) > MAXJSON: errs.append(dict(key=k, why='内容过大')); continue
            设[k] = v
    return 设, 清, errs

def _日志(lid, rec):
    """调 修改日志(p1)追加;它还没就位时返回 None,由调用方用本地计数兜底。"""
    try: import 修改日志 as M
    except ImportError: return None
    r = M.追加(lid, rec)
    return r if isinstance(r, int) else (r or {}).get('rev')

def _缺():
    try: import 修改日志 as M; return M.缺
    except ImportError: return None

def _快照(lid, why):
    try: import 修改日志 as M
    except ImportError: return
    try: M.快照(lid, why)
    except Exception: pass

def 保存(lid, eid, 改动, ip='', 基rev=0, who='人工'):
    if not L.exists(lid): return dict(ok=False, error='没有这个库')
    if not isinstance(改动, dict) or not 改动: return dict(ok=False, error='没有要改的内容')
    with L.locked(lid):
        es = L.entries(lid); e = R._find(es, eid)
        if not e: return dict(ok=False, error='没有这个编号')
        if e.get('deleted'): return dict(ok=False, error='这条已删除,先恢复再改')
        cur = e.get('rev', 0)
        if int(基rev or 0) != cur: return dict(ok=False, conflict=True, error='这条已被别处改过,请刷新后再改', 当前rev=cur, 条目=e)
        设, 清, errs = _校验(lid, e, 改动)
        if errs: return dict(ok=False, error='改动不合规,没有保存', details=errs)
        新 = {**设, **{k: None for k in 清}}
        改 = {k: v for k, v in 新.items() if (e.get(k) if k in 顶层字段 else e['attrs'].get(k)) != v}
        if not 改: return dict(ok=True, 无变化=True, rev=cur, 条目=e)
        _快照(lid, '保存前 %s' % eid)
        t = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'); 旧 = {}
        旧prov = {k: (e['attrs'].get('x__prov') or {}).get(k, _缺()) for k in 改}
        for k, v in 改.items(): 旧[k] = _写字段(lid, e, k, v, ip, t)
        # 日志里的字段写成条目内路径(顶层字段原名,其余 attrs.<名>),溯源一并记,撤销才能连「人工」标记一起还原
        路 = lambda k: k if k in 顶层字段 else 'attrs.' + k
        字段们 = [路(k) for k in 改] + ['attrs.x__prov.' + k for k in 改]
        旧值 = {**{路(k): 旧[k] for k in 改}, **{'attrs.x__prov.' + k: 旧prov[k] for k in 改}}
        新值 = {**{路(k): v for k, v in 改.items()}, **{'attrs.x__prov.' + k: e['attrs']['x__prov'][k] for k in 改}}
        if 'doi' in 改:   # DOI 改了/清了:连带撤旧 DOI 派生的书目元数据与『原文补过』标记;旧值进修改日志(不进 edits)
            撤 = D.撤(e, 改['doi'])
            for 路径, 旧v in 撤['旧值'].items():
                字段们.append(路径); 旧值[路径] = 旧v; 新值[路径] = (e.get('source') or {}).get('note', _缺()) if 路径 == 'source.note' else _缺()
        rev = _日志(lid, dict(at=t, ip=ip, who=who, op='edit', id=eid, 字段=字段们, 旧值=旧值, 新值=新值))
        e['rev'] = rev if rev else cur + 1
        e.setdefault('edits', []).append({'at': t[:16], 'by': who, 'ip': ip, 'rev': e['rev'], 'from': 旧, 'to': 改})
        L.save(lid, es, 记=False); L.log(lid, op='edit', id=eid, who=who, ip=ip, changed=list(改))
    return dict(ok=True, rev=e['rev'], 条目=e, 改了=list(改))

if __name__ == '__main__':
    a = sys.argv[1:]
    if len(a) >= 3 and a[0] == 'schema': print(json.dumps(schema(a[1], a[2]), ensure_ascii=False, indent=1))
    elif len(a) >= 4 and a[0] == '保存':
        print(json.dumps(保存(a[1], a[2], json.loads(a[3]), a[4] if len(a) > 4 else '', int(a[5]) if len(a) > 5 else 0), ensure_ascii=False, indent=1))
    else: print(__doc__)
