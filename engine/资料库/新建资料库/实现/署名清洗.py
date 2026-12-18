#!/usr/bin/env python3
"""署名清洗:把论文署名名单(x_authorships)里的非人名残留(IEEE 的 Senior/Graduate Student/Member 等职称词)去掉、并识别整份被污染的名单(如只剩「San Zhang School」一项),避免本人位次错位;只返回结果,不写盘。"""
import re, sys
sys.dont_write_bytecode = True

_噪 = re.compile(r"^(senior|junior|graduate student|student member|student|member|fellow|life fellow|life member|ieee|professor|associate professor|lecturer|dr\.?|ph\.?d\.?|and)$", re.I)


def 清(署名们):
    """→ (清后列表, 被删的词们)。非列表/非 dict 项原样保留。"""
    if not isinstance(署名们, list):
        return 署名们, []
    留, 删 = [], []
    for x in 署名们:
        n = (x.get("name") or "").strip() if isinstance(x, dict) else None
        if n is not None and _噪.match(n):
            删.append(n)
        else:
            留.append(x)
    return 留, 删


_机构词 = re.compile(r"\b(school|university|department|institute|college|laboratory)\b", re.I)


def 污染(署名们, authors串=""):
    """整份署名名单不可信:某项「姓名」里夹着机构词,或只剩 1 项而 authors 串明明有多人。→ 该丢掉重提。"""
    if not isinstance(署名们, list) or not 署名们:
        return False
    名们 = [(x.get("name") or "") for x in 署名们 if isinstance(x, dict)]
    if any(_机构词.search(n) for n in 名们):
        return True
    人数 = len([a for a in re.split(r"[,;]|\band\b", authors串 or "") if a.strip()])
    return len(名们) == 1 and 人数 >= 2
