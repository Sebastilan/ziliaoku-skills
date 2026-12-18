"""身份号归一:比对前把号的写法统一,全资料库一处定。
专利号/申请号/批准号/证书号等:全角转半角,去空白与标点,大写;CN 申请号去 ZL/CN 前缀与末尾公开种类码
(ZL202210126121.5、CN 2022 1 0126121.5、2022101261215 同键,校验位 x/X 同)。
链接与 DOI:去协议、www.、doi.org/、doi: 与末尾 /,小写。空值返回 ''。
专利的申请号、公开号、专利号三栏常填错,同件与否按条跨栏比(专利拆号/专利同件/专利号冲突)。"""
import re, unicodedata

_链 = re.compile(r'^(https?://|www\.|doi:|10\.\d{4,}/)', re.I)


def 归一(值):
    s = unicodedata.normalize('NFKC', str(值 if 值 is not None else '')).strip()
    if not s: return ''
    if _链.match(s):
        s = re.sub(r'^(https?://)?(www\.)?((dx\.)?doi\.org/)?', '', s.lower())
        return re.sub(r'^doi:\s*', '', s).rstrip('/')
    s = re.sub(r'[\W_]+', '', s).upper()
    s = re.sub(r'^CN(\d{12}[\dX])[A-Z]$', r'\1', s)                  # 申请号带公开种类码(CN…5A)
    return re.sub(r'^(?:ZL|CN)+(?=\d+X?$)', '', s)                         # 专利号 ZL… 即申请号;公开号 CN…B 不动


def 同号(a, b):
    """两边归一后非空且相同。"""
    x = 归一(a)
    return bool(x) and x == 归一(b)


def 号不同(a, b):
    """两边都有号且归一后不同 → True(另一件);任一方没号 → False。"""
    x, y = 归一(a), 归一(b)
    return bool(x and y and x != y)


专利号栏 = ('application_no', 'patent_no', 'publication_no')


def 公开键(号):
    """公开号去种类码后的键(CN120030870A/B 同键);不是公开号形态返回 None。"""
    m = re.match(r'^CN(\d{9})[A-Z]\d?$', 归一(号))
    return m.group(1) if m else None


def 专利拆号(a):
    """一条专利(attrs)的(申请号, 三栏认得的全部号);申请号栏里填的是公开号的,不当申请号。"""
    申, 全 = a.get('application_no'), []
    for k in 专利号栏:
        v = a.get(k)
        全 += v if isinstance(v, (list, tuple)) else [v]
    return (None if 公开键(申) else 申), [x for x in 全 if 归一(x)]


def 专利同件(甲, 乙):
    """两条专利有号可证是同一件:申请号不是两边都有且不同,且三栏里有一对同号。"""
    (a, xs), (b, ys) = 专利拆号(甲), 专利拆号(乙)
    return not 号不同(a, b) and any(同号(x, y) for x in xs for y in ys)


def 专利号冲突(甲, 乙):
    """没有同号可证、要退到比标题时先问:申请号栏两边是同一种号(都是申请号或都是公开号)且不同 → 另一件。一边错填公开号的两种号比不了,不算冲突。"""
    a, b = 甲.get('application_no'), 乙.get('application_no')
    return bool(公开键(a)) == bool(公开键(b)) and 号不同(a, b)
