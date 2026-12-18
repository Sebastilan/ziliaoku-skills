"""删除(进回收站)、恢复、回收站清单、替换/补传/按序号摘下证明。软删复用 修改日志.软删/恢复(留快照与日志,可回退);回收期 RETAIN_DAYS 天内可恢复,超期不再从这里恢复(要恢复走快照)。
证明文件存取复用 记入._存(按证件判定公开/私有,private 的 key 记 attrs.x_私有文件);替换时旧文件只从条目上摘下,OSS 上的对象不删,旧值进 edits 与修改日志,可撤销。"""
import datetime, json, os, sys
sys.dont_write_bytecode = True
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L, 修改日志 as M, 记入 as R
RETAIN_DAYS = 30
def _找(lib, eid): return next((e for e in L.entries(lib) if e.get('id') == eid), None)
def _摘(e): return dict(id=e['id'], 类别=e.get('kind'), 标题=e.get('title'), 日期=e.get('date') or '无日期')
def 预览(lib, eid):
    """删前给用户看:是哪一条(不含证件号等私密字段,只标题/类别/日期/有无证明)。"""
    if not L.exists(lib): return dict(ok=False, error='没有这个库')
    e = _找(lib, eid)
    if not e: return dict(ok=False, error='没有这个编号')
    a = e.get('attrs') or {}
    return dict(ok=True, **_摘(e), 已在回收站=bool(e.get('deleted')), 有证明=bool(a.get('proof') or a.get('fulltext') or a.get('x_私有文件')))
def 删除(lib, eid, ip='', who=''):
    r = 预览(lib, eid)
    if not r['ok']: return r
    if r['已在回收站']: return dict(ok=True, 已是=True, **_摘(_找(lib, eid)))
    r2 = M.软删(lib, eid, ip=ip, who=who)
    if r2.get('ok'): r2.update(_摘(_找(lib, eid)), 可恢复天数=RETAIN_DAYS)
    return r2
def _删于(lib, eid):
    for r in reversed(M._records(lib)):
        if r.get('id') == eid and r.get('op') == 'softdel': return r.get('at')
def 清单(lib):
    if not L.exists(lib): return dict(ok=False, error='没有这个库')
    now = datetime.datetime.now(); out = []
    for e in L.entries(lib):
        if not e.get('deleted'): continue
        t = _删于(lib, e['id']); 余 = None
        if t:
            try: 余 = RETAIN_DAYS - (now - datetime.datetime.strptime(t, '%Y-%m-%d %H:%M:%S')).days
            except ValueError: pass
        out.append(dict(_摘(e), 删除时间=t, 剩余天数=余))
    return dict(ok=True, items=out, 保留天数=RETAIN_DAYS)
def 恢复(lib, eid, ip='', who=''):
    e = _找(lib, eid) if L.exists(lib) else None
    if not e: return dict(ok=False, error='没有这个编号')
    if not e.get('deleted'): return dict(ok=True, 已是=True, **_摘(e))
    t = _删于(lib, eid)
    if t and (datetime.datetime.now() - datetime.datetime.strptime(t, '%Y-%m-%d %H:%M:%S')).days > RETAIN_DAYS:
        return dict(ok=False, error='已超过 %d 天回收期,不能从回收站恢复(需要找管理员走快照)' % RETAIN_DAYS)
    r = M.恢复(lib, eid, ip=ip, who=who)
    if r.get('ok'): r.update(_摘(_找(lib, eid)))
    return r
def 文件属性说明(spec): return '、'.join('%s(%s)' % (k, a.get('label') or k) for k, a in spec['attrs'].items() if a['type'] == 'file')
def 证明属性(spec, 指定=None):
    """证明挂哪个文件属性:指定了按键或中文名认(唯一命中);没指定取标签含「证明/证书/通知书」或键含 proof 的第一个,
    都没有才退回 file_attr。论文的 file_attr 是 fulltext(原文),换/摘证明不能落到原文上。"""
    fs = [k for k, a in spec['attrs'].items() if a['type'] == 'file']
    if 指定:
        z = str(指定).strip()
        hit = [k for k in fs if z == k or z == (spec['attrs'][k].get('label') or '')] or [k for k in fs if z in (spec['attrs'][k].get('label') or '')]
        return hit[0] if len(hit) == 1 else None
    return next((k for k in fs if 'proof' in k or any(w in (spec['attrs'][k].get('label') or '') for w in ('证明', '证书', '通知书'))), None) or R.file_attr(spec)
