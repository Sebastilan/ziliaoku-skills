#!/usr/bin/env python3
"""暂存:批次暂存区——任务与清单的读写、去重(库内/包内/文件md5)、证明归类、用户修正、白话待确认清单、批次记录;只管暂存数据,不解压、不识别、不写库。"""
import fcntl, json, os, re, sys
sys.dont_write_bytecode = True
from contextlib import contextmanager
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 定位
状态目录 = 定位.状态目录          # 实现/接口约定.txt 约定:暂存.状态目录(任务id),任务.py 按此调用

有效 = ('高把握', '待确认', '重复')            # 还参与去重/可被修正的状态
无效 = ('敏感已排除', '跳过', '失败')
活跃任务 = ('排队', '运行', '待确认', '已入库')   # 同一压缩包再传时视为「已处理」
别名 = {'类别': ('kind', '类别'), '标题': ('title', '标题'), '日期': ('date', '日期', '年份')}


def _引擎():
    定位.引入引擎()
    import 库 as L, 记入 as R
    return L, R

def _原子写(p, 数据):
    p = Path(p); t = p.with_name(p.name + '.tmp%d' % os.getpid())
    t.write_text(json.dumps(数据, ensure_ascii=False, indent=1), encoding='utf-8'); os.replace(t, p)

def _读(p, 缺省):
    try: return json.loads(Path(p).read_text(encoding='utf-8'))
    except (OSError, ValueError): return 缺省

@contextmanager
def _锁(id):
    with open(定位.状态目录(id) / '.lock', 'w') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try: yield
        finally: fcntl.flock(f, fcntl.LOCK_UN)


# ── 任务 ──
def 任务id(md5): return 'b' + str(md5)[:10]

def 新任务(库, 用户, 包名, md5):
    id = 任务id(md5); 旧 = 读任务(id)
    if 旧 and 旧.get('状态') in 活跃任务: return id
    d = 定位.状态目录(id)
    _原子写(d / '任务.json', dict(id=id, 库=库, 用户=用户, 压缩包名=包名, md5=md5, 状态='排队', 步骤='', 进度=dict(已处理=0, 总数=0), 费用=0.0, 费用上限=10.0, 报告='', 批次号=''))
    _原子写(d / '清单.json', [])
    return id

def 已处理(库, md5):
    """同库同 md5 的压缩包是否已有在途或已完成的任务;有则返回任务id。失败/需密码/已撤销的不算(可重来)。"""
    根 = 定位.状态目录()
    for p in sorted(Path(根).glob('*/任务.json')):
        t = _读(p, {})
        if t.get('库') == 库 and t.get('md5') == md5 and t.get('状态') in 活跃任务: return t.get('id') or p.parent.name
    return None

def 读任务(id): return _读(定位.状态目录(id) / '任务.json', None)

def 写任务(id, **改):
    with _锁(id):
        t = 读任务(id) or {'id': id}; t.update(改); _原子写(定位.状态目录(id) / '任务.json', t)
    return t


# ── 清单 ──
def 读清单(id): return _读(定位.状态目录(id) / '清单.json', [])

def 存清单(id, 条目们):
    with _锁(id): _原子写(定位.状态目录(id) / '清单.json', list(条目们))

def _补默认(c):
    for k, v in (('状态', '待确认'), ('原因', ''), ('动作', '无'), ('目标编号', ''), ('类别', ''), ('标题', ''), ('日期', ''), ('属性', {}), ('pending', []), ('摘要', '')):
        c.setdefault(k, v)
    return c

def _脱敏(c, id):
    """敏感已排除:只留 序号/文件/状态/原因;解包里的文件当场删(只删本任务目录内的)。"""
    p = c.get('路径')
    if p:
        try:
            if Path(p).resolve().is_relative_to(定位.状态目录(id).resolve()): os.remove(p)
        except OSError: pass
    return {k: c[k] for k in ('序号', '文件', '状态', '原因') if k in c}

def 加条目(id, 条目):
    """追加一条:自动编序号;有效状态的自动去重(同批=已在清单里的);敏感已排除的脱敏。返回存下的条目。"""
    with _锁(id):
        清 = 读清单(id); c = _补默认(dict(条目)); c['序号'] = max([x.get('序号', 0) for x in 清] + [0]) + 1
        if c['状态'] == '敏感已排除': c = _脱敏(c, id)
        elif c['状态'] in 有效:
            t = 读任务(id) or {}
            c = 去重(t.get('库'), c, 同批=清)
        清.append(c); _原子写(定位.状态目录(id) / '清单.json', 清)
    return c

