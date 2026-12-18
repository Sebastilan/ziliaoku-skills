"""批量入库·写入:把暂存清单里确认的条目写进库(写前备份、新增/补证明/论文原文三条路、标批次号),并可整批撤销。
  入库(任务id, 序号们=None) -> {ok, 写入, 补证明, 跳过, 失败, 批次号}(跳过=本就不该写;失败=该写没写成,有则 ok=False)      撤销批次(任务id) -> {还原条数, 未还原}
批次记录在 <状态目录>/批次.json;写前备份在 <状态目录>/批次备份/(条目.jsonl 原样字节 + 整库快照路径)。"""
import contextlib, fcntl, hashlib, json, os, shutil, sys, time, traceback
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 定位
定位.引入引擎()
import 库 as L
import 记入 as R

可写状态 = ('高把握', '待确认')
批次文件, 备份目录, 备份名 = '批次.json', '批次备份', '条目.jsonl'
无变化 = '证明已是这份,无变化'      # 唯一不算失败的写入回执


def _暂存():
    import 暂存            # 懒加载:暂存与本件互不依赖启动顺序
    return 暂存


def _上传原文():
    import 上传原文
    return 上传原文


def _条目文件(库):
    return L.libdir(库) / '条目.jsonl'


def _sha(p):
    p = Path(p)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ''


def _读批次(目录):
    p = Path(目录) / 批次文件
    return json.loads(p.read_text(encoding='utf-8')) if p.is_file() else None