def 证明列表(lib, eid, 属性=None):
    """条目某文件属性上挂的附件,按序号列(公开在前、私有在后,与 传证明 存法同序)。只读。返回 {ok, 属性, 标签, 文件:[{序号, 名, 私有}]}。"""
    e = _找(lib, eid) if L.exists(lib) else None
    if not e: return dict(ok=False, error='没有这个编号')
    spec = R._spec(lib, e['kind']); fa = 证明属性(spec, 属性)
    if not fa: return dict(ok=False, error='没有「%s」这个文件属性,可用:%s' % (属性, 文件属性说明(spec)) if 属性 else '这个类别没有证明文件属性')
    a = e.get('attrs') or {}
    fs = [dict(名=os.path.basename(str(u).split('?')[0]), 私有=False) for u in R._split_urls(a.get(fa))] + [dict(名=os.path.basename(str(k)), 私有=True) for k in (a.get('x_私有文件') or [])]
    for i, f in enumerate(fs, 1): f['序号'] = i
    return dict(ok=True, id=eid, 标题=e.get('title'), 类别=e.get('kind'), 属性=fa, 标签=spec['attrs'][fa].get('label') or fa, 文件=fs, 可选属性=文件属性说明(spec))
def 摘证明(lib, eid, 序号, 属性=None, ip='', who=''):
    """按序号把附件从条目上摘下(序号见 证明列表,可多个);OSS 对象不删,旧值进 edits(by=微信·who,撤销入库可还原)与修改日志。"""
    if not L.exists(lib): return dict(ok=False, error='没有这个库')
    try: 号 = sorted({int(x) for x in str(序号).replace('，', ',').replace('、', ',').replace(';', ',').split(',') if x.strip()})
    except ValueError: return dict(ok=False, error='序号要写数字,多个用逗号隔开,如 2,3')
    if not 号: return dict(ok=False, error='缺序号:先不带序号调一次看列表,再写要摘的序号')
    with L.locked(lib):
        es = L.entries(lib); e = next((x for x in es if x.get('id') == eid), None)
        if not e: return dict(ok=False, error='没有这个编号')
        if e.get('deleted'): return dict(ok=False, error='这条在回收站里,先恢复再改证明')
        spec = R._spec(lib, e['kind']); fa = 证明属性(spec, 属性)
        if not fa: return dict(ok=False, error='没有「%s」这个文件属性,可用:%s' % (属性, 文件属性说明(spec)) if 属性 else '这个类别没有证明文件属性')
        a = e.setdefault('attrs', {}); pub = list(R._split_urls(a.get(fa))); priv = list(a.get('x_私有文件') or []); 全 = [(0, x) for x in pub] + [(1, x) for x in priv]
        坏 = [n for n in 号 if not 1 <= n <= len(全)]
        if 坏: return dict(ok=False, error='序号 %s 不存在:这条「%s」现有 %d 份' % ('、'.join(map(str, 坏)), spec['attrs'][fa].get('label') or fa, len(全)))
        旧 = {fa: a.get(fa), 'x_私有文件': a.get('x_私有文件')}
        留 = [x for i, x in enumerate(全, 1) if i not in 号]; 摘 = [os.path.basename(str(x[1]).split('?')[0]) for i, x in enumerate(全, 1) if i in 号]
        pub = [x for t, x in 留 if t == 0]; priv = [x for t, x in 留 if t == 1]
        if pub: a[fa] = pub[0] if len(pub) == 1 else pub
        else: a.pop(fa, None)
        if priv: a['x_私有文件'] = priv
        else: a.pop('x_私有文件', None)
        新 = {fa: a.get(fa), 'x_私有文件': a.get('x_私有文件')}
        e.setdefault('edits', []).append(dict(at=datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), by='微信·' + (who or '人工'), ip=ip, file=None, 摘证明=摘, **{'from': 旧, 'to': 新}))
        L.save(lib, es, who=who or '人工', ip=ip, note='摘证明 %s 序号%s' % (eid, ','.join(map(str, 号))))
        L.log(lib, op='proof_detach', id=eid, who=who, 属性=fa, 序号=号, 摘=摘)
    return dict(ok=True, id=eid, 标题=e.get('title'), 属性=fa, 标签=spec['attrs'][fa].get('label') or fa, 摘=摘, 剩=len(留))