def 改条目(id, 序号, **改):
    with _锁(id):
        清 = 读清单(id); c = next((x for x in 清 if x.get('序号') == 序号), None)
        if c is None: return None
        c.update(改); _原子写(定位.状态目录(id) / '清单.json', 清)
    return c


# ── 去重 ──
def _复位(c):
    """撤掉上一次去重打的标记,回到只看 pending 的状态(重复去重要幂等)。"""
    if c.get('去重来源'):
        if c['状态'] == '重复': c['状态'] = '待确认' if c.get('pending') else '高把握'
        c['动作'] = '无'; c['目标编号'] = ''; c['原因'] = ''; c['去重来源'] = None
    return c

def 去重(库id, 条目, 同批=None):
    """库内(身份键/标题归一+年份)→补证明/论文原文/重复;包内(同批里更早的同一件、同 md5 文件)→重复。幂等。"""
    c = _补默认(条目)
    if c['状态'] not in 有效: return c
    _复位(c)
    同批 = [x for x in (同批 or []) if x.get('序号') != c.get('序号') and (c.get('序号') is None or x.get('序号', 0) < c['序号'])]
    前 = [x for x in 同批 if x.get('状态') in ('高把握', '待确认')]
    if c.get('md5'):
        o = next((x for x in 前 if x.get('md5') == c['md5']), None)
        if o: return dict(c, 状态='重复', 原因='和第%s个文件内容完全相同' % o['序号'], 去重来源='md5')
    L, R = _引擎()
    spec = next((k for k in (L.可用类别(库id) if 库id and L.exists(库id) else []) if k['kind'] == c['类别']), None) if c['类别'] else None
    if not spec or not c['标题']:
        if c['动作'] in ('', '无'): c['动作'] = '新增' if (c['类别'] and c['标题']) else '无'
        return c
    属 = c.get('属性') or {}
    伪 = [dict(id='第%s个' % x['序号'], kind=x['类别'], title=x['标题'], date=x['日期'], attrs=x.get('属性') or {}) for x in 前 if x.get('类别') and x.get('标题')]
    o = R.duplicate_of(伪, c['类别'], spec, c['标题'], c['日期'], 属)
    if o: return dict(c, 状态='重复', 原因='和%s是同一条(%s)' % (o['id'], o['title'][:20]), 去重来源='包内')
    d = R.duplicate_of(L.entries(库id), c['类别'], spec, c['标题'], c['日期'], 属)
    if not d:
        c['动作'] = '新增'; return c
    fa = R.file_attr(spec); 有证 = bool(fa and d['attrs'].get(fa))
    if c.get('路径') and not 有证:
        return dict(c, 动作='论文原文' if c['类别'] == 'papers' else '补证明', 目标编号=d['id'], 原因='库里已有 %s,补上这份文件' % d['id'], 去重来源='库')
    return dict(c, 状态='重复', 动作='无', 目标编号=d['id'], 原因='库里已有 %s%s' % (d['id'], ',且已有证明文件' if 有证 else ''), 去重来源='库')

def 重去重(id):
    """按序号从头把有效条目再去重一遍(修正后用)。"""
    with _锁(id):
        清 = 读清单(id); 库 = (读任务(id) or {}).get('库'); 出 = []
        for c in 清:
            出.append(去重(库, c, 同批=出) if c.get('状态') in 有效 else c)
        _原子写(定位.状态目录(id) / '清单.json', 出)
    return 出


# ── 证明归类 ──
def 归类(条目, 文字):
    """按证明文件的文字判 共享/个人/待判,写进 条目['证明归类'];敏感已排除的不归。"""
    if 条目.get('状态') == '敏感已排除': return 条目
    定位.引入引擎()
    import 证明归类 as G
    条目['证明归类'] = G.归类(文字); return 条目


# ── 用户修正 ──
def _标签(spec, 字段):
    """用户说的字段名(键或白话标签)→ 属性键;找不到返回 None。"""
    字段 = 字段.strip()
    if 字段 in spec['attrs'] or 字段.startswith('x_'): return 字段
    return next((k for k, a in spec['attrs'].items() if a.get('label') == 字段), None)

