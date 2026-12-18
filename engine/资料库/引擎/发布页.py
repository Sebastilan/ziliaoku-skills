"""把某人的库发布成一页可点开核对的网页(单文件 HTML,数据内嵌),返回固定地址 http://localhost/u/<库id>/。
发到 OSS 公开读前缀 u/<库id>/index.html(域名 nginx 已把 /u/ 转到 OSS,与「建库」同一通道):
  地址固定、永不过期;同一个库的老师、学生、不同微信号看到的是同一页;库变了就覆盖同一个对象,链接不变。
  页面本身不设访问控制(维护者定:库里没有保密内容,证件除外);文件类属性在页内是临时签名地址(30 天),
  证件等私有对象不进页面、不签发(判法见 私有对象.py);页内还残留私有 key 就抛异常,不发布。
  库没变也每 20 天重新发布一次,保证页内文件链接不过期。"""

import collections, json, os, re, sys, time, urllib.request
sys.dont_write_bytecode = True
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L
import 基金号
import 私有对象
H = Path(__file__).resolve().parent
MAX_AGE = 20 * 86400                                  # 页面最长沿用 20 天(页内文件地址 30 天有效,留余量)
SIGN_SECS = 30 * 86400
SITE = os.environ.get('LIB_SITE', 'http://localhost')
XLSX_KEY = 'lib/sheetjs/xlsx.full.min.js'
XLSX_SRC = 'https://cdn.sheetjs.com/xlsx-0.20.3/package/dist/xlsx.full.min.js'
def _ensure_lib(bk, key, src=XLSX_SRC):
    """OSS 上没有该库文件就从 src 下载并上传(校验像 JS 且 >100KB),返回签名地址;失败返回空串(页面降级为不预览表格)。"""
    try:
        if not bk.object_exists(key):
            body = urllib.request.urlopen(urllib.request.Request(src, headers={'User-Agent': 'Mozilla/5.0'}), timeout=60).read()
            if len(body) < 100000 or b'SheetJS' not in body[:400]: raise RuntimeError('下载内容异常')
            bk.put_object(key, body, headers={'Content-Type': 'application/javascript', 'x-oss-object-acl': 'public-read'})
        return bk.sign_url('GET', key, SIGN_SECS)
    except Exception as ex:
        print('库文件 %s 准备失败: %s' % (key, ex), file=sys.stderr); return ''
def edit_api(lid):
    """页面里编辑服务的基址(同源相对路径,约定 /api/lib/<库>/);LIB_EDIT_API=0 关闭(页面不显示编辑入口),设成别的值则整体替换基址。"""
    v = os.environ.get('LIB_EDIT_API')
    if v == '0': return ''
    return (v.rstrip('/') if v else '/api/lib') + '/%s/' % lid
def 公开who(p):
    """档案→公开页 who:只留白名单 name、org(org 缺时取「单位」);不收论文/姓名变体/scholar_id/建库等内部字段一律不出。"""
    p = p or {}; org = p.get('org') or p.get('单位') or ''
    if isinstance(org, (list, tuple)): org = '、'.join(str(x) for x in org if x)
    return {'name': str(p.get('name') or ''), 'org': str(org)}
