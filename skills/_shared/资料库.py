#!/usr/bin/env python3
"""资料库技能共用薄壳:把包内资料库引擎(查库、入库、批量入库、新建资料库)包成一条命令行,自身不改库、不算数。
用法(python3 资料库.py <子命令> …;库默认取配置,任一命令可加 --库 <库id>):
  库                                   看当前用哪个库、本机有哪些库、哪些只读
  设库 <库id> [--只读 是|否]            设默认库(写进本机配置)
  目录                                 库里有哪些类别、按什么筛、条件代码
  查 <类别> [条件]                     数条数(条件如 date=2026 或 date=2022..2026&role=first)
  清单 <类别> [条件] [--列 标题,期刊]  满足条件的每一条列成表(全部,不截断)
  导出 <类别> [条件] [--列 …] [--到 目录]   导成 Excel,默认放当前目录
  素材包 | 摘要 [条件] [--最多 30] | 原文 <论文> | 要点卡 <论文>
  证明 <编号|专利号|标题> [--类别 …] [--附件 原文|首页|检索证明] [--到 目录]   取库里存的证明原件
  填Word <模板.docx|.md> [--出 输出路径]   把模板里的 {{数:类别:条件}} {{列表:类别:条件}} {{表:类别:条件}} 照库填好
  入库 <文件绝对路径|-> --类别 … --标题 … [--日期 …] [--属性 …] [--待确认 …] [--证件 是|否] …
  补充 <编号> [--属性 …] [--文件 路径] … | 撤销 <编号> | 新建类别 --类别 … --中文名 … --字段 JSON
  批量 开始 <压缩包绝对路径> [--密码 …] | 批量 进度|清单 [任务] | 批量 修正 <序号> <字段> <值> [--任务 …]
  批量 入库 [--任务 …] [--序号 1,2] | 批量 撤销 <任务>
  找候选 <姓名> <单位> [--英文名 …] | 建库 <编号> [--库id …] [--费用上限 元] | 建库进度 [库id]
  专利候选 <库id> | 确认专利 <库id> <编号们> | 建空库 <库id> <姓名> [单位]
库落本机:LIB_ROOT(缺省 ~/.ziliaoku/libs)。配置:~/.config/workbuddy-ziliaoku/配置.json。
所有子进程设 LIB_PUBLISH=0(不重发库网页)、NEWLIB_NO_SEND=1(建库不发通知不发布页面)、开通码与绑定写本机沙盒、
只读库拒一切写。"""
import json, os, re, subprocess, sys, tempfile
from pathlib import Path

CFG = Path(os.environ.get('ZLK_CONFIG') or Path.home() / '.config' / 'workbuddy-ziliaoku' / '配置.json')
DOCPY = os.path.expanduser(os.environ.get('DOC_READ_PY') or sys.executable)
写命令 = {'入库', '补充', '撤销', '新建类别', '批量', '确认专利'}


def 说(s): print(s, flush=True)
def 停(s, rc=1): print(s, flush=True); sys.exit(rc)


def 根目录():
    """引擎目录:环境 ZLK_HOME → 配置里的 engine_home → ~/.ziliaoku(install.sh 装在这)。"""
    for c in (os.environ.get('ZLK_HOME'), 配置().get('engine_home'), str(Path.home() / '.ziliaoku')):
        if c and (Path(c) / '.zlk-locations.json').is_file(): return Path(c)
    停('失败: 找不到引擎。先在包目录跑 ./install.sh,或设环境变量 ZLK_HOME 指向装好的引擎目录。')


def 工具(rel):
    r = 根目录(); loc = json.loads((r / '.zlk-locations.json').read_text(encoding='utf-8'))
    return r / loc['资料库'] / rel


def 配置():
    try: return json.loads(CFG.read_text(encoding='utf-8'))
    except (OSError, ValueError): return {}


def 存配置(c):
    CFG.parent.mkdir(parents=True, exist_ok=True)
    CFG.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding='utf-8')


def 库根():
    return Path(os.environ.get('LIB_ROOT') or Path.home() / '.ziliaoku' / 'libs')


