#!/usr/bin/env python3
"""llm提取(B 方案):把论文关键页文字交给模型,让它按原句提取署名/单位/通讯/基金/邮箱。

为什么这么做(2026-10-20 对照实验,19 篇人工标准答案):
  规则卡在 3 篇 Elsevier 排版稿上直接 source_missing,基金段不在首页的 3 篇漏 23 个编号;
  同一任务交给模型,ds-flash 与更大的模型打平、0 漏。所以关键页文字 + 逐值原句 + 程序校验。

规矩(作者定的,不自行放宽):
  · 每个值必须带 quote(逐字原句);quote 不在所给页文字里(忽略空白/连字符)→ 丢弃并计数。
  · 共同一作/共同通讯:模型一律不猜,输出「待人工」;它们靠上标+页脚孤句标注,实验里五种做法全漏。
  · 基金号不要资助机构名;取不到填 null 并写原因。
  · 不截 References:截断会切掉贴着致谢末尾的编号(p09 实测漏 2 个);改为限制送入总字数。

用法:
  llm提取.py <pdf> [--标题 T --作者 "A,B"] [--模型 ds-flash] [--上限页 8]
             [--字上限 120000] [--最大调用 4] [--最大费用 1.0] [--价 1.0,4.0] [--json out.json]
输出:一行 JSON(契约见 输出契约)。
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY_PDF = Path(os.environ.get('LITERATURE_PDF_PY') or sys.executable)
默认模型 = "ds-flash"
默认价 = (1.0, 4.0)      # 元/百万 token;网关目录与 usage.json 都没有价目字段,故只能假设,--价 可覆盖

PROMPT = """你从论文首页与致谢/基金页提取书目信息。只输出 JSON,不要解释、不要代码围栏。

结构:
{"authors":[{"name":"","affiliations":["该作者名下的单位原文"],"emails":["该作者的邮箱"],"quote":"含该作者姓名的逐字原句"}],
 "corresponding_authors":[{"name":"","quote":"标记通讯作者的原句"}],
 "grants":[{"code":"基金编号原文","quote":"该编号所在的逐字原句"}],
 "missing":[{"field":"authors|corresponding_authors|grants","reason":"为什么取不到"}]}

规则:
1. authors 按印刷顺序全部列出,不省、不排序、不合并;姓名保持原文写法。
2. affiliations 照抄该作者名下单位原文(学院/实验室/城市/邮编/国别),不改写;按脚注字母或上标数字对应;判不出留空数组。
3. corresponding_authors 只在文中有明确标记时填(如 "(Corresponding author: X)"、通信作者、信封符号、* 注);无标记填空数组,不猜。
4. grants 只收基金/项目编号(如 62206255、2022YFD2001200、BDIC-2023-A-007),不收资助机构名、不收计划名;一个编号一条。
   **按原样抄**:编号逐字照原文抄,连字符、大小写都不改;原文在行末断开的地方,把断开的编号拼回一个完整编号再抄。
