"""任务:后台独立进程跑 解压→读材料→敏感→识别→去重归类→暂存,写进度与费用上限,完成后微信通知报告。"""
import hashlib, importlib, inspect, json, os, subprocess, sys, time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def _m(name):
    return importlib.import_module(name)


def _md5(path):
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def _log(tid, msg):
    """日志只记序号/状态,不记文件内容。"""
    try:
        d = _m('暂存').状态目录(tid)
        with open(os.path.join(d, '日志.txt'), 'a', encoding='utf-8') as f:
            f.write(time.strftime('%F %T ') + str(msg) + '\n')
    except Exception:
        pass


def 启动(库, 用户, 包路径, 密码=None, 费用上限=10):
    """登记任务并 detach 起 `python3 任务.py 跑 <id>`;同包(md5)已处理则直接返回原任务id。"""
    zc = _m('暂存')
    md5 = _md5(包路径)
    old = zc.已处理(库, md5)
    if old:
        t = zc.读任务(old) or {}
        if t.get('状态') not in ('失败', '需密码'):
            return old
        tid = old
    else:
        tid = zc.新任务(库, 用户, os.path.basename(包路径), md5)
    zc.写任务(tid, 状态='排队', 步骤='排队', 包路径=os.path.abspath(包路径), 费用=0.0, 费用上限=float(费用上限),
          进度={'已处理': 0, '总数': 0})
    env = {k: v for k, v in os.environ.items()
           if not any(w in k.upper() for w in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD'))}
    if 密码:
        env['MB_PWD'] = 密码
    logf = open(os.path.join(zc.状态目录(tid), '日志.txt'), 'ab')
    subprocess.Popen([sys.executable, '-I', os.path.abspath(__file__), '跑', tid], env=env,
                     stdin=subprocess.DEVNULL, stdout=logf, stderr=logf, start_new_session=True, close_fds=True)
    return tid


def _去重(zc, 库, e, tid):
    try:
        if 'id' in inspect.signature(zc.去重).parameters or '任务id' in inspect.signature(zc.去重).parameters:
            k = '任务id' if '任务id' in inspect.signature(zc.去重).parameters else 'id'
            return zc.去重(库, e, **{k: tid}) or e
    except (TypeError, ValueError):
        pass
    return zc.去重(库, e) or e


def _处理一个(tid, 库, 包内相对, 绝对, 序, 累计):
    """处理单个文件,返回 (条目, 本文件费用)。敏感命中:删文件、条目不留路径/摘要/属性。"""
    rd, sens, rec, zc = _m('读材料'), _m('敏感'), _m('识别'), _m('暂存')
    e = {'文件': 包内相对, '路径': 绝对, 'md5': _md5(绝对), '动作': '无', '属性': {}, 'pending': []}
    mat = rd.读(绝对)
    if not mat.get('ok') or mat.get('类型') == '跳过':
        e.update(状态='跳过', 原因=mat.get('原因') or '读取失败' if not mat.get('ok') else (mat.get('原因') or '不认的类型'))
        return e, 0.0
    文字 = mat.get('文字') or ''

    def 排除(why):
        try:
            os.remove(绝对)
        except OSError:
            pass
        return {'文件': 包内相对, '状态': '敏感已排除', '原因': why, '动作': '无'}

    if 文字:
        r = sens.扫(文字)
        if r.get('命中'):
            return 排除(r.get('原因') or '敏感信息'), 0.0
    r = rec.识别(库, mat, os.path.basename(包内相对))
    cost = float(r.get('费用') or 0)
    if r.get('身份证类'):
        return 排除('疑似身份/证件类'), cost
    if not r.get('ok'):
        e.update(状态='失败', 原因=r.get('错误') or '识别失败')
        return e, cost
    if r.get('无关'):
        e.update(状态='跳过', 原因='与资料库无关', 摘要=r.get('摘要') or '')
        return e, cost
    e.update(类别=r.get('类别'), 标题=r.get('标题') or '', 日期=r.get('日期') or '', 属性=r.get('属性') or {},
             pending=list(r.get('pending') or []), 摘要=r.get('摘要') or '', 证件='否')   # 经模型看过且非身份证类
    e['状态'] = '待确认' if (e['pending'] or not e['标题'] or not e['类别']) else '高把握'
    e = _去重(zc, 库, e, tid)
    try:
        zc.归类(e, 文字)
    except Exception as ex:
        e['证明归类'] = {'类': '待判', '原因': '归类出错:' + type(ex).__name__}
    return e, cost


def _报告(entries, 费用, 停因=''):
    n = {}
    for e in entries:
        n[e.get('状态')] = n.get(e.get('状态'), 0) + 1
    skip = {}
    for e in entries:
        if e.get('状态') in ('跳过', '失败'):
            skip[e.get('原因') or '?'] = skip.get(e.get('原因') or '?', 0) + 1
    return {'总数': len(entries), '高把握': n.get('高把握', 0), '待确认': n.get('待确认', 0), '重复': n.get('重复', 0),
            '敏感已排除': n.get('敏感已排除', 0), '跳过': n.get('跳过', 0), '失败': n.get('失败', 0),
            '跳过原因': skip, '费用': round(费用, 4), '停因': 停因}


def _报告文本(tid, rep, 清单文本):
    s = ['【批量入库】包已处理完,共%d个文件:' % rep['总数'],
         '可入库(高把握)%d · 待确认%d · 重复%d · 敏感已排除%d · 跳过%d · 失败%d' % (
             rep['高把握'], rep['待确认'], rep['重复'], rep['敏感已排除'], rep['跳过'], rep['失败'])]
    if rep['跳过原因']:
        s.append('跳过/失败原因:' + ';'.join('%s×%d' % kv for kv in rep['跳过原因'].items()))
    if rep['停因']:
        s.append('⚠ ' + rep['停因'])
    s.append('费用约%.2f元。回复「清单」看全部,「第N个级别改省级」修正,「入库」写入,未入库前不改库。' % rep['费用'])
    if 清单文本:
        t = 清单文本 if len(清单文本) <= 1200 else 清单文本[:1200] + '…(余下回复「清单」)'
        s.append('')
        s.append(t)
    return '\n'.join(s)


def 交付通知(tid, 文本=None):
    """给任务所属用户发微信;失败只记日志不抛。同任务同类只发一次。"""
    zc = _m('暂存')
    t = zc.读任务(tid) or {}
    if not 文本:
        文本 = _报告文本(tid, t.get('报告') or {}, zc.清单文本(tid))
    if t.get('已通知') == 文本[:60]:
        return False
    try:
        fn = 'zlk-ext'
        try:
            fn = _m('定位').ext() or 'zlk-ext'
        except Exception:
            pass
        r = subprocess.run([fn, '发', '文字', t.get('用户') or '', 文本], capture_output=True, text=True, timeout=120)
        ok = r.returncode == 0
    except Exception as ex:
        ok = False
        _log(tid, '通知异常 ' + type(ex).__name__)
    _log(tid, '通知' + ('已发' if ok else '失败'))
    if ok:
        zc.写任务(tid, 已通知=文本[:60])
    return ok


def 跑(tid):
    """流水线主体;任何整体异常都落为状态=失败并通知。"""
    zc, jy = _m('暂存'), _m('定位').解压模块()
    t = zc.读任务(tid)
    库, 包 = t['库'], t['包路径']
    上限 = float(t.get('费用上限') or 10)
    try:
        zc.写任务(tid, 状态='运行', 步骤='解压')
        目标 = os.path.join(zc.状态目录(tid), '解包')
        r = jy.解压(包, 目标, 密码=os.environ.pop('MB_PWD', None) or None)
        if r.get('需密码'):
            zc.写任务(tid, 状态='需密码', 步骤='解压')
            交付通知(tid, '【批量入库】这个压缩包有密码。请回复密码重新开始(我不会猜)。')
            return
        if not r.get('ok'):
            raise RuntimeError('解压失败:' + str(r.get('错误') or '未知'))
        zc.存清单(tid, [])
        for j in r.get('拒') or []:
            zc.加条目(tid, {'文件': j.get('名'), '状态': '跳过', '原因': '解压拒绝:' + str(j.get('原因')), '动作': '无'})
        文件 = r.get('文件') or []
        zc.写任务(tid, 步骤='识别', 进度={'已处理': 0, '总数': len(文件)})
        费用, 停因 = 0.0, ''
        for i, f in enumerate(文件, 1):
            if 费用 >= 上限:
                停因 = '费用达上限%.2f元,余下%d个文件未处理(可调高上限重开)' % (上限, len(文件) - i + 1)
                for g in 文件[i - 1:]:
                    zc.加条目(tid, {'文件': g['相对'], '路径': g['绝对'], '状态': '跳过', '原因': '费用上限未处理', '动作': '无'})
                break
            try:
                e, c = _处理一个(tid, 库, f['相对'], f['绝对'], i, 费用)
            except Exception as ex:
                e, c = {'文件': f['相对'], '状态': '失败', '原因': '处理出错:' + type(ex).__name__, '动作': '无'}, 0.0
            费用 += c
            zc.加条目(tid, e)
            zc.写任务(tid, 进度={'已处理': i, '总数': len(文件)}, 费用=round(费用, 4))
            _log(tid, '%d/%d %s' % (i, len(文件), e.get('状态')))
        entries = zc.读清单(tid)
        rep = _报告(entries, 费用, 停因)
        zc.写任务(tid, 状态='待确认', 步骤='完成', 报告=rep)
        交付通知(tid)
    except Exception as ex:
        zc.写任务(tid, 状态='失败', 步骤='失败', 报告={'错误': type(ex).__name__ + ':' + str(ex)[:200]})
        _log(tid, '失败 ' + type(ex).__name__)
        交付通知(tid, '【批量入库】处理失败:%s。可重新上传重试。' % str(ex)[:120])


if __name__ == '__main__':
    if len(sys.argv) >= 3 and sys.argv[1] == '跑':
        跑(sys.argv[2])
    else:
        print('用法: 任务.py 跑 <任务id>')
        sys.exit(2)
