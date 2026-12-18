#!/usr/bin/env python3
"""敏感:扫文字里的身份证/银行卡/手机号/护照号,只返回{命中,原因},绝不返回或记录命中的内容。"""
import re, sys

sys.dont_write_bytecode = True
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))

_手机 = re.compile(r"(?<![\dA-Za-z])(?:\+?86[- ]?)?1[3-9]\d{9}(?![\dA-Za-z])")
_护照词 = re.compile(r"护照|passport", re.I)
_护照号 = re.compile(r"(?<![A-Za-z\d])[EGPSDMeg]\d{8}(?!\d)|(?<![A-Za-z\d])(?:PE|PA|PD|PS|PP|PM)\d{7}(?!\d)")
_身份证 = re.compile(r"(?<![\dA-Za-z])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![\dA-Za-z])")
_卡 = re.compile(r"(?<![\d])\d(?:[ -]?\d){15,18}(?![\d])")
_卡词 = re.compile(r"银行卡|卡号|储蓄卡|信用卡|开户行|开户银行|银行账[号户]|账号")
_权 = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]


def _身份证真(s):
    return "10X98765432"[sum(int(c) * w for c, w in zip(s[:17], _权)) % 11] == s[17].upper()


def _luhn(s):
    t = 0
    for i, c in enumerate(reversed(s)):
        d = int(c)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        t += d
    return t % 10 == 0


def _引擎敏感(文):
    try:
        from 定位 import 引入引擎
        引入引擎()
        import 证明归类
        return 证明归类.敏感(文)
    except Exception:
        return ""


def 扫(文字):
    文 = 文字 or ""
    原因 = []
    for m in _身份证.finditer(文):
        if _身份证真(m.group()):
            原因.append("含身份证号"); break
    for m in _卡.finditer(文):
        d = re.sub(r"\D", "", m.group())
        if 16 <= len(d) <= 19 and not _身份证.fullmatch(d) and (_luhn(d) or _卡词.search(文[max(0, m.start() - 12):m.end() + 4])):
            原因.append("含银行卡号"); break
    if _手机.search(文):
        原因.append("含手机号")
    if _护照号.search(文) and (_护照词.search(文) or re.search(r"(?<![A-Za-z\d])E\d{8}(?!\d)", 文)):
        原因.append("含护照号")
    if not 原因:
        s = _引擎敏感(文)
        if s:
            原因.append(s)
    return {"命中": bool(原因), "原因": "、".join(原因)}


def _自测():
    def 身份证(前17):
        return 前17 + "10X98765432"[sum(int(c) * w for c, w in zip(前17, _权)) % 11]
    sid = 身份证("11010519900307123")
    例 = [
        ("姓名 张三 身份证号 " + sid, "身份证"),
        ("银行卡号:6222 0212 3456 7890 123", "银行卡"),
        ("联系 13812345678 谢谢", "手机"),
        ("护照号码 E12345678 有效期", "护照"),
        ("Passport No. E87654321", "护照"),
        ("发明专利 ZL201910123456.7 授权公告号 CN110123456A 共 12 页", None),
        ("DOI 10.1234/5678 page 11010519900307123 序列", None),
        ("电话 0571-88123456;年份 2023;编号 E1234", None),
        ("", None),
    ]
    坏 = 0
    for 文, 期 in 例:
        r = 扫(文)
        ok = (not r["命中"]) if 期 is None else (r["命中"] and 期 in r["原因"])
        if not ok:
            坏 += 1; print("FAIL", 期, r)
        for 片 in re.findall(r"\d{6,}", 文):
            assert 片 not in r["原因"], "原因泄漏内容"
    print("敏感自测:%d 例,失败 %d" % (len(例), 坏))
    return 1 if 坏 else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["自测"]:
        sys.exit(_自测())
    print(扫(sys.stdin.read()))