def build_html(lid, sign=True):
    kinds, es, who = L.kinds(lid), L.entries_full(lid), 公开who(L.profile(lid))
    es = [e for e in es if not (e.get('deleted') or e.get('待核'))]               # 软删与待核条目不发布
    # 页面只拿各类待核条数,不带条目。本件与读口不用 库 的待核函数:编辑服务常驻进程可能还缓存着旧 库
    待核 = dict(collections.Counter(e.get('kind') for e in L.entries(lid) if e.get('待核') and not (e.get('deleted') or e.get('secret'))))
    for e in es:
        if e.get('kind') == 'papers': e['grants'] = 基金号.论文基金号们(e)             # 页内点基金号筛论文用(x_ 属性不外发,基金号单独带)
    for e in es:   # 公开布尔:是否用户上传的原文(页面据此出「撤销上传」);必须在剥 x_ 之前判
        a = e.get('attrs') or {}; pe = (a.get('x__prov') or {}).get('pdf_oss_key')
        if a.get('x_upload') and isinstance(pe, dict) and pe.get('src') == '用户上传': e['user_upload'] = True
        if a.get('x_cit_src') == '非谷歌': e['cit_src'] = '非谷歌'                    # 页面引用行据此写「(非谷歌来源)」
    for e in es: e['_priv'] = set(e['attrs'].get('x_私有文件') or [])              # 私有文件的 key:不签发链接(对象 ACL 挡不住签名链接)
    for e in es: e.pop('edits', None); (e.get('source') or {}).pop('from', None)    # 修改痕迹(旧值/ip)、上传人微信号不上公开页
    for e in es: e['attrs'] = {k: v for k, v in e['attrs'].items() if not k.startswith('x_')}
    fkeys = {k['kind']: [a for a, s in k['attrs'].items() if s['type'] == 'file'] for k in kinds}
    keyof = lambda u: unquote(u.split('files.example.invalid/', 1)[1].split('?')[0]) if 'files.example.invalid/' in u else None
    登记单 = 私有对象.读登记(); 禁 = set(登记单)                                    # 登记单坏了在这里抛,不发布
    for e in es:                                                                  # 签名链接挡不住对象 ACL:私有对象先从文件属性摘掉,不分是否签名、什么域名
        禁 |= e['_priv']; 单 = 登记单 | e['_priv']
        for k in fkeys.get(e['kind'], []):
            v = e['attrs'].get(k)
            if not v: continue
            留 = [u for u in (v if isinstance(v, list) else [v]) if not 私有对象.依据(u, 单)]
            if not 留: del e['attrs'][k]
            elif isinstance(v, list): e['attrs'][k] = 留
    libs = {}
    if sign:
        bk = L.bucket()
        if bk:
            todo = [(e, k, u) for e in es for k in fkeys.get(e['kind'], []) if e['attrs'].get(k) for u in (e['attrs'][k] if isinstance(e['attrs'][k], list) else [e['attrs'][k]])]
            with ThreadPoolExecutor(12) as ex: oks = list(ex.map(lambda t: (not keyof(t[2])) or bk.object_exists(keyof(t[2])), todo))
            got = {}
            for (e, k, u), ok in zip(todo, oks):
                if ok: got.setdefault((id(e), k), []).append(bk.sign_url('GET', keyof(u), SIGN_SECS) if keyof(u) else u)
            for e in es:
                for k in fkeys.get(e['kind'], []):
                    if not e['attrs'].get(k): continue
                    g = got.get((id(e), k))
                    if not g: del e['attrs'][k]
                    else: e['attrs'][k] = g if isinstance(e['attrs'][k], list) else g[0]
            libs = {'pdf': bk.sign_url('GET', 'lib/pdfjs-3/pdf.min.js', SIGN_SECS), 'worker': bk.sign_url('GET', 'lib/pdfjs-3/pdf.worker.min.js', SIGN_SECS)}
            libs['xlsx'] = _ensure_lib(bk, XLSX_KEY)   # 表格预览用 SheetJS;OSS 缺则自动补传
    for e in es: e.pop('_priv', None)
    n = 私有对象.残留数(json.dumps(es, ensure_ascii=False), 禁)
    if n: raise RuntimeError('页内还残留 %d 个私有对象(不在文件属性里),页面没发布' % n)
    html = (H / '页面/index.html').read_text(encoding='utf-8')
    css, js = (H / '页面/style.css').read_text(encoding='utf-8'), (H / '筛选.js').read_text(encoding='utf-8') + '\n' + (H / '页面/app.js').read_text(encoding='utf-8')
    data = json.dumps({'kinds': kinds, 'who': who, 'entries': es, '待核': 待核, 'libs': libs, 'api': edit_api(lid)}, ensure_ascii=False).replace('</', '<\\/')
    html = html.replace('<link rel="stylesheet" href="style.css">', '<style>' + css + '</style>').replace('<script src="筛选.js"></script>', '')
    html = html.replace('<script src="app.js"></script>', '<script>window.__DATA=' + data + ';</script><script>' + js.replace('</script', '<\\/script') + '</script>')
    return html.replace('</title>', '</title><meta name="robots" content="noindex,nofollow">')

