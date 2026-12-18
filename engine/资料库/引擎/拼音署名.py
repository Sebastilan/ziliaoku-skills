#!/usr/bin/env python3
"""拼音缩写作者对中文署名(姓拼音+名首字母)。

库内作者常是 GS/OpenAlex 给的拼音缩写(J Xu / Xu J / J.-J. Xu / JJ Xu),中文论文首页却印中文署名
(许建军 毕 莹 …)。本件把缩写对到前两页文字里的中文名:姓字拼音含多音字(单 shan、曾 zeng),
两字姓按拼音拼接(Ouyang→欧阳),名逐字比首字母(只给一个首字母时名可 1 或 2 字)。
防误配(「毕业」配 Y Bi):须至少 min(作者数,2) 位库内作者在中文流里按库内顺序首尾相接连成一串,
且整串前后都有分隔(空白、标点、数字、行首尾)才认。
接在 补全原文.身份核验:中文论文库内作者是拼音缩写被拒时它自己回落到这里,不必先改库内作者。
只做映射,不判身份;认不认由 全文核验 拿中文名重跑决定。需 pypinyin(缺则 可用=False,调用方不回退)。
"""
import re

try:
    from pypinyin import pinyin as _pinyin, Style as _Style
    可用 = True
except Exception:          # 缺 pypinyin:不做中文署名映射
    _pinyin = _Style = None
    可用 = False

_汉字 = re.compile(r"[一-鿿㐀-䶿]")
_首字母段 = re.compile(r"^(?:[A-Z]\.?-?)+$")
_缓存 = {}


def 字拼音(字):
    """一个汉字的全部读音(小写、无声调;ü 兼收 v/u/yu 写法)。"""
    if 字 in _缓存:
        return _缓存[字]
    s = set()
    if 可用:
        for p in (_pinyin(字, style=_Style.NORMAL, heteronym=True) or [[]])[0]:
            p = p.lower()
            if not p.isalpha():
                continue
            s.add(p)
            if "v" in p or "ü" in p:
                for 替 in ("u", "yu", "v"):
                    s.add(p.replace("ü", 替).replace("v", 替))
    _缓存[字] = s
    return s


def 解析缩写(作者):
    """'J Xu' / 'Xu J' / 'J.-J. Xu' / 'JJ Xu' → ('xu', 'jj' 或 'j');不是缩写形态(全名、单段)回 None。"""
    段 = [x for x in re.split(r"[\s,]+", (作者 or "").strip()) if x]
    if len(段) != 2:
        return None
    是首 = [bool(_首字母段.match(x)) and 1 <= len(re.sub(r"[^A-Z]", "", x)) <= 3 for x in 段]
    是姓 = [x.isalpha() and len(x) >= 2 and x.isascii() for x in 段]
    if 是首[0] and 是姓[1] and not (是首[1] and not 是首[0]):
        首, 姓 = 段[0], 段[1]          # 西式 J Xu(两段都像首字母时按西式)
    elif 是姓[0] and 是首[1]:
        姓, 首 = 段[0], 段[1]          # Xu J
    else:
        return None
    return 姓.lower(), re.sub(r"[^A-Z]", "", 首).lower()


def 中文流(文字):
    """抽出汉字序列,每字带「其后是否有分隔」(空白、标点、数字等非汉字)。"""
    流 = []
    for i, c in enumerate(文字 or ""):
        if _汉字.match(c):
            if 流:
                流[-1][1] = 流[-1][1] or 流[-1][2] != i - 1
            流.append([c, False, i])
    if 流:
        流[-1][1] = True
    return [(c, 隔) for c, 隔, _ in 流]


def _姓长(流, i, 姓):
    """从 i 起能对上姓拼音的字数列表(1 字,或 2 字拼接)。"""
    out = []
    if i < len(流) and 姓 in 字拼音(流[i][0]):
        out.append(1)
    if i + 1 < len(流):
        for p in 字拼音(流[i][0]):
            if 姓.startswith(p) and len(p) < len(姓) and 姓[len(p):] in 字拼音(流[i + 1][0]):
                out.append(2)
                break
    return out


def _名长(流, j, 首):
    """从 j 起名字能取的字数列表:首字母逐字比;只给 1 个首字母时名可 1 或 2 字(只比首字)。"""
    def 中(k, 字母):
        return k < len(流) and any(p.startswith(字母) for p in 字拼音(流[k][0]))
    if not all(中(j + n, 字母) for n, 字母 in enumerate(首)):
        return []
    长 = [len(首)]
    if len(首) == 1 and j + 1 < len(流):
        长.append(2)
    return 长


def _候选(流, i, 缩):
    """作者缩写在 i 起的全部可能中文名(结束位置)。"""
    姓, 首 = 缩
    out = []
    for a in _姓长(流, i, 姓):
        for b in _名长(流, i + a, 首):
            out.append(i + a + b)
    return out


def _串(流, i, 缩们, k):
    """从流位置 i 起,缩们[k:] 首尾相接能对多远;回 [(起, 止)…](取最长,同长取末位有分隔的)。"""
    if k >= len(缩们) or 缩们[k] is None:
        return []
    最好 = None
    for 止 in _候选(流, i, 缩们[k]):
        后 = _串(流, 止, 缩们, k + 1)
        cand = [(i, 止)] + 后
        分 = (len(cand), 1 if 流[cand[-1][1] - 1][1] else 0)
        if 最好 is None or 分 > 最好[0]:
            最好 = (分, cand)
    return 最好[1] if 最好 else []


def 对(作者们, 文字):
    """库内作者们(列表)对文字里的中文署名。成串够 min(作者数,2) 位回
    {"中文名":[…], "对照":[("J Xu","许建军")…]};不够或不可用回 None。"""
    作者们 = [a for a in (作者们 or []) if (a or "").strip()]
    if not 可用 or not 作者们:
        return None
    缩们 = [解析缩写(a) for a in 作者们]
    流 = 中文流(文字)
    要 = min(len(作者们), 2)
    最好 = None
    for k in range(len(作者们)):
        if 缩们[k] is None:
            continue
        for i in range(len(流)):
            if i and not 流[i - 1][1]:
                continue                    # 串首前须有分隔
            段 = _串(流, i, 缩们, k)
            if 段 and not 流[段[-1][1] - 1][1]:
                continue                    # 串尾后须有分隔
            if len(段) >= 要 and (最好 is None or len(段) > len(最好[1])):
                最好 = (k, 段)
    if not 最好:
        return None
    k, 段 = 最好
    对照 = [(作者们[k + n], "".join(c for c, _ in 流[a:b])) for n, (a, b) in enumerate(段)]
    return {"中文名": [z for _, z in 对照], "对照": 对照}