def 库名单():
    out = []
    for d in sorted(库根().iterdir() if 库根().is_dir() else []):
        if d.is_dir() and not d.name.startswith('_') and (d / '条目.jsonl').is_file():
            try: n = json.loads((d / '档案.json').read_text(encoding='utf-8')).get('name', '')
            except (OSError, ValueError): n = ''
            out.append((d.name, n))
    return out


def 拆参(argv):
    """位置参数与 --名 值 / --名=值;返回 (位置列表, 命名字典)。"""
    pos, kw, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a.startswith('--') and len(a) > 2:
            k, eq, v = a[2:].partition('=')
            if not eq:
                v = argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith('--') else ''
                i += 1 if v != '' or (i + 1 < len(argv) and argv[i + 1] == '') else 0
            kw[k] = v
        else: pos.append(a)
        i += 1
    return pos, kw


def 定库(kw, 写=False):
    c = 配置(); lid = (kw.pop('库', '') or c.get('库') or '').strip()
    if not lid:
        停('还没选库。先跑:资料库.py 设库 <库id>。本机有的库:' + ',  '.join('%s(%s)' % x for x in 库名单()) or '(没有)')
    if lid not in [x[0] for x in 库名单()]:
        停('本机没有库「%s」。本机有的库:%s' % (lid, ',  '.join('%s(%s)' % x for x in 库名单()) or '(没有)'))
    if 写 and lid in c.get('只读', []):
        停('库「%s」设成了只读,这个命令要写库,没执行。要往演示库写,加 --库 <演示库id>;确要写这个库,先由本人跑 设库 %s --只读 否。' % (lid, lid))
    return lid


def 环境(lid='', 收件='', 输出=''):
    e = {k: v for k, v in os.environ.items() if k not in ('MB_USER', 'MB_VAULT', 'ZLK_CALLER')}
    e.update(LIB_PUBLISH='0', NEWLIB_NO_SEND='1', NEWLIB_SEND_LOG=str(CFG.parent / '未发送.jsonl'))
    e['PATH'] = '/usr/local/bin:/usr/bin:/bin' + os.pathsep + e.get('PATH', '')
    e['ZLK_ROOT'] = str(根目录()); e['LIB_ROOT'] = str(库根())
    sb = CFG.parent / '沙盒'; sb.mkdir(parents=True, exist_ok=True)      # 建库收尾的开通码、微信绑定只写本机沙盒,不进微信助手
    e.update(GLUE_CODES_FILE=str(sb / 'invite_codes.json'), GLUE_BINDINGS_FILE=str(sb / 'bindings.json'))
    if lid: e['MB_VAULT'] = lid
    if 收件: e['MB_IN'] = 收件
    e['MB_OUT'] = 输出 or os.getcwd()
    return e


改话 = [('处理完会微信通知待确认清单,期间可问进度。', '本技能不发微信:隔半分钟到一分钟跑一次「批量 进度」,识别完再「批量 清单」给用户看。'),
       ('建好会微信通知;随时可问进度。', '本技能不发通知:隔几分钟跑一次「建库进度」看。'),
       ('请用发消息工具把这个文件发给用户。', '把这个文件交给用户。')]


def 跑(cmd, env, 收=False, timeout=900):
    p = subprocess.run([str(x) for x in cmd], env=env, capture_output=True, text=True, timeout=timeout)
    if 收: return p
    out = (p.stdout + ('\n' + p.stderr if p.stderr.strip() else '')).strip()
    for a, b in 改话: out = out.replace(a, b)
    说(out)
    return p.returncode


def 查库(lid, *args, 输出='', 收=False):
    return 跑([sys.executable, '-B', 工具('查库/实现/查库.py')] + list(args), 环境(lid, 输出=输出), 收=收)


# ---------- 查询 ----------
def 读表(xlsx):
    code = ('import openpyxl,json,sys\nwb=openpyxl.load_workbook(sys.argv[1],read_only=True)\n'
            'print(json.dumps({n:[[("" if v is None else str(v)) for v in r] for r in wb[n].iter_rows(values_only=True)] for n in wb.sheetnames},ensure_ascii=False))')
    p = subprocess.run([DOCPY, '-c', code, str(xlsx)], capture_output=True, text=True)
    if p.returncode: 停('读导出表失败: ' + p.stderr.strip()[-200:])
    return json.loads(p.stdout)