def _取值(a, 值):
    """枚举取值:用户可说白话(省级)或代码(province)。"""
    反 = {v: k for k, v in (a.get('values') or {}).items()}
    if a['type'] == 'enum': return 反.get(值.strip(), 值.strip())
    if a['type'] == 'enum[]': return [反.get(x.strip(), x.strip()) for x in re.split(r'[;；、,，]', 值) if x.strip()]
    return 值

def _去pending(c, 名们):
    名 = set(名们); c['pending'] = [p for p in c.get('pending', []) if re.split(r'[::]', str(p), 1)[0].strip() not in 名]

def 修正(id, 序号, 字段, 值=''):
    """改第 序号 个:字段=类别/标题/日期/摘要/某属性(键或白话标签);或 排除/确认。改后从 pending 去掉该字段、重校验、重去重。返回 {ok, 条目|错误}。"""
    t = 读任务(id) or {}
    if t.get('状态') != '待确认': return dict(ok=False, 错误='这个批次现在是「%s」,不能再修正' % t.get('状态'))
    L, R = _引擎(); 库 = t.get('库'); 值 = str(值).strip(); 字段 = str(字段).strip()
    with _锁(id):
        清 = 读清单(id); c = next((x for x in 清 if x.get('序号') == int(序号)), None)
        if c is None: return dict(ok=False, 错误='没有第 %s 个' % 序号)
        if c['状态'] not in 有效: return dict(ok=False, 错误='第 %s 个是「%s」,不入库,不用改' % (序号, c['状态']))
        kinds = L.可用类别(库); spec = next((k for k in kinds if k['kind'] == c['类别']), None)
        if 字段 in ('排除', '不入库', '跳过'):
            c.update(状态='跳过', 原因='用户排除', 动作='无', 去重来源=None)
        elif 字段 == '确认':
            c['pending'] = []
        elif 字段 == '类别':
            新 = next((k for k in kinds if 值 in (k['kind'], k.get('label'))), None)
            if not 新: return dict(ok=False, 错误='没有这个类别', 可用=['%s(%s)' % (k['kind'], k.get('label', '')) for k in kinds])
            c['类别'] = 新['kind']; _去pending(c, 别名['类别'])
            属, 错 = R.clean_attrs(新, c.get('属性') or {})
            c['属性'] = 属; c['pending'] += [e['key'] for e in 错 if e['key'] not in c['pending']]
        elif 字段 == '标题':
            if not 值: return dict(ok=False, 错误='标题不能为空')
            c['标题'] = 值; _去pending(c, 别名['标题'])
        elif 字段 in ('日期', '年份'):
            m = re.match(r'^(\d{4})\s*[年\-./]?\s*(?:(\d{1,2})\s*[月\-./]?\s*(?:(\d{1,2})\s*日?)?)?$', 值)
            if not m: return dict(ok=False, 错误='日期应为 2025 或 2025-06 或 2025-06-11')
            c['日期'] = '-'.join([m.group(1)] + ['%02d' % int(x) for x in m.groups()[1:] if x]); _去pending(c, 别名['日期'])
        elif 字段 == '摘要':
            c['摘要'] = 值
        else:
            if not spec: return dict(ok=False, 错误='第 %s 个还没有类别,先改类别' % 序号)
            k = _标签(spec, 字段)
            if not k: return dict(ok=False, 错误='「%s」这一类没有这个字段' % 字段, 可用=[a.get('label', x) for x, a in spec['attrs'].items() if a['type'] != 'file'])
            if k in spec['attrs'] and spec['attrs'][k]['type'] == 'file': return dict(ok=False, 错误='文件字段不能这样改')
            a = spec['attrs'].get(k) or {'type': 'text'}
            属, 错 = R.clean_attrs(spec, {k: _取值(a, 值)})
            if 错: return dict(ok=False, 错误=错[0]['why'], 可用=[a.get('values', {}).get(x, x) for x in 错[0].get('allowed', [])] if 错[0].get('allowed') else None)
            c.setdefault('属性', {}).update(属)
            if not 属: c['属性'].pop(k, None)
            _去pending(c, (k, spec['attrs'].get(k, {}).get('label', k)))
        if c['状态'] in 有效:
            c['状态'] = '待确认' if (c['pending'] or not (c['类别'] and c['标题'])) else '高把握'
            if c.get('去重来源') == '库' or c.get('去重来源') == '包内' or c.get('去重来源') == 'md5': c['去重来源'] = c.get('去重来源')
        _原子写(定位.状态目录(id) / '清单.json', 清)
    出 = 重去重(id)
    return dict(ok=True, 条目=next(x for x in 出 if x['序号'] == c['序号']))