5. 每个值都必须带 quote,quote 必须逐字出现在所给文字里(空格差异可以)。不翻译、不改写、不补全。
6. 共同一作、共同通讯**不要判断**,不要输出。
7. 取不到的填 null/空数组,并在 missing 写原因。"""

# 命中词:与 页取文字.py 一致
HIT = re.compile(
    r"(acknowledg|funding|financ|financial\s+support|致\s*谢|基金|基金项目|资助|"
    r"support(?:ed)?\s+(?:in\s+part\s+)?by|grant\s+(?:no|nos|number)|"
    r"通信作者|通讯作者|corresponding\s+author|correspondence)", re.I)


通讯标记 = re.compile(
    r"(通信作者|通讯作者|corresponding\s+author|correspondence|\u2709|\u2709\ufe0f|\u2706|\U0001F4E7|信封|"
    r"(?:^|\n)\s*[*\u2217\u2731]\s*(?:corresponding|correspondence|通))", re.I)


def 有通讯标记(页文列表):
    """所选页文本里是否有明确通讯标记(通信作者/corresponding author/correspondence/信封符/行首*注)。
    与模型是否给出通讯作者无关;扫描版无文字层时恒为 False(看不见字,不判)。"""
    return bool(通讯标记.search("\n".join(页文列表 or [])))


def 读网关():
    """模型网关(Anthropic /v1/messages 兼容):地址取环境 ZLK_LLM_BASE,密钥取环境 ZLK_LLM_KEY(也认 MCC_GATEWAY_BASE/KEY)。
    没配就如实返回空,调用方据此报「没配模型」;密钥不打印。"""
    base = (os.environ.get("ZLK_LLM_BASE") or os.environ.get("MCC_GATEWAY_BASE") or "").rstrip("/")
    key = os.environ.get("ZLK_LLM_KEY") or os.environ.get("MCC_GATEWAY_KEY") or ""
    note = [] if (base and key) else ["没配模型:请设环境变量 ZLK_LLM_BASE 与 ZLK_LLM_KEY"]
    return base, key, note


def 查模型(base, key, 名):
    """按网关目录实查模型;不写死。返回 (是否可用, 可用清单, 是否有vision标注)。"""
    req = urllib.request.Request(base + "/v1/model-catalog",
                                headers={"Authorization": "Bearer " + key})
    try:
        d = json.load(urllib.request.urlopen(req, timeout=15))
    except Exception as e:
        return False, [], [], "目录查询失败:%s" % type(e).__name__
    models = d.get("models") or []
    ids = [m.get("id") for m in models]
    vision = [m.get("id") for m in models
              if "vision" in (m.get("capabilities") or [])]
    return (名 in ids), ids, vision, ""


def 选页(pages, hits, 上限页, 字上限, 提示词字):
    """首页 + 全部命中页(每命中页留 ±1 页余量),连续页合并;超上限按页码就近合并后截断。
    没有命中 → 整篇(不截 References),按字数上限截断。返回 (送出的页列表, 说明)。"""
    全部 = {p["page"]: p["text"] for p in pages}
    末页 = max(全部) if 全部 else 0
    if not hits:
        选, 字 = [], 0
        for n in sorted(全部):
            t = 全部[n]
            if 字 + len(t) > 字上限 and 选:
                break
            选.append(n)
            字 += len(t)
        return 选, "无命中词:整篇(未截 References),按字数上限停在第 %d 页" % (选[-1] if 选 else 0)
    want = {1}
    for h in hits:
        余 = (0,) if h == 1 else (-1, 0, 1)   # 首页已含署名与脚注,不额外扩
        for d in 余:
            n = h + d
            if 1 <= n <= 末页:
                want.add(n)
    want = sorted(want)
    # 连续段合并
    段, 起, 前 = [], None, None
    for n in want:
        if 起 is None:
            起 = 前 = n
        elif n == 前 + 1:
            前 = n
        else:
            段.append((起, 前))
            起 = 前 = n
    if 起 is not None:
        段.append((起, 前))
    # 总页数上限:优先保留各段开头的页(首页必留),超出就丢掉各段尾部
    计数 = sum(b - a + 1 for a, b in 段)
    if 计数 > 上限页:
        选 = []
        for a, b in 段:
            剩 = 上限页 - len(选)
            if 剩 <= 0:
                break
            选.extend(range(a, min(b, a + 剩 - 1) + 1))
        # 首页兜底
        if 1 not in 选:
            选 = [1] + [x for x in 选 if x != 1][:上限页 - 1]
        说明 = "首页+命中页 %s,合并后 %d 页超上限 %d,按段就近取前几页" % (hits, 计数, 上限页)
    else:
        选 = want
        说明 = "首页+命中页 %s(每命中页留 ±1 页),共 %d 页" % (hits, len(选))
    # 字数上限:超了从尾部去掉,首页保留
    字 = 0
    保留 = []
    for n in 选:
        t = 全部.get(n, "")
        if 字 + len(t) + 提示词字 > 字上限 and 保留:
            break
        保留.append(n)
        字 += len(t)
    if len(保留) < len(选):
        说明 += ";超字数上限 %d,截到第 %d 页" % (字上限, 保留[-1])
    return 保留, 说明


def 备页(pg, 上限页, 字上限):
    """有文字层时:抽页结果 → (页码表, 页文列表, 送模型的文本, 选页说明)。进程内纯函数,不碰网络与文件。"""
    pages, hits = pg["pages"], pg["hits"]
    页码表, 说明 = 选页(pages, hits, 上限页, 字上限, len(PROMPT))
    m = {p["page"]: p["text"] for p in pages}
    # 只保留文档里真实存在的页(命中页可能在末页附近,扩 ±1 会越界)
    页码表 = [n for n in 页码表 if n in m]
    页文 = [m[n] for n in 页码表]
    文本 = "\n\n".join("[第 %d 页]\n%s" % (n, m[n]) for n in 页码表)
    return 页码表, 页文, 文本, 说明


def norm(s):
    """归一:连字、断行连字符、全部空白都去掉(PDF 断行不是内容差异)。"""
    s = s or ""
    for a, b in (("\u00ad", ""), ("\ufb01", "fi"), ("\ufb02", "fl"), ("\ufb00", "ff"),
                 ("\ufb03", "ffi"), ("\ufb04", "ffl")):
        s = s.replace(a, b)
    s = re.sub(r"[-\u2010\u2011\u2012\u2013\u2014_]", "", s)
    return re.sub(r"\s+", "", s)


def 校验(raw, 页文, 页码表):
    """quote 必须逐字出现在所给页文字里;对不上丢弃并计数。返回 (清洗后, 丢弃数, 丢弃明细)。"""
    N = norm(" ".join(页文))
    丢 = []
    def 一页(quote):
        # 返回命中的页号(用于溯源 ev);找不到返回 None
        nq = norm(quote)
        if not nq:
            return None
        for n, t in zip(页码表, 页文):
            if nq in norm(t):
                return n
        return None

    def 清(列表, 名):
        留 = []
        for it in 列表 or []:
            if not isinstance(it, dict):
                丢.append({"field": 名, "why": "不是对象"}); continue
            q = it.get("quote")
            if not q or norm(q) not in N:
                丢.append({"field": 名, "value": (it.get("name") or it.get("code") or it.get("email") or "")[:60],
                           "quote": str(q or "")[:300], "why": "quote 未命中所给页文字"})
                continue
            it["_page"] = 一页(q)
            留.append(it)
        return 留

    出 = {
        "authors": 清(raw.get("authors"), "authors"),
        "corresponding_authors": 清(raw.get("corresponding_authors"), "corresponding_authors"),
        "grants": 清(raw.get("grants"), "grants"),
    }
    return 出, len(丢), 丢




上标符 = "*\u2020\u2021\u00a7\u00b6\u2225\u2217\u2731\u2732\u22c6#"


def 清姓名(名):
    """剥掉作者名上的上标标记(通讯星号、共同一作符号、上标数字)。返回 (净名, 去掉的标记)。

    由来(2026-10-20):p03 的原文是 "Wei Zhang*",模型把星号抄进名字,写出 "Wei Zhang*" 这个错值。
    不剥就会进库。只剥符号与名字末尾的上标数字,不动中名缩写(Wei H. Zhang)。
    """
    if not 名:
        return 名, ""
    原 = 名
    净 = re.sub("[" + re.escape(上标符) + "]", "", 名)
    净 = re.sub(r"[\s,\u3001]*\d{1,2}(?:\s*,\s*\d{1,2})*$", "", 净)   # 末尾上标数字 1 或 1,2
    净 = re.sub(r"\s{2,}", " ", 净).strip(" ,;\u3001")
    标记 = ""
    if 净 != 原.strip():
        标记 = "名字带上标标记已剥:%s → %s" % (原, 净)
    return 净, 标记

连字符类 = "-\u00ad\u2010\u2011\u2012\u2013\u2014_"


def _去空白(s):
    return re.sub(r"[\s\u00ad]+", "", s or "")


def _去断行连字符(s):
    """原文里「连字符 + 空白/换行」= 断行用的连字符,合并掉;紧贴的连字符(BDIC-2023-A-007)保留。"""
    return re.sub(r"[" + re.escape(连字符类) + r"][\s\u00ad]+", "", s or "")


def 编号归一(码, 页文):
    """按原文形态校正模型给的编号。返回 (校正后编号, 说明, 状态)。

    状态: done=可用;miss=原文里找不到(调用方应丢弃)。
    规则(维护者):
      1. 先忽略空白在原文里找这个编号的出处(逐字符允许夹空白)。
      2. 出处文中若是「字母数字+连字符+空白/换行+字母数字」→ 断行连字符,去掉连字符与空白合并;
         紧贴无空白的连字符(BDIC-2023-A-007)原样保留。
      3. 合并后的编号仍必须能在原文(同样去空白、去断行连字符)中找到,否则判 miss。
    """
    if not 码:
        return 码, "", "done"
    文 = 页文 or ""
    紧 = _去空白(码)
    if not 紧:
        return 码, "", "done"
    # ① 逐字符命中(字符之间允许空白/软连字符),拿命中段判断连字符是不是断行用的
    模式 = r"[\s\u00ad]*".join(re.escape(c) for c in 紧)
    for m in re.finditer(模式, 文):
        段 = m.group(0)
        校 = _去空白(_去断行连字符(段))
        if 校 == 紧:
            if 紧 != 码:
                return 紧, "去掉编号内空白:%s → %s" % (码, 紧), "done"
            return 紧, "", "done"
        if 校:
            return 校, "断行连字符合并:%s → %s" % (码, 校), "done"
    # ② 逐字符没命中:模型可能多加了连字符(原文本身没有或原文的连字符更少)
    平 = _去空白(_去断行连字符(文))
    无连 = re.sub("[" + re.escape(连字符类) + "]", "", 紧)
    if 无连 and 无连 in 平:
        if 无连 != 紧:
            return 无连, "模型多加的连字符已去掉:%s → %s" % (码, 无连), "done"
        return 紧, "", "done"
    return 码, "原文里找不到这个编号", "miss"

def 解析(txt):
    m = re.search(r"\{.*\}", txt or "", re.S)
    if not m:
        return None
    for cand in (m.group(0), re.sub(r",\s*([}\]])", r"\1", m.group(0))):
        try:
            return json.loads(cand)
        except ValueError:
            continue
    return None


def 调模型(base, key, 模型, 文本, 图列表, 最大token=3000):
    parts = [{"type": "text", "text": PROMPT + "\n\n=== 页面文字 ===\n" + 文本}]
    for 图 in 图列表 or []:
        b64 = base64.b64encode(图["png"]).decode()
        parts.append({"type": "text", "text": "[第 %d 页截图]" % 图["page"]})
        parts.append({"type": "image", "source": {"type": "base64",
                                                  "media_type": "image/png", "data": b64}})
    body = json.dumps({"model": 模型, "max_tokens": 最大token, "temperature": 0,
                       "messages": [{"role": "user", "content": parts}]}).encode()
    req = urllib.request.Request(base + "/v1/messages", data=body,
                                 headers={"Authorization": "Bearer " + key,
                                          "Content-Type": "application/json",
                                          "anthropic-version": "2023-06-01"})
    t = time.time()
    d = json.load(urllib.request.urlopen(req, timeout=300))
    txt = "".join(b.get("text", "") for b in (d.get("content") or []) if isinstance(b, dict))
    return txt, (d.get("usage") or {}), time.time() - t


def 核验(pdf, 标题, 作者):
    """原文身份核验:标题+作者都要在 PDF 前两页命中。用 全文核验 卡(只读)。
    返回 {"passed":bool,"why":[...],"raw":{...}}"""
    if not 标题:
        return {"passed": False, "why": ["没有标题可比,拒收"], "raw": {}}
    try:
        r = subprocess.run(["zlk-ext", "全文核验", str(pdf), 标题, 作者 or ""],
                           capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"passed": False, "why": ["核验超时"], "raw": {}}
    for line in reversed((r.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            v = d.get("value") if isinstance(d.get("value"), dict) else {}
            why = v.get("why") or []
            # 库内没有作者名单时,核验卡会因「空作者也拒收」判不通过;此时退化为只核标题,
            # 并在 why 里写明「仅标题核验」,不假装做了作者核验。
            if (not v.get("passed")) and (not (作者 or "").strip()) and v.get("title"):
                if any("空作者" in str(x) for x in why) or any("作者" in str(x) for x in why):
                    return {"passed": True, "only_title": True,
                            "why": ["库内无作者名单,仅按标题核验通过"], "raw": v}
            return {"passed": bool(v.get("passed")), "why": why, "raw": v}
    return {"passed": False, "why": ["核验卡无 JSON 输出(rc=%s)" % r.returncode], "raw": {}}


def 取页(pdf, 上限页):
    """子进程跑 页取文字.py(literature-pdf 解释器)。"""
    if not PY_PDF.is_file():
        return {"ok": False, "why": "找不到 literature-pdf 环境(没装 pymupdf)"}
    try:
        r = subprocess.run([str(PY_PDF), str(HERE / "页取文字.py"), str(pdf), "--上限页", str(上限页)],
                           capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return {"ok": False, "why": "页取文字超时"}
    for line in reversed((r.stdout or "").splitlines()):
        if line.strip().startswith("{"):
            try:
                return json.loads(line.strip())
            except ValueError:
                continue
    return {"ok": False, "why": "页取文字无 JSON 输出(rc=%s)" % r.returncode}


def 渲染(pdf, 页码, dpi=150):
    """扫描版回退:渲染指定页为 PNG(literature-pdf 环境)。"""
    if not PY_PDF.is_file():
        return []
    脚本 = (
        "import sys,json\n"
        "try:\n import pymupdf\nexcept ImportError:\n import fitz as pymupdf\n"
        "d=pymupdf.open(sys.argv[1]);out=[]\n"
        "for n in json.loads(sys.argv[2]):\n"
        "  if 1<=n<=d.page_count:\n"
        "    p=d[n-1].get_pixmap(dpi=int(sys.argv[3]));out.append((n,p.tobytes('png')))\n"
        "d.close()\n"
        "print(json.dumps([{'page':n,'b64':__import__('base64').b64encode(b).decode()} for n,b in out]))\n")
    try:
        r = subprocess.run([str(PY_PDF), "-c", 脚本, str(pdf), json.dumps(页码), str(dpi)],
                           capture_output=True, text=True, timeout=180)
        for line in reversed((r.stdout or "").splitlines()):
            if line.strip().startswith("["):
                return [{"page": x["page"], "png": base64.b64decode(x["b64"])}
                        for x in json.loads(line)]
    except (subprocess.TimeoutExpired, ValueError):
        return []
    return []


def 身份不符(出, why列表):
    """原文身份核验不过:写 miss/why,并把六个字段都标 identity_mismatch(进程内纯函数)。"""
    出["miss"] = "identity_mismatch"
    出["why"] = "原文身份不符,不提取:%s" % ";".join(why列表[:3])
    for k in ("authorships", "affiliations_unique", "corresponding_authors_extracted",
              "grant_codes", "co_first_authors", "co_corresponding_authors"):
        出["fields"][k] = {"miss": "identity_mismatch", "why": 出["why"],
                           "prov": {"src": "pdf_extract", "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                    "method": "llm_quoted"}}


def 整理字段(raw, 页文, 页码表, want, 出):
    """模型原始输出 → quote 校验丢弃 → 姓名/编号归一 → 字段与溯源;结果写进 出(fields/drops/drop_detail/ok/missing…)。进程内纯函数。"""
    洁, 丢数, 丢明细 = 校验(raw, 页文, 页码表)
    出["drops"] = 丢数
    出["drop_detail"] = 丢明细

    # 6) 转成补全原文认的字段形态(每个值带 prov:页码+quote)
    at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    def ev(q, pg_):
        return "第%s页:%s" % (pg_ if pg_ else "?", (q or "")[:160])
    sus = []
    名洁记 = []
    for au in 洁["authors"]:
        n0 = au.get("name") or ""
        n1, 标 = 清姓名(n0)
        if 标:
            名洁记.append({"原文": n0, "改为": n1, "说明": 标})
        au["name"] = n1
    for au in 洁["corresponding_authors"]:
        n1, 标 = 清姓名(au.get("name") or "")
        if 标:
            名洁记.append({"原文": au.get("name"), "改为": n1, "说明": 标})
        au["name"] = n1
    出["姓名归一"] = 名洁记
    for au in 洁["authors"]:
        sus.append({"name": au.get("name") or "",
                    "affiliations": au.get("affiliations") or [],
                    "emails": au.get("emails") or []})
    # 单位去重(全序)
    单 = []
    for s in sus:
        for af in s["affiliations"]:
            if af and af not in 单:
                单.append(af)
    作q = 洁["authors"][0].get("quote") if 洁["authors"] else ""
    f = {}
    if sus:
        f["authorships"] = {"值": sus, "prov": {"src": "pdf_extract", "at": at,
            "ev": ev(作q, 洁["authors"][0].get("_page")), "conf": 0.9,
            "method": "llm_quoted", "model": want, "pages": 页码表}}
    else:
        f["authorships"] = {"miss": "source_missing", "why": (raw.get("missing") or [{}])[0].get("reason")
                            or "模型未给出作者", "prov": {"src": "pdf_extract", "at": at,
                                                         "method": "llm_quoted", "model": want,
                                                         "pages": 页码表}}
    if 单:
        f["affiliations_unique"] = {"值": 单, "prov": {"src": "pdf_extract", "at": at,
            "ev": ev(作q, 洁["authors"][0].get("_page")), "conf": 0.85,
            "method": "llm_quoted", "model": want, "pages": 页码表}}
    else:
        f["affiliations_unique"] = {"miss": "source_missing", "why": "模型未给出单位",
                                    "prov": {"src": "pdf_extract", "at": at, "method": "llm_quoted",
                                             "model": want, "pages": 页码表}}
    corr = [c.get("name") for c in 洁["corresponding_authors"] if c.get("name")]
    if corr:
        f["corresponding_authors_extracted"] = {"值": corr, "prov": {"src": "pdf_extract", "at": at,
            "ev": ev(洁["corresponding_authors"][0].get("quote"),
                     洁["corresponding_authors"][0].get("_page")), "conf": 0.9,
            "method": "llm_quoted", "model": want, "pages": 页码表}}
    else:
        f["corresponding_authors_extracted"] = {"miss": "source_missing",
            "why": "文中无明确通讯作者标记(不猜)", "prov": {"src": "pdf_extract", "at": at,
                                                          "method": "llm_quoted", "model": want,
                                                          "pages": 页码表}}
    # 5b) 编号按原文形态归一(断行连字符合并;紧贴连字符保留;找不到即丢)
    页文全 = " ".join(页文)
    codes, 归一记 = [], []
    for g in 洁["grants"]:
        c0 = (g.get("code") or "").strip()
        if not c0:
            continue
        c1, 说明, 态 = 编号归一(c0, 页文全)
        if 态 != "done":
            出["drop_detail"].append({"field": "grants", "value": c0[:60], "quote": str(g.get("quote") or "")[:300],
                                     "why": 说明 or "原文里找不到这个编号"})
            出["drops"] += 1
            continue
        if 说明:
            归一记.append({"原文": c0, "改为": c1, "说明": 说明})
        g["code"] = c1
        if c1 not in codes:
            codes.append(c1)
    出["grant_归一"] = 归一记
    if codes:
        f["grant_codes"] = {"值": codes, "prov": {"src": "pdf_extract", "at": at,
            "ev": ev(洁["grants"][0].get("quote"), 洁["grants"][0].get("_page")), "conf": 0.9,
            "method": "llm_quoted", "model": want, "pages": 页码表,
            "quotes": [{"code": g.get("code"), "page": g.get("_page"), "quote": (g.get("quote") or "")[:160]}
                       for g in 洁["grants"]]}}
    else:
        f["grant_codes"] = {"miss": "source_missing", "why": "所给页里没有基金编号",
                            "prov": {"src": "pdf_extract", "at": at, "method": "llm_quoted",
                                     "model": want, "pages": 页码表}}
    # 共同一作/共同通讯:一律待人工
    for k, 说明2 in (("co_first_authors", "共同一作靠上标+页脚孤句标注,模型不可靠,待人工"),
                     ("co_corresponding_authors", "共同通讯标记同理,待人工")):
        f[k] = {"miss": "manual", "why": 说明2,
                "prov": {"src": "pdf_extract", "at": at, "method": "llm_quoted",
                         "model": want, "pages": 页码表}}
    出["fields"] = f
    出["ok"] = True
    出["missing"] = raw.get("missing") or []


def 主(argv=None):
    ap = argparse.ArgumentParser(description="B 方案:关键页文字交模型提取署名信息")
    ap.add_argument("pdf")
    ap.add_argument("--标题", default="")
    ap.add_argument("--作者", default="")
    ap.add_argument("--模型", default="")
    ap.add_argument("--上限页", type=int, default=8)
    ap.add_argument("--字上限", type=int, default=120000)
    ap.add_argument("--最大调用", type=int, default=4)
    ap.add_argument("--最大费用", type=float, default=1.0)
    ap.add_argument("--价", default="")
    ap.add_argument("--假", default="", help="离线夹具:从该文件读假模型输出,不调网关")
    ap.add_argument("--不核验", action="store_true", help="跳过原文身份核验(仅测试用)")
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)

    价 = 默认价
    if a.价:
        try:
            x, y = a.价.split(",")
            价 = (float(x), float(y))
        except ValueError:
            pass
    base, key, 注 = 读网关()
    出 = {"ok": False, "pdf": a.pdf, "notes": 注, "drops": 0, "drop_detail": [],
          "pages": [], "model": "", "usage": {}, "cost": None, "fields": {}}
    if not key and not a.假:
        出["why"] = "没有网关凭证(环境没有 ZLK_LLM_KEY)"
        return 收(出, a)

    # 0) 原文身份核验:标题/作者对不上就不提取(缓存错文件是最贵的错)
    if not a.不核验:
        ck = 核验(a.pdf, a.标题, a.作者)
        出["identity"] = {"passed": ck["passed"], "why": ck["why"]}
        if not ck["passed"]:
            身份不符(出, ck["why"])
            return 收(出, a)

    # 1) 取页文字
    pg = 取页(a.pdf, a.上限页)
    if not pg.get("ok"):
        出["why"] = "页取文字失败:%s" % (pg.get("why") or "")
        return 收(出, a)
    pages, hits = pg["pages"], pg["hits"]
    出["n_pages_doc"] = pg.get("n_pages")
    出["has_text"] = pg.get("has_text")
    出["hits"] = hits

    # 2) 选模型(按目录实查)
    want = a.模型 or 默认模型
    if a.假:
        ok, ids, vision, why = True, [want], [], ""
    else:
        ok, ids, vision, why = 查模型(base, key, want)
    if not ok:
        出["why"] = "模型 %s 不在网关目录(原因:%s)" % (want, why or "未登记")
        出["model_catalog"] = ids
        return 收(出, a)
    出["model"] = want
    出["model_vision_flagged"] = want in vision

    # 3) 选页 / 扫描版回退
    图 = []
    if not pg.get("has_text"):
        # 扫描版:没有文字层,只能看图。取前几页(首页+末几页,致谢常在末尾)
        末 = pg.get("n_pages") or 1
        页码 = sorted(set([1] + [x for x in range(max(1, 末 - 2), 末 + 1)]) | set(hits[:2]))
        页码 = 页码[:a.上限页]
        图 = 渲染(a.pdf, 页码)
        if not 图:
            出["why"] = "扫描版且渲染失败,无法提取"
            return 收(出, a)
        页文 = [""] * len(图)
        页码表 = [x["page"] for x in 图]
        说明 = "无文字层(扫描版)→ 回退截图 %s" % 页码表
        文本 = "(扫描版:文字层为空,见截图)"
    else:
        页码表, 页文, 文本, 说明 = 备页(pg, a.上限页, a.字上限)
    出["通讯标记"] = 有通讯标记(页文)
    出["pages"] = 页码表
    出["page_plan"] = 说明
    出["input_chars"] = len(文本)
    出["scan_fallback"] = bool(图)

    # 4) 调用(每篇 1 次;调用数与费用受护栏)
    次数, 累计费 = 0, 0.0
    if 次数 + 1 > a.最大调用:
        出["why"] = "超过最大调用数 %d" % a.最大调用
        return 收(出, a)
    if a.假:
        try:
            fx = json.loads(Path(a.假).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            出["why"] = "假模型夹具读不出来"
            return 收(出, a)
        txt = fx.get("text") if isinstance(fx, dict) else json.dumps(fx, ensure_ascii=False)
        usage = (fx.get("usage") if isinstance(fx, dict) else None) or {"input_tokens": 100, "output_tokens": 100}
        sec = 0.0
        for 图 in []:
            pass
    else:
        try:
            txt, usage, sec = 调模型(base, key, want, 文本, 图, 最大token=6000)
        except urllib.error.HTTPError as e:
            出["why"] = "网关 HTTP %s:%s" % (e.code, (e.read() or b"")[:200].decode("utf-8", "ignore"))
            return 收(出, a)
        except Exception as e:
            出["why"] = "调用失败:%s" % type(e).__name__
            return 收(出, a)
    次数 += 1
    tin = (usage.get("input_tokens") or 0) + (usage.get("cache_read_input_tokens") or 0) \
          + (usage.get("cache_creation_input_tokens") or 0)
    tout = usage.get("output_tokens") or 0
    cost = tin / 1e6 * 价[0] + tout / 1e6 * 价[1]
    累计费 += cost
    出["usage"] = usage
    出["tokens"] = {"in": tin, "out": tout}
    出["cost"] = round(cost, 6)
    出["sec"] = round(sec, 1)
    if 累计费 > a.最大费用:
        出["why"] = "超过最大费用 %.2f 元(本次 %.4f)" % (a.最大费用, 累计费)
        return 收(出, a)

    raw = 解析(txt)
    if raw is None:
        出["why"] = "模型输出不是 JSON(前 200 字:%s)" % (txt or "")[:200]
        return 收(出, a)

    整理字段(raw, 页文, 页码表, want, 出)
    return 收(出, a)


def 收(出, a):
    s = json.dumps(出, ensure_ascii=False)
    if a.json:
        Path(a.json).write_text(s, encoding="utf-8")
    print(s)
    return 0 if 出.get("ok") else 1


if __name__ == "__main__":
    sys.exit(主())