def 取清单(lid, kind, cond, cols=''):
    """经 查库 导出到临时目录再读回:返回 (表头, 行们, 说明页行们, 查库原话)。数与行出自同一筛选。"""
    with tempfile.TemporaryDirectory(prefix='zlk-') as td:
        p = 查库(lid, '--能力=导出', '--类别=' + kind, '--条件=' + cond, '--列=' + cols, 输出=td, 收=True)
        if p.returncode: 停((p.stdout + p.stderr).strip())
        fs = list(Path(td).glob('*.xlsx'))
        if not fs: 停('导出没有产出表格:' + p.stdout.strip())
        sheets = 读表(fs[0])
    names = list(sheets); main = sheets[names[0]]
    note = [r for r in sheets.get('说明', []) if any(r)]
    q = 查库(lid, '--能力=查', '--类别=' + kind, '--条件=' + cond, 收=True)
    return main[0], [r for r in main[1:] if any(r)], note, q.stdout.strip()


def 清单(lid, pos, kw):
    if not pos: 停('用法:清单 <类别> [条件] [--列 标题,期刊]')
    kind, cond = pos[0], (pos[1] if len(pos) > 1 else '')
    head, rows, note, q = 取清单(lid, kind, cond, kw.get('列', ''))
    keep = [i for i, h in enumerate(head) if any(r[i] for r in rows if i < len(r))] or list(range(len(head)))
    说(q.split('\n(以上数字')[0])
    说('\n共 %d 条,全部列出:\n' % len(rows))
    说('| ' + ' | '.join(head[i] for i in keep) + ' |')
    说('|' + '---|' * len(keep))
    for r in rows: 说('| ' + ' | '.join((r[i] if i < len(r) else '').replace('|', '/').replace('\n', ' ') for i in keep) + ' |')
    if note: 说('\n说明:' + ';'.join(' '.join(x for x in r if x) for r in note))
    说('\n(以上条目与数字都出自资料库,原样用;库里没有的不要补编。)')
    return 0


# ---------- 填 Word ----------
标记 = re.compile(r'\{\{\s*(数|列表|表)\s*[::]\s*([^:：}]+?)\s*(?:[::]\s*([^}]*?))?\s*\}\}')
同义 = {'标题': ['名称', '题目', '论文题目', '论文名称', '专利名称', '奖项名称', '获奖名称', '项目名称', '成果名称', '题名'],
       '期刊': ['刊物', '期刊名称', '发表期刊', '期刊/会议', '刊物名称', '出处'],
       '年份': ['时间', '日期', '年度', '发表时间', '发表年份', '获奖时间', '获奖年份'],
       '申请日': ['时间', '日期', '申请时间', '申请日期'], '起始': ['时间', '日期', '立项时间', '立项年份', '起始时间', '开始时间'],
       '作者角色': ['本人角色', '本人排名', '作者排名', '排名', '角色'], '本人排名': ['本人排名', '排名', '发明人排名', '本人角色', '角色'],
       '排名': ['本人排名', '排名', '本人角色'], '中科院分区': ['分区', '期刊分区'], '级别': ['奖项级别', '项目级别', '获奖级别'],
       '等级': ['获奖等级', '奖励等级'], '批准号': ['项目编号', '项目号', '编号'], '经费(万元)': ['经费', '金额', '经费（万元）', '合同经费'],
       '来源': ['项目来源', '类别'], '颁发单位': ['授奖单位', '发证单位', '颁奖单位'], '状态': ['法律状态', '授权状态', '项目状态'],
       '身份': ['主持/参与', '本人身份'], '专利号': ['授权号'], '类型': ['专利类型', '论文类型']}


def 对列(head, 词):
    w = re.sub(r'\s', '', 词)
    if w in ('序号', '编号') and '序号' in head: return head.index('序号')
    for i, h in enumerate(head):
        if h == w: return i
    for i, h in enumerate(head):
        if w in 同义.get(h, []): return i
    return None