def page_slug(lid):
    """页面路径名:档案.json 有「页面密钥」的库(私密库)用 <库id>-<密钥>,链接不可猜;没有的照旧 <库id>。"""
    k = (L.profile(lid) or {}).get('页面密钥')
    return '%s-%s' % (lid, k) if k else lid
def page_url(lid): return '%s/u/%s/' % (SITE, page_slug(lid))
def _reachable(url, need=None):
    """这个地址现在从公网真能打开吗(必要时还核对内容里有标记)。"""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'Cache-Control': 'no-cache'}), timeout=15) as r:
            body = r.read(2_000_000) if need else b''
            return r.status == 200 and (need is None or need in body)
    except Exception: return False

def _sig(d):
    m = lambda n: (d / n).stat().st_mtime_ns if (d / n).exists() else 0
    pm = (d.parent / L.POOL_ID / '条目.jsonl')       # 论文池变了(客观字段/证明)页面也要重发
    return '%s|%s|%s|%s' % (m('条目.jsonl'), m('类别.json'), m('修改日志.jsonl'), pm.stat().st_mtime_ns if pm.exists() else 0)

def ensure_page(lid, force=False):
    """返回库页面的固定 URL。库没变且页面还新就不重发;否则重建并覆盖 OSS 对象,发完从公网核对一次。失败抛异常由调用方兜成"暂无核对链接"。"""
    d = L.libdir(lid); info = d / '页面.json'; url = page_url(lid)
    if os.environ.get('LIB_PUBLISH') == '0': return url                       # 测试/离线:只给地址,不上传
    sig = _sig(d)
    try: cur = json.loads(info.read_text(encoding='utf-8'))
    except (OSError, ValueError): cur = {}
    if not force and cur.get('sig') == sig and time.time() - cur.get('built_at', 0) < MAX_AGE: return url
    bk = L.bucket()
    if not bk: raise RuntimeError('OSS 连不上,页面没发布')
    html = build_html(lid); mark = ('"built":"%d"' % time.time()).encode()
    html = html.replace('window.__DATA={', 'window.__DATA={"built":"%d",' % time.time(), 1)
    bk.put_object('u/%s/index.html' % page_slug(lid), html.encode('utf-8'), headers={'Content-Type': 'text/html; charset=utf-8', 'Content-Disposition': 'inline', 'Cache-Control': 'no-cache', 'x-oss-object-acl': 'public-read'})
    if not _reachable(url, need=mark): raise RuntimeError('页面发到了 OSS,但从域名打不开(%s)' % url)
    info.write_text(json.dumps({'url': url, 'sig': sig, 'built_at': time.time()}, ensure_ascii=False), encoding='utf-8')
    return url
def refresh_page(lid, min_gap=45):
    """保存后调用:库有变化才重发,且距上次发布不足 min_gap 秒则只返回 'deferred'(下次调用或定时再补),不阻塞保存。
    增量 = 只重发这一个库的单页;库没变返回 'fresh'。"""
    d = L.libdir(lid)
    try: cur = json.loads((d / '页面.json').read_text(encoding='utf-8'))
    except (OSError, ValueError): cur = {}
    if cur.get('sig') == _sig(d) and time.time() - cur.get('built_at', 0) < MAX_AGE: return 'fresh'
    if time.time() - cur.get('built_at', 0) < min_gap: return 'deferred'
    ensure_page(lid); return 'published'
if __name__ == '__main__':
    if '--refresh' in sys.argv: print(refresh_page(sys.argv[1]))
    else: print(ensure_page(sys.argv[1], force='--force' in sys.argv))
