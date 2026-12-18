"""识别:把一份材料(文字或图)交网关模型判类别、抽字段,按该库类别说明校验,没把握的字段进 pending,并记本次费用。"""
import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.request

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import 定位

定位.引入引擎()
import 库 as L              # noqa: E402  引擎:类别说明读取
import 记入 as R            # noqa: E402  引擎:clean_attrs 校验
import llm提取 as G         # noqa: E402  引擎:读网关(KEY 不打印)

文字模型 = os.environ.get('BATCH_TEXT_MODEL', 'ds-flash')
看图模型 = os.environ.get('BATCH_VISION_MODEL', 'glm-5.3-flash')
字上限 = 14000
默认价 = G.默认价                      # 元/百万 token (输入, 输出);网关无价目,假设值,环境 BATCH_PRICE=1.0,4.0 可覆盖


def 价():
    v = os.environ.get('BATCH_PRICE')
    try:
        a, b = [float(x) for x in v.split(',')]
        return a, b
    except Exception:
        return 默认价


def 类别提示(库id):
    """从库的类别说明生成:可选类别、可填属性、枚举取值代码。文件类属性不列。"""
    行 = []
    for k in L.可用类别(库id):
        属 = []
        for key, a in k['attrs'].items():
            if a['type'] == 'file':
                continue
            s = '%s(%s,%s)' % (key, a.get('label', key), a['type'])
            if a['type'] in ('enum', 'enum[]'):
                s += '取值:' + '/'.join('%s=%s' % (c, n) for c, n in a.get('values', {}).items())
            属.append(s)
        行.append('- %s(%s) 身份键:%s\n  属性:%s' % (k['kind'], k.get('label', ''), ','.join(k.get('identity') or []) or '无', ';'.join(属)))
    return '\n'.join(行)


提示词 = """你替一位高校教师把他的材料(证书、专利、立项、荣誉、论文原文、会议、教材等)归入他的资料库。只依据给你的材料,不编。
只回一个 JSON 对象,不要解释、不要代码围栏:
{"无关":false,"身份证类":false,"类别":"下面某个 kind","标题":"","日期":"2025 或 2025-06 或 2025-06-11","属性":{"属性键":"值"},"待确认":["没把握的字段名"],"摘要":"一句话:这是什么材料"}
规则:
1. 材料与下面任何类别都无关(合同、发票、简历空白页、乱码等)→ "无关":true,其余可空。
2. 材料本身是身份证、银行卡、护照、户口本 → "身份证类":true,"无关":true,不要抄号码。
3. "属性"的键只能用所选类别列出的属性键;枚举必须填取值代码(等号左边),不要填中文;日期格式必须如上。
4. 材料上看不到的字段不要填,更不要猜;看到但不确定的字段也不要填,把字段名写进"待确认"。标题、日期、类别拿不准同样写进"待确认"。是教师的成果材料但下面没有对应类别:类别留空并写进"待确认",不要塞进相近的类别。
5. 身份键(专利申请号、论文 DOI、证书号、项目号等)材料上有就逐字抄,别改格式。
6. 论文原文(整篇论文/首页)→ papers;标题填论文题名,日期填发表年份,authors/doi/journal 材料上有才填。
7. 指导学生获奖(获奖人是学生)属性 group=student 并在 winner 写学生,拿不准 group 就待确认。
可选类别:
%s
文件名:%s"""


def 解析(txt):
    m = re.search(r'\{.*\}', txt or '', re.S)
    return json.loads(m.group(0)) if m else {}


def 调网关(模型, 文字, 图列表, 提示, 最大token=2500):
    """唯一出网处。返回 (文本, usage)。KEY 只进请求头。"""
    base, key, _ = G.读网关()
    parts = [{'type': 'text', 'text': 提示 + '\n\n=== 材料文字 ===\n' + (文字 or '(无文字层,见截图)')}]
    for g in 图列表 or []:
        parts.append({'type': 'text', 'text': '[第 %s 页]' % g.get('page', '?')})
        parts.append({'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png',
                                                  'data': base64.b64encode(g['png']).decode()}})
    body = json.dumps({'model': 模型, 'max_tokens': 最大token, 'temperature': 0,
                       'messages': [{'role': 'user', 'content': parts}]}).encode()
    req = urllib.request.Request(base + '/v1/messages', data=body, headers={
        'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json', 'anthropic-version': '2023-06-01'})
    d = json.load(urllib.request.urlopen(req, timeout=180))
    txt = ''.join(b.get('text', '') for b in (d.get('content') or []) if isinstance(b, dict))
    return txt, (d.get('usage') or {})