def 一行(kind, head, r):
    g = lambda *ns: next((r[head.index(n)] for n in ns if n in head and head.index(n) < len(r) and r[head.index(n)]), '')
    if kind == 'papers':
        tail = ','.join(x for x in [g('中科院分区') and '中科院' + g('中科院分区'), g('作者角色')] if x)
        return '%s. %s, %s.%s' % (g('标题'), g('期刊') or '(期刊未标)', g('年份') or '(年份未标)', '(%s)' % tail if tail else '')
    if kind == 'patents':
        return ','.join(x for x in [g('标题'), g('类型'), g('专利号') or g('申请号'), g('状态'), g('申请日') and '申请日 ' + g('申请日'), g('授权日') and '授权日 ' + g('授权日'), g('本人排名')] if x)
    if kind == 'awards':
        return ','.join(x for x in [g('标题'), g('级别') + g('等级'), g('颁发单位'), g('年份'), g('类型'), g('排名')] if x)
    if kind == 'projects':
        return ','.join(x for x in [g('标题'), g('批准号'), g('来源'), g('级别'), g('身份'), g('期限') or g('起始'), g('经费(万元)') and g('经费(万元)') + ' 万元', g('状态')] if x)
    return ','.join(x for x in [g('标题'), g('年份', '出版年', '日期', '起始')] if x)


def 解析标记(lid, cache, 种, 类, 条件):
    key = (类.strip(), (条件 or '').strip())
    if key not in cache:
        kind = 归一(lid, key[0])
        if kind is None:
            cache[key] = {'kind': None, 'head': [], 'rows': [], 'note': [], 'q': '库里没有「%s」这一类,已写「待补」,别换相近类别凑' % key[0]}
        else:
            head, rows, note, q = 取清单(lid, kind, key[1])
            cache[key] = {'kind': kind, 'head': head, 'rows': rows, 'note': note, 'q': q}
    return cache[key]


def 归一(lid, 类):
    # 借 查库 自己的类别归一(查一次,取它报错或结果里的 kind)
    p = 查库(lid, '--能力=目录', 收=True)
    m = {}
    for line in p.stdout.splitlines():
        mm = re.match(r'■\s*(\S+)\s+kind=(\w+)', line)
        if mm: m[mm.group(1)] = mm.group(2); m[mm.group(2)] = mm.group(2)
    if 类 in m: return m[类]
    别 = {'文章': 'papers', '论文': 'papers', '专利': 'patents', '获奖': 'awards', '奖励': 'awards', '奖项': 'awards', '项目': 'projects', '课题': 'projects', '基金': 'projects', '著作': 'books', '专著': 'books'}
    if 别.get(类) in m.values(): return 别[类]
    return None


def 填Word(lid, pos, kw):
    if not pos: 停('用法:填Word <模板绝对路径(.docx 或 .md)> [--出 输出路径]')
    src = Path(pos[0]).expanduser().resolve()
    if not src.is_file(): 停('模板不存在:%s' % src)
    out = Path(kw.get('出') or src.with_name(src.stem.replace('模板', '') + '(初版)' + src.suffix)).expanduser().resolve()
    cache, 记 = {}, []
    if src.suffix.lower() == '.md': 填md(lid, src, out, cache, 记)
    elif src.suffix.lower() == '.docx':
        p = subprocess.run([DOCPY, '-B', os.path.realpath(__file__), '_填docx', str(src), str(out), '--库', lid], capture_output=True, text=True)
        if p.returncode: 停('填 Word 失败:' + (p.stdout + p.stderr).strip()[-400:])
        记 = json.loads(p.stdout.strip().splitlines()[-1])
    else: 停('模板只认 .docx 或 .md(旧 .doc 先另存为 .docx)。')
    说('已照资料库填好:%s' % out)
    if not 记: 说('模板里没找到 {{数:…}} {{列表:…}} {{表:…}} 标记,什么都没填。'); return 1
    for x in 记:
        说('- %s %s「%s」:%s 条%s' % (x['种'], x['类'], x['条件'] or '全部', x['数'], (';' + x['q']) if x.get('q') else ''))
        if x.get('空列'): 说('  这些列库里没有,已留空待补:%s' % '、'.join(x['空列']))
    说('数字和条目都出自资料库,不要改值;库里没有的格子保持空着或写「待补」,不要编。下一步把这份文件交给用户看。')
    return 0