# ── 批次记录(写入 用) ──
def 读批次(id): return _读(定位.状态目录(id) / '批次.json', None)
def 写批次(id, 数据): _原子写(定位.状态目录(id) / '批次.json', 数据)


# ── 白话清单 ──
def 计数(清):
    n = {k: 0 for k in ('高把握', '待确认', '重复', '敏感已排除', '跳过', '失败', '新增', '补证明', '论文原文')}
    for c in 清:
        n[c['状态']] = n.get(c['状态'], 0) + 1
        if c['状态'] in ('高把握', '待确认') and c.get('动作') in n: n[c['动作']] += 1
    return n

def _标签表(库):
    try: L, _ = _引擎(); return {k['kind']: k for k in L.可用类别(库)}
    except Exception: return {}

def 清单文本(id):
    t = 读任务(id) or {}; 清 = 读清单(id); 表 = _标签表(t.get('库')); n = 计数(清)
    def 类名(c): return (表.get(c['类别']) or {}).get('label') or c['类别'] or '未判类'
    def 字段名(c, p):
        p = str(p); s = 表.get(c['类别']); 键 = re.split(r'[::]', p, 1)[0].strip()
        return {'kind': '类别', 'title': '标题', 'date': '日期'}.get(键) or ((s or {}).get('attrs', {}).get(键) or {}).get('label') or 键
    def 一句(c): return '%s《%s》%s' % (类名(c), c['标题'] or '没识别出标题', c['日期'] or '') if (c['类别'] or c['标题']) else (c['摘要'] or '没识别出内容')
    行 = ['批次 %s(%s):共 %d 个文件' % (id, t.get('压缩包名', ''), len(清)),
          '可入库 %d(新增 %d、补证明 %d、论文原文 %d),其中待确认 %d;重复 %d;敏感已排除 %d;跳过 %d;失败 %d' % (n['高把握'] + n['待确认'], n['新增'], n['补证明'], n['论文原文'], n['待确认'], n['重复'], n['敏感已排除'], n['跳过'], n['失败'])]
    待 = [c for c in 清 if c['状态'] == '待确认']
    if 待:
        行.append('\n【待确认】')
        for c in 待:
            缺 = [字段名(c, p) for p in c.get('pending', [])] or (['类别/标题'] if not (c['类别'] and c['标题']) else [])
            建 = '回复「第%d个%s改成…」补上' % (c['序号'], 缺[0]) if 缺 else '没问题可直接入库'
            行.append('%d. %s — %s。没把握:%s。建议:%s,或「第%d个排除」' % (c['序号'], c['文件'], 一句(c), '、'.join(缺) or '无', 建, c['序号']))
    高 = [c for c in 清 if c['状态'] == '高把握']
    if 高:
        行.append('\n【高把握】')
        for c in 高[:80]: 行.append('%d. %s → %s%s' % (c['序号'], c['文件'], 一句(c), '(补证明到 %s)' % c['目标编号'] if c['动作'] == '补证明' else '(补原文到 %s)' % c['目标编号'] if c['动作'] == '论文原文' else ''))
        if len(高) > 80: 行.append('……另 %d 条' % (len(高) - 80))
    for 状, 名 in (('重复', '重复(不会再入)'), ('敏感已排除', '敏感已排除(文件未保存、内容未记录)'), ('跳过', '跳过'), ('失败', '失败')):
        组 = [c for c in 清 if c['状态'] == 状]
        if 组:
            行.append('\n【%s】' % 名)
            for c in 组: 行.append('%d. %s — %s' % (c['序号'], c['文件'], c.get('原因') or '-'))
    行.append('\n说「入库」写进资料库(待确认的也会写,并标未确认);「撤销」可整批撤回。')
    return '\n'.join(行)


if __name__ == '__main__':
    print(__doc__)