def 费用(usage):
    tin = sum((usage.get(k) or 0) for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'))
    tout = usage.get('output_tokens') or 0
    a, b = 价()
    return round((tin * a + tout * b) / 1e6, 6)


def 识别(库id, 材料, 文件名, 调用=None):
    """材料=读材料.读 的返回。调用(模型,文字,图,提示)->(文本,usage) 可注入(测试用)。永不抛异常。"""
    out = dict(ok=False, 无关=False, 类别='', 标题='', 日期='', 属性={}, pending=[], 摘要='', 身份证类=False, 费用=0.0, 错误='')
    try:
        if not 材料 or not 材料.get('ok') or 材料.get('类型') == '跳过':
            out['错误'] = '材料不可读:%s' % ((材料 or {}).get('原因') or '空')
            return out
        图 = 材料.get('图') or []
        文字 = (材料.get('文字') or '')[:字上限]
        if not 文字.strip() and not 图:
            out['错误'] = '材料没有文字也没有图'
            return out
        模型 = 看图模型 if 图 else 文字模型
        提示 = 提示词 % (类别提示(库id), 文件名)
        调 = 调用 or 调网关
        txt, usage, err = '', {}, ''
        for i in range(2):                                   # 网络/解析失败重试一次
            try:
                txt, usage = 调(模型, 文字, 图, 提示)
                out['费用'] = round(out['费用'] + 费用(usage), 6)
                raw = 解析(txt)
                if raw:
                    break
                err = '模型没返回 JSON'
            except Exception as e:
                err = '调模型失败:%s' % type(e).__name__
            time.sleep(1)
        else:
            out['错误'] = err
            return out
        return 整理(库id, raw, out)
    except Exception as e:
        out['错误'] = '识别异常:%s' % type(e).__name__
        return out


def 整理(库id, raw, out):
    """模型输出 → 校验后的结构;不合规字段移入 pending,不硬塞。"""
    out['ok'] = True
    out['摘要'] = str(raw.get('摘要') or '')[:200]
    if raw.get('身份证类'):
        out.update(无关=True, 身份证类=True, 摘要='')
        return out
    if raw.get('无关'):
        out['无关'] = True
        return out
    pend = [str(x) for x in (raw.get('待确认') or []) if x]
    kinds = {k['kind']: k for k in L.可用类别(库id)}
    kind = str(raw.get('类别') or '')
    if kind not in kinds:
        out['pending'] = list(dict.fromkeys(pend + ['类别']))
        out['标题'] = str(raw.get('标题') or '').strip()
        return out
    out['类别'] = kind
    out['标题'] = str(raw.get('标题') or '').strip()
    if not out['标题']:
        pend.append('标题')
    日期 = str(raw.get('日期') or '').strip()
    if 日期 and not R.DATE_RE.match(日期):
        pend.append('日期')
        日期 = ''
    out['日期'] = 日期
    原 = raw.get('属性') if isinstance(raw.get('属性'), dict) else {}
    原 = {k: v for k, v in 原.items() if k not in pend}       # 模型自己说待确认的不采纳
    属, 错 = R.clean_attrs(kinds[kind], 原)
    for e in 错:                                              # 校验不过的不硬塞
        pend.append(e['key'])
    out['属性'] = 属
    有效 = set(kinds[kind]['attrs']) | {'类别', '标题', '日期'}
    out['pending'] = [x for x in dict.fromkeys(pend) if x in 有效 or x.startswith('x_') or x in 原]
    return out


def _自检():
    """用桩模型跑一遍,不出网、不碰真库(临时 LIB_ROOT)。"""
    src = 定位.库根()
    库 = next((p.name for p in sorted(src.iterdir()) if (p / '类别.json').is_file()), None)
    if not 库:
        return dict(ok=False, 错误='无可用库做自检')
    桩 = lambda m, t, g, p: (json.dumps({'无关': False, '类别': 'awards', '标题': '某某奖', '日期': '2025-06',
                                         '属性': {'level': '不存在的级别', 'organization': '某学会', 'bogus': 1},
                                         '待确认': ['grade'], '摘要': '一张获奖证书'}, ensure_ascii=False),
                             {'input_tokens': 1000, 'output_tokens': 100})
    r = 识别(库, dict(ok=True, 类型='文字', 文字='获奖证书 某某奖', 图=[]), 'a.pdf', 调用=桩)
    ok = r['ok'] and r['类别'] == 'awards' and 'level' in r['pending'] and 'bogus' in r['pending'] \
        and 'grade' in r['pending'] and r['属性'].get('organization') == '某学会' and r['费用'] > 0
    return dict(ok=bool(ok), 样例=r)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--check', action='store_true')
    a = ap.parse_args()
    if a.check:
        print(json.dumps(_自检(), ensure_ascii=False))