def _简q(q):
    first = q.split('\n')[0]
    if first.startswith('库里没有'): return first
    return first if ('没有标注' in first or '无法判断' in first or '待核' in first) else ''


def 填md(lid, src, out, cache, 记):
    lines = src.read_text(encoding='utf-8').splitlines(); new = []
    for ln in lines:
        m = 标记.search(ln)
        if not m: new.append(ln); continue
        while m:
            种, 类, 条件 = m.group(1), m.group(2), m.group(3) or ''
            d = 解析标记(lid, cache, 种, 类, 条件)
            rec = {'种': 种, '类': 类, '条件': 条件, '数': len(d['rows']), 'q': _简q(d['q'])}
            if 种 == '数':
                ln = ln[:m.start()] + (str(len(d['rows'])) if d['kind'] else '(库里没有,待补)') + ln[m.end():]
            elif 种 == '列表':
                items = ['%d. %s' % (i + 1, 一行(d['kind'], d['head'], r)) for i, r in enumerate(d['rows'])] or ['(库里没有符合条件的条目,待补)' if d['kind'] else '(库里没有这一类,待补)']
                前, 后 = ln[:m.start()].strip(), ln[m.end():].strip()
                if 前: new.append(前)
                new.extend(items)
                if 后: new.append(后)
                ln = None
            else:  # 表:标记所在行是 markdown 表的模板行,上一行分隔线、再上一行表头
                hdr = [c.strip() for c in new[-2].strip().strip('|').split('|')] if len(new) >= 2 else []
                idx = [对列(d['head'], h) for h in hdr]; rec['空列'] = [h for h, i in zip(hdr, idx) if i is None]
                for r in d['rows']: new.append('| ' + ' | '.join((r[i] if i is not None and i < len(r) else '') for i in idx) + ' |')
                ln = None
            记.append(rec)
            m = 标记.search(ln) if ln else None
        if ln is not None: new.append(ln)
    out.write_text('\n'.join(new) + '\n', encoding='utf-8')