def _存批次(目录, b):
    p = Path(目录) / 批次文件
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(b, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(tmp, p)


@contextlib.contextmanager
def _任务锁(目录):
    f = open(Path(目录) / '.写入.lock', 'a')
    try:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def _备份(库, 目录):
    """首次写入前:条目文件原样字节 + 整库快照(修改日志.快照)。"""
    d = Path(目录) / 备份目录
    d.mkdir(exist_ok=True)
    src = _条目文件(库)
    shutil.copy2(src, d / 备份名)
    try:
        import 修改日志 as M
        snap = M.快照(库, '批量入库前')
    except Exception as e:                     # 快照失败不拦(已有字节备份),但要留痕
        snap = '快照失败:%s' % type(e).__name__
    return dict(条目备份=str(d / 备份名), 快照=snap, 写前sha=_sha(src))


def _标批次(库, 编号, 批次号, 新增):
    """新增 → source.batch;补证明/论文原文 → 该条最近一次 edits 记录上的 batch。"""
    with L.locked(库):
        es = L.entries(库)
        e = next((x for x in es if x['id'] == 编号), None)
        if not e:
            return
        if 新增:
            e['source']['batch'] = 批次号
        elif e.get('edits'):
            e['edits'][-1]['batch'] = 批次号
        L.save(库, es, who='批量入库', note='标批次 %s' % 批次号)


def _有文件属性(库, 类别):
    s = next((k for k in L.kinds(库) if k['kind'] == 类别), None)
    return bool(s and R.file_attr(s))


def _可写(it, 序号集):
    """返回 None=可写,否则跳过原因。"""
    if 序号集 is not None and it.get('序号') not in 序号集:
        return '未被选中'
    st = it.get('状态')
    if st in ('敏感已排除', '重复'):
        return st
    if st not in 可写状态:
        return '状态是 %s,不入库' % st
    if it.get('已入库'):
        return '已入库过(批次 %s)' % it['已入库']
    if (it.get('动作') or '无') == '无':
        return '没有可做的动作'
    return None


def _证件(it):
    """经模型识别且非身份证类的条目才传 '否';没识别过的不传(引擎按文本/默认判)。"""
    return '否' if it.get('证件') == '否' else None


def _权限(r):
    return {k: r[k] for k in ('文件权限', '文件说明') if r.get(k)}


def 私有说明(记录们):
    """按私有保存的回执一句(含文件说明,不含号码);没有则空串。"""
    私 = [r for r in 记录们 if r.get('文件权限') == 'private']
    if not 私:
        return ''
    return '其中 %d 份按私有保存,不上主页:%s。' % (len(私), ';'.join('《%s》%s' % (r.get('标题') or '', r.get('文件说明') or '') for r in 私))


def _写一条(库, 用户, it, 批次号):
    """写一条,返回 (记录dict, 错误str|None)。"""
    动作, 路径 = it.get('动作'), it.get('路径')
    if not 路径 or not os.path.isfile(路径):
        return None, '材料文件已不在'
    if 动作 == '新增':
        带文件 = 路径 if _有文件属性(库, it.get('类别')) else None
        r = R.add(库, 用户, it.get('类别'), it.get('标题'), it.get('日期') or '',
                  json.dumps(it.get('属性') or {}, ensure_ascii=False), 带文件, it.get('pending') or None,
                  证件=_证件(it))
        if not r.get('ok'):
            return None, r.get('error') or '写入失败'
        _标批次(库, r['id'], 批次号, True)
        return dict(序号=it['序号'], 编号=r['id'], 动作='新增', 标题=r['title'], 类别=r['kind'], 带文件=r['带文件'], **_权限(r)), None
    if 动作 == '补证明':
        r = R.amend(库, 用户, it.get('目标编号'), '{}', 路径, 证件=_证件(it))
        if not r.get('ok'):
            return None, r.get('error') or '补证明失败'
        if r.get('无变化'):
            return None, 无变化
        _标批次(库, r['id'], 批次号, False)
        return dict(序号=it['序号'], 编号=r['id'], 动作='补证明', 标题=r['title'], **_权限(r)), None
    if 动作 == '论文原文':
        r = _上传原文().上传(库, it.get('目标编号'), 路径, ip='批量入库')
        if not r.get('ok'):
            return None, r.get('error') or '上传原文失败'
        _标批次(库, r['id'], 批次号, False)
        return dict(序号=it['序号'], 编号=r['id'], 动作='论文原文', 标题=(r.get('条目') or {}).get('title', '')), None
    return None, '不认识的动作 %s' % 动作


def _记程序错误(目录, it):
    """堆栈只进任务日志;回给用户的只有异常类型。"""
    with open(Path(目录) / '日志.txt', 'a', encoding='utf-8') as f:
        f.write('%s 入库第 %s 条程序错误\n%s\n' % (time.strftime('%F %T'), it.get('序号'), traceback.format_exc(limit=-3)))


def 入库(任务id, 序号们=None):
    S = _暂存()
    任务 = S.读任务(任务id)
    if not 任务:
        return dict(ok=False, error='没有这个任务')
    if 任务.get('状态') == '已撤销':
        return dict(ok=False, error='这个批次已整批撤销,不能再入库;请重新上传')
    if 任务.get('状态') not in ('待确认', '已入库'):
        return dict(ok=False, error='任务还没跑完(状态:%s),暂不能入库' % 任务.get('状态'))
    库, 用户 = 任务['库'], 任务['用户']
    if not L.exists(库):
        return dict(ok=False, error='这个人还没有资料库')
    目录 = 定位.状态目录(任务id)
    选 = set(int(x) for x in 序号们) if 序号们 else None
    with _任务锁(目录):
        清单 = S.读清单(任务id)
        待写, 跳过 = [], []
        for it in 清单:
            why = _可写(it, 选)
            if why is None:
                待写.append(it)
            elif why == '未被选中' or (选 is None and why.startswith('已入库过')):
                continue                         # 没点名/早已写过的不吵
            else:
                跳过.append(dict(序号=it.get('序号'), 文件=it.get('文件'), 原因=why))
        if not 待写:
            return dict(ok=True, 写入=[], 补证明=[], 跳过=跳过, 批次号=任务.get('批次号'), 提示='没有可入库的条目')
        批次 = _读批次(目录)
        if not 批次:
            批次号 = 'B%s-%s' % (time.strftime('%Y%m%d%H%M%S'), 任务id[:7])
            批次 = dict(批次号=批次号, 库=库, 用户=用户, 任务id=任务id, 开始=time.strftime('%Y-%m-%d %H:%M:%S'),
                      备份=_备份(库, 目录), 记录=[])
            _存批次(目录, 批次)
        批次号 = 批次['批次号']
        写入, 补, 失败 = [], [], []
        for it in 待写:
            try:
                rec, err = _写一条(库, 用户, it, 批次号)
            except Exception as e:                 # 单条异常不拖垮整批;已写的照常记录
                _记程序错误(目录, it)
                失败.append(dict(序号=it['序号'], 文件=it.get('文件'), 原因='程序错误 %s' % type(e).__name__, 程序错误=True))
                continue
            if err == 无变化:
                跳过.append(dict(序号=it['序号'], 文件=it.get('文件'), 原因=err))
                continue
            if err:
                失败.append(dict(序号=it['序号'], 文件=it.get('文件'), 原因=err))
                continue
            批次['记录'].append(rec)
            _存批次(目录, 批次)                      # 每条落盘,中途断了也能撤
            it['已入库'] = 批次号
            (写入 if rec['动作'] == '新增' else 补).append(rec)
        批次['入库后sha'] = _sha(_条目文件(库))
        _存批次(目录, 批次)
        S.存清单(任务id, 清单)
        旧欠 = set(S.读任务(任务id).get('未写成') or []) - {it['序号'] for it in 待写}
        S.写任务(任务id, 未写成=sorted(旧欠 | {x['序号'] for x in 失败}))
        if 写入 or 补:
            S.写任务(任务id, 状态='已入库', 批次号=批次号)
    return dict(ok=not 失败, 写入=写入, 补证明=补, 跳过=跳过, 失败=失败, 批次号=批次号)


def 撤销批次(任务id):
    S = _暂存()
    任务 = S.读任务(任务id)
    if not 任务:
        return dict(ok=False, error='没有这个任务')
    目录 = 定位.状态目录(任务id)
    with _任务锁(目录):
        批次 = _读批次(目录)
        if not 批次 or not 批次.get('记录'):
            return dict(ok=False, error='这个任务还没有入库过,没有可撤销的')
        if 批次.get('已撤销'):
            return dict(ok=True, 还原条数=0, 未还原=[], 提示='已经撤销过了')
        库, 用户 = 批次['库'], 批次['用户']
        没人动过 = _sha(_条目文件(库)) == 批次.get('入库后sha')      # 入库之后没有别的写入
        还原, 未还原 = 0, []
        for rec in reversed(批次['记录']):
            if rec.get('已撤销'):
                continue
            if rec['动作'] == '论文原文':
                r = _上传原文().撤销上传(库, rec['编号'], ip='批量入库')
            else:
                r = R.undo(库, 用户, rec['编号'])
            if r.get('ok'):
                rec['已撤销'] = True
                还原 += 1
            else:
                未还原.append(dict(编号=rec['编号'], 标题=rec.get('标题'), 原因=r.get('error')))
            _存批次(目录, 批次)
        字节一致 = None
        备份 = Path(批次['备份']['条目备份'])
        if not 未还原 and 没人动过 and 备份.is_file():               # 逐条撤销可能改了行格式:无他人改动时原样字节放回
            with L.locked(库):
                if _sha(_条目文件(库)) != _sha(备份):
                    tmp = _条目文件(库).with_suffix('.tmp')
                    shutil.copyfile(备份, tmp)
                    os.replace(tmp, _条目文件(库))
                    L.log(库, op='batch_undo_restore', batch=批次['批次号'])
            字节一致 = _sha(_条目文件(库)) == 批次['备份'].get('写前sha')
        if not 未还原:
            批次['已撤销'] = time.strftime('%Y-%m-%d %H:%M:%S')
            _存批次(目录, 批次)
            S.写任务(任务id, 状态='已撤销')
    return dict(ok=not 未还原, 还原条数=还原, 未还原=未还原, 批次号=批次['批次号'], 字节一致=字节一致,
              说明='论文库里的 PDF 是共享唯一一份,撤销不删' if any(r['动作'] == '论文原文' for r in 批次['记录']) else '')