#!/usr/bin/env python3
"""证明归类:按证明文件的文字判 共享|个人|待判(+原因)——只判不写,不碰库。
个人(留用户库,不入池):含身份证号/银行卡号等敏感页;聘书、任职/在职/工作证明、个人奖状。
共享(可入池):含多人名单(专利证书发明人≥2、获奖名单/完成人≥2)。
单个本人姓名 → 个人;其余拿不准 → 待判(留库并列清单)。判定顺序:敏感 > 个人类型词 > 多人名单 > 单人 > 待判。

用法:  证明归类.py <文字文件>   或   echo 文字 | 证明归类.py -
"""
import json, re, sys

sys.dont_write_bytecode = True

_身份证 = re.compile(r"(?<![\dA-Za-z])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![\dA-Za-z])")
_卡关键 = re.compile(r"银行卡|卡号|储蓄卡|信用卡|开户行|开户银行|银行账[号户]|账号")
_长数字 = re.compile(r"(?<!\d)\d{16,19}(?!\d)")
_个人词 = re.compile(r"兹证明.{1,20}(?:任职|在职|工作|聘)|聘书|聘任书|任职证明|在职证明|工作证明|个人奖状|荣誉证书|聘用证明|劳动合同")
_名单头 = re.compile(r"(发明人|设计人|主要完成人|完成人|获奖人员|获奖者|获奖人|获奖名单|名单)\s*[::]?\s*")
_止 = re.compile(r"专利权人|申请人|申请日|地址|完成单位|获奖单位|授权|证书号|专利号|发证|颁发")


def _luhn(s):
    t = 0
    for i, c in enumerate(reversed(s)):
        d = int(c)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        t += d
    return t % 10 == 0


def 敏感(文):
    if _身份证.search(文):
        return "含身份证号"
    for m in _长数字.finditer(文):
        近 = 文[max(0, m.start() - 12):m.end() + 4]
        if _卡关键.search(近) or _luhn(m.group()):
            return "含银行卡号"
    return ""


def _人名们(段):
    段 = _止.split(段, 1)[0]
    if re.search(r"[一-鿿]", 段):
        ts = re.split(r"[、，,;；/\s和及与]+", 段)
        return {t for t in ts if re.fullmatch(r"[一-鿿·]{2,4}", t)}
    ts = re.split(r"[,;、/\n]+", 段)
    return {t.strip().lower() for t in ts if re.fullmatch(r"[A-Z][A-Za-z.\-]*(?:\s+[A-Z][A-Za-z.\-]*){0,2}", t.strip())}


def 名单人数(文):
    """各「名单头」后 100 字内能认出的不同人名数,取最大。"""
    最 = 0
    for m in _名单头.finditer(文):
        最 = max(最, len(_人名们(文[m.end():m.end() + 100])))
    return 最


def 归类(文字):
    """返回 {"类": 共享|个人|待判, "原因": str}。"""
    文 = 文字 or ""
    if not 文.strip():
        return {"类": "待判", "原因": "无文字"}
    s = 敏感(文)
    if s:
        return {"类": "个人", "原因": s + "(敏感页,留库)"}
    m = _个人词.search(文)
    if m:
        return {"类": "个人", "原因": "个人类证明(%s)" % m.group()}
    n = 名单人数(文)
    if n >= 2:
        return {"类": "共享", "原因": "含多人名单(%d 人)" % n}
    if n == 1:
        return {"类": "个人", "原因": "只含单个姓名"}
    return {"类": "待判", "原因": "未识别出名单或个人类型词,拿不准留库"}


def main(argv=None):
    a = (argv if argv is not None else sys.argv[1:])
    if len(a) != 1:
        print(__doc__); return 2
    文 = sys.stdin.read() if a[0] == "-" else open(a[0], encoding="utf-8", errors="replace").read()
    print(json.dumps(归类(文), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