def _填docx(argv):
    """在 doc-read 环境里跑(要 python-docx):按标记填,最后一行打印记录 JSON。"""
    import copy, docx
    pos, kw = 拆参(argv); lid = kw.get('库'); src, out = pos[0], pos[1]
    D = docx.Document(src); cache, 记 = {}, []

    def 设字(p, text):
        rs = p.runs
        if rs:
            rs[0].text = text
            for r in rs[1:]: r.text = ''
        else: p.add_run(text)

    def 段们(container):
        for p in container.paragraphs: yield p
        for t in container.tables:
            for row in t.rows:
                for c in row.cells: yield from 段们(c)

    # 1) 表:标记在表格某行
    def 处理表(t):
        for ri, row in enumerate(list(t.rows)):
            txt = ''.join(c.text for c in row.cells)
            m = 标记.search(txt)
            if not m or m.group(1) != '表': continue
            d = 解析标记(lid, cache, '表', m.group(2), m.group(3) or '')
            hdr = [c.text.strip() for c in t.rows[ri - 1].cells] if ri > 0 else []
            idx = [对列(d['head'], h) for h in hdr]
            记.append({'种': '表', '类': m.group(2), '条件': m.group(3) or '', '数': len(d['rows']), 'q': _简q(d['q']), '空列': sorted({h for h, i in zip(hdr, idx) if i is None and h})})
            tr = row._tr; prev = tr
            for k, r in enumerate(d['rows']):
                ntr = copy.deepcopy(tr); prev.addnext(ntr); prev = ntr
                nrow = docx.table._Row(ntr, t)
                for ci, cell in enumerate(nrow.cells):
                    i = idx[ci] if ci < len(idx) else None
                    v = str(k + 1) if (i is not None and d['head'][i] == '序号') else ((r[i] if i is not None and i < len(r) else ''))
                    ps = cell.paragraphs
                    设字(ps[0], v)
                    for extra in ps[1:]: extra._p.getparent().remove(extra._p)
            if d['rows']: tr.getparent().remove(tr)
            else:
                for ci, cell in enumerate(row.cells): 设字(cell.paragraphs[0], ('库里没有符合条件的条目,待补' if d['kind'] else '库里没有这一类,待补') if ci == 0 else '')
            return True
        return False

    def 所有表(container):
        for t in container.tables:
            yield t
            for row in t.rows:
                for c in row.cells: yield from 所有表(c)
    again = True
    while again:
        again = any(处理表(t) for t in list(所有表(D)))

    # 2) 列表:独占一段的标记 → 多段
    for p in list(段们(D)):
        m = 标记.search(p.text)
        if not m or m.group(1) != '列表': continue
        d = 解析标记(lid, cache, '列表', m.group(2), m.group(3) or '')
        记.append({'种': '列表', '类': m.group(2), '条件': m.group(3) or '', '数': len(d['rows']), 'q': _简q(d['q'])})
        items = ['%d. %s' % (i + 1, 一行(d['kind'], d['head'], r)) for i, r in enumerate(d['rows'])] or ['(库里没有符合条件的条目,待补)' if d['kind'] else '(库里没有这一类,待补)']
        prev = p._p
        for it in items:
            np_ = copy.deepcopy(p._p); prev.addnext(np_); prev = np_
            设字(docx.text.paragraph.Paragraph(np_, p._parent), it)
        p._p.getparent().remove(p._p)

    # 3) 数:行内
    for p in list(段们(D)) + [q for s in D.sections for q in s.header.paragraphs + s.footer.paragraphs]:
        if '{{' not in p.text: continue
        t = p.text; changed = False
        for m in list(标记.finditer(t))[::-1]:
            if m.group(1) != '数': continue
            d = 解析标记(lid, cache, '数', m.group(2), m.group(3) or '')
            记.append({'种': '数', '类': m.group(2), '条件': m.group(3) or '', '数': len(d['rows']), 'q': _简q(d['q'])})
            t = t[:m.start()] + (str(len(d['rows'])) if d['kind'] else '(库里没有,待补)') + t[m.end():]; changed = True
        if changed: 设字(p, t)
    D.save(out)
    print(json.dumps(记[::-1] if False else 记, ensure_ascii=False))


# ---------- 入库 / 批量 / 建库 ----------
def 收件(path):
    p = Path(path).expanduser().resolve()
    if not p.is_file(): 停('文件不存在:%s(要写绝对路径)' % p)
    return str(p.parent), p.name


def 入库类(cmd, lid, pos, kw):
    I = 工具('入库/实现/入库.py'); 目录 = ''
    if cmd == '入库':
        args = ['--操作=新增']
        if pos and pos[0] != '-': 目录, kw['文件'] = 收件(pos[0])
    elif cmd == '补充':
        if not pos: 停('用法:补充 <编号> [--属性 …] [--文件 路径]')
        args = ['--操作=补充', '--编号=' + pos[0]]
        if kw.get('文件'): 目录, kw['文件'] = 收件(kw['文件'])
    elif cmd == '撤销':
        if not pos: 停('用法:撤销 <入库回执编号>')
        args = ['--操作=撤销', '--编号=' + pos[0]]
    else:
        args = ['--操作=新建类别']
    args += ['--%s=%s' % (k, v) for k, v in kw.items()]
    return 跑([sys.executable, I] + args, 环境(lid, 收件=目录))