def 传证明(lib, eid, 文件, 文件名=None, 替换=False, ip='', who='', 证件=None, 属性=None):
    """给条目补传(替换=False,追加)或替换(替换=True,旧的摘下)证明文件。返回 {ok, 权限, 属性, key|url}。"""
    if not L.exists(lib): return dict(ok=False, error='没有这个库')
    if not 文件 or not os.path.isfile(文件): return dict(ok=False, error='没收到文件')
    if os.path.getsize(文件) == 0: return dict(ok=False, error='文件是空的')
    with L.locked(lib):
        es = L.entries(lib); e = next((x for x in es if x.get('id') == eid), None)
        if not e: return dict(ok=False, error='没有这个编号')
        if e.get('deleted'): return dict(ok=False, error='这条在回收站里,先恢复再传证明')
        spec = R._spec(lib, e['kind']); fa = 证明属性(spec, 属性)
        if not fa: return dict(ok=False, error='这个类别没有证明文件属性' if not 属性 else '没有「%s」这个文件属性,可用:%s' % (属性, 文件属性说明(spec)))
        if fa not in spec['attrs'] or spec['attrs'][fa]['type'] != 'file': return dict(ok=False, error='文件属性不对')
        a = e.setdefault('attrs', {}); 旧 = {fa: a.get(fa), 'x_私有文件': a.get('x_私有文件')}
        try: fr = R._存(lib, e['kind'], 文件, 证件)
        except RuntimeError as ex: return dict(ok=False, error=str(ex))
        pub = list(R._split_urls(a.get(fa))); priv = list(a.get('x_私有文件') or [])
        if 替换: pub, priv = [], []
        if fr['权限'] == 'public':
            if fr['url'] not in pub: pub.append(fr['url'])
        elif fr['key'] not in priv: priv.append(fr['key'])
        if pub: a[fa] = pub[0] if len(pub) == 1 else pub
        else: a.pop(fa, None)
        if priv: a['x_私有文件'] = priv
        else: a.pop('x_私有文件', None)
        新 = {fa: a.get(fa), 'x_私有文件': a.get('x_私有文件')}
        e.setdefault('edits', []).append(dict(at=datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), by='证明·' + (who or '人工'), ip=ip, file=文件名 or os.path.basename(文件), **{'from': 旧, 'to': 新}))
        L.save(lib, es, who=who or '人工', ip=ip, note=('替换' if 替换 else '补传') + '证明 ' + eid)
    return dict(ok=True, id=eid, 属性=fa, 权限=fr['权限'], 说明=fr.get('说明', ''), 替换=bool(替换), **({'url': fr['url']} if 'url' in fr else {'key': fr['key']}))
def 证明链接(lib, eid, 秒=3600):
    """给页面/微信的可打开链接:公开的原样给,私有的现签(默认 1 小时)。"""
    e = _找(lib, eid) if L.exists(lib) else None
    if not e: return dict(ok=False, error='没有这个编号')
    a = e.get('attrs') or {}; spec = R._spec(lib, e['kind']); fa = R.file_attr(spec)
    urls = [dict(url=u, 私有=False) for u in R._split_urls(a.get(fa))]; b = L.bucket()
    for k in (a.get('x_私有文件') or []):
        if not b: return dict(ok=False, error='OSS 暂时连不上')
        urls.append(dict(url=b.sign_url('GET', k, 秒), 私有=True))
    return dict(ok=True, id=eid, 文件=urls)

# ---- 微信两步确认:先预览(写待确认标记),确认须在 10 分钟内、同一人、同一条,否则拒;防止模型没给用户看就删 ----
待确认秒 = 600
def _待路(lib): return L.libdir(lib) / '待删确认.json'
def _待读(lib):
    try: return json.loads(_待路(lib).read_text(encoding='utf-8'))
    except (OSError, ValueError): return {}
def 微信预览删除(lib, eid, who):
    r = 预览(lib, eid)
    if not r['ok'] or r['已在回收站']: return r
    import time
    with L.locked(lib):
        d = {k: v for k, v in _待读(lib).items() if time.time() - v['t'] < 待确认秒}; d['%s|%s' % (who, eid)] = dict(t=time.time())
        _待路(lib).write_text(json.dumps(d), encoding='utf-8')
    return r
def 微信确认删除(lib, eid, who):
    import time
    k = '%s|%s' % (who, eid)
    with L.locked(lib):
        d = _待读(lib); v = d.pop(k, None)
        if v is not None: _待路(lib).write_text(json.dumps(d), encoding='utf-8')
    if not v or time.time() - v['t'] > 待确认秒: return dict(ok=False, 要先预览=True, error='还没有给用户确认过这一条(或确认已超过 10 分钟):先不带「确认」调一次把条目给用户看,他说确认再删')
    return 删除(lib, eid, ip='wechat', who='微信·' + who)
