"""库读写层:每人一个库目录 <LIB_ROOT>/<库id>/{条目.jsonl, 类别.json, 档案.json, 日志.jsonl, 备份/}。
LIB_ROOT 缺省 $ZLK_DATA/资料库(无 ZLK_DATA 则 ~/.local/share/ziliaoku/资料库)。库 id 只许 字母数字_-,另放行 _论文池。
所有写入:加锁 → 先备份 → 临时文件 + 原子替换。"""
import contextlib, datetime, fcntl, hashlib, json, os, re, shutil, time
from pathlib import Path

ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,40}$')
POOL_ID = '_论文池'  # 唯一放行的非 ASCII 库 id(真实论文池)
HERE = Path(__file__).resolve().parent
def root():
    return Path(os.environ.get('LIB_ROOT') or (Path(os.environ.get('ZLK_DATA') or (Path.home() / '.local/share/ziliaoku')) / '资料库'))
def libdir(lid):
    if not lid or not (str(lid) == POOL_ID or ID_RE.match(str(lid))): raise ValueError('库 id 不合法')
    return root() / lid
def exists(lid):
    try: return (libdir(lid) / '条目.jsonl').exists()
    except ValueError: return False
def kinds(lid): return json.loads((libdir(lid) / '类别.json').read_text(encoding='utf-8'))
def entries(lid): return [json.loads(l) for l in (libdir(lid) / '条目.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
def 在库条目(lid, 含待核=False):
    """给用户看的读点统一入口:entries_full 去掉软删。查、导出、填表、定位都走它;恢复、纠错、写回才看软删(用 entries)。
    含待核=True 只给要数「另有 N 篇待核」的调用方(原样交给 查询.mjs,由它排除并单列)。"""
    return [e for e in entries_full(lid, 含待核) if not e.get('deleted')]
def entries_full(lid, 含待核=False):
    """读点统一入口:与迁移前同形的完整条目(池视图.展开库,模式'无'),缺省不含待核。库里没有 x_pool_key(未迁移)→原样用 entries,不碰池。读后要写回的代码仍用 entries(瘦条目)。"""
    es = entries(lid)
    if any((e.get('attrs') or {}).get('x_pool_key') for e in es):
        import 池视图
        es = 池视图.展开库(lid, 模式='无')
    return es if 含待核 else [e for e in es if not e.get('待核')]
# ---- 待核:公开源自动补入、还没人核过是不是本人的条目;顶层字段 待核 = {at, 理由}。查数、列表一律不算它,结果里单列;核过/撤回在 修改日志(命令行 待核.py) ----
def 待核记号(理由=''): return {'at': datetime.date.today().isoformat(), '理由': str(理由 or '')}
def 待核清单(lid):
    """待核条目的摘要(给人核用)。取展开后的完整条目:迁过论文池的库,刊名与 DOI 在池里。"""
    return [dict(id=e.get('id'), 标题=e.get('title'), 日期=e.get('date') or '', 刊=(e.get('attrs') or {}).get('journal') or '', doi=(e.get('attrs') or {}).get('doi') or '',
                 理由=e['待核'].get('理由') or '', 补入=e['待核'].get('at') or '') for e in 在库条目(lid, 含待核=True) if e.get('待核')]
def 待核条目(lid, kind=None):
    """在回收站外的待核条目(瘦条目)。"""
    return [e for e in entries(lid) if e.get('待核') and not e.get('deleted') and kind in (None, e.get('kind'))]
def 待核话(n, 单位='篇'): return '另有 %d %s待核未计入' % (n, 单位) if n else ''
def profile(lid):
    p = libdir(lid) / '档案.json'
    try: return json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError): return {}

@contextlib.contextmanager
def locked(lid):
    d = libdir(lid); f = open(d / '.lock', 'a')
    try: fcntl.flock(f, fcntl.LOCK_EX); yield
    finally: fcntl.flock(f, fcntl.LOCK_UN); f.close()
def _记账(lid, old, new, who, ip, note):
    """把 old→new 的差异记进修改日志(逻辑在 修改日志.记账)。失败只告警不拦保存。"""
    try:
        import 修改日志 as M
        M.记账(lid, old, new, ip=ip, who=who, note=note)
    except Exception as e:
        import sys; print('库.save 记账失败(保存已完成): %s: %s' % (type(e).__name__, e), file=sys.stderr)
模板库们 = ('_模板',)
def 补类别(lid, es):
    """条目里出现了库的 类别.json 没有的类别 → 从现有库的类别模板补上并记日志(入库/批量入库/导入/上传原文都经 save,不因类别缺失报错);模板里也没有的类别不动。返回补上的 kind 列表。"""
    if str(lid) == POOL_ID: return []
    try: ks = kinds(lid)
    except (OSError, ValueError): return []
    if not isinstance(ks, list) or not all(isinstance(k, dict) for k in ks): return []     # 不是标准类别列表的库不碰
    有 = {k.get('kind') for k in ks}; 缺 = list(dict.fromkeys(e.get('kind') for e in es if e.get('kind') and e.get('kind') not in 有))
    if not 缺: return []
    模 = 模板类别(lid)
    加 = []
    for kd in 缺:
        spec = next((x for x in 模 if x.get('kind') == kd), None)
        if spec: ks.append(spec); 加.append(kd)
    if 加:
        写类别(lid, ks)
        log(lid, by='补类别', 加=加, 说明='条目出现了类别.json 没有的类别,按现有库模板补上')
    return 加
def 写类别(lid, ks):
    """整份写回 类别.json:先备份,原子替换。"""
    d = libdir(lid); (d / '备份').mkdir(exist_ok=True)
    shutil.copy2(d / '类别.json', d / '备份' / ('类别-%s.json' % datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')))
    tmp = (d / '类别.json').with_suffix('.tmp'); tmp.write_text(json.dumps(ks, ensure_ascii=False, indent=1), encoding='utf-8'); os.replace(tmp, d / '类别.json')
def 模板类别(lid=None):
    """模板库们 的类别合起来(同 kind 取先出现的);lid 自己不算模板。类别进模板 = 进任一模板库的 类别.json。"""
    模 = {}
    for t in 模板库们:
        f = root() / t / '类别.json'
        if t != lid and f.exists():
            try: ks = json.loads(f.read_text(encoding='utf-8'))
            except (OSError, ValueError): continue
            for k in ks if isinstance(ks, list) else []:
                if isinstance(k, dict) and k.get('kind'): 模.setdefault(k['kind'], k)
    return list(模.values())
def 按名找类别(ks, 名):
    """按 kind、中文名、别名(类别说明的 aliases)认类别;kind 不分大小写。认不出 None。"""
    n = str(名 or '').strip()
    if not n or not isinstance(ks, list): return None
    return next((k for k in ks if isinstance(k, dict) and (str(k.get('kind', '')).lower() == n.lower() or k.get('label') == n or n in (k.get('aliases') or []))), None)
def 类别定义(lid, 名):
    """这个库能用的类别:先本库,再模板。模板的类别不在这里写进库,首条入库时由 save→补类别 写。"""
    return 按名找类别(kinds(lid), 名) or 按名找类别(模板类别(lid), 名)
def 可用类别(lid):
    """本库类别 + 模板里本库还没有的。批量入库让模型挑类别、校验都用它。"""
    ks = kinds(lid); 有 = {k.get('kind') for k in ks}
    return ks + [k for k in 模板类别(lid) if k['kind'] not in 有]
def save(lid, es, 记=True, who='', ip='', note=''):
    """原子保存。记=True(默认):保存前后按条目 id 对比自动记修改日志;自己已记账的调用方传 记=False。"""
    d = libdir(lid); p = d / '条目.jsonl'
    old = []
    if 记 and p.exists():
        try: old = entries(lid)
        except (OSError, ValueError): old = []
    补类别(lid, es)
    (d / '备份').mkdir(exist_ok=True)
    if p.exists(): shutil.copy2(p, d / '备份' / ('条目-%s.jsonl' % datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')))
    for o in sorted((d / '备份').glob('条目-*.jsonl'))[:-30]: o.unlink()          # 只留最近 30 份
    tmp = p.with_suffix('.tmp'); tmp.write_text('\n'.join(json.dumps(e, ensure_ascii=False) for e in es) + '\n', encoding='utf-8'); os.replace(tmp, p)
    if 记: _记账(lid, old, es, who, ip, note)
_无 = object()
def _并键(基, 新, 现, 跳=lambda k: False):
    """本次改过(新≠基)且期间没人动过(现==基)的键才写进 现;两边都改的以库内为准。"""
    for k in {**基, **新}:
        b, n = 基.get(k, _无), 新.get(k, _无)
        if n == b or 跳(k) or 现.get(k, _无) != b: continue
        if n is _无: 现.pop(k, None)
        else: 现[k] = n
def _并条目(基, 新, 现):
    原 = json.loads(json.dumps(现))
    _并键(基, 新, 现, lambda k: k in ('attrs', 'source', 'edits'))
    添 = [x for x in 新.get('edits') or [] if x not in (基.get('edits') or []) and x not in (现.get('edits') or [])]
    if 添: 现['edits'] = (现.get('edits') or []) + 添
    d = lambda e, k: e.get(k) if isinstance(e.get(k), dict) else {}
    源 = dict(d(现, 'source')); _并键(d(基, 'source'), d(新, 'source'), 源)
    if 源 or 'source' in 现: 现['source'] = 源
    ba, na, ca = d(基, 'attrs'), d(新, 'attrs'), dict(d(现, 'attrs'))
    动 = {k for k in {**ba, **d(原, 'attrs')} if ba.get(k, _无) != d(原, 'attrs').get(k, _无)}   # 期间被别人改过的属性
    _并键(ba, na, ca, lambda k: k == 'x__prov')
    溯 = dict(d({'p': ca.get('x__prov')}, 'p'))
    _并键(d(ba, 'x__prov'), d(na, 'x__prov'), 溯, lambda f: f in 动 or 'x_' + f in 动)            # 值归别人,它的溯源也归别人
    if 溯 or 'x__prov' in ca: ca['x__prov'] = 溯
    if ca or 'attrs' in 现: 现['attrs'] = ca
    return 现
def 合并存(lid, 基, 新, **kw):
    """「读 → 长跑 → 存」的写回口,不要拿旧读数整份 save。基=读出时的深拷贝,新=长跑改完的列表。
    持 locked 重读当前条目,只按条目 id、字段并入 基→新 的改动;期间删掉的不复活,期间新增、改过的不覆盖。调用方不得已持 locked(不可重入)。"""
    with locked(lid):
        现 = entries(lid); b = {e.get('id'): e for e in 基}; n = {e.get('id'): e for e in 新}
        出 = [_并条目(b[i], n[i], e) if (i := e.get('id')) in b and i in n and n[i] != b[i] else e
              for e in 现 if not (e.get('id') in b and e.get('id') not in n)]
        有 = {e.get('id') for e in 现}
        出 += [e for e in 新 if e.get('id') not in b and e.get('id') not in 有]
        save(lid, 出, **kw)
    return 出
def log(lid, **rec):
    rec['at'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    with open(libdir(lid) / '日志.jsonl', 'a', encoding='utf-8') as f: f.write(json.dumps(rec, ensure_ascii=False) + '\n')

def norm_title(t): return re.sub(r'[\W_]+', '', (t or '').lower())
def sid(prefix, key):
    n = int(hashlib.sha1(key.encode()).hexdigest()[:10], 16); s = ''
    while n and len(s) < 6: s = '0123456789abcdefghijklmnopqrstuvwxyz'[n % 36] + s; n //= 36
    return '%s-%s' % (prefix, s)

_bucket = None
class 本地桶:
    """开源版文件存储:oss2 Bucket 的最小本地替身,文件落在一个本机文件夹(缺省 <库根>/_files,或 ZLK_FILE_STORE)。
    只实现本包用到的方法;sign_url 返回 file:// 地址(不过期、无访问控制)。"""
    bucket_name = 'local'
    def __init__(s, root): s.root = Path(root); s.root.mkdir(parents=True, exist_ok=True)
    def _p(s, key):
        seg = [x for x in str(key).split('/')]
        if not key or '..' in seg or str(key).startswith('/'): raise ValueError('键不合法: %r' % key)
        return s.root.joinpath(*seg)
    def object_exists(s, key): return s._p(key).is_file()
    def put_object_from_file(s, key, path, headers=None):
        d = s._p(key); d.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(path, d)
    def put_object(s, key, data, headers=None):
        d = s._p(key); d.parent.mkdir(parents=True, exist_ok=True); d.write_bytes(data if isinstance(data, bytes) else str(data).encode('utf-8'))
    def put_object_acl(s, key, acl): return None
    def copy_object(s, src_bucket, src_key, dst_key, headers=None):
        d = s._p(dst_key); d.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(s._p(src_key), d)
    def get_object_to_file(s, key, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(s._p(key), path)
    def head_object(s, key):
        f = s._p(key)
        class _H: headers = {'Content-Length': str(f.stat().st_size), 'Content-Type': 'application/octet-stream'}; content_length = f.stat().st_size
        return _H()
    def sign_url(s, method, key, expires=0, **kw): return s._p(key).as_uri()
def bucket():
    """文件存储:缺省本机文件夹;设了 OSS_PY(指向一个有 get_bucket() 的 Python 文件)才用云桶。"""
    global _bucket
    if _bucket: return _bucket
    py = os.environ.get('OSS_PY')
    try:
        if py:
            import importlib.util, io
            with contextlib.redirect_stdout(io.StringIO()):
                spec = importlib.util.spec_from_file_location('machine_oss', os.path.expanduser(py)); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
                _bucket = m.get_bucket()
        else:
            _bucket = 本地桶(os.environ.get('ZLK_FILE_STORE') or (root() / '_files'))
    except Exception: _bucket = None
    return _bucket
def oss_url(key):
    """条目里存的文件地址:设了 ZLK_FILE_BASE 用它(自己的文件服务),否则指向本机文件夹的 file:// 地址。"""
    b = os.environ.get('ZLK_FILE_BASE')
    if not b: b = Path(os.environ.get('ZLK_FILE_STORE') or (root() / '_files')).resolve().as_uri() + '/'
    return b + key
def 本库键(lid, 键):
    """OSS 键是否在这个库名下:<库id>/… 或 库/<库id>/…;任一路径段为 .. 拒(按段判,文件名含 .. 不误拒)。导出签链接、查库取原文共用。"""
    if not lid or not isinstance(键, str): return False
    段 = 键.split('/')
    if '..' in 段: return False
    return (len(段) > 1 and 段[0] == str(lid) and all(段[1:])) or (len(段) > 2 and 段[0] == '库' and 段[1] == str(lid) and all(段[2:]))
def 复制进本库(lid, 键, 目录='原文'):
    """本桶别处的对象(论文库等共享件)在服务端复制一份到 库/<库id>/<目录>/<原键>,私有;已在本库名下原样返回,目标已在不重复复制。
    挂附件的写入口指针只写它的返回值。→ 本库键;键不合法、拿不到桶、复制失败抛错。"""
    libdir(lid)
    if 本库键(lid, 键): return 键
    段 = str(键 or '').split('/')
    if not 键 or not all(段) or '..' in 段: raise ValueError('OSS 键不合法: %r' % 键)
    新 = '库/%s/%s/%s' % (lid, 目录, 键)
    b = bucket()
    if not b: raise RuntimeError('拿不到 OSS 桶,不能复制进本库')
    if not b.object_exists(新): b.copy_object(b.bucket_name, 键, 新, headers={'x-oss-object-acl': 'private'})
    return 新