def 批量(lid, pos, kw):
    if not pos: 停('用法:批量 开始|进度|清单|修正|入库|撤销 …')
    B = 工具('批量入库/入口.py'); sub, rest = pos[0], pos[1:]; 目录 = ''
    if sub == '开始':
        if not rest: 停('用法:批量 开始 <压缩包绝对路径> [--密码 …]')
        目录, name = 收件(rest[0]); rest = [name]
    elif sub == '修正':
        if len(rest) < 3: 停('用法:批量 修正 <序号> <字段> <值> [--任务 …]')
        rest = [rest[0], '%s=%s' % (rest[1], ' '.join(rest[2:]))]
    args = [sub] + rest + ['--%s=%s' % (k, v) for k, v in kw.items()] + ['--库=' + lid]
    env = 环境(lid, 收件=目录)
    if sub != '开始': return 跑([sys.executable, '-B', B] + args, env, timeout=1800)
    p = 跑([sys.executable, '-B', B] + args, env, 收=True)
    out = p.stdout.strip()
    for a, b in 改话: out = out.replace(a, b)
    说(out + (('\n' + p.stderr.strip()) if p.stderr.strip() else ''))
    m = re.search(r'任务 (b[0-9a-f]+)', out)
    if p.returncode or not m: return p.returncode
    return 补跑识别(m.group(1), env)


def 补跑识别(tid, env):
    """WorkBuddy 的沙箱会拦批量入库脱离会话另起的识别进程(读文件 Operation not permitted,任务卡在「排队」):
    几秒后还卡着就在本进程前台把识别跑完(同一个 任务.py 跑 <任务>),跑完再报。"""
    import time
    d = Path(env.get('ZLK_STATE') or Path.home() / '.local/state/ziliaoku') / '批量入库' / tid
    for _ in range(8):
        time.sleep(1)
        try: t = json.loads((d / '任务.json').read_text(encoding='utf-8'))
        except (OSError, ValueError): continue
        if t.get('状态') != '排队' or (t.get('进度') or {}).get('已处理'): return 0
    日志 = (d / '日志.txt').read_text(encoding='utf-8', errors='replace') if (d / '日志.txt').exists() else ''
    if 'not permitted' not in 日志 and 'Traceback' not in 日志: return 0
    说('(后台识别进程被本机沙箱拦下了,改在前台跑完,材料多时要等几分钟。)')
    q = subprocess.run([sys.executable, '-I', str(工具('批量入库/实现/任务.py')), '跑', tid], env=env, capture_output=True, text=True, timeout=1800)
    r = 跑([sys.executable, '-B', 工具('批量入库/入口.py'), '进度', tid], env, 收=True)
    说(r.stdout.strip() or q.stderr.strip()[-300:])
    return 0


def 建库类(cmd, pos, kw):
    N = 工具('新建资料库/入口.py')
    m = {'找候选': '找', '建库': '建', '建库进度': '状态', '专利候选': '专利', '确认专利': '专利确认'}[cmd]
    if cmd == '建库进度' and pos: kw['库id'] = pos.pop(0)
    if cmd == '确认专利':
        if len(pos) < 2: 停('用法:确认专利 <库id> <编号们>')
        if pos[0] in 配置().get('只读', []): 停('库「%s」是只读库,不改。' % pos[0])
    args = [m] + pos + ['--%s=%s' % (k, v) for k, v in kw.items()]
    return 跑([sys.executable, '-B', N] + args, 环境(), timeout=1200)


def 建空库(pos):
    if len(pos) < 2: 停('用法:建空库 <库id> <姓名> [单位]')
    sys.path.insert(0, str(工具('新建资料库/实现')))
    import 开库
    try: lid = 开库.建(pos[1], pos[2] if len(pos) > 2 else '', {}, [], wxid='', 指定id=pos[0])
    except 开库.建库拒绝 as e: 停('没建:%s' % e)
    说('已建空资料库「%s」(库 id:%s),初始只有论文、专利两类,其它类别入库时自动补。在 %s。' % (pos[1], lid, 库根() / lid))
    return 0


def 换系统python():
    """WorkBuddy 跑命令时排在 PATH 前面的是它自带的 python3(缺本技能要的包,缺了它会自己 pip 装):换成系统 python3 重跑本脚本。"""
    sysp = os.environ.get('ZLK_PYTHON') or '/usr/bin/python3'
    if os.environ.get('ZLK_REEXEC') or not os.path.isfile(sysp) or os.path.realpath(sys.executable) == os.path.realpath(sysp): return
    env = dict(os.environ, ZLK_REEXEC='1', PATH='/usr/local/bin:/usr/bin:/bin:' + os.environ.get('PATH', ''))
    os.execve(sysp, [sysp, '-B', os.path.realpath(__file__)] + sys.argv[1:], env)


def main():
    换系统python()
    os.environ['LIB_ROOT'] = str(库根()); os.environ['ZLK_ROOT'] = str(根目录())
    argv = sys.argv[1:]
    if not argv or argv[0] in ('-h', '--help', '帮助'): 说(__doc__); return 0
    if argv[0] == '_填docx': return _填docx(argv[1:])
    cmd, (pos, kw) = argv[0], 拆参(argv[1:])
    c = 配置()
    if cmd == '库':
        说('当前默认库:%s;只读库:%s;库根:%s' % (c.get('库') or '(未设)', '、'.join(c.get('只读', [])) or '(无)', 库根()))
        for i, n in 库名单(): 说('  %s  %s%s' % (i, n, '  [只读]' if i in c.get('只读', []) else ''))
        return 0
    if cmd == '设库':
        if not pos: 停('用法:设库 <库id> [--只读 是|否]')
        if pos[0] not in [x[0] for x in 库名单()]: 停('本机没有库「%s」。' % pos[0])
        c['库'] = pos[0]; ro = set(c.get('只读', []))
        if kw.get('只读') in ('是', '1', 'yes'): ro.add(pos[0])
        if kw.get('只读') in ('否', '0', 'no'): ro.discard(pos[0])
        c['只读'] = sorted(ro); 存配置(c); 说('默认库设为 %s%s。' % (pos[0], '(只读)' if pos[0] in ro else '')); return 0
    if cmd in ('找候选', '建库', '建库进度', '专利候选', '确认专利'): return 建库类(cmd, pos, kw)
    if cmd == '建空库': return 建空库(pos)
    lid = 定库(kw, 写=cmd in 写命令 and not (cmd == '批量' and pos[:1] in (['进度'], ['清单'])))
    if cmd == '目录': return 查库(lid, '--能力=目录')
    if cmd == '查':
        if not pos: 停('用法:查 <类别> [条件]')
        return 查库(lid, '--能力=查', '--类别=' + pos[0], '--条件=' + (pos[1] if len(pos) > 1 else ''))
    if cmd == '清单': return 清单(lid, pos, kw)
    if cmd == '导出':
        if not pos: 停('用法:导出 <类别> [条件] [--列 …] [--到 目录]')
        to = str(Path(kw.get('到') or os.getcwd()).expanduser().resolve())
        return 查库(lid, '--能力=导出', '--类别=' + pos[0], '--条件=' + (pos[1] if len(pos) > 1 else ''), '--列=' + kw.get('列', ''), 输出=to)
    if cmd == '素材包': return 查库(lid, '--能力=素材包')
    if cmd == '摘要': return 查库(lid, '--能力=摘要批量', '--条件=' + (pos[0] if pos else ''), '--最多=' + kw.get('最多', ''), '--每篇字数=' + kw.get('每篇字数', ''))
    if cmd in ('原文', '要点卡'):
        if not pos: 停('用法:%s <论文 id|DOI|标题>' % cmd)
        return 查库(lid, '--能力=' + cmd, '--论文=' + ' '.join(pos), *(['--最大字数=' + kw['最大字数']] if kw.get('最大字数') else []))
    if cmd == '证明':
        if not pos: 停('用法:证明 <编号|专利号|标题> [--类别 …] [--附件 …] [--到 目录]')
        to = str(Path(kw.get('到') or os.getcwd()).expanduser().resolve())
        return 查库(lid, '--能力=证明', '--号或标题=' + ' '.join(pos), '--类别=' + kw.get('类别', ''), '--附件=' + kw.get('附件', ''), 输出=to)
    if cmd == '填Word': return 填Word(lid, pos, kw)
    if cmd in ('入库', '补充', '撤销', '新建类别'): return 入库类(cmd, lid, pos, kw)
    if cmd == '批量': return 批量(lid, pos, kw)
    停('不认识的子命令「%s」。python3 资料库.py 帮助 看全部用法。' % cmd)


if __name__ == '__main__':
    sys.exit(main() or 0)
