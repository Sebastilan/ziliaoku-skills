#!/usr/bin/env python3
"""补全原文:把「论文内容类」字段从论文原文补齐,接在 同步论文 之后。

为什么有这一步(2026-10-20 维护者):真实库里的通讯/基金号/署名/单位/关键词/摘要
大量是 legacy 或降级来源;这些字段的第一可信源是论文原文本身。同步论文只补
书目与引用,不碰原文,所以单开一环。

流程(一条命令跑完):
  1. 选对象:缺内容类字段之一,或该字段现有来源不是第一可信源;补过未满 30 天的跳过。
  2. 取原文:调 `zlk-ext 外部下载器 <DOI> out=<临时目录>`;取不到就标「待原文」写原因,不编、不用二手源顶。
  3. 提取:PDF 直调 `zlk-ext 署名/基金号/摘要/关键词`;库里若存有 md(OSS),两路都跑,
     两路都有值且不一致 → 不择优,记「待人工」并列两边值。
  4. 写入:空→写;已是第一可信源→不动(值不同则报警);manual→永不覆盖;
     降级/legacy→升级并把旧值与旧来源记进 edits。
  5. 派生:一作/通讯/位次由 作者名单 + 通讯名单 + 本人姓名 算出,src=derived。
     缩写署名(W Zhang)须该作者单位命中本库「常用单位」才认本人,判不了不写真假、记待人工;
     新旧值不同时旧值+旧来源进 edits,真→假计入 派生翻转_真转假。
     通讯 miss 且原文有通讯标记 → 重试 1 次;网关 5xx 重试 1 次;--库费用上限(默认 5 元)超限即停。
  6. 默认只试算;--写 才落盘(库.save 自带写前备份)。幂等。锁按库(库写-<库>)。--并发 N(默认1):逐篇取证放线程池并行,合并/写库/日志按篇序串行。
  6b. 写库时本地下载(非用户上传/OSS)且身份核验明确通过、条目无 x_pdf_oss_key 的 PDF → 上传原文.存一篇(存论文库+复制进本库+写指针),摘要「原文入库」;失败不挡字段写入。
  7. 提取=llm 时分流(快路径):有 x_pdf_oss_key 且审计不在须新件→签 URL;其余先批量下载(≤--慢并发,默认3);无 DOI 先按标题+作者补 DOI(Crossref/OpenAlex,只用于下载,不回写,清单进报告),补不到按题名交下载;两批都整批交 快路径.py(literature-pdf 子进程,--快并发 默认64,只用模型一路);没走到模型的回落逐篇路径;摘要缺项批量一步;结果按原序一次合并、库只存一次。

用法:
  补全原文.py --库 demo1 [--篇数 30 --种子 20261020] [--报告 out.md] [--json out.json]
  补全原文.py --库 demo1 --写
  补全原文.py --库 demo1 --只 paper-7b1xrr,paper-7pxic6
  补全原文.py --库 demo1 --重补            # 忽略 30 天标记
  补全原文.py --库 demo2 --补存原文 1 [--只 ids] [--写 1]   # tmp 里已下载的 PDF 重核身份后入论文库、写本库原文指针(上传原文.补存)
  补全原文.py --check                      # 离线自测(不联网)

写库规则(与 可信源规范.md 对齐,判定复用 来源审计.py):
  空 → 写 | 第一可信源 → 不动 | 降级/legacy → 升级留痕 | manual → 不覆盖 | 两第一可信源打架 → 报警不写
"""
import argparse, collections, datetime, json, os, re, shutil, subprocess, sys, threading, time
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import 库 as L
import 来源审计 as A
import 基金号 as G   # 编号规整/归一的唯一实现
import 同步论文 as S   # 复用其跨进程 flock 锁(按库命名「库写-<库>」,同库互斥、不同库可并行)

内容字段 = ["corresponding_authors_extracted", "grant_codes", "authorships", "affiliations_unique", "keywords_author", "abstract"]
标记词 = "原文补过"
重试天数 = 30

# B 方案(llm 提取)的本次运行配置;main() 里按参数填,不用全局改函数签名
提取配置 = {"方式": "规则", "模型": "", "最大调用": 4, "最大费用": 1.0, "上限页": 8,
            "字上限": 120000, "价": "", "核验": True, "记录llm": "", "库费用上限": 5.0}
try:
    import llm提取 as _LLM
except Exception:          # 缺 pymupdf 环境等情况下仍能跑规则路
    _LLM = None
try:
    import 拼音署名 as _拼音
    if not _拼音.可用:     # 缺 pypinyin:不做中文署名映射,也不回退
        _拼音 = None
except Exception:
    _拼音 = None


def 库内作者们(条目):
    """从条目 attrs.authors 取作者名列表。库里既可能是 [{name:…}] 列表,
    也可能是 "A, B, C" 这样的字符串(会被逐字符迭代,必须显式切分)。"""
    a = (条目.get("attrs") or {})
    v = a.get("authors")
    出 = []
    if isinstance(v, str):
        for x in re.split(r"[,，;；、]", v):
            x = x.strip()
            if x:
                出.append(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            if isinstance(x, dict) and x.get("name"):
                出.append(str(x["name"]).strip())
            elif isinstance(x, str) and x.strip():
                出.append(x.strip())
    return [x for x in 出 if x]


_摘要锁 = threading.Lock()       # 保护 摘要 里费用/调用/丢弃/重试 的并发更新
_下载闸 = threading.Semaphore(3)  # 取原文(下载)同时至多 3 路
_转MD闸 = threading.Semaphore(3)  # 转MD 同时至多 3 路


class _线程输出:
    """sys.stdout 的线程感知代理:线程本地有 buf 就写进去(收 llm提取 的 JSON 行),否则写原 stdout。
    取代 redirect_stdout(它改的是全局,多线程会串)。"""
    本地 = threading.local()

    def __init__(self, 原):
        self.原 = 原

    def write(self, s):
        b = getattr(_线程输出.本地, "buf", None)
        return (b if b is not None else self.原).write(s)

    def flush(self):
        if getattr(_线程输出.本地, "buf", None) is None:
            self.原.flush()

    def __getattr__(self, k):
        return getattr(self.原, k)


_费闸 = threading.Condition()     # llm 调用前的费用闸:已花 + 在途×均价 < 上限 才放行,否则等/拒
_闸态 = {}                        # id(摘要) → [在途数, 完成数]


class _费用拒(Exception):
    """库费用上限已到,本次 llm 调用被闸拒绝。"""


def _闸进(摘要):
    """放行返回 True;费用已到上限返回 False。N=1 时在途恒 0,等价于原「超限即停」。"""
    上限 = _库费用上限()
    with _费闸:
        st = _闸态.setdefault(id(摘要), [0, 0])
        while True:
            if _超费用(摘要):
                return False
            if 上限 <= 0 or st[0] == 0:
                break
            if st[1] > 0 and float(摘要.get("llm费用") or 0) + st[0] * (float(摘要.get("llm费用") or 0) / st[1]) < 上限:
                break
            _费闸.wait(1.0)
        st[0] += 1
        return True


def _闸出(摘要):
    with _费闸:
        st = _闸态.setdefault(id(摘要), [0, 0])
        st[0] -= 1
        st[1] += 1
        _费闸.notify_all()


def _装线程输出():
    with _摘要锁:
        if not isinstance(sys.stdout, _线程输出):
            sys.stdout = _线程输出(sys.stdout)


def _llm提取(pdf, 标题, 作者):
    """调 B 方案(子进程内部抽页/调网关),返回契约 dict;失败给 {"ok":False,"why"}。"""
    if _LLM is None:
        return {"ok": False, "why": "llm提取 模块不可用"}
    import io
    配 = 提取配置
    argv = [str(pdf), "--标题", 标题 or "", "--作者", 作者 or "", "--不核验",
            "--上限页", str(配.get("上限页") or 8), "--字上限", str(配.get("字上限") or 120000),
            "--最大调用", str(配.get("最大调用") or 4), "--最大费用", str(配.get("最大费用") or 1.0)]
    if 配.get("模型"):
        argv += ["--模型", str(配["模型"])]
    if 配.get("价"):
        argv += ["--价", str(配["价"])]
    buf = io.StringIO()
    _装线程输出()
    _线程输出.本地.buf = buf
    try:
        _LLM.主(argv)
    except SystemExit:
        pass
    finally:
        _线程输出.本地.buf = None
    lines = [x for x in buf.getvalue().splitlines() if x.strip().startswith("{")]
    if not lines:
        return {"ok": False, "why": "llm提取 无 JSON 输出"}
    try:
        return json.loads(lines[-1])
    except ValueError:
        return {"ok": False, "why": "llm提取 输出无法解析"}


_瞬时失败 = re.compile(r"HTTP\s*5\d\d|调用失败")


def _通讯缺(出L):
    """B 方案结果里通讯作者字段是 miss(原文里没取到)。身份不符不算。"""
    f = ((出L or {}).get("fields") or {}).get("corresponding_authors_extracted")
    return isinstance(f, dict) and bool(f.get("miss")) and f.get("miss") != "identity_mismatch"


def _库费用上限():
    try:
        return float(提取配置.get("库费用上限") if 提取配置.get("库费用上限") is not None else 5.0)
    except (TypeError, ValueError):
        return 5.0


def _超费用(摘要):
    上限 = _库费用上限()
    return 上限 > 0 and float(摘要.get("llm费用") or 0) >= 上限


def _记丢弃(摘要, 条目id, 标题, 出L, 路, 次=1):
    """quote丢弃 只经此处累加(调用方持 _摘要锁):计数与逐条清单同进,停库才抽查得到。
    回本次记下的清单行。"""
    数 = int(出L.get("drops") or 0)
    细 = list(出L.get("drop_detail") or [])[:数]
    细 += [{"why": "提取结果未带明细"}] * (数 - len(细))
    行们 = [dict(d, 条目=条目id, 标题=(标题 or "")[:90], 页=出L.get("pages"), 路=路, 次=次, 采用=True) for d in 细]
    摘要["quote丢弃"] += 数
    摘要.setdefault("_丢弃", []).extend(行们)
    return 行们


def _llm带重试(pdf, 标题, 作者, 摘要, 日志, 条目id=""):
    """调 B 方案;两种情形各重试 1 次(全程至多 1 次重试),调用数与费用都计入摘要:
    ① 网关瞬时失败(HTTP 5xx/调用失败);② 通讯作者 miss 且原文有明确通讯标记(出L.通讯标记)。
    ②重试得值则用重试结果整体;重试前先看库费用上限。"""
    账 = []    # 每次成功调用的 (结果, 丢弃行);没被采用的那次照旧计数,清单里标 采用=False
    def 一次(首=False):
        if not _闸进(摘要):
            if 首:
                raise _费用拒()
            return None
        try:
            r = _llm提取(pdf, 标题, 作者)
            with _摘要锁:
                摘要["外部调用数"] += 1
                if r.get("ok"):
                    摘要["llm调用"] += 1
                    账.append((r, _记丢弃(摘要, 条目id, 标题, r, "逐篇", len(账) + 1)))
                try:
                    摘要["llm费用"] = round(float(摘要["llm费用"]) + float(r.get("cost") or 0), 6)
                except (TypeError, ValueError):
                    pass
        finally:
            _闸出(摘要)   # 费用记账之后才放闸,等待者看到的已花费用是准的
        return r
    r = 一次(True)
    if not r.get("ok") and _瞬时失败.search(str(r.get("why") or "")) and not _超费用(摘要):
        日志("      网关瞬时失败,重试 1 次:%s" % str(r.get("why"))[:60])
        with _摘要锁:
            摘要["网关重试"] = 摘要.get("网关重试", 0) + 1
        r = 一次() or r
    elif r.get("ok") and _通讯缺(r) and r.get("通讯标记") and not _超费用(摘要):
        with _摘要锁:
            摘要["通讯重试"]["试"] += 1
        日志("      通讯 miss 但原文有通讯标记,重试 1 次")
        r2 = 一次() or {}
        if r2.get("ok") and not _通讯缺(r2):
            with _摘要锁:
                摘要["通讯重试"]["得"] += 1
            r = r2
    for 果, 行们 in 账:
        if 果 is not r:
            for 行 in 行们:
                行["采用"] = False
    return r


def 身份核验(pdf, 标题, 作者们):
    """原文身份核验:标题与作者都要在 PDF 前两页命中(用 全文核验 卡,只读)。
    标题过、页数过、作者没中时:库内拼音缩写作者对前两页中文署名(拼音署名),用对出的中文名重跑 全文核验 由它判。"""
    if _LLM is None:
        return {"passed": False, "why": ["llm提取 模块不可用,无法核验"]}
    作者们 = [a for a in (作者们 or []) if a]
    r = _LLM.核验(pdf, 标题, ",".join(作者们[:4]))
    raw = r.get("raw") or {}
    if r.get("passed") or not (raw.get("title") and raw.get("pages")) or raw.get("author") or _拼音 is None:
        return r
    页 = _LLM.取页(pdf, 2)
    文字 = "\n".join(x.get("text") or "" for x in (页.get("pages") or [])) if 页.get("ok") else ""
    对 = _拼音.对(作者们, 文字) if 文字 else None
    if not 对:
        return r
    r2 = _LLM.核验(pdf, 标题, ",".join(对["中文名"][:4]))
    r2["why"] = ["拼音缩写对中文署名:" + ",".join("%s→%s" % x for x in 对["对照"])] + list(r2.get("why") or [])
    r2["拼音对中文"] = 对["对照"]
    return r2

# —— 第一可信源(与 可信源规范.md D 段 + 维护者对齐;窄而明确,不用 来源审计 的近似词表) ——
第一 = {
    "corresponding_authors_extracted": {"pdf_extract", "publisher_pdf", "elsevier", "publisher_web"},
    "grant_codes": {"pdf_extract", "publisher_pdf", "elsevier"},
    "authorships": {"pdf_extract", "publisher_pdf", "elsevier"},
    "affiliations_unique": {"pdf_extract", "publisher_pdf", "elsevier"},
    "keywords_author": {"pdf_extract", "publisher_pdf", "elsevier"},
    "abstract": {"elsevier", "publisher_web", "publisher_pdf", "pdf_extract"},
}
降级源 = {"s2", "scopus", "openalex", "crossref", "gs", "serper"}


def 等级(f, src):
    """'第一' / '降级' / 'manual' / '无'。规范未定第一的字段按表判,表里没有一律算降级。"""
    t = (src or "").strip().lower()
    if not t:
        return "无"
    if t in ("manual", "人工"):
        return "manual"
    return "第一" if t in 第一.get(f, set()) else "降级"


def 是人工值(条目, f):
    """人工值判据(与 编辑.py 一致):attrs.x__prov[字段].src == "人工"(兼容旧 manual)。"""
    a = (条目.get("attrs") or {})
    prov = a.get("x__prov") if isinstance(a.get("x__prov"), dict) else {}
    pe = prov.get(f) or prov.get(字段键(条目, f))
    return isinstance(pe, dict) and (pe.get("src") or "") in ("人工", "manual")


def 记人工差异(条目, f, 自动值, 来源="补全原文"):
    """遇人工值跳过时,若自动值与库内值不同,在 edits 记 {by,why:"自动值与人工不同",字段,自动值};
    同字段同自动值不重复记。返回是否新记。"""
    旧 = (条目.get("attrs") or {}).get(字段键(条目, f))
    if not 有值(自动值) or 同值(旧, 自动值):
        return False
    ed = 条目.setdefault("edits", [])
    for x in ed[-20:]:
        if isinstance(x, dict) and x.get("why") == "自动值与人工不同" and x.get("字段") == f and x.get("自动值") == 自动值:
            return False
    ed.append({"at": str(今()), "by": 来源, "why": "自动值与人工不同", "字段": f, "自动值": 自动值})
    return True


# —— 字段卡名(调外部命令用) ——
卡 = {"authorships": "署名", "affiliations_unique": "署名", "corresponding_authors_extracted": "署名",
     "grant_codes": "基金号", "keywords_author": "关键词", "abstract": "摘要"}


def 今():
    return datetime.date.today()


# ————————————— 调用层 —————————————
def _解析输出(stdout):
    """从工具 stdout 里取最后一个能 json.loads 的对象。

    别依赖对方输出干净:署名卡曾把 PyMuPDF 的 warning 打到 stdout 首行,
    按「首行就是 JSON」解析必失败。这里先逐行从后往前试,再按括号配平找
    最后一个完整对象;返回 (对象或 None, 是否被非 JSON 行污染)。
    """
    s = stdout or ""
    body = [l.strip() for l in s.splitlines() if l.strip()]
    d = None
    行号 = -1
    for i in range(len(body) - 1, -1, -1):
        try:
            d = json.loads(body[i])
        except ValueError:
            continue
        if not isinstance(d, (dict, list)):    # 多行美化 JSON 的末行 "md" 本身也是合法 JSON,不是结果
            d = None
            continue
        行号 = i
        break
    if d is None and s.strip():
        try:
            d = json.loads(s)
            if isinstance(d, (dict, list)):
                return d, False
            d = None
        except ValueError:
            d = None
    if d is not None:
        return d, (行号 != len(body) - 1 or 行号 > 0)
    # 多行美化 JSON 前有横幅/warning 行:找某个行首的 { 或 [ ,从那里一直解析到结尾刚好用完(取最靠前=最外层)
    pos = 0
    for l in s.splitlines(True):
        if l[:1] in "{[":
            try:
                obj, 止 = json.JSONDecoder().raw_decode(s[pos:])
                if isinstance(obj, (dict, list)) and not s[pos + 止:].strip():
                    return obj, pos > 0
            except ValueError:
                pass
        pos += len(l)
    # 多行 JSON:从末尾往前找能配平的最外层对象
    end = len(s)
    while end > 0:
        i = s.rfind("{", 0, end)
        if i < 0:
            break
        depth, j, ins, esc = 0, i, False, False
        while j < len(s):
            ch = s[j]
            if ins:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    ins = False
            elif ch == '"':
                ins = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(s[i:j + 1]), (i > 0)
                    except ValueError:
                        break
            j += 1
        end = i
    return None, bool(body) and not body[-1].startswith("{")


def 跑fn(卡名, 参数, 超时=180, 函数=None):
    """调 `zlk-ext <卡名> <函数> <参数…>`;函数缺省=卡名(单函数卡)。
    多参数传 list。返回 (JSON 或 None, rc, stderr, 诊)。
    诊={"污染": stdout 里 JSON 之外还有别的行(如 warning),"首行": 第一行前 160 字}"""
    env = dict(os.environ)
    函 = 函数 or 卡名
    尾 = list(参数) if isinstance(参数, (list, tuple)) else [参数]
    try:
        r = subprocess.run(["zlk-ext", 卡名, 函] + [str(x) for x in 尾], capture_output=True, text=True, timeout=超时, env=env)
    except subprocess.TimeoutExpired:
        return None, 124, "超时 %ds" % 超时, {"污染": False, "首行": "", "超时": True}
    d, 污染 = _解析输出(r.stdout)
    首行 = next((l.strip() for l in (r.stdout or "").splitlines() if l.strip()), "")[:160]
    return d, r.returncode, (r.stderr or ""), {"污染": bool(污染), "首行": 首行}


审计缓存 = {"路径": "", "索引": {}, "载入时间": "", "错误": ""}


def 载审计(路径=""):
    """载外部下载器节点的缓存身份审计清单(只读)。清单结构见 外部下载器/框架/缓存身份审计.py 输出。
    返回 {doi: {"类": 错配|同篇异版|坏件|残件|无PDF|无法判定, "处": [...]

    , "印的DOI": ...}};文件不存在返回空表(不报错,只记原因)。"""
    if 审计缓存["索引"] and 审计缓存["路径"] == 路径:
        return 审计缓存["索引"]
    索引, 错 = {}, ""
    if not 路径:
        错 = "未给 --审计清单,不做缓存身份拦截"
    elif not Path(路径).is_file():
        错 = "审计清单不存在:%s" % 路径
    else:
        try:
            d = json.loads(Path(路径).read_text(encoding="utf-8"))
            for k in ("错配", "同篇异版", "坏件", "残件", "无PDF", "无法判定"):
                for r in d.get(k + "清单") or []:
                    doi = str(r.get("doi") or "").strip().lower()
                    if not doi:
                        continue
                    项 = 索引.setdefault(doi, {"类": k, "处": [], "印的DOI": []})
                    # 严重程度优先:错配 > 坏件 > 残件 > 无PDF > 同篇异版
                    序 = {"错配": 0, "坏件": 1, "残件": 2, "无PDF": 3, "同篇异版": 4, "无法判定": 5}
                    if 序.get(k, 9) < 序.get(项["类"], 9):
                        项["类"] = k
                    项["处"].append(r.get("store") or "")
                    pd = r.get("printed_doi") or (r.get("foreign_doi") or [None])[0]
                    if pd:
                        项["印的DOI"].append(pd)
            错 = "" if 索引 else "审计清单里没有可识别的条目"
        except (ValueError, OSError) as e:
            错 = "审计清单读不动:%s" % e
    审计缓存.update({"路径": 路径, "索引": 索引, "载入时间": str(今()), "错误": 错})
    return 索引


def 审计判定(doi):
    if not doi:
        return None
    return 审计缓存["索引"].get(str(doi).strip().lower())


# 判为「缓存件不可作提取源」的类;这些必须用新下的好件
须新件 = ("错配", "坏件", "残件", "无PDF")
缓存源 = ("论文库", "n150库", "OSS中转", "课题库", "论文库:n150", "缓存")


def 原文目录(名):
    """取原文的下载目录:$ZLK_DATA/补全原文/tmp/<名清洗>(名=DOI,或无 DOI 时的条目 id)。上传原文.补存 按同一规则找。"""
    根 = Path(os.environ.get("ZLK_DATA") or (Path.home() / ".local" / "share" / "ling")) / "补全原文" / "tmp"
    return 根 / re.sub(r"[^A-Za-z0-9._-]", "_", str(名))[:120]


def 取原文(doi, 标题="", 题名模式=False, 作者="", 目录名=""):
    """下载原文到 $ZLK_DATA 下的临时目录。返回 dict:
       {ok, file, format, source, cache_rejected, why}
       题名模式:无 DOI 时把标题当输入交 外部下载器(它自己按题名解析,带 title=/authors=)。"""
    if not doi and not (题名模式 and 标题):
        return {"ok": False, "why": "无 DOI,无法取原文"}
    输入 = 标题 if (题名模式 and not doi) else doi
    目录 = 原文目录(目录名 or 输入)
    目录.mkdir(parents=True, exist_ok=True)
    # out= 对下载主线不生效(主线落回 cwd),故把子进程 cwd 定在这里,并回读绝对路径
    env0 = dict(os.environ)
    try:
        with _下载闸:
            命令 = ["zlk-ext", "外部下载器", "外部下载器", 输入, "out=%s" % 目录]
            if 题名模式 and not doi:
                命令 += ["title=%s" % 标题] + (["authors=%s" % 作者] if 作者 else [])
            r = subprocess.run(命令, capture_output=True,
                               text=True, timeout=240, env=env0, cwd=str(目录))
    except subprocess.TimeoutExpired:
        r = None
    d, rc, err = None, (0 if r is not None else 124), (getattr(r, "stderr", "") or "超时")
    if r is not None:
        for line in reversed((r.stdout or "").splitlines()):
            if line.strip().startswith("{"):
                try:
                    d = json.loads(line.strip())
                    break
                except ValueError:
                    continue
    拒 = None
    for line in err.splitlines():
        if line.startswith("cache_rejected"):
            try:
                拒 = json.loads(line.split(" ", 1)[1])
            except (ValueError, IndexError):
                拒 = {"raw": line[:200]}
    出 = {"ok": False, "doi": doi, "cache_rejected": 拒}
    if 题名模式 and not doi:
        出["按题名"] = True
    f0 = (d or {}).get("file")
    if f0 and not Path(f0).is_absolute():
        f0 = str(目录 / f0)
    if d and d.get("ok") and f0 and Path(f0).is_file():
        f = Path(f0)
        出.update({"ok": True, "file": str(f), "format": f.suffix.lower().lstrip("."),
                   "source": d.get("source") or d.get("node") or "", "bytes": f.stat().st_size})
    else:
        出["why"] = (d or {}).get("why") or (d or {}).get("miss") or ("rc=%s %s" % (rc, (err or "")[-160:]))
    return 出


def 提取一路(文件, 格式=""):
    """对一份原文文件跑四张字段卡,返回 {规范字段名: {"值":…} | {"miss":…, "prov":…, "格式", "污染"}}。
    miss 里带上原文格式与 stdout 是否被污染,供缺漏原因分类。"""
    出 = {}
    格式 = (格式 or Path(文件).suffix.lstrip(".") or "").lower()
    d, rc, err, 诊 = 跑fn("署名", 文件, 90)
    v = (d or {}).get("value") or {}
    for k in ("authorships", "affiliations_unique", "corresponding_authors_extracted"):
        item = v.get(k) if isinstance(v, dict) else None
        if isinstance(item, dict) and "value" in item:
            出[k] = {"值": item["value"], "prov": item.get("prov") or (d or {}).get("prov")}
        elif isinstance(item, dict) and item.get("miss"):
            出[k] = {"miss": item["miss"], "why": item.get("why"), "prov": (d or {}).get("prov"),
                     "格式": 格式, "污染": 诊.get("污染")}
        else:
            出[k] = {"miss": "failed", "why": "署名 无该字段(%s)" % ((d or {}).get("why") or rc),
                     "prov": (d or {}).get("prov"), "格式": 格式, "污染": 诊.get("污染")}
    for 名, 键 in (("基金号", "grant_codes"), ("关键词", "keywords_author")):
        d, rc, err, 诊 = 跑fn(名, 文件, 90)
        if d and "value" in d and d.get("value") not in (None, "", []):
            出[键] = {"值": d["value"], "prov": d.get("prov")}
        else:
            出[键] = {"miss": (d or {}).get("miss") or "failed", "why": (d or {}).get("why") or ("rc=%s" % rc),
                     "prov": (d or {}).get("prov"), "格式": 格式, "污染": 诊.get("污染")}
    d, rc, err, 诊 = 跑fn("摘要", 文件, 90)
    v = ((d or {}).get("value") or {}) if isinstance(d, dict) else {}
    a = v.get("abstract") if isinstance(v, dict) else None
    if isinstance(a, dict) and a.get("value"):
        出["abstract"] = {"值": a["value"], "prov": a.get("prov") or d.get("prov"),
                          "abstract_source": (v.get("abstract_source") or {}).get("value")}
    else:
        出["abstract"] = {"miss": (d or {}).get("miss") or "failed", "why": (d or {}).get("why") or ("rc=%s" % rc),
                          "prov": (d or {}).get("prov"), "格式": 格式, "污染": 诊.get("污染")}
    return 出


def 归一pdf文本(文件):
    """把 PDF 抽出的文字还原成字段卡能吃的形态(只做形态还原,不改内容):
       - 大写标题被拆成 'a b s t r a c t' → 'Abstract'
       - Keywords 段每行一个词 → 逗号分隔
       - 作者行上标(单独一行的 'a,∗')并回上一行
    返回临时 txt 路径;失败返回 None。"""
    try:
        import fitz
    except ImportError:
        return None
    p = Path(文件)
    目录 = p.parent / ("归一-" + p.stem)
    目录.mkdir(exist_ok=True)
    出 = 目录 / "原文.txt"
    try:
        with fitz.open(str(p)) as doc:
            t = "\n".join(pg.get_text() for pg in doc)
    except Exception:
        return None
    # 字间空格标题还原
    def _还原(m):
        return re.sub(r"(?<=\w) (?=\w)", "", m.group(0))
    t = re.sub(r"(?:(?<![A-Za-z])[A-Za-z] ){2,}[A-Za-z](?![A-Za-z])", _还原, t)
    lines = t.split("\n")
    # 上标独立行并回上一行
    out = []
    for ln in lines:
        s = ln.strip()
        if out and re.fullmatch(r"[a-z](?:[,;]\s*[a-z])*\s*[,;]?\s*[*∗✉⊠]?", s) and len(s) <= 12:
            out[-1] = out[-1].rstrip() + " " + s
        else:
            out.append(ln)
    lines = out
    # 标题词恢复大小写 + 关键词段并成一行
    out, i = [], 0
    while i < len(lines):
        ln = lines[i]
        if re.fullmatch(r"(?i)\s*abstract\s*", ln):
            out.append("Abstract")
            i += 1
            continue
        if re.match(r"(?i)^\s*keywords?\s*:", ln) and not ln.split(":", 1)[1].strip():
            out.append("Keywords:")
            i += 1
            词们 = []
            while i < len(lines) and lines[i].strip() and not re.match(r"(?i)^\s*(abstract|1\.|I\.|a r t i c l e)", lines[i]):
                词们.append(lines[i].strip())
                i += 1
            if len(词们) >= 2 and not any(re.search(r"[,;；，]", k) for k in 词们):
                out.append(", ".join(词们))
            else:
                out.extend(词们)
            continue
        out.append(ln)
        i += 1
    出.write_text("\n".join(out), encoding="utf-8")
    return str(出)


# ————————————— 选对象 —————————————
def 有值(v):
    return v not in (None, "", [], {})


def 取标记(条目):
    note = ((条目.get("source") or {}).get("note") or "")
    m = re.search(标记词 + r"@(\d{4}-\d{2}-\d{2})", note)
    return m.group(1) if m else ""


def 未过期(条目, 天=重试天数):
    s = 取标记(条目)
    if not s:
        return False
    try:
        return (今() - datetime.date.fromisoformat(s)).days < 天
    except ValueError:
        return False


def 字段键(条目, 规范名):
    """规范字段名 → 条目 attrs 里的实际键。优先条目已有的键,否则 x_ 前缀(abstract 无前缀)。"""
    a = 条目.get("attrs") or {}
    if 规范名 == "grant_codes":
        return "grant_codes" if "grant_codes" in a else "x_grant_codes"          # 查库(基金号.py)只读它;x_grants/x_openalex_grants 是带资助方的另一份,不顶替
    for k in a:
        if k == "x__prov":
            continue
        名, _ = A.规范名(k)
        if 名 == 规范名:
            return k
    if 规范名 in a:
        return 规范名
    return 规范名 if 规范名 in ("abstract",) else "x_" + 规范名


def 选(条目, 规范, 重补=False, 强制=False):
    """返回 (是否选中, 缺哪些字段[(规范名, 现状)])。强制=True 时已是第一可信源也算缺(评估/回填用)。"""
    if (条目.get("kind") or "") != "papers":
        return False, []
    缺 = []
    a = 条目.get("attrs") or {}
    prov = a.get("x__prov") if isinstance(a.get("x__prov"), dict) else {}
    for f in 内容字段:
        k = 字段键(条目, f)
        旧 = a.get(k)
        pe = prov.get(f) or prov.get(k)
        src = (pe or {}).get("src") if isinstance(pe, dict) else ""
        if 有值(旧):
            if 等级(f, src) == "第一" and not 强制:
                continue
            缺.append((f, "有值·%s" % (src or "无来源")))
        else:
            缺.append((f, "%s" % ("缺" if not (isinstance(pe, dict) and pe.get("miss")) else "查过无")))
    if not 缺:
        return False, []
    if not 重补 and 未过期(条目):
        return False, []
    return True, 缺


# ————————————— 两路合并 —————————————
_是 = {"是": True, "否": False, "true": True, "false": False, "yes": True, "no": False}


def _布尔化(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in _是:
        return _是[v.strip().lower()]
    return v


def 同值(x, y):
    bx, by = _布尔化(x), _布尔化(y)
    if isinstance(bx, bool) and isinstance(by, bool):
        return bx == by
    try:
        return json.dumps(x, ensure_ascii=False, sort_keys=True) == json.dumps(y, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return x == y


_单位词 = re.compile(r"universit|laborator|school|institut|college|department|academy|cent(er|re)|china|"
                   r"road|street|city|province|\d{5,}", re.I)


def _题名质量(值):
    """署名 md 路的质量门槛:作者名至少两词、且不像单位串;otherwise 视为不可用。"""
    if not isinstance(值, list) or len(值) < 1:
        return False
    好 = []
    for x in 值:
        名 = x.get("name") if isinstance(x, dict) else str(x)
        名 = (名 or "").strip()
        if len(名.split()) < 2 or _单位词.search(名):
            continue
        好.append(x)
    return 好


清单字段 = {"grant_codes", "keywords_author", "affiliations_unique"}


def _值键(f, v):
    """并集去重键:基金号/关键词/单位都按「字母数字全去符号」归一,
    这样 'meta- learning' 与 'metalearning'、'2022YFD2001200' 与 '2022yfd2001200' 算同一个。"""
    return _降(str(v))


def _逐人并集(路们):
    """署名逐人并集:取作者多的一路为骨架,另一路按 同一人 配对后并单位/邮箱,姓名全名优先。
    返回 (值, from表, 说明列表)。"""
    组 = [(n, x["值"]) for n, x in ((n, r.get("authorships")) for n, r in 路们)
         if isinstance(x, dict) and 有值(x.get("值"))]
    if not 组:
        return None, {}, []
    组.sort(key=lambda t: -len(t[1]))
    骨名, 骨 = 组[0]
    出 = []
    for a in 骨:
        名 = a.get("name") if isinstance(a, dict) else str(a)
        项 = {"name": 名, "affiliations": list((a or {}).get("affiliations") or []) if isinstance(a, dict) else [],
              "emails": list((a or {}).get("emails") or []) if isinstance(a, dict) else []}
        来 = [骨名]
        for 别名, 别 in 组[1:]:
            for b in 别:
                bn = b.get("name") if isinstance(b, dict) else str(b)
                if not 同一人(名, bn):
                    continue
                来.append(别名)
                if (not _全名(项["name"])) and _全名(bn):
                    项["name"] = bn
                for k in ("affiliations", "emails"):
                    已有 = {_降(x) for x in 项[k]}
                    for x in ((b or {}).get(k) or []):
                        if _降(x) not in 已有:
                            项[k].append(x)
                            已有.add(_降(x))
                break
        出.append(项)
    名表 = {}
    for 项 in 出:
        来 = [n for n, 值 in 组 if any(同一人(项["name"], (a.get("name") if isinstance(a, dict) else str(a)))
                                      for a in 值)]
        名表[项["name"]] = "both" if len(set(来)) > 1 else 来[0]
    return 出, 名表, []


def 合并两路(路们, 字段们):
    """分层取并集(维护者):
       ① 有出版商 XML → XML 值直接作第一源;
       ② 否则 PDF 与 MD 两路都跑:清单型(基金号/关键词/单位)取并集,每值带 from=pdf/md/both;
          署名逐人并集(全名优先,单位/邮箱互相补);单值型(通讯作者、摘要)两路不同 → 待人工;
       ③ 两路都没有 → 无(由写缺标待原文)。
       返回 {字段: {"决定", "值", "prov", "待人工", "两边", "paths", "from", "增益"}}"""
    出 = {}
    路名 = [名 for 名, _ in 路们]
    for f in 字段们:
        有 = [(名, r[f]) for 名, r in 路们 if isinstance(r.get(f), dict)]
        # ① XML 优先
        xml项 = next((x for 名, x in 有 if 名 == "xml" and 有值(x.get("值"))), None)
        if xml项:
            p = dict(xml项.get("prov") or {})
            p["paths"] = ["xml"]
            p["note"] = ((p.get("note") or "") + "; 出版商 XML 为第一源").strip("; ")
            出[f] = {"决定": "用", "值": xml项["值"], "prov": p, "待人工": False, "路": "xml",
                     "paths": ["xml"], "from": {}}
            continue
        值们 = [(名, x) for 名, x in 有 if 有值(x.get("值"))]
        if f == "authorships" and 值们:
            值, from表, _说 = _逐人并集([(n, r) for n, r in 路们])
            if 值:
                p = dict(值们[0][1].get("prov") or {})
                p["paths"] = [n for n, _ in 值们]
                p["from"] = from表
                p["note"] = ((p.get("note") or "") + "; 署名两路并集(单位/邮箱互相补)").strip("; ")
                出[f] = {"决定": "用", "值": 值, "prov": p, "待人工": False,
                         "路": "+".join(n for n, _ in 值们), "paths": p["paths"], "from": from表}
                continue
        if f in 清单字段 and 值们:
            序, 表, from表 = [], {}, {}
            for 名, x in 值们:
                for v in (x["值"] if isinstance(x["值"], list) else [x["值"]]):
                    k = _值键(f, v)
                    if not k:
                        continue
                    if k not in 表:
                        表[k] = v
                        序.append(k)
                        from表[k] = 名
                    elif from表.get(k) != 名:
                        from表[k] = "both"
            if 序:
                值 = [表[k] for k in 序]
                p = dict(值们[0][1].get("prov") or {})
                p["paths"] = [n for n, _ in 值们]
                p["from"] = {表[k]: from表[k] for k in 序}
                仅 = sum(1 for k in 序 if from表[k] != "both")
                p["note"] = ((p.get("note") or "") + "; %s 两路并集(单路独有 %d 个)" % (f, 仅)).strip("; ")
                出[f] = {"决定": "用", "值": 值, "prov": p, "待人工": False,
                         "路": "+".join(n for n, _ in 值们), "paths": p["paths"], "from": p["from"],
                         "增益": {"并集": len(序), "两路都有": sum(1 for k in 序 if from表[k] == "both"),
                                 "仅单路": 仅,
                                 "各路": {n: len({_值键(f, v) for v in (x["值"] if isinstance(x["值"], list) else [x["值"]])})
                                         for n, x in 值们}}}
                continue
        if len({json.dumps(x["值"], ensure_ascii=False, sort_keys=True) for _, x in 值们}) > 1:
            # 单值字段:先用语义比较(断字/连字/缩写/前缀)判等,真不同才待人工
            首名, 首项 = 值们[0]
            同 = all(比对(f, 首项["值"], x["值"])[0] == "一致" for _, x in 值们[1:])
            if 同:
                更 = max(值们, key=lambda t: len(str(t[1]["值"])))
                p2 = dict(更[1].get("prov") or {})
                p2["paths"] = [n for n, _ in 值们]
                p2["from"] = {}
                p2["note"] = ((p2.get("note") or "") + "; 两路语义一致(%s),取较长一路" % (
                    "断字/截断差异" if f == "abstract" else "写法差异")).strip("; ")
                出[f] = {"决定": "用", "值": 更[1]["值"], "prov": p2, "待人工": False, "路": 更[0],
                         "paths": p2["paths"], "from": {}}
                continue
            出[f] = {"决定": "待人工", "待人工": True,
                     "两边": [{"路": 名, "值": x.get("值"), "prov": x.get("prov")} for 名, x in 值们]}
            continue
        if 值们:
            名, x = 值们[0]
            p = dict(x.get("prov") or {})
            if 名 != "pdf":
                p["note"] = ((p.get("note") or "") + "; 由 %s 路提取" % 名).strip("; ")
            elif len(值们) == 1 and any(名2 != "pdf" and r.get(f, {}).get("miss") for 名2, r in 路们):
                p["note"] = ((p.get("note") or "") + "; md 路无此项,单路为准").strip("; ")
            p["paths"] = [n for n, _ in 值们]
            出[f] = {"决定": "用", "值": x["值"], "prov": p, "待人工": False, "路": 名,
                     "paths": p["paths"], "from": {}}
            continue
        miss们 = [(名, x) for 名, x in 有 if x.get("miss")]
        if miss们:
            名, x = miss们[0]
            出[f] = {"决定": "无", "miss": x.get("miss"), "why": x.get("why"), "prov": x.get("prov"),
                     "格式": x.get("格式"), "污染": x.get("污染"), "待人工": False}
        else:
            出[f] = {"决定": "无", "miss": "failed", "why": "两路都没有该字段输出", "待人工": False}
    return 出


# ————————————— 写入 —————————————
def _全名(名):
    """像全名:至少两段、每段不止一个字母。'Ke Chen' 是,'K. Chen' 不是。"""
    w = [x.strip(".,") for x in re.split(r"\s+", (名 or "").strip()) if x.strip(".,")]
    return len(w) >= 2 and all(len(x) > 1 for x in w)


def _署名项(值):
    """规范成 [{"name","affiliations","emails"}];不是这形态返回 None。"""
    if not isinstance(值, list) or not 值:
        return None
    出 = []
    for x in 值:
        if not isinstance(x, dict) or not x.get("name"):
            return None
        出.append({"name": str(x["name"]), "affiliations": list(x.get("affiliations") or []),
                   "emails": list(x.get("emails") or [])})
    return 出


def 保护姓名(旧名单, 新名单):
    """新提取的作者名若只是库内全名的缩写形态(K. Chen vs Ke Chen),不覆盖全名;
    视为同一人,只允许补充其余信息。返回 (新名单, 说明列表)。"""
    旧名 = [str(x.get("name") if isinstance(x, dict) else x) for x in (旧名单 or [])]
    出, 说明 = [], []
    for x in (新名单 or []):
        名 = str(x.get("name") if isinstance(x, dict) else x)
        替 = ""
        if not _全名(名):
            for o in 旧名:
                if _全名(o) and 同一人(o, 名):
                    替 = o
                    break
        if 替:
            说明.append("缩写 %s 不覆盖库内全名 %s" % (名, 替))
            名 = 替
        if isinstance(x, dict):
            y = dict(x)
            y["name"] = 名
            出.append(y)
        else:
            出.append(名)
    return 出, 说明


def 合并署名(旧, 新):
    """库值 + 新提取合成一份:全名优先、空单位/邮箱用新值补;人数不同返回 None。
    返回 (合并值, 说明列表) 或 None。"""
    o, n = _署名项(旧), _署名项(新)
    if not o or not n or len(o) != len(n):
        return None
    用 = [False] * len(n)
    合并, 说明 = [], []
    for a in o:
        命中 = next((j for j, b in enumerate(n) if not 用[j] and 同一人(a["name"], b["name"])), None)
        if 命中 is None:
            return None
        用[命中] = True
        b = n[命中]
        项 = {"name": a["name"], "affiliations": list(a["affiliations"]), "emails": list(a["emails"])}
        if (not _全名(a["name"])) and _全名(b["name"]):
            项["name"] = b["name"]
            说明.append("署名升级:%s→%s" % (a["name"], b["name"]))
        elif a["name"] != b["name"]:
            说明.append("保留库内全名 %s(新提取 %s)" % (a["name"], b["name"]))
        if not 项["affiliations"] and b["affiliations"]:
            项["affiliations"] = list(b["affiliations"])
            说明.append("%s 补单位" % 项["name"])
        if not 项["emails"] and b["emails"]:
            项["emails"] = list(b["emails"])
            说明.append("%s 补邮箱" % 项["name"])
        合并.append(项)
    return 合并, 说明


def _名键(名):
    return " ".join(re.findall(r"[a-z0-9\u4e00-\u9fff]+", (名 or "").lower()))


def 补单位(旧署名, 新署名):
    """旧署名里单位为空的作者,若新署名中有「姓名归一后完全相同」的唯一一人且带单位,就补上。
    不改姓名/顺序/邮箱,不动已有单位;缩写≠全名、任一边同名重复都不补。
    返回 (新署名, 补人数, 说明列表);无可补则原样返回 (旧署名, 0, [])。"""
    o, n = _署名项(旧署名), _署名项(新署名)
    if not o or not n:
        return 旧署名, 0, []
    计 = {}
    for x in n:
        计[_名键(x["name"])] = 计.get(_名键(x["name"]), 0) + 1
    旧计 = {}
    for x in o:
        旧计[_名键(x["name"])] = 旧计.get(_名键(x["name"]), 0) + 1
    出, 数, 说明 = [], 0, []
    for orig, a in zip(旧署名, o):
        k = _名键(a["name"])
        y = dict(orig)
        if k and not a["affiliations"] and 旧计[k] == 1 and 计.get(k) == 1:
            b = next(x for x in n if _名键(x["name"]) == k)
            if b["affiliations"]:
                y["affiliations"] = list(b["affiliations"])
                数 += 1
                说明.append("%s 补单位" % a["name"])
        出.append(y)
    return (出, 数, 说明) if 数 else (旧署名, 0, [])


def _清单并集(旧, 新, f):
    """清单型字段(基金号/单位/邮箱)把库内旧值与 B 方案新值取并集,旧的在前。
    返回 (并集值, 新增条数, 标记表)。只对简单字符串清单或 {code/email} 清单生效。"""
    def 归一(x):
        if isinstance(x, str) and f == "affiliations_unique":
            return _单位键(x)
        if isinstance(x, str):
            return re.sub(r"[\s\-\u2010-\u2014_]", "", x).upper()
        if isinstance(x, dict):
            return 归一(x.get("code") or x.get("email") or x.get("name") or json.dumps(x, ensure_ascii=False))
        return json.dumps(x, ensure_ascii=False)
    出 = list(旧) if isinstance(旧, list) else []
    有 = {归一(x) for x in 出}
    加 = 0
    for x in (新 or []):
        k = 归一(x)
        if k and k not in 有:
            出.append(x)
            有.add(k)
            加 += 1
    return 出, 加


def 归一编号(新值):
    """基金号等编号清单入库前 NFKC 归一(全角数字/字母→半角)、去首尾空白、保序去重。"""
    if not isinstance(新值, list):
        return 新值
    出 = []
    for c in 新值:
        if isinstance(c, str):
            c = G.规整(c)
        if isinstance(c, str) and _像页码或无号(c):
            continue
        if c not in 出 and c not in ("", None):
            出.append(c)
    return 出


_页码样 = re.compile(r"^\d+\s*[–—]\s*\d+$|^(?:pp?|pages?)\.?\s*\d+", re.I)   # 普通连字符的 2019-1234 可能是真编号,不删


def _像页码或无号(c):
    """不是编号:页码范围(p.268–285 / 268–285 / pp.1-9)、不含数字的串。"""
    c = c.strip()
    if not re.search(r"\d", c):
        return True
    if len(c) > 40 or len(c.split()) > 5:      # 长句不是编号
        return True
    return bool(_页码样.match(c)) and not re.search(r"[A-Za-z]{2,}\d|\d[A-Za-z]{2,}", c)


# ————————————— 入库前清洗:通讯名 / 单位串 —————————————
_邮箱串 = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_通讯前缀 = re.compile(
    r"(?i)\b(?:e-?mail|corresponding\s+authors?|correspondence(?:\s+to)?|affiliations?\s+of|"
    r"(?:author\s+)?to\s+whom\s+correspondence\s+(?:should\s+be\s+)?addressed)\b\s*[:：]?")
_非名词 = {"university", "department", "institute", "school", "college", "laboratory", "lab", "of", "the", "for",
          "affiliation", "affiliations", "author", "authors", "corresponding", "email", "e-mail", "address",
          "tel", "fax", "key", "state", "centre", "center", "hospital", "china", "usa", "email:", "and", "at"}
_上标 = "⁰¹²³⁴⁵⁶⁷⁸⁹*†‡§¶#⁎∗"


def _清一名(t):
    """一个通讯名串 → 干净人名;不是人名(残片/机构/单词)返回 None。"""
    import unicodedata
    t = unicodedata.normalize("NFKC", str(t or ""))
    t = re.sub(r"\(.*$|\b[Ee]-?mail\b.*$|\S*@.*$", " ", t)      # 人名后面跟的括号/邮箱(含被截断的残片)整段截掉,保住前面的人名
    t = _邮箱串.sub(" ", t)
    t = _通讯前缀.sub(" ", t)
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t)
    t = re.sub(r"[¹²³⁰-⁹*†‡§¶#⁎∗]", " ", t)
    t = re.sub(r"(?<=[A-Za-z])\d+(?=\s|$)", "", t)           # 姓名尾巴的上标数字
    t = re.sub(r"[\s,;:.\-–—]+$|^[\s,;:.\-–—]+", "", t.strip())
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"(?<=[一-鿿])\s+(?=[一-鿿])", "", t)        # 中文姓名被排版拆开('张 三')合回
    if not t:
        return None
    if re.fullmatch(r"[一-鿿·]{2,6}", t):
        return t
    w = t.split(" ")
    if not (2 <= len(w) <= 5):
        return None
    for x in w:
        if x.lower().strip(".,") in _非名词 or not re.fullmatch(r"[^\W\d_][\w.'’\-]*", x):
            return None
    return t


def 清通讯名(串):
    """一个通讯名原串 → 干净人名列表(可拆出多人);全是残片则为空。"""
    出 = []
    for part in re.split(r"[;；]|\band\b|&", str(串 or "")):
        n = _清一名(part)
        if n and n not in 出:
            出.append(n)
    return 出


def 清通讯清单(值, 作者们=None, 严=True):
    """通讯名清单入库前清洗。严=True(新值):清完的名字必须是作者名单里的人(名单为空则无法核,放过);
    严=False(旧值):只剥邮箱/前缀/残片,不按名单删。返回 (清单, 丢弃[(原串, 原因)])。"""
    if not isinstance(值, list):
        return 值, []
    出, 丢 = [], []
    for x in 值:
        d = isinstance(x, dict)
        原 = str(x.get("name") if d else x)
        名们 = 清通讯名(原)
        if not 名们:
            丢.append((原, "不是人名(邮箱/前缀/残片)"))
            continue
        for n in 名们:
            if 严 and 作者们 and not any(同一人(n, a) for a in 作者们):
                丢.append((原, "非作者名单中人:%s" % n))
                continue
            项 = dict(x, name=n) if d else n
            if (n if not d else 项["name"]) not in [(i.get("name") if isinstance(i, dict) else i) for i in 出]:
                出.append(项)
    return 出, 丢


def _单位键(u):
    import unicodedata
    t = unicodedata.normalize("NFKC", str(u or "")).lower()
    t = re.sub(r"^\W*the\s+", "", t.strip())
    return re.sub(r"[\W_]+", "", t)


def 拆单位(串):
    """一个合并的单位串 → 单位列表:按分号、上标数字/行首序号 '1 Dept…; 2 Dept…' 拆;不确定的不拆。"""
    import unicodedata
    t = unicodedata.normalize("NFKC", str(串 or "")) if not re.search(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]|[一-鿿]", str(串 or "")) else str(串)   # 含中文/上标时不改字形(全角标点保留)
    t = re.sub(r",?\s*(?:and\s+)?(?:(?:she|he)\s+(?:is\s+)?)?also\s+(?:with|at)\s+(?:the\s+)?", ";", t)   # 'X, also with the Y'
    部 = re.split(r"[;；]|(?<=\S)\s*[¹²³⁰-⁹]+\s*(?=[A-Z])", t)
    if len(部) == 1 and re.match(r"^\s*\(?\d{1,2}\)?[.)]?\s+[A-Z]", t):
        部 = re.split(r"\s+(?=\(?\d{1,2}\)?[.)]?\s+[A-Z][a-z])", t)    # '1 Dept A 2 Dept B'
    出 = []
    for u in 部:
        u = re.sub(r"^\s*[¹²³⁰-⁹]+\s*", "", u)
        u = re.sub(r"^\s*\(?\d{1,2}\)?[.)]?\s+(?=[A-Z])", "", u)
        u = re.sub(r"[\s,;.]+$", "", u.strip())
        if u:
            出.append(u)
    return 出


def 归一单位(清单):
    """单位清单:每项先拆分,再按归一键去重(大小写/标点/the 前缀相同才合,保留首个写法)。非清单原样返回。"""
    if not isinstance(清单, list):
        return 清单
    出, 有 = [], {}
    for x in 清单:
        for u in (拆单位(x) if isinstance(x, str) else [x]):
            k = _单位键(u) if isinstance(u, str) else json.dumps(u, ensure_ascii=False)
            if not k:
                continue
            if k not in 有:
                有[k] = len(出)
                出.append(u)
            elif isinstance(u, str) and isinstance(出[有[k]], str) and u.count(",") > 出[有[k]].count(","):
                出[有[k]] = u        # 同一单位多种写法:留标点更全(带逗号)的那个
    return 出


def 拆署名单位(署名):
    """新署名单:每位作者的 affiliations 同样拆分去重;其它字段不动。"""
    if not isinstance(署名, list):
        return 署名
    出 = []
    for x in 署名:
        if isinstance(x, dict) and isinstance(x.get("affiliations"), list):
            x = dict(x, affiliations=归一单位(x["affiliations"]))
        出.append(x)
    return 出


def _有引文(pe):
    """溯源里有 B 方案校验过的逐字原句。"""
    return isinstance(pe, dict) and pe.get("method") == "llm_quoted" and bool(pe.get("ev") or pe.get("quotes"))


def _作者名们(条目, 新作者们=None):
    a = 条目.get("attrs") or {}
    名 = []
    for src in (a.get(字段键(条目, "authorships")), 新作者们):
        for x in (src or []) if isinstance(src, list) else []:
            n = str(x.get("name") if isinstance(x, dict) else x or "")
            if n and n not in 名:
                名.append(n)
    return 名


def _沿用同人(a, b):
    """同一人,或首词、末词都相同(Dana K. Briscoe vs Dana Briscoe 这类中间名有无)。"""
    if 同一人(a, b):
        return True
    wa, wb = _词(a), _词(b)
    return len(wa) >= 2 and len(wb) >= 2 and wa[0] == wb[0] and wa[-1] == wb[-1]


def 保留旧单位(旧名单, 新名单):
    """升级署名时不降级:新作者的单位为空而库内同一人有单位 → 沿用旧单位(邮箱同理)。
    返回 (新名单, 说明列表)。"""
    if not (isinstance(旧名单, list) and isinstance(新名单, list)):
        return 新名单, []
    出, 说明 = [], []
    for x in 新名单:
        if not isinstance(x, dict):
            出.append(x)
            continue
        y = dict(x)
        for o in 旧名单:
            if isinstance(o, dict) and _沿用同人(str(o.get("name") or ""), str(y.get("name") or "")):
                补 = []
                if not y.get("affiliations") and o.get("affiliations"):
                    y["affiliations"] = list(o["affiliations"])
                    补.append("单位")
                if not y.get("emails") and o.get("emails"):
                    y["emails"] = list(o["emails"])
                    补.append("邮箱")
                if 补:
                    说明.append("%s 新值%s为空,沿用库内旧%s" % (y.get("name"), "/".join(补), "/".join(补)))
                break
        出.append(y)
    return 出, 说明


def 写一个(条目, 规范, f, 新值, 新prov, 记录, 作者们=None):
    """按来源规则写一个字段,返回 写|升级|覆盖|并集|不动|manual|冲突|待人工|派不动。
    作者们:本轮新提取的署名单(通讯名按 库内署名 + 它 核对是否作者名单中人)。"""
    if f == "grant_codes":
        新值 = 归一编号(新值)
    if f == "affiliations_unique":
        新值 = 归一单位(新值)
    if f == "authorships":
        新值 = 拆署名单位(新值)
    if 是人工值(条目, f) and 有值((条目.get("attrs") or {}).get(字段键(条目, f))):
        记人工差异(条目, f, 新值)          # 人工值一律跳过(含清单并集/通讯清洗),只留差异痕迹
        记录.append({"条目": 条目["id"], "字段": f, "动作": "manual", "旧": (条目.get("attrs") or {}).get(字段键(条目, f)),
                     "旧src": "人工", "新": 新值, "新src": (新prov or {}).get("src"), "why": "人工值不覆盖,已记 edits"})
        return "manual"
    if f == "corresponding_authors_extracted":
        名们 = _作者名们(条目, 作者们)
        a1 = 条目.setdefault("attrs", {})
        k1 = 字段键(条目, f)
        pe1 = (a1.get("x__prov") or {}).get(f) if isinstance(a1.get("x__prov"), dict) else None
        旧1 = a1.get(k1)
        if isinstance(旧1, list) and 旧1 and 等级(f, (pe1 or {}).get("src") if isinstance(pe1, dict) else "") != "manual":
            清旧, 丢旧 = 清通讯清单(旧1, 名们, 严=False)
            if 清旧 != 旧1:
                a1[k1] = 清旧
                if not 清旧 and isinstance(a1.get("x__prov"), dict):
                    a1["x__prov"].pop(f, None)       # 旧值全是残片:连同溯源清掉,让新值能写
                条目.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
                    "why": "清洗 %s 旧值:%s → %s;丢弃:%s" % (f, json.dumps(旧1, ensure_ascii=False)[:200],
                                                         json.dumps(清旧, ensure_ascii=False)[:200],
                                                         "; ".join("%s(%s)" % d for d in 丢旧)[:200] or "无")})
                记录.append({"条目": 条目["id"], "字段": f, "动作": "清洗旧值", "旧": 旧1, "新": 清旧,
                             "旧src": (pe1 or {}).get("src") if isinstance(pe1, dict) else "", "新src": ""})
        清新, 丢新 = 清通讯清单(新值, 名们, 严=True)
        if 丢新:
            记录.append({"条目": 条目["id"], "字段": f, "动作": "清洗新值", "旧": 新值, "新": 清新, "旧src": "",
                         "新src": (新prov or {}).get("src"), "why": "; ".join("%s(%s)" % d for d in 丢新)[:300]})
        if not 清新 and 有值(新值):
            if not 有值(a1.get(k1)):
                a1.setdefault("x__prov", {})
                if not (isinstance(a1["x__prov"].get(f), dict) and a1["x__prov"][f].get("src")):
                    a1["x__prov"][f] = {"miss": "need_manual", "at": str(今()), "note": "待人工",
                                        "why": "提取到的通讯名均非人名/非作者名单中人:" + "; ".join(d[0] for d in 丢新)[:200]}
            记录.append({"条目": 条目["id"], "字段": f, "动作": "待人工", "旧": a1.get(k1), "新": 新值,
                         "旧src": "", "新src": (新prov or {}).get("src"), "why": "新值清洗后为空"})
            return "待人工"
        新值 = 清新
    # 清单型字段 + B 方案(llm_quoted):旧值与新值取并集,不判冲突(需求第 6 条)
    清单型 = {"grant_codes", "affiliations_unique"}
    a0 = 条目.setdefault("attrs", {})
    k0 = 字段键(条目, f)
    旧0 = a0.get(k0)
    if (f in 清单型 and (新prov or {}).get("method") == "llm_quoted"
            and isinstance(旧0, list) and isinstance(新值, list)):
        旧清 = 归一编号(旧0) if f == "grant_codes" else 归一单位(旧0)
        并0, 加0 = _清单并集(旧清, 新值, f)
        洗0 = len(旧清) != len(旧0) or 旧清 != 旧0
        if 加0 or 洗0:
            a0[k0] = 并0
            a0.setdefault("x__prov", {})[f] = dict(新prov or {}, note=("与库内旧值取并集,新增 %d 条%s" % (加0, ";旧值清洗" if 洗0 else "")))
            条目.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
                                               "why": "补全 %s(B 方案原句并集,新增 %d 条%s)" % (
                                                   f, 加0, ";旧值清洗:%s→%s" % (json.dumps(旧0, ensure_ascii=False)[:120],
                                                                             json.dumps(旧清, ensure_ascii=False)[:120]) if 洗0 else "")})
            记录.append({"条目": 条目["id"], "字段": f, "动作": "并集", "旧": 旧0, "旧src": "",
                         "新": 新值, "新src": (新prov or {}).get("src"),
                         "why": "清单型取并集,新增 %d 条" % 加0})
            return "并集"
        return "不动"
    a = 条目.setdefault("attrs", {})
    k = 字段键(条目, f)
    旧 = a.get(k)
    prov = a.get("x__prov") if isinstance(a.get("x__prov"), dict) else {}
    pe = (prov.get(f) or prov.get(k)) if isinstance(prov, dict) else None
    旧src = (pe or {}).get("src") if isinstance(pe, dict) else ""
    新src = (新prov or {}).get("src") or ""
    旧等, 新等 = 等级(f, 旧src), 等级(f, 新src)
    基 = {"条目": 条目["id"], "字段": f, "旧": 旧, "旧src": 旧src, "新": 新值, "新src": 新src}
    if 有值(旧) and 旧等 == "manual":
        记录.append(dict(基, 动作="manual", why="manual 永不覆盖"))
        return "manual"
    # 署名缩写形态不覆盖库内全名(维护者);旧已第一时顺带补单位/邮箱
    说明 = []
    if f == "authorships" and 有值(旧) and 有值(新值):
        if 旧等 == "第一":
            合 = 合并署名(旧, 新值)
            if 合:
                合并值, 说明 = 合
                if not 同值(合并值, 旧) and 比对(f, 旧, 合并值)[0] == "一致":
                    a[k] = 合并值
                    a.setdefault("x__prov", {})[f] = dict(新prov or {}, note=("单位/邮箱与署名形态按库内全名合并"))
                    条目.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
                                                       "why": "补全 %s(全名优先,补单位/邮箱):%s" % (f, "; ".join(说明))})
                    记录.append(dict(基, 动作="补单位", 新=合并值, why="; ".join(说明)))
                    return "补单位"
                新值 = 合并值
        else:
            新值, 说明 = 保护姓名(旧, 新值)
            新值, 说2 = 保留旧单位(旧, 新值)       # 不降级:新单位为空且旧有 → 沿用旧单位,留 note
            if 说2:
                说明 = list(说明) + 说2
                新prov = dict(新prov or {}, note="; ".join(说2))
    elif f == "corresponding_authors_extracted" and 有值(旧) and 有值(新值):
        新值, 说明 = 保护姓名(旧, 新值)
    if 说明:
        基["新"] = 新值
        基["姓名说明"] = "; ".join(说明)
    if 有值(旧) and 旧等 == "第一":
        判定, _说 = 比对(f, 旧, 新值)
        if 判定 == "形态异常":
            # 库值形态不合规(如基金号存的是资助机构名):允许被原文编号替换并留痕
            a[k] = 新值
            a.setdefault("x__prov", {})[f] = 新prov
            条目.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
                                               "why": "形态不合规替换 %s:旧值=%s(来源 %s,形态异常)→新值=%s(来源 %s)" % (
                                                   f, json.dumps(旧, ensure_ascii=False)[:200], 旧src or "无",
                                                   json.dumps(新值, ensure_ascii=False)[:200], 新src)})
            记录.append(dict(基, 动作="替换", why="旧值形态不合规(资助机构名非编号),用第一可信源编号替换"))
            return "替换"
        if 新等 == "第一" and 判定 != "一致":
            新q, 旧q = _有引文(新prov), _有引文(pe)
            少人 = f == "authorships" and isinstance(旧, list) and isinstance(新值, list) and len(新值) < len(旧)
            if 新q and not 旧q and not 少人:
                a[k] = 新值
                a.setdefault("x__prov", {})[f] = dict(新prov or {}, note="新值有校验过的原句,旧值(来源 %s)无引文 → 新值覆盖" % (旧src or "无"))
                条目.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
                    "why": "覆盖 %s:旧值=%s(来源 %s,无引文)→新值=%s(带校验原句)" % (
                        f, json.dumps(旧, ensure_ascii=False)[:200], 旧src or "无", json.dumps(新值, ensure_ascii=False)[:200])})
                记录.append(dict(基, 动作="覆盖", why="新值有 verbatim 原句、旧值无引文"))
                return "覆盖"
            if f == "authorships" and 有值(旧) and 有值(新值):
                补后, 补n, 补说 = 补单位(旧, 新值)       # 不整体覆盖:只把能一一对应的同名作者补上单位
                if 补n:
                    a[k] = 补后
                    a.setdefault("x__prov", {})[f] = dict(pe if isinstance(pe, dict) else {},
                        补单位={"src": 新src, "人数": 补n, "at": str(今())},
                        note="署名未整体覆盖;%d 位同名作者补单位(来自 %s)" % (补n, 新src or "新提取"))
                    条目.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
                        "why": "署名冲突未覆盖,仅补单位 %d 人:%s(单位来源 %s)" % (补n, "; ".join(补说)[:200], 新src)})
                    记录.append(dict(基, 动作="补单位", 新=补后, 补人数=补n, why="冲突未覆盖,仅补单位:" + "; ".join(补说)))
            记录.append(dict(基, 动作="冲突", why=("两边都有引文且矛盾,待人工;" if 新q and 旧q else "") + "两个第一可信源说法不同,不写" +
                            ("(同源重提取不一致)" if 旧src == 新src else "")))
            return "冲突"
        记录.append(dict(基, 动作="不动", why="已是第一可信源,且新值一致或不更可信"))
        return "不动"
    if 新等 != "第一":
        if 有值(旧):
            record_why = "新值不是第一可信源,旧值也不升级不降级"
            记录.append(dict(基, 动作="不动", why=record_why))
            return "不动"
        # 旧值也没有:降级源的值也不写(不拿二手源顶)
        记录.append(dict(基, 动作="不动", why="新值非第一可信源,不写"))
        return "不动"
    # 旧值空 / 降级 / legacy → 写或升级
    if not 有值(旧) and isinstance(pe, dict) and (pe.get("src") or pe.get("miss")) and 旧src:
        记录.append(dict(基, 动作="不动", why="字段已有来源记录"))
        return "不动"
    if not isinstance(a.get("x__prov"), dict):
        a["x__prov"] = {}
    a[k] = 新值
    a["x__prov"][f] = 新prov
    if 有值(旧):
        条目.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
                                           "why": "升级 %s:旧值=%s(来源 %s)→新值来源 %s" % (
                                               f, json.dumps(旧, ensure_ascii=False)[:200], 旧src or "无", 新src)})
        记录.append(dict(基, 动作="升级"))
        return "升级"
    记录.append(dict(基, 动作="写"))
    return "写"


def 写缺(条目, f, miss, why, 记录):
    """取不到原文/无此项:只给无名值且不属于 manual 的字段补 miss 溯源。"""
    a = 条目.setdefault("attrs", {})
    prov = a.get("x__prov") if isinstance(a.get("x__prov"), dict) else {}
    k = 字段键(条目, f)
    pe = prov.get(f) or prov.get(k)
    if 有值(a.get(k)):
        return "不动"
    if isinstance(pe, dict) and (pe.get("src") or pe.get("miss")):
        return "不动"
    a.setdefault("x__prov", {})
    a["x__prov"][f] = {"miss": miss, "at": str(今()), "why": why, "note": "待原文"}
    记录.append({"条目": 条目["id"], "字段": f, "动作": "标缺", "miss": miss})
    return "标缺"


# ————————————— 派生 —————————————
def _词(s):
    return [w for w in re.split(r"[\s,.;:()]+", (s or "").strip().lower()) if w]


def 同一人(a, b):
    wa, wb = _词(a), _词(b)
    if not wa or not wb:
        return False
    if wa == wb or set(wa) == set(wb):
        return True
    if len(wa) != len(wb):
        # 一方带中名缩写:Wei Zhang vs Wei H. Zhang
        if len(wa) > len(wb):
            wa, wb = wb, wa
        if len(wb) - len(wa) == 1 and _可缩(wb[0], wa[0]) and wb[1:] == [w for w in wa[1:]]:
            return True
        return False
    for x, y in zip(wa, wb):
        if x == y:
            continue
        if not _可缩(x, y):
            return False
    return True


def _可缩(x, y):
    """x 与 y 互为缩写:一方是单字母且另一方以它开头;或一方是另一方去点缩写。"""
    if x == y:
        return True
    if len(x) == 1 and y.startswith(x):
        return True
    if len(y) == 1 and x.startswith(y):
        return True
    return False


def 姓名们(条目, 档案):
    """本人姓名变体:只读 档案.json 的「姓名变体」列表。
    没有就返回空 —— 中文名与英文署名对不上,猜等于造假(维护者)。"""
    v = 档案.get("姓名变体") if isinstance(档案, dict) else None
    return [str(x) for x in (v or []) if str(x).strip()] if isinstance(v, list) else []


def _布尔形态(条目们, 字段, 新值):
    """同库同字段最常见写法:库里写「是/否」就跟着写「是/否」,写 true/false 就跟着写布尔。"""
    import collections as _c
    计 = _c.Counter()
    k = "x_" + 字段
    for e in 条目们:
        v = (e.get("attrs") or {}).get(k)
        if v is True or v is False:
            计["布尔"] += 1
        elif v in ("是", "否"):
            计["中文"] += 1
    if 计.get("中文", 0) > 计.get("布尔", 0):
        return "是" if 新值 else "否"
    return bool(新值)


def _缩写名(名):
    """除姓(末词)外含单字母或全大写≤3 字母的词 → 缩写写法(W Zhang、J. W. Zhang、JW Zhang、Wei H. Zhang)。"""
    词 = [w.strip(".") for w in re.split(r"\s+", (名 or "").strip()) if w.strip(".")]
    if len(词) < 2:
        return False
    return any(len(w) == 1 or (w.isupper() and len(w) <= 3) for w in 词[:-1])


_单位段词 = re.compile(r"universit|大学", re.I)


def _单位段(s):
    """一条单位字符串 → 含大学/学院/研究院词的逗号段(小写去空白两端),作归一词。"""
    出 = []
    for 段 in re.split(r"[,;，；]", str(s or "")):
        段 = 段.strip().lower()
        if 段 and _单位段词.search(段):
            出.append(段)
    return 出


def _作者单位们(作者项):
    affs = (作者项 or {}).get("affiliations") if isinstance(作者项, dict) else None
    if isinstance(affs, str):
        affs = [affs]
    return [str(x) for x in (affs or []) if str(x).strip()]


def 常用单位(条目们, 变体, 前=5, 至少=1):
    """从本库已有条目统计本人常用单位:作者名与「非缩写变体」同一人(且作者名本身非缩写)时,
    取其 affiliations 里含 University/大学 的归一词(逗号段),按次数排序取前几。
    至少=最少出现次数(默认 1:单位只能来自「非缩写全名」的作者,已够严)。无非缩写变体/无数据 → []。"""
    全 = [v for v in (变体 or []) if re.search(r"[A-Za-z]", v) and not _缩写名(v)]
    if not 全:
        return []
    计 = collections.Counter()
    for e in 条目们 or []:
        if (e.get("kind") or "") != "papers" or e.get("待核"):      # 待核条目还没认定是本人,不能反过来当认人依据
            continue
        作者 = (e.get("attrs") or {}).get(字段键(e, "authorships")) or []
        for x in 作者 if isinstance(作者, list) else []:
            if not isinstance(x, dict) or not x.get("name") or _缩写名(x["name"]):
                continue
            if not any(同一人(v, x["name"]) for v in 全):
                continue
            段们 = set()
            for s in _作者单位们(x):
                段们.update(_单位段(s))
            for 段 in 段们:
                计[段] += 1
    return [段 for 段, c in 计.most_common(前) if c >= 至少]


def _认人(名, 作者项, 变体们, 常用):
    """名 是不是本人 → 是|否|待判。
    只有「变体与作者名都不是缩写」的全名命中才单独算;涉及缩写(W Zhang)须该作者单位命中常用单位。"""
    命中 = [v for v in 变体们 if 同一人(v, 名)]
    if not 命中:
        return "否"
    if any(not _缩写名(v) for v in 命中) and not _缩写名(名):
        return "是"
    低 = [s.lower() for s in _作者单位们(作者项)]
    if 常用 and any(u in s for u in 常用 for s in 低):
        return "是"
    return "待判"


def 署名序对不上(题录作者, 姓名变体, 状):
    """署名表里本人(首个非「否」)的位次与题录作者串里的位次不同 → 署名表顺序多半错,一作/位次不可据它派。
    题录作者串里认不出本人 → 无从对照,不拦。"""
    署 = next((i + 1 for i, s in enumerate(状) if s != "否"), 0)
    名们 = [n.strip() for n in re.split(r"[,;，；、]", 题录作者 if isinstance(题录作者, str) else "")]
    题 = next((i + 1 for i, n in enumerate(名们) if any(同一人(v, n) for v in 姓名变体)), 0)
    return bool(署 and 题 and 署 != 题)


def 派生(条目, 规范, 姓名变体, 记录, 条目们=None, 常用=None, 待人工们=None):
    """一作/通讯/位次:由 作者名单 + 通讯名单 + 本人姓名 算,src=derived。
    规则A:缩写写法须作者单位命中常用单位才认本人;判不了 → 不写真假,记待人工(派生:缩写无单位佐证)。
    规则B:新旧值不同 → 旧值+旧来源写进 edits(src=derived),真→假记 翻转。"""
    a = 条目.get("attrs") or {}
    prov = a.get("x__prov") if isinstance(a.get("x__prov"), dict) else {}
    作者 = a.get(字段键(条目, "authorships")) or []
    项们 = [x for x in (作者 if isinstance(作者, list) else []) if isinstance(x, dict) and x.get("name")]
    作者名 = [x["name"] for x in 项们]
    通讯 = a.get(字段键(条目, "corresponding_authors_extracted")) or []
    通讯 = 通讯 if isinstance(通讯, list) else []
    if not 作者名 or not 姓名变体:
        return []
    if 常用 is None:
        常用 = 常用单位(条目们, 姓名变体)
    状 = [_认人(x["name"], x, 姓名变体, 常用) for x in 项们]
    待判名 = [项们[i]["name"] for i, s in enumerate(状) if s == "待判"]
    一作 = {"是": True, "否": False}.get(状[0])
    位次 = 0
    位次判不了 = False
    for i, s in enumerate(状):
        if s == "否":
            continue
        if s == "是":
            位次 = i + 1
        else:
            位次判不了 = True
        break
    if 署名序对不上(a.get("authors"), 姓名变体, 状):
        一作, 位次, 位次判不了 = None, 0, True          # 只派与顺序无关的通讯
        if 待人工们 is not None:
            待人工们.append({"条目": 条目["id"], "标题": (条目.get("title") or "")[:80],
                          "字段": "派生:署名顺序与题录作者串不一致",
                          "两边": [{"路": "库内署名", "值": 作者名[:12]}, {"路": "题录作者", "值": str(a.get("authors"))[:200]}]})
        记录.append({"条目": 条目["id"], "字段": "派生", "动作": "派生待人工", "值": 作者名[:12],
                   "算法": "署名顺序与题录作者串不一致,不派一作/位次"})
    通讯中 = None
    if 通讯:
        通状 = []
        for n in 通讯:
            项 = next((x for x in 项们 if 同一人(n, x["name"])), None)
            s = _认人(项["name"] if 项 else n, 项, 姓名变体, 常用)
            通状.append(s)
            if s == "待判":
                待判名.append(n)
        通讯中 = True if "是" in 通状 else (None if "待判" in 通状 else False)
    if 位次 == 0 and not 位次判不了:
        # 本人不在署名名单:库里每篇都该有本人,多半是署名残缺/错值 —— 不据此派生,交人工
        if 待人工们 is not None:
            待人工们.append({"条目": 条目["id"], "标题": (条目.get("title") or "")[:80],
                          "字段": "派生:本人不在署名名单",
                          "两边": [{"路": "库内署名", "值": 作者名[:12]}, {"路": "姓名变体", "值": 姓名变体}]})
        记录.append({"条目": 条目["id"], "字段": "派生", "动作": "派生待人工", "值": 作者名[:12],
                   "算法": "本人不在署名名单(位次0),不派生"})
        return []
    算法 = "authorships[0] 是否本人=%s;本人位次=%s;通讯名单命中=%s(姓名变体:%s;缩写须单位佐证,常用单位:%s)" % (
        "待判" if 一作 is None else 一作, "待判" if 位次判不了 else 位次,
        "未知" if 通讯中 is None else 通讯中, "/".join(姓名变体), "/".join(常用) or "无")
    值 = {}
    if 一作 is not None:
        值["is_first_author"] = 一作
    if not 位次判不了:
        值["author_rank"] = 位次 if 位次 else None
    if 通讯中 is not None:
        值["is_corresponding"] = 通讯中
    if 通讯中 is not None and 一作 is not None:
        值["is_main_author"] = bool(一作 or 通讯中)
        值["is_collaboration"] = not (一作 or 通讯中)
    elif 通讯中 is True:
        值["is_main_author"] = True
        值["is_collaboration"] = False
    if 待判名 and 待人工们 is not None:
        待人工们.append({"条目": 条目["id"], "标题": (条目.get("title") or "")[:80],
                      "字段": "派生:缩写无单位佐证",
                      "两边": [{"路": "缩写命中待判作者", "值": sorted(set(待判名))},
                              {"路": "常用单位", "值": 常用}]})
        记录.append({"条目": 条目["id"], "字段": "派生", "动作": "派生待人工", "值": sorted(set(待判名)), "算法": 算法})
    出 = []
    for f, v in 值.items():
        if v is None:
            continue
        if isinstance(v, bool) and 条目们 is not None:
            v = _布尔形态(条目们, f, v)
        k = 字段键(条目, f)
        旧 = a.get(k)
        pe = (prov.get(f) or prov.get(k) or {}) if isinstance(prov, dict) else {}
        if 有值(旧) and (pe.get("src") in ("manual", "人工")):
            记人工差异(条目, f, v)
            continue
        if 有值(旧) and 同值(旧, v):
            continue
        旧src = pe.get("src") if isinstance(pe, dict) else ""
        翻转 = bool(有值(旧) and _布尔化(旧) is True and _布尔化(v) is False)
        a[k] = v
        a.setdefault("x__prov", {})[f] = {"src": "derived", "at": str(今()), "ev": 算法}
        项记 = {"条目": 条目["id"], "字段": f, "动作": "派生", "值": v, "算法": 算法}
        if 有值(旧):
            条目.setdefault("edits", []).append({
                "at": str(今()), "by": "补全原文", "src": "derived",
                "why": "派生更新 %s:旧值=%s(旧来源 %s)→新值=%s;%s" % (
                    f, json.dumps(旧, ensure_ascii=False)[:100], 旧src or "无",
                    json.dumps(v, ensure_ascii=False)[:100], 算法[:160])})
            项记.update({"旧": 旧, "旧src": 旧src or "", "翻转": 翻转})
        记录.append(项记)
        出.append(f)
    from 同步角色 import 应用 as _同步角色
    _角记 = []
    if _同步角色(条目, _角记):
        出.append("role")
        记录.append({"条目": 条目["id"], "字段": "role", "动作": "派生", "值": a.get("role"),
                   "旧": (_角记[0].get("旧") if _角记 else None), "算法": "同步角色:由一作/通讯派生"})
    return 出


_连字 = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}


def _降(s):
    s = "".join(_连字.get(ch, ch) for ch in (s or ""))
    return re.sub(r"[\W_]+", "", s.lower())


def _降摘要(s):
    """摘要归一:连字还原、断字(multi- objective)复原、空白与标点全去。"""
    s = "".join(_连字.get(ch, ch) for ch in (s or ""))
    s = re.sub(r"(?<=[a-z])-\s+(?=[a-z])", "-", s)
    return re.sub(r"[\W_]+", "", s.lower())


def _人名(名):
    """姓名归一成 '姓 首字母' 便于缩写互通:K. Chen / Ke Chen → 'chen k'。"""
    w = [x.strip(".,") for x in re.split(r"[\s]+", (名 or "").strip()) if x.strip(".,")]
    if not w:
        return ""
    return (w[-1].lower() + " " + (w[0][0].lower() if len(w) > 1 else "")).strip()


def _配对(旧, 新):
    """两组人名一对一配对(同一人认定含顺序互换/缩写互通)。返回 (全配上, 未配上数)。"""
    o = [str(i.get("name") if isinstance(i, dict) else i) for i in (旧 or [])]
    n = [str(i.get("name") if isinstance(i, dict) else i) for i in (新 or [])]
    if len(o) != len(n):
        return False, abs(len(o) - len(n))
    用 = [False] * len(n)
    for a in o:
        j = next((k for k, b in enumerate(n) if not 用[k] and 同一人(a, b)), None)
        if j is None:
            return False, 1
        用[j] = True
    return True, 0


def _名单集(x):
    if isinstance(x, list):
        return {_人名(i.get("name") if isinstance(i, dict) else i) for i in x} - {""}
    return {_人名(i) for i in re.split(r"[,;，；]", str(x or ""))} - {""}


def _单位集(x):
    if isinstance(x, str):
        x = [x]
    if not isinstance(x, list):
        return set()
    出 = set()
    for i in x:
        项 = i.get("affiliations") if isinstance(i, dict) else i
        for a in (项 or []) if isinstance(项, list) else [项]:
            t = re.sub(r"^\W*the\s+", "", str(a or "").strip(), flags=re.I)
            if t:
                出.add(_降(t))
    return 出


def _串集(x):
    if isinstance(x, str):
        x = [x]
    if not isinstance(x, list):
        return set()
    return {_降(str(i)) for i in x if str(i or "").strip()} - {""}


def 比对(f, 旧, 新):
    """返回 (判定, 说明)。判定 ∈ 一致/不一致/形态异常。"""
    if f == "abstract":
        a, b = _降摘要(str(旧 or "")), _降摘要(str(新 or ""))
        if not a or not b:
            return ("不一致", "")
        if a == b or a.startswith(b) or b.startswith(a):
            return ("一致", "断字/空白差异" if _降(str(旧)) != _降(str(新)) else "")
        import difflib
        r = difflib.SequenceMatcher(None, a, b).ratio()
        return ("一致", "相似度 %.3f" % r) if r >= 0.97 else ("不一致", "相似度 %.3f" % r)
    if f in ("authorships", "corresponding_authors_extracted"):
        # 一对一配对:顺序互换(Xiaobo Mao/Mao Xiaobo)、缩写(K. Chen/Ke Chen)都算同一人
        配, 差 = _配对(旧, 新)
        if 配:
            if f == "authorships":
                差单位 = _单位集(旧) != _单位集(新)
                return ("一致", "作者同;单位不同(新带单位)" if 差单位 else "作者与单位同")
            return ("一致", "")
        return ("不一致", "作者名单不同(人数差 %d 或有人对不上)" % 差)
    if f == "affiliations_unique":
        return ("一致", "") if _单位集(旧) == _单位集(新) else ("不一致", "单位集合不同")
    if f in ("grant_codes",):
        if isinstance(旧, list) and 旧 and all(isinstance(i, dict) and i.get("funder") and not i.get("award_id") for i in 旧):
            return ("形态异常", "库里是资助机构名,不是基金编号")
        return ("一致", "") if _串集(旧) == _串集(新) else ("不一致", "编号集合不同")
    if f == "keywords_author":
        return ("一致", "") if _串集(旧) == _串集(新) else ("不一致", "集合不同")
    return ("一致", "") if 同值(旧, 新) else ("不一致", "")


def _对比(对, f, 旧, 新, 旧src, 新prov, 条目id):
    d = 对.setdefault(f, collections.Counter())
    rec = {"条目": 条目id, "字段": f, "库里": 旧, "库里src": 旧src, "新提取": 新,
           "新ev": (新prov or {}).get("ev"), "新src": (新prov or {}).get("src")}
    if 有值(旧) and 有值(新):
        判, 说明 = 比对(f, 旧, 新)
        d[判] += 1
        rec["判定"] = 判
        rec["说明"] = 说明
    elif 有值(新):
        d["新多出"] += 1
        rec["判定"] = "新多出"
    elif 有值(旧):
        d["新缺"] += 1
        rec["判定"] = "新缺"
    else:
        d["两边都无"] += 1
        rec["判定"] = "两边都无"
    return rec


# ————————————— 缺漏分类 —————————————
分类桶 = ["取到原文但版式认不出", "原文是 XML", "署名工具 stdout 被警告污染", "取不到原文", "其它"]


def 分类缺漏(f, 项, 格式):
    """新提取缺的原因归桶(维护者要的四类 + 取不到原文单列,细因进括号)。
    顺序有讲究:污染先于版式(XML 也可能被污染),取不到原文最外层。"""
    fmt = str(项.get("格式") or 格式 or "").lower()
    why = (项.get("why") or "").replace("\n", " ").strip()
    if 项.get("miss") == "not_attempted":
        return "取不到原文"
    if 项.get("污染"):
        return "署名工具 stdout 被警告污染"
    if fmt == "xml":
        return "原文是 XML"
    if "未识别原文作者署名" in why:
        return "取到原文但版式认不出(署名)"
    if "未提供单位" in why:
        return "取到原文但版式认不出(署名未抽出,单位随之缺)"
    if "调用失败" in why:
        return "其它:调用失败(%s)" % why[:34]
    if "只回二手源" in why:
        return "其它:原文无此项,只有二手源"
    if "未提供" in why or "无明确" in why:
        return "其它:原文未提供该项"
    if "未抽到" in why or "award-id" in why:
        return "其它:原文有资助段但无编号"
    return "其它:%s" % why[:34]


def 记缺漏(摘要, 缺漏们, 条目id, f, 项, 格式, 原因=None):
    """一条「库里有值、新提取缺」:进细因计数与清单。"""
    类 = 分类缺漏(f, 项, 格式)
    摘要.setdefault("缺漏分类", {}).setdefault(f, collections.Counter())[类] += 1
    缺漏们.append({"条目": 条目id, "字段": f, "分类": 类, "miss": 项.get("miss"),
                   "why": 项.get("why") or (原因 or ""),
                   "格式": 项.get("格式") or 格式 or ""})


def 桶名(类):
    """细类 → 四类主桶(汇报用)。"""
    for b in 分类桶[:-1]:
        if 类.startswith(b):
            return b
    return "其它"


# ————————————— 主流程 —————————————
def md身份核验(md文件, 标题, 作者们):
    """md 路身份核验:判据同 快路径.身份核验(完整标题+作者命中于开头约两页文字);读不到/模块缺一律不通过(宁丢勿错)。"""
    try:
        import 快路径 as _K
        文 = Path(md文件).read_text(encoding="utf-8", errors="replace")[:8000]
        return _K.身份核验(2, [文], 标题, [a for a in 作者们 if a][:4])
    except Exception as ex:
        return {"passed": False, "why": ["md 核验失败:%s" % type(ex).__name__]}


def 取md(条目, pdf=None):
    """MD 路:①库里已有 md(OSS)→ 取;②没有就用 转MD 现转(它会命中 vault 缓存)。
    返回 {"file":路径, "how":"oss"/"转MD", "cached":True/False/None, "why":…} 或 None。"""
    a = 条目.get("attrs") or {}
    目录 = Path(os.environ.get("ZLK_DATA") or (Path.home() / ".local" / "share" / "ling")) / "补全原文" / "tmp" / "md"
    目录.mkdir(parents=True, exist_ok=True)
    键 = a.get("x_md_oss_key") or a.get("md_oss_key")
    if 键:
        出 = 目录 / re.sub(r"[^A-Za-z0-9._-]", "_", 键.replace("/", "_"))
        if 出.is_file():
            return {"file": str(出), "how": "oss", "cached": None}
        d, rc, err, _诊 = 跑fn("OSS", ["get", 键, str(出)], 90)
        if d and d.get("ok") and 出.is_file():
            return {"file": str(出), "how": "oss", "cached": None}
    if not pdf or not Path(pdf).is_file():
        return None
    出目录 = 目录 / re.sub(r"[^A-Za-z0-9._-]", "_", Path(pdf).stem)
    with _转MD闸:
        d, rc, err, 诊 = 跑fn("转MD", [pdf, "out=%s" % 出目录], 1500)
    for r in ((d or {}).get("results") or []):
        mp = r.get("md_path")
        if r.get("ok") and mp and Path(mp).is_file():
            return {"file": str(mp), "how": "转MD", "cached": bool(r.get("cached"))}
    return None


def _记录llm(e, doi, 标题, 出L):
    """--记录llm 给了目录时,把本篇 B 方案原始输出落盘(评估用)。"""
    if not (出L.get("ok") and 提取配置.get("记录llm")):
        return
    try:
        目 = Path(提取配置["记录llm"])
        目.mkdir(parents=True, exist_ok=True)
        (目 / ("%s.json" % e["id"])).write_text(
            json.dumps({"id": e["id"], "doi": doi, "title": 标题,
                        "pages": 出L.get("pages"), "model": 出L.get("model"),
                        "drops": 出L.get("drops"), "tokens": 出L.get("tokens"),
                        "cost": 出L.get("cost"), "fields": 出L.get("fields")},
                       ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _取源(e, doi=None, 题名模式=False):
    """审计判定 + 取原文 + 缓存件被审计判错时另取。返回 (审, 源, 头部日志行)。
    doi 给了就用它(补到的 DOI,只用于下载,不回写);题名模式=无 DOI 按标题找。"""
    行们 = []
    if doi is None:
        doi = str((e.get("attrs") or {}).get("doi") or "").strip()
    标题 = e.get("title") or ""
    审 = 审计判定(doi)
    if 题名模式 and not doi:
        源 = 取原文(doi, 标题, 题名模式=True, 作者=",".join(库内作者们(e)[:4]), 目录名=e["id"])
    else:
        源 = 取原文(doi, 标题)
    if 审 and 审["类"] in 须新件:
        if 源.get("ok") and (源.get("source") or "") in 缓存源:
            行们.append("      缓存在审计清单上(判「%s」),不作提取源,另取" % 审["类"])
            源 = {"ok": False, "doi": doi, "source": 源.get("source"),
                  "why": "缓存件已判「%s」,不作提取源(须新下的好件)" % 审["类"]}
    return 审, 源, 行们


def _取证一篇(e, 摘要):
    """阶段1(线程内,纯取证):审计判定→取原文→审计重取判定→身份核验→提取各路→llm。
    只读 e;摘要只经 _llm带重试 在锁内更新费用类计数;日志缓冲成列表由主线程按序输出。"""
    行们 = []
    日志 = lambda *a: 行们.append(" ".join(str(x) for x in a))
    doi = str((e.get("attrs") or {}).get("doi") or "").strip()
    标题 = e.get("title") or ""
    审, 源, 头行 = _取源(e)
    行们.extend(头行)
    出 = {"审": 审, "源": 源, "日志": 行们, "路们": [], "路径们": [], "md信息": None, "核": None, "出L": None, "格式": ""}
    if not 源.get("ok"):
        return 出
    日志("      原文:%s(%s)" % (源.get("format"), 源.get("source") or "-"))
    格式 = 源.get("format") or ""
    出["格式"] = 格式
    if 提取配置["方式"] in ("llm", "并集") or (提取配置.get("核验") and 格式 != "xml"):   # 规则路 PDF 也核(p29:错篇 PDF 不得写库)
        库作者 = 库内作者们(e)
        核 = 身份核验(源["file"], 标题, 库作者) if 提取配置.get("核验") else {"passed": True, "why": []}
        if 核.get("only_title"):
            日志("      身份核验:库无作者名单,仅按标题通过")
        if not 核.get("passed"):
            日志("      身份不符,跳过:%s" % (";".join((核.get("why") or [])[:2])))
            出["核"] = 核
            return 出
        if 提取配置.get("核验"):
            出["核"] = 核          # 明确通过的核也留证:写库阶段据此决定原文入库
    路们, 路径们 = [], []
    if 格式 == "xml":
        路们.append(("xml", 提取一路(源["file"], "xml")))
        路径们.append("xml")
    else:
        路们.append(("pdf", 提取一路(源["file"], 格式)))
        路径们.append("pdf")
        if 格式 == "pdf":
            归 = 归一pdf文本(源["file"])
            if 归:
                路们.append(("pdf归一", 提取一路(归, "txt")))
    md信息 = 取md(e, 源.get("file") if 格式 == "pdf" else None)
    if md信息 and 提取配置.get("核验", True):
        mdv = md身份核验(md信息["file"], 标题, 库内作者们(e))
        if not mdv.get("passed"):
            日志("      md 身份不符,丢弃该路:%s" % (";".join((mdv.get("why") or [])[:2])))
            md信息 = None
    if md信息:
        路们.append(("md", 提取一路(md信息["file"], "md")))
        路径们.append("md")
    pdf系 = [r for 名, r in 路们 if 名.startswith("pdf")]
    用pdf = None
    if len(pdf系) > 1:
        计 = [(sum(1 for f in 内容字段 if 有值(r.get(f, {}).get("值"))), r) for r in pdf系]
        用pdf = max(计, key=lambda x: x[0])[1]
    elif pdf系:
        用pdf = pdf系[0]
    md路 = [r for 名, r in 路们 if 名 == "md"]
    for r in md路:
        if isinstance(r.get("authorships"), dict) and 有值(r["authorships"].get("值")):
            好 = _题名质量(r["authorships"]["值"])
            if not 好:
                r["authorships"] = {"miss": "failed", "why": "md 路署名切出的是单位串或单作者,不作证据",
                                    "prov": r["authorships"].get("prov")}
            else:
                r["authorships"]["值"] = 好
    路们 = ([("pdf", 用pdf)] if 用pdf else []) + [("md", r) for r in md路]
    if 提取配置["方式"] in ("llm", "并集") and 格式 in ("pdf", ""):
        库作者2 = 库内作者们(e)
        出L = _llm带重试(源["file"], 标题, ",".join(库作者2[:4]), 摘要, 日志, e["id"])
        _记录llm(e, doi, 标题, 出L)
        if 出L.get("ok"):
            if 提取配置["方式"] == "llm":
                路们 = [("llm", 出L.get("fields") or {})] + [("md", r) for r in md路]
            else:
                路们.append(("llm", 出L.get("fields") or {}))
            日志("      llm:%s 页%s tok%s 丢弃%d" % (出L.get("model"), 出L.get("pages"),
                                                  (出L.get("tokens") or {}).get("in"), 出L.get("drops")))
        else:
            日志("      llm 未出结果:%s" % (出L.get("why") or "")[:80])
        出["出L"] = 出L
    出["路们"], 出["路径们"], 出["md信息"] = 路们, 路径们, md信息
    return 出


# ---------- 快路径分流(提取方式=llm):有原文/没原文两批,整批交 快路径.py(模型一路) ----------
快路径执行 = None     # 可注入:fn(jobs, 并发, 配置) -> (结果{id:出L}, 统计);None=起 literature-pdf 子进程跑 快路径.py
摘要并发 = 8          # 批量 DOI 摘要接口的并发


补DOI函数 = None   # 可注入:fn(标题, [作者]) -> {"doi","来源","依据"} 或 None


def _补DOI一篇(标题, 作者们):
    """按「标题+作者」查 Crossref/OpenAlex(复用 同步论文 的 网 与 作者关系);宁漏勿错:
    标题同篇(精确或前缀近似)且作者一致/子集才采纳。无作者名单不采纳。返回 {doi,来源,依据} 或 None。"""
    if 补DOI函数 is not None:
        return 补DOI函数(标题, 作者们)
    if not 标题 or not 作者们:
        return None
    网_ = S.网()
    g = {"title": 标题, "authors": ", ".join(作者们)}
    for 取, 来源 in ((网_.crossref标题, "crossref"), (网_.openalex标题, "openalex")):
        try:
            cs = 取(标题)
        except Exception:
            cs = []
        for c in cs or []:
            if c.get("doi") and S.作者关系(g, c) in ("一致", "子集"):
                return {"doi": c["doi"], "来源": 来源, "依据": "标题%s+作者%s" % ("近似" if c.get("近似") else "精确", S.作者关系(g, c))}
    return None


def _快路径py():
    return Path(os.environ.get('LITERATURE_PDF_PY') or sys.executable)


分流启用 = True       # 测试/排障可关:关了 llm 方式也走原逐篇路径


def _快可用():
    return bool(分流启用 and (快路径执行 is not None or ((HERE / "快路径.py").is_file() and _快路径py().is_file())))


def _默认快路径执行(jobs, 并发, 配置):
    """整批一个子进程(literature-pdf 解释器,有 fitz);jobs/配置走临时 json,结果读回。"""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="bq-快路径-") as 目:
        jf, of = Path(目) / "jobs.json", Path(目) / "out.json"
        jf.write_text(json.dumps({"jobs": jobs, "配置": 配置, "并发": 并发}, ensure_ascii=False), encoding="utf-8")
        r = subprocess.run([str(_快路径py()), str(HERE / "快路径.py"), "--jobs", str(jf), "--out", str(of),
                            "--并发", str(并发)],
                           capture_output=True, text=True, env=dict(os.environ))
        if not of.is_file():
            raise RuntimeError("快路径子进程无输出 rc=%s %s" % (r.returncode, (r.stderr or "")[-200:]))
        d = json.loads(of.read_text(encoding="utf-8"))
        return (d.get("结果") or d.get("results") or {}), (d.get("统计") or d.get("stats") or {})


def _快配置(上限, 已花=0.0):
    配 = 提取配置
    出 = {k: 配.get(k) for k in ("模型", "最大调用", "最大费用", "上限页", "字上限", "价") if 配.get(k) not in (None, "")}
    出["库费用上限"] = 上限
    出["已花"] = round(float(已花 or 0), 6)
    出["核验"] = bool(配.get("核验", True))
    return 出


def _签url(key, 秒=3600):
    b = L.bucket()
    if b is None:
        return None
    try:
        return b.sign_url("GET", key, 秒)
    except Exception:
        return None


def _跑快批(jobs, 并发, 上限, 已花=0.0):
    """调注入或默认执行;整批失败不抛,返回 ({}, {"失败":原因})。"""
    if not jobs:
        return {}, {}
    try:
        return (快路径执行 or _默认快路径执行)(jobs, 并发, _快配置(上限, 已花))
    except Exception as exc:
        return {}, {"失败": "%s: %s" % (type(exc).__name__, str(exc)[:200])}


def _快证(审, 源, 出L):
    """快路径结果 → 与 _取证一篇 同形的「证」。出L 身份不符→核;ok→路们=[llm]。"""
    行们 = list(出L.get("_头行") or [])
    证 = {"审": 审, "源": 源, "日志": 行们, "路们": [], "路径们": [], "md信息": None,
          "核": None, "出L": 出L, "格式": "pdf"}
    行们.append("      原文:pdf(%s)" % (源.get("source") or "-"))
    身 = 出L.get("身份")
    if isinstance(身, dict):
        if 身.get("only_title"):
            行们.append("      身份核验:库无作者名单,仅按标题通过")
        if 身.get("passed") is False:
            证["核"] = {"passed": False, "why": 身.get("why") or []}
            行们.append("      身份不符,跳过:%s" % (";".join((身.get("why") or [])[:2])))
            return 证
    if 出L.get("ok"):
        证["路们"] = [("llm", 出L.get("fields") or {})]
        证["路径们"] = ["pdf"]
        行们.append("      llm:%s 页%s tok%s 丢弃%d" % (出L.get("model"), 出L.get("pages"),
                                                  (出L.get("tokens") or {}).get("in"), int(出L.get("drops") or 0)))
    else:
        行们.append("      llm 未出结果:%s" % (str(出L.get("why") or ""))[:80])
    return 证


def _该回落(出L):
    """快路径没给结果,或根本没走到模型(下载/解析失败、整批失败)→ 回落原逐篇路径;费用拒/身份不符/模型已调用不回落。"""
    if not 出L:
        return True
    if (出L.get("身份") or {}).get("passed") is False or 出L.get("ok"):
        return False
    if "费用" in str(出L.get("why") or ""):
        return False
    return not (出L.get("秒") or {}).get("模型")


def _分流取证(候选, 摘要, 工, 快并发, 慢并发, 日志):
    """提取方式=llm:有 x_pdf_oss_key 且审计不在须新件→签URL直读;其余→批量下载(≤慢并发路)→本地 path;
    两批都整批交 快路径(只用模型一路)。返回 {条目id: 证};回落的在慢池里走原 工(e)。"""
    from concurrent.futures import ThreadPoolExecutor
    库费用 = _库费用上限()
    题 = {e["id"]: e.get("title") for e, _ in 候选}
    证们, 快工, 下载们 = {}, [], []
    for e, _缺 in 候选:
        a = e.get("attrs") or {}
        doi = str(a.get("doi") or "").strip()
        审 = 审计判定(doi)
        key = str(a.get("x_pdf_oss_key") or "").strip()
        url = _签url(key) if key and not (审 and 审["类"] in 须新件) else None
        (快工 if url else 下载们).append((e, 审, key, url))
    # 无 DOI 且无现成原文:先批量按「标题+作者」补 DOI(只用于下载,不回写库)
    补到, 补不到 = [], []
    无doi = [x for x in 下载们 if not str((x[0].get("attrs") or {}).get("doi") or "").strip()]
    补表 = {}
    if 无doi:
        from concurrent.futures import ThreadPoolExecutor as _TP
        with _TP(max_workers=max(1, min(4, len(无doi)))) as 池0:
            for x, r in zip(无doi, 池0.map(lambda x: _补DOI一篇(x[0].get("title") or "", 库内作者们(x[0])), 无doi)):
                e0 = x[0]
                if r and r.get("doi"):
                    补表[e0["id"]] = r["doi"]
                    补到.append({"条目": e0["id"], "标题": (e0.get("title") or "")[:90], "DOI": r["doi"],
                                "来源": r.get("来源"), "依据": r.get("依据"), "写库": False})
                else:
                    补不到.append(e0["id"])

    def 作业(e, 位置):
        库作者 = 库内作者们(e)
        j = {"id": e["id"], "标题": e.get("title") or "", "作者": ",".join(库作者[:4]), "作者们": 库作者,
             "key": str((e.get("attrs") or {}).get("x_pdf_oss_key") or "")}
        j.update(位置)
        return j

    def 并入(批, 结果, 统计):
        with _摘要锁:
            摘要["外部调用数"] += int(统计.get("调用数") or 0)
            摘要["llm调用"] += int(统计.get("调用数") or 0)
            摘要["llm费用"] = round(float(摘要["llm费用"]) + float(统计.get("费用") or 0), 6)
            摘要["网关重试"] = 摘要.get("网关重试", 0) + int(统计.get("重试数") or 0)
            for i, r in 结果.items():
                if (r or {}).get("ok"):
                    _记丢弃(摘要, i, 题.get(i), r, "快路径")
            总 = 摘要.setdefault("快路径", {})
            for k, v in 统计.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    总[k] = round(总.get(k, 0) + v, 4)
                elif k == "失败":
                    总.setdefault("失败", []).append(v)

    结果A, 统计A, 线A = {}, {}, None
    if 快工:
        jobs = [作业(e, {"url": url}) for e, 审, key, url in 快工]
        def 跑A():
            r, st = _跑快批(jobs, 快并发, 库费用, float(摘要.get('llm费用') or 0))
            结果A.update(r)
            统计A.update(st)
        线A = threading.Thread(target=跑A, daemon=True)
        线A.start()
        日志("  分流:%d 篇走 OSS 快路径;%d 篇先批量下载(≤%d 路)" % (len(快工), len(下载们), 慢并发))
    else:
        日志("  分流:无 OSS 现成件;%d 篇先批量下载(≤%d 路)" % (len(下载们), 慢并发))

    def 下一篇(项):
        e, 审, key, url = 项
        try:
            有doi = bool(str((e.get("attrs") or {}).get("doi") or "").strip())
            if 有doi:
                审2, 源, 头行 = _取源(e)
            elif e["id"] in 补表:
                审2, 源, 头行 = _取源(e, doi=补表[e["id"]])
                头行 = ["      无 DOI,%s 补到 %s(仅用于下载,未回写)" % ("Crossref/OpenAlex", 补表[e["id"]])] + 头行
            else:
                审2, 源, 头行 = _取源(e, doi="", 题名模式=True)
                头行 = ["      无 DOI 且补不到,按标题交 外部下载器"] + 头行
            return 项, 审2, 源, 头行
        except Exception as exc:
            doi_ = str((e.get("attrs") or {}).get("doi") or "").strip()
            return 项, 审计判定(doi_), {"ok": False, "doi": doi_, "why": "异常:%s: %s" % (type(exc).__name__, exc)}, []

    下完 = []
    if 下载们:
        with ThreadPoolExecutor(max_workers=max(1, 慢并发)) as 池:
            下完 = list(池.map(下一篇, 下载们))
    jobsB, 下载源 = [], {}
    for 项, 审2, 源, 头行 in 下完:
        e = 项[0]
        下载源[e["id"]] = (审2, 源, 头行)
        if 源.get("ok") and (源.get("format") == "pdf"):
            jobsB.append(作业(e, {"path": 源["file"]}))
    if 线A:
        线A.join()
    并入("A", 结果A, 统计A)
    结果B, 统计B = {}, {}
    if jobsB:
        结果B, 统计B = _跑快批(jobsB, 快并发, 库费用, float(摘要.get("llm费用") or 0))
        并入("B", 结果B, 统计B)
    if 统计A.get("失败") or 统计B.get("失败"):
        日志("  快路径整批失败,相关篇回落原逐篇路径:%s" % (统计A.get("失败") or 统计B.get("失败")))

    回落 = []
    for e, 审, key, url in 快工:
        出L = 结果A.get(e["id"])
        if _该回落(出L):
            回落.append(e)
            continue
        _记录llm(e, str((e.get("attrs") or {}).get("doi") or "").strip(), e.get("title") or "", 出L)
        证们[e["id"]] = _快证(审, {"ok": True, "file": key, "format": "pdf", "source": "oss", "doi": ""}, 出L)
    for 项, 审2, 源, 头行 in 下完:
        e = 项[0]
        if not 源.get("ok"):
            证们[e["id"]] = {"审": 审2, "源": 源, "日志": list(头行), "路们": [], "路径们": [],
                           "md信息": None, "核": None, "出L": None, "格式": ""}
            continue
        if 源.get("format") != "pdf":
            回落.append(e)       # xml 等非 PDF:原逐篇路径(规则路 XML 优先)
            continue
        出L = 结果B.get(e["id"])
        if _该回落(出L):
            回落.append(e)
            continue
        _记录llm(e, str((e.get("attrs") or {}).get("doi") or "").strip(), e.get("title") or "", 出L)
        证 = _快证(审2, 源, dict(出L, _头行=头行))
        证们[e["id"]] = 证
    if 回落:
        摘要.setdefault("快路径", {})["回落篇数"] = len(回落)
        with ThreadPoolExecutor(max_workers=max(1, 慢并发)) as 池:
            for e, 证 in zip(回落, 池.map(工, 回落)):
                证们[e["id"]] = 证
    下载成功 = sum(1 for _, _a, 源, _h in 下完 if 源.get("ok"))
    摘要["分拣"] = {"有原文(快)": len(快工), "有DOI无原文": len(下载们) - len(无doi), "无DOI无原文": len(无doi),
                  "补到DOI": len(补到), "按题名交下载": len(补不到),
                  "下载成功": 下载成功, "仍待原文": len(下完) - 下载成功}
    摘要["补到DOI清单"] = 补到
    摘要.setdefault("快路径", {}).update({"OSS篇": len(快工), "下载篇": len(下载们)})
    return 证们


def 清洗存量(lib, 写=False):
    if 写:
        with L.locked(lib):
            return _清洗存量(lib, 写)
    return _清洗存量(lib, 写)


def _清洗存量(lib, 写):
    """存量清洗(不联网、不调模型):对库里已有的 通讯名清单(宽模式:只剥邮箱/前缀/残片,不按名单删)与
    基金号清单(拒页码/长句,NFKC 归一)逐篇清洗;改动的旧值进 edits(by=补全原文,why=存量清洗)。
    manual 来源不动。返回 {库, 篇数, 改动篇, 清洗通讯, 清洗基金号, 明细[(条目,字段,旧,新)]};写=True 时 L.save 一次(自带备份)。"""
    条目们 = L.entries(lib)
    明 = []
    for e in 条目们:
        if e.get("kind") != "papers":
            continue
        a = e.get("attrs") or {}
        for f, 清 in (("corresponding_authors_extracted", lambda v: 清通讯清单(v, None, 严=False)[0]),
                      ("grant_codes", 归一编号)):
            k = 字段键(e, f)
            旧 = a.get(k)
            if not (isinstance(旧, list) and 旧):
                continue
            pe = (a.get("x__prov") or {}).get(f) if isinstance(a.get("x__prov"), dict) else None
            if f == "grant_codes" and any(not isinstance(x, str) for x in 旧):
                continue      # 结构化(dict)基金项不动
            新 = 清(旧)
            if 新 == 旧:
                continue
            if 等级(f, (pe or {}).get("src") if isinstance(pe, dict) else "") == "manual":
                记人工差异(e, f, 新, "存量清洗")
                continue
            a[k] = 新
            if not 新 and isinstance(a.get("x__prov"), dict):
                a["x__prov"].pop(f, None)
            e.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
                "why": "存量清洗 %s:%s → %s" % (f, json.dumps(旧, ensure_ascii=False)[:200], json.dumps(新, ensure_ascii=False)[:200])})
            明.append((e["id"], f, 旧, 新))
    for e in 条目们:                       # 基金号回填:历史上被别名写进 x_grants,查库只读 x_grant_codes;取来源记录 quotes 的 code(全),无则 x_grants 的 award_id
        if e.get("kind") != "papers":
            continue
        a = e.get("attrs") or {}
        pe = (a.get("x__prov") or {}).get("grant_codes") if isinstance(a.get("x__prov"), dict) else None
        pe = pe if isinstance(pe, dict) else {}
        if a.get("x_grant_codes") or a.get("x_wrong_fulltext") or not (pe.get("src") == "pdf_extract" or str(a.get("x_grants_source") or "") == "pdf_extract"):
            continue
        g = a.get("x_grants")
        码 = 归一编号([q.get("code") for q in (pe.get("quotes") or []) if isinstance(q, dict) and q.get("code")]
                     or ([x.get("award_id") for x in g if isinstance(x, dict) and x.get("award_id")] if isinstance(g, list) else []))
        if not 码:
            continue
        a["x_grant_codes"] = 码
        e.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
            "why": "存量回填 grant_codes:取自 pdf_extract 的来源记录/x_grants,查库只读 x_grant_codes"})
        明.append((e["id"], "grant_codes", [], 码))
    for e in 条目们:                       # 单位:署名里每位作者的单位、affiliations_unique 拆分+归一去重
        if e.get("kind") != "papers":
            continue
        a = e.get("attrs") or {}
        for f, 清 in (("authorships", 拆署名单位), ("affiliations_unique", 归一单位)):
            k = 字段键(e, f)
            旧 = a.get(k)
            if not (isinstance(旧, list) and 旧):
                continue
            pe = (a.get("x__prov") or {}).get(f) if isinstance(a.get("x__prov"), dict) else None
            新 = 清(旧)
            if 新 == 旧:
                continue
            if 等级(f, (pe or {}).get("src") if isinstance(pe, dict) else "") == "manual":
                记人工差异(e, f, 新, "存量清洗")
                continue
            a[k] = 新
            e.setdefault("edits", []).append({"at": str(今()), "by": "补全原文",
                "why": "存量清洗 %s:单位拆分/归一去重(旧值 %s)" % (f, json.dumps(旧, ensure_ascii=False)[:300])})
            明.append((e["id"], f, "(见 edits)", "(单位去重/拆分)"))
    if 写 and 明:
        L.save(lib, 条目们)
    return {"库": lib, "改动篇": len({x[0] for x in 明}), "清洗单位": sum(1 for x in 明 if x[1] in ("authorships", "affiliations_unique")), "清洗通讯": sum(1 for x in 明 if x[1] == "corresponding_authors_extracted"),
            "清洗基金号": sum(1 for x in 明 if x[1] == "grant_codes"), "明细": 明, "试算": not 写}


原文入库函数 = None   # 可注入:fn(lib, 条目, 文件, 核, 来源) -> {ok, why, 跳过?};None=上传原文.存一篇


def _原文入库(lib, 待写, 写):
    """本地下载的 PDF(非用户上传/OSS 现成件)且身份核验明确通过、条目尚无 x_pdf_oss_key → 存论文库并写本库指针。
    试算只计数;失败只记,不挡字段写入。"""
    出 = {"成功": 0, "失败": [], "跳过": 0, "试算": not 写}
    for w in 待写:
        源, e = w["源"], w["e"]
        if not (源.get("ok") and 源.get("format") == "pdf" and 源.get("file")):
            continue
        if (源.get("source") or "") in ("user_upload", "oss"):
            continue
        if w.get("核过") is None or str((e.get("attrs") or {}).get("x_pdf_oss_key") or "").strip():
            出["跳过"] += 1
            continue
        if not 写:
            出["成功"] += 1
            continue
        try:
            if 原文入库函数:
                r = 原文入库函数(lib, e, 源["file"], w["核过"], 源.get("source") or "")
            else:
                import 上传原文 as U
                r = U.存一篇(lib, e, 源["file"], w["核过"], 来源=源.get("source") or "")
        except Exception as ex:
            r = {"ok": False, "why": "%s: %s" % (type(ex).__name__, str(ex)[:120])}
        if r.get("ok"):
            出["成功"] += 1
        elif r.get("跳过"):
            出["跳过"] += 1
        else:
            出["失败"].append({"条目": e.get("id"), "why": r.get("why")})
    return 出


def 跑一库(lib, 规范, 写=False, 篇数=0, 种子=0, 只=None, 重补=False, 日志=None, 用锁=False, 并发=1, 快并发=64):
    """用锁=True 时整个库的处理持有按库 flock 锁「库写-<库>」(跑批才用;离线自测不加锁)。"""
    if 用锁:
        with S.进程锁("库写-" + lib):
            return _跑一库(lib, 规范, 写, 篇数, 种子, 只, 重补, 日志, 并发, 快并发)
    return _跑一库(lib, 规范, 写, 篇数, 种子, 只, 重补, 日志, 并发, 快并发)


def _跑一库(lib, 规范, 写=False, 篇数=0, 种子=0, 只=None, 重补=False, 日志=None, 并发=1, 快并发=64):
    日志 = 日志 or (lambda *a: print(*a, flush=True))
    条目们 = L.entries(lib)
    基 = json.loads(json.dumps(条目们)) if 写 else None   # 写回时据此只并入本次改动,见 库.合并存
    论文 = [e for e in 条目们 if (e.get("kind") or "") == "papers"]
    档案 = L.profile(lib)
    变体 = 姓名们(None, 档案)
    候选 = []
    for e in 论文:
        选上, 缺 = 选(e, 规范, 重补, 强制=bool(提取配置.get("强制")))
        if 选上:
            候选.append((e, 缺))
    if 只:
        候选 = [(e, 缺) for e, 缺 in 候选 if e["id"] in 只]
    if 篇数 and len(候选) > 篇数:
        import random
        rnd = random.Random(种子 or 0)
        候选 = rnd.sample(候选, 篇数)
    统计 = collections.Counter()
    记录, 待人工们, 冲突们, 姓名缺, 缺漏们 = [], [], [], [], []
    身份不符们 = []
    形态替换 = set()
    增益 = collections.defaultdict(collections.Counter)
    对比, 不一致们 = {}, []
    摘要 = {"库": lib, "论文数": len(论文), "选中": len(候选), "有原文": 0, "取不到原文": 0,
            "字段写入": 0, "字段升级": 0, "字段补全": 0, "基金号形态替换": 0, "标缺": 0, "不动": 0, "manual": 0, "冲突": 0, "缺漏分类": {},
            "待人工": 0, "派生": 0, "外部调用数": 0, "失败原因": None, "库内改动": 0, "试算": not 写,
            "姓名变体": 变体, "提取方式": 提取配置["方式"], "身份不符": 0, "quote丢弃": 0,
            "llm调用": 0, "llm费用": 0.0, "通讯重试": {"试": 0, "得": 0}, "网关重试": 0,
            "费用超限": False, "未处理": 0, "库费用上限": _库费用上限(),
            "派生翻转_真转假": 0, "常用单位": [],
            "审计重取": {}, "审计未拦截": 0, "审计版注": 0}
    if not 变体:
        名 = (档案 or {}).get("name") if isinstance(档案, dict) else ""
        if 名:
            姓名缺.append("库 %s(档案名:%s):有中文名,缺英文署名写法 —— 请在 档案.json 补「姓名变体」列表,如 [\"%s\", \"Wei Zhang\", \"W. Zhang\"]" % (lib, 名, 名))
        else:
            姓名缺.append("库 %s:档案.json 无 姓名变体 也无 name" % lib)
    常用 = 常用单位(条目们, 变体)
    摘要["常用单位"] = 常用
    def 工(e):
        """线程内:只取证,不碰共享状态(摘要费用等经 _摘要锁);异常不抛,标该篇待原文。"""
        if _超费用(摘要):
            return {"跳过": True}
        try:
            return _取证一篇(e, 摘要)
        except _费用拒:
            return {"跳过": True}
        except Exception as exc:
            doi_ = str((e.get("attrs") or {}).get("doi") or "").strip()
            return {"审": 审计判定(doi_), "源": {"ok": False, "doi": doi_, "why": "异常:%s: %s" % (type(exc).__name__, exc)},
                    "日志": ["      取证异常:%s: %s" % (type(exc).__name__, str(exc)[:100])],
                    "路们": [], "路径们": [], "md信息": None, "核": None, "出L": None, "格式": ""}

    分流 = 提取配置["方式"] == "llm" and 候选 and _快可用()
    预取 = _分流取证(候选, 摘要, 工, max(1, int(快并发 or 64)), max(1, int(并发 or 1)), 日志) if 分流 else None

    def 证们():
        if 预取 is not None:
            for i, (e, 缺) in enumerate(候选, 1):
                证 = 预取[e["id"]]
                if _超费用(摘要) and 证.get("出L") is not None and not 证["出L"].get("ok") and "费用" in str(证["出L"].get("why") or ""):
                    证 = {"跳过": True}
                yield i, e, 缺, 证
            return
        n = max(1, int(并发 or 1))
        if n <= 1:
            for i, (e, 缺) in enumerate(候选, 1):
                yield i, e, 缺, 工(e)
            return
        from concurrent.futures import ThreadPoolExecutor
        池 = ThreadPoolExecutor(max_workers=n)
        try:
            futs = [池.submit(工, e) for e, _ in 候选]
            for i, (e, 缺) in enumerate(候选, 1):
                yield i, e, 缺, futs[i - 1].result()
        finally:
            池.shutdown(wait=False, cancel_futures=True)

    待写 = []
    生成 = 证们()
    for i, e, 缺, 证 in 生成:
        if 证.get("跳过"):
            摘要["费用超限"] = True
            摘要["未处理"] = len(候选) - i + 1
            日志("  llm费用 %.4f 已达库费用上限 %.2f,停止本库后续 %d 篇" % (摘要["llm费用"], _库费用上限(), 摘要["未处理"]))
            break
        doi = str((e.get("attrs") or {}).get("doi") or "").strip()
        标题 = e.get("title") or ""
        日志("  [%d/%d] %s %s" % (i, len(候选), e["id"], 标题[:50]))
        for 行 in 证["日志"]:
            日志(行)
        审, 源 = 证["审"], 证["源"]
        统计["取原文"] += 1
        摘要["外部调用数"] += 1
        版注, 审槽 = "", None
        if 审 and 审["类"] in 须新件:
            审槽 = 摘要["审计重取"].setdefault(审["类"], {"需": 0, "取到": 0, "未取到": 0, "条目": []})
            审槽["需"] += 1
            审槽["条目"].append({"条目": e["id"], "DOI": doi, "类": 审["类"], "处": 审["处"][:3]})
        elif 审 and 审["类"] == "同篇异版":
            版注 = "同篇异版:首页印 %s(缓存身份审计 2026-10-20)" % (审["印的DOI"][0] if 审["印的DOI"] else "另一 DOI")
            摘要["审计版注"] += 1
        路们, 路径们, md信息 = 证["路们"], 证["路径们"], 证["md信息"]
        格式 = 证["格式"]
        if not 源.get("ok"):
            摘要["取不到原文"] += 1
        if 源.get("ok"):
            摘要["有原文"] += 1
        if 审槽 is not None:
            审槽["取到" if 源.get("ok") else "未取到"] += 1
        if 源.get("ok"):
            核 = 证.get("核")
            if 核 is not None and not 核.get("passed"):
                摘要["身份不符"] += 1
                身份不符们.append({"条目": e["id"], "DOI": doi, "标题": 标题[:90],
                                  "原文": Path(源["file"]).name,
                                  "原因": ";".join((核.get("why") or [])[:2]) or "核验未过"})
                at0 = str(今())
                for f in 内容字段:
                    pe0 = (e.setdefault("attrs", {}).setdefault("x__prov", {}) or {}).get(f)
                    记录.append({"条目": e["id"], "字段": f, "动作": "身份不符",
                                 "旧": (e.get("attrs") or {}).get(字段键(e, f)), "旧src": (pe0 or {}).get("src") if isinstance(pe0, dict) else "",
                                 "新": None, "新src": "pdf_extract",
                                 "why": "原文身份不符,不提取:%s" % (";".join((核.get("why") or [])[:2]))})
                统计["身份不符"] += 1
                continue
            出L = 证.get("出L")
            if 出L is not None and not 出L.get("ok"):
                缺漏们.append({"条目": e["id"], "字段": "llm", "分类": "B方案未出结果",
                              "原因": 出L.get("why") or "llm 未出结果",
                              "why": 出L.get("why") or "llm 未出结果", "格式": 格式})
        合 = 合并两路(路们, 内容字段) if 路们 else {}
        if 版注 and 合:
            for f in 内容字段:
                pr = 合.get(f, {}).get("prov")
                if isinstance(pr, dict):
                    pr["version_note"] = 版注
        if not 路们:
            合 = {f: {"决定": "无", "miss": "not_attempted", "why": ("取不到原文：%s" if not 源.get("ok") else "未提取到：%s") % (源.get("why") or (证.get("出L") or {}).get("why") or "")}
                  for f in 内容字段}
        核0 = 证.get("核")
        身0 = (证.get("出L") or {}).get("身份")
        核过 = (核0 if isinstance(核0, dict) and 核0.get("passed") is True
              else (身0 if isinstance(身0, dict) and 身0.get("passed") is True else None))
        待写.append({"e": e, "合": 合, "源": 源, "路径们": 路径们, "md信息": md信息, "标题": 标题, "doi": doi, "核过": 核过,
                   "需摘要": bool(路们 and (合.get("abstract", {}).get("决定") == "无") and doi)})
    生成.close()
    # ---- 批量一步:摘要缺项(DOI 出版商接口),并发取回后统一落到各篇的 合 ----
    需 = [w for w in 待写 if w["需摘要"]]
    if 需:
        from concurrent.futures import ThreadPoolExecutor
        def 取摘要(w):
            return 跑fn("摘要", w["doi"], 60)
        with ThreadPoolExecutor(max_workers=max(1, min(摘要并发, len(需)))) as 池:
            结果们 = list(池.map(取摘要, 需))
        for w, (dA, rcA, _e, _诊) in zip(需, 结果们):
            vA = ((dA or {}).get("value") or {}).get("abstract") if isinstance(dA, dict) else None
            srcA = ((vA or {}).get("prov") or {}).get("src") or ""
            摘要["外部调用数"] += 1
            if isinstance(vA, dict) and vA.get("value") and 等级("abstract", srcA) == "第一":
                w["合"]["abstract"] = {"决定": "用", "值": vA["value"], "prov": dict(vA.get("prov") or {}, note="DOI 出版商接口"),
                                      "待人工": False, "路": "doi接口"}
            else:
                w["合"]["abstract"] = {"决定": "无", "miss": "source_missing",
                                      "why": "DOI 接口只回二手源(%s),按规范不采" % (srcA or "无")}
        摘要["摘要批量"] = len(需)
    # ---- 统一合并写入(按候选原序;库只在最后 L.save 一次) ----
    for w in 待写:
        e, 合, 源, 路径们, md信息, 标题, doi = w["e"], w["合"], w["源"], w["路径们"], w["md信息"], w["标题"], w["doi"]
        for f in 内容字段:
            if f not in 合:
                continue
            项 = 合[f]
            if 项.get("待人工"):
                摘要["待人工"] += 1
                待人工们.append({"条目": e["id"], "标题": 标题[:80], "字段": f, "两边": 项["两边"]})
                continue
            旧值 = (e.get("attrs") or {}).get(字段键(e, f))
            旧pe = ((e.get("attrs") or {}).get("x__prov") or {}).get(f) or {}
            旧src = 旧pe.get("src") if isinstance(旧pe, dict) else ""
            if 项["决定"] == "用":
                if 项.get("增益"):
                    for k, v in 项["增益"].items():
                        if k != "各路":
                            增益[f][k] += v
                    for n2, cnt in (项["增益"].get("各路") or {}).items():
                        增益[f]["路:" + n2] += cnt
                项["prov"] = dict(项.get("prov") or {})
                if 路径们:
                    项["prov"].setdefault("paths", list(路径们))
                if md信息 and md信息.get("cached") is not None:
                    项["prov"]["cached"] = md信息["cached"]
                cmp = _对比(对比, f, 旧值, 项["值"], 旧src, 项.get("prov"), e["id"])
                if cmp.get("判定") in ("不一致", "形态异常"):
                    不一致们.append(cmp)
                if cmp.get("判定") == "新缺":
                    记缺漏(摘要, 缺漏们, e["id"], f, 项, 源.get("format"))
                _新署 = (合.get("authorships") or {}).get("值") if (合.get("authorships") or {}).get("决定") == "用" else None
                动 = 写一个(e, 规范, f, 项["值"], 项["prov"], 记录, 作者们=_新署)
                if 动 == "待人工":
                    摘要["待人工"] += 1
                    待人工们.append({"条目": e["id"], "标题": 标题[:80], "字段": f, "两边": [{"路": "新值", "值": 项["值"]}, {"路": "旧值", "值": 旧值}]})
            else:
                _对比(对比, f, 旧值, None, 旧src, None, e["id"])
                原因 = "取不到原文：%s" % (源.get("why") or "") if not 源.get("ok") else "原文无此项：%s" % (项.get("why") or "")
                动 = 写缺(e, f, "not_attempted" if not 源.get("ok") else "source_missing", 原因, 记录)
                if 有值(旧值):   # 库里已有值、新提取缺 —— 需要分类计数
                    记缺漏(摘要, 缺漏们, e["id"], f, 项, 源.get("format"), 原因)
            统计[动] += 1
            if 项["决定"] == "用":
                cmp2 = 比对(f, 旧值, 项["值"]) if 有值(旧值) and 有值(项.get("值")) else ("", "")
                if cmp2[0] == "形态异常" and 动 in ("升级", "替换"):
                    形态替换.add((e["id"], f))
            键 = {"写": "字段写入", "升级": "字段升级", "覆盖": "字段升级", "补单位": "字段补全", "替换": "基金号形态替换",
                 "标缺": "标缺", "不动": "不动", "manual": "manual", "冲突": "冲突"}.get(动)
            if 键:
                摘要[键] += 1
            if 动 == "冲突":
                冲突们.append(记录[-1])
        派生(e, 规范, 变体, 记录, 条目们, 常用=常用, 待人工们=待人工们)
        摘要["派生"] = sum(1 for r in 记录 if r["动作"] == "派生")
        if 写:
            s = 取标记(e)
            note = ((e.get("source") or {}).get("note") or "")
            note = re.sub(标记词 + r"@\d{4}-\d{2}-\d{2}\s*;?\s*", "", note).strip("; ")
            e.setdefault("source", {})["note"] = (note + "; " if note else "") + "%s@%s" % (标记词, 今())
    摘要["并集增益"] = {f: dict(c) for f, c in 增益.items()}
    摘要["派生"] = sum(1 for r in 记录 if r["动作"] == "派生")
    摘要["冲突"] = sum(1 for r in 记录 if r["动作"] == "冲突")
    摘要["补单位人数"] = sum(r.get("补人数", 0) for r in 记录)
    摘要["派生翻转_真转假"] = sum(1 for r in 记录 if r.get("翻转"))
    摘要["待人工"] = len(待人工们)
    摘要["原文入库"] = _原文入库(lib, 待写, 写)
    if 写:
        L.合并存(lib, 基, 条目们)   # 跑批期间到达的 amend 等改动保留
        L.log(lib, by="补全原文", 选中=len(候选), 写=摘要["字段写入"], 升级=摘要["字段升级"], 试算=False)
    摘要["库内改动"] = sum(1 for r in 记录 if r["动作"] in ("写", "升级", "派生", "标缺"))
    摘要["字段对比"] = {f: dict(c) for f, c in 对比.items()}
    摘要["一致率"] = {f: (round(c["一致"] / max(1, c["一致"] + c["不一致"]), 3)) for f, c in 对比.items()}
    摘要["形态异常数"] = sum(1 for x in 不一致们 if x.get("判定") == "形态异常")
    摘要["基金号形态替换"] = len(形态替换)
    摘要["形态替换清单"] = sorted(x[0] + ":" + x[1] for x in 形态替换)
    摘要["缺漏主桶"] = {f: dict(collections.Counter({桶名(k2): 0 for k2 in 分类桶})) for f in 摘要.get("缺漏分类", {})}
    for f, c in 摘要.get("缺漏分类", {}).items():
        for k2, v2 in c.items():
            摘要["缺漏主桶"][f][桶名(k2)] += v2
        for k3 in list(摘要["缺漏主桶"][f]):
            if not 摘要["缺漏主桶"][f][k3]:
                del 摘要["缺漏主桶"][f][k3]
    丢们 = sorted(摘要.pop("_丢弃", []), key=lambda x: x["条目"])   # 稳定排序:产物与并发数无关
    return 摘要, {"quote丢弃": 丢们, "记录": 记录, "待人工": 待人工们, "冲突": 冲突们, "姓名缺": 姓名缺,
                "对比": 对比, "不一致": 不一致们, "缺漏": 缺漏们, "身份不符": 身份不符们}


def 报告md(摘要们, 明细们, 库们):
    Ls = ["# 补全原文%s" % ("试算报告" if 摘要们 and 摘要们[0].get("试算") else "报告"), "",
          "库:%s。%s" % ("、".join(库们), "只读试算,未写任何库。" if 摘要们 and 摘要们[0].get("试算") else "已落盘(写前备份)。"), ""]
    for 摘要, 明 in zip(摘要们, 明细们):
        Ls += ["## %s" % 摘要["库"], "",
               "| 项 | 数 |", "|---|---|"]
        for k in ("论文数", "选中", "有原文", "取不到原文", "提取方式", "身份不符", "字段写入", "字段升级",
                  "字段补全", "补单位人数", "基金号形态替换", "标缺", "不动", "manual", "冲突", "待人工", "派生",
                  "外部调用数", "llm调用", "quote丢弃", "llm费用", "库费用上限", "费用超限", "未处理",
                  "通讯重试", "网关重试", "派生翻转_真转假", "库内改动"):
            if k in 摘要:
                Ls.append("| %s | %s |" % (k, 摘要[k]))
        if 摘要.get("分拣"):
            Ls += ["", "### 分拣(提取=llm,模型一路)", "", "| 类 | 数 |", "|---|---|"]
            for k, v in 摘要["分拣"].items():
                Ls.append("| %s | %s |" % (k, v))
            if 摘要.get("摘要批量"):
                Ls.append("| 批量摘要接口 | %s |" % 摘要["摘要批量"])
            补 = 摘要.get("补到DOI清单") or []
            if 补:
                Ls += ["", "**补到的 DOI(仅用于下载,未写回库,请过目)**：", "",
                       "| 条目 | 标题 | DOI | 来源 | 依据 |", "|---|---|---|---|---|"]
                for x in 补:
                    Ls.append("| %s | %s | %s | %s | %s |" % (x["条目"], x["标题"], x["DOI"], x["来源"], x["依据"]))
        if 摘要.get("审计清单"):
            审 = 摘要["审计清单"]
            Ls += ["", "### 缓存身份审计清单", "",
                   "清单:%s；条目 %s 个；%s" % (审.get("路径") or "（未给）", 审.get("条目"), 审.get("说明") or "")]
            重 = 摘要.get("审计重取") or {}
            if 重:
                Ls += ["", "| 审计判定 | 需重取 | 取到新原文 | 未取到(标待原文) | 取到比例 |", "|---|---|---|---|---|"]
                for 类, c in sorted(重.items()):
                    需 = c.get("需", 0)
                    比 = ("%.0f%%" % (100.0 * c.get("取到", 0) / 需)) if 需 else "-"
                    Ls.append("| %s | %d | %d | %d | %s |" % (类, 需, c.get("取到", 0), c.get("未取到", 0), 比))
                for 类, c in sorted(重.items()):
                    if c.get("未取到"):
                        Ls += ["", "**%s 未取到(%d 篇)**：" % (类, c["未取到"]) +
                               "、".join("%s(%s)" % (x["条目"], x["DOI"]) for x in c["条目"]
                                        if x.get("类") == 类) ]
            else:
                Ls += ["", "本库没有命中审计清单的论文。"]
            if 摘要.get("审计版注"):
                Ls.append("")
                Ls.append("同篇异版 %d 篇:提取后在溯源记 version_note。" % 摘要["审计版注"])
        if 摘要.get("姓名变体"):
            Ls.append("")
            Ls.append("姓名变体:%s" % "、".join(摘要["姓名变体"]))
            Ls.append("")
            Ls.append("常用单位(从本库已有条目统计,缩写署名须单位命中才认本人):%s" % (
                "、".join(摘要.get("常用单位") or []) or "（无 —— 缩写署名一律判不了,标待人工）"))
        翻们 = [r for r in 明.get("记录", []) if r.get("翻转")]
        if 翻们:
            Ls += ["", "### 派生翻转 真→假(%d 条;旧值与旧来源已进 edits)" % len(翻们)]
            for r in 翻们[:60]:
                Ls.append("- `%s` %s:旧 %s(%s)→新 %s" % (r["条目"], r["字段"], r.get("旧"), r.get("旧src") or "-", r.get("值")))
        if 摘要.get("费用超限"):
            Ls += ["", "**费用超限**:llm费用 %s 达库费用上限 %s,已停止,未处理 %s 篇(可调高上限续跑)。" % (
                摘要.get("llm费用"), 摘要.get("库费用上限"), 摘要.get("未处理"))]
        if 明["姓名缺"]:
            Ls += ["", "**需要维护者补的人**：" + "；".join(明["姓名缺"])]
        if 明.get("quote丢弃"):
            格 = lambda v: " ".join(str(v or "").split()).replace("|", "\\|")
            Ls += ["", "### quote 丢弃明细(%d 处)" % len(明["quote丢弃"]), "",
                   "| 条目 | 字段 | 值 | 模型给的 quote | 原因 | 页 | 路 | 次 | 采用 |", "|---|---|---|---|---|---|---|---|---|"]
            for x in 明["quote丢弃"]:
                Ls.append("| %s |" % " | ".join(格(v) for v in (
                    x["条目"], x.get("field"), x.get("value"), x.get("quote"), x.get("why"), x.get("页"),
                    x["路"], x["次"], "是" if x["采用"] else "否")))
        if 明.get("身份不符"):
            Ls += ["", "### 原文身份不符(未提取)", "",
                   "| 条目 | DOI | 标题 | 取到的原文 | 原因 |", "|---|---|---|---|---|"]
            for x in 明["身份不符"][:40]:
                Ls.append("| %s | %s | %s | %s | %s |" % (x["条目"], x["DOI"], x["标题"], x["原文"], x["原因"]))
        if 摘要.get("字段对比"):
            Ls += ["", "### 逐字段对比(新提取 vs 现有库值)", "",
                   "| 字段 | 一致 | 不一致 | 一致率 | 形态异常 | 新多出 | 新缺 | 两边都无 |", "|---|---|---|---|---|---|---|---|"]
            for f, c in 摘要["字段对比"].items():
                Ls.append("| %s | %d | %d | %.0f%% | %d | %d | %d | %d |" % (
                    f, c.get("一致", 0), c.get("不一致", 0), 100 * 摘要["一致率"].get(f, 0), c.get("形态异常", 0),
                    c.get("新多出", 0), c.get("新缺", 0), c.get("两边都无", 0)))
            if 明.get("不一致"):
                Ls += ["", "### 不一致清单(各字段最多 10 条)"]
                按 = collections.defaultdict(list)
                for x in 明["不一致"]:
                    按[x["字段"]].append(x)
                for f, xs in 按.items():
                    Ls.append("")
                    Ls.append("**%s**" % f)
                    for x in xs[:10]:
                        Ls.append("- `%s`（%s%s）" % (x["条目"], x.get("判定") or "",
                                                   ("·" + x["说明"]) if x.get("说明") else ""))
                        Ls.append("  - 库里(%s)：%s" % (x.get("库里src") or "-", json.dumps(x["库里"], ensure_ascii=False)[:300]))
                        Ls.append("  - 新提取(%s)：%s" % (x.get("新src") or "-", json.dumps(x["新提取"], ensure_ascii=False)[:300]))
                        if x.get("新ev"):
                            Ls.append("  - 证据：%s" % str(x["新ev"])[:300].replace("\n", " "))
        if 摘要.get("缺漏主桶"):
            Ls += ["", "### 新提取缺 · 四类汇总", "", "| 字段 | " + " | ".join(分类桶) + " |",
                   "|---|" + "---|" * len(分类桶)]
            for f, c in 摘要["缺漏主桶"].items():
                Ls.append("| %s | " % f + " | ".join(str(c.get(b, 0)) for b in 分类桶) + " |")
        if 摘要.get("缺漏分类"):
            Ls += ["", "### 新提取缺 · 细因", "", "| 字段 | 分类 | 条数 |", "|---|---|---|"]
            for f, c in 摘要["缺漏分类"].items():
                for k2, v2 in c.most_common():
                    Ls.append("| %s | %s | %d |" % (f, k2, v2))
            if 明.get("缺漏"):
                Ls += ["", "逐条:"]
                for x in 明["缺漏"]:
                    Ls.append("- `%s` %s · %s · %s（%s）" % (x["条目"], x["字段"], x["分类"],
                            x.get("格式") or "-", (x.get("why") or "")[:90].replace("\n", " ")))
        if 明["待人工"]:
            Ls += ["", "### 待人工(两路不一致,不择优)"]
            for x in 明["待人工"][:30]:
                Ls.append("- `%s` %s · %s" % (x["条目"], x["标题"], x["字段"]))
                for b in x["两边"]:
                    if isinstance(b, dict):
                        Ls.append("  - %s：%s" % (b.get("路"), json.dumps(b.get("值"), ensure_ascii=False)[:300]))
                    else:
                        Ls.append("  - %s" % json.dumps(b, ensure_ascii=False)[:300])
        if 明["冲突"]:
            Ls += ["", "### 冲突(两个第一可信源打架,不写)"]
            for x in 明["冲突"][:30]:
                Ls.append("- `%s` %s：旧 %s(%s) vs 新 %s(%s)" % (x["条目"], x["字段"],
                        json.dumps(x.get("旧"), ensure_ascii=False)[:120], x.get("旧src"),
                        json.dumps(x.get("新"), ensure_ascii=False)[:120], x.get("新src")))
        动 = collections.Counter(r["动作"] for r in 明["记录"])
        Ls += ["", "动作分布:" + "、".join("%s %d" % (k, v) for k, v in 动.most_common()), ""]
    return "\n".join(Ls)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--库", nargs="?", const="", default="", help="逗号分隔库 id")
    ap.add_argument("--篇数", nargs="?", const="", default="", help="随机抽多少篇(0/空=全部候选)")
    ap.add_argument("--种子", nargs="?", const="", default="", help="随机种子(空=0)")
    ap.add_argument("--只", nargs="?", const="", default="", help="逗号分隔条目 id,只跑这些")
    ap.add_argument("--重补", nargs="?", const="1", default="", help="忽略 30 天标记(写 1)")
    ap.add_argument("--写", nargs="?", const="1", default="", help="真正落盘(写 1;默认只试算)")
    ap.add_argument("--报告", nargs="?", const="", default="")
    ap.add_argument("--json", nargs="?", const="", default="")
    ap.add_argument("--提取", nargs="?", const="规则", default="规则",
                    help="规则(默认)|llm(B 方案,关键页文字交模型)|并集(两路都跑,清单取并集)")
    ap.add_argument("--模型", nargs="?", const="", default="", help="llm 提取用的模型(空=网关默认 ds-flash;按目录实查)")
    ap.add_argument("--最大调用", nargs="?", const="", default="", help="单篇最大模型调用数(默认 4)")
    ap.add_argument("--最大费用", nargs="?", const="", default="", help="单篇最大费用(元,默认 1.0)")
    ap.add_argument("--库费用上限", nargs="?", const="", default="", help="单库 llm 总费用上限(元,默认 5.0;0=不限),超限停止该库后续篇")
    ap.add_argument("--价", nargs="?", const="", default="", help="假设单价 输入,输出(元/百万token;网关无价目,默认 1.0,4.0)")
    ap.add_argument("--上限页", nargs="?", const="", default="", help="最多送几页(默认 8)")
    ap.add_argument("--字上限", nargs="?", const="", default="", help="送入总字数上限(默认 120000)")
    ap.add_argument("--记录llm", nargs="?", const="", default="", help="把每篇 B 方案原始输出写到这个目录(评估用)")
    ap.add_argument("--强制", nargs="?", const="", default="", help="1=已是第一可信源也重做(评估/回填用)")
    ap.add_argument("--审计清单", nargs="?", const="", default="", help="外部下载器节点的缓存身份审计 JSON;清单上判错配/坏件/残件/无PDF 的论文不用缓存原文提取")
    ap.add_argument("--并发", nargs="?", const="", default="", help="同 --慢并发(兼容旧名);提取=规则/并集 时是逐篇取证线程数")
    ap.add_argument("--快并发", nargs="?", const="", default="", help="快路径(提取=llm 时,整批交 快路径.py)的线程数,默认 64")
    ap.add_argument("--慢并发", nargs="?", const="", default="", help="没现成原文的批量下载并发(≤3 口径),及回落逐篇路径的并发,默认 3;--并发 与之同义(兼容)")
    ap.add_argument("--清洗存量", nargs="?", const="1", default="", help="不联网:清洗库内已有通讯名残片与基金号页码/长句(默认试算,配 --写 落盘)")
    ap.add_argument("--补存原文", nargs="?", const="1", default="", help="不提取:把 tmp 里已下载、重核身份通过的 PDF 存论文库并写本库原文指针(默认试算,配 --写 落盘;--只 限条目)")
    ap.add_argument("--check", action="store_true")
    def _数(v, 名):
        v = (v or "").strip()
        if not v:
            return 0
        try:
            return int(v)
        except ValueError:
            raise SystemExit("--%s 须是整数,收到 %r" % (名, v))

    值参 = ("--库", "--篇数", "--种子", "--只", "--报告", "--json", "--写", "--重补",
            "--提取", "--模型", "--最大调用", "--最大费用", "--库费用上限", "--价", "--上限页", "--字上限", "--记录llm", "--并发", "--快并发", "--慢并发")
    argv, i = [], 1
    while i < len(sys.argv):
        x = sys.argv[i]
        if not x.strip():
            i += 1
            continue
        if x in 值参 and (i + 1 >= len(sys.argv) or not sys.argv[i + 1].strip()):
            i += 2               # 值参数后跟空白 = 未给
            continue
        argv.append(x)
        i += 1
    a = ap.parse_args(argv)
    a.篇数, a.种子 = _数(a.篇数, "篇数"), _数(a.种子, "种子")
    a.并发 = max(1, _数(a.慢并发, "慢并发") or _数(a.并发, "并发") or 3)
    a.快并发 = max(1, _数(a.快并发, "快并发") or 64)
    方式 = (a.提取 or "规则").strip()
    if 方式 not in ("规则", "llm", "并集"):
        raise SystemExit("--提取 只能是 规则/llm/并集")
    提取配置.update({"方式": 方式, "模型": (a.模型 or "").strip(), "价": (a.价 or "").strip(),
                     "记录llm": (a.记录llm or "").strip(), "强制": a.强制})
    for 键, 值 in (("最大调用", a.最大调用), ("上限页", a.上限页), ("字上限", a.字上限)):
        if str(值 or "").strip():
            try:
                提取配置[键] = int(str(值).strip())
            except ValueError:
                raise SystemExit("--%s 须是整数" % 键)
    a.强制 = bool(str(a.强制 or "").strip() and str(a.强制).strip() not in ("0", "no", "false", "否"))
    if str(a.最大费用 or "").strip():
        try:
            提取配置["最大费用"] = float(a.最大费用)
        except ValueError:
            raise SystemExit("--最大费用 须是数字")
    if str(a.库费用上限 or "").strip():
        try:
            提取配置["库费用上限"] = float(a.库费用上限)
        except ValueError:
            raise SystemExit("--库费用上限 须是数字")
    a.写 = bool(str(a.写 or "").strip() and str(a.写).strip().lower() not in ("0", "no", "false", "否"))
    a.重补 = bool(str(a.重补 or "").strip() and str(a.重补).strip().lower() not in ("0", "no", "false", "否"))
    if a.check:
        import 测试_补全原文 as T
        return T.主()
    库们 = [x.strip() for x in a.库.split(",") if x.strip()]
    if not 库们:
        print(json.dumps({"失败": "须给 --库"}, ensure_ascii=False))
        return 1
    if str(a.清洗存量 or "").strip() and str(a.清洗存量).strip().lower() not in ("0", "no", "false", "否"):
        for lib in 库们:
            with S.进程锁("库写-" + lib):
                r = 清洗存量(lib, 写=a.写)
            print(json.dumps(r, ensure_ascii=False))
        return 0
    if str(a.补存原文 or "").strip() and str(a.补存原文).strip().lower() not in ("0", "no", "false", "否"):
        import 上传原文 as U
        只0 = [x.strip() for x in a.只.split(",") if x.strip()] or None
        rs = [U.补存(lib, 只=只0, 写=a.写) for lib in 库们]
        print(json.dumps(rs if len(rs) > 1 else rs[0], ensure_ascii=False))
        return 1 if any(r.get("失败") for r in rs) else 0
    规范 = A.载入规范()
    审索引 = 载审计((a.审计清单 or "").strip())
    只 = set(x.strip() for x in a.只.split(",") if x.strip()) or None
    摘要们, 明细们, 失败 = [], [], None
    for lib in 库们:
        try:
            摘要, 明 = 跑一库(lib, 规范, 写=a.写, 篇数=a.篇数, 种子=a.种子, 只=只, 重补=a.重补, 用锁=True, 并发=a.并发, 快并发=a.快并发)
            摘要["审计清单"] = {"路径": 审计缓存["路径"], "条目": len(审索引),
                                "说明": 审计缓存["错误"] or "已载入"}
            摘要们.append(摘要)
            明细们.append(明)
        except Exception as exc:
            摘要们.append({"库": lib, "失败原因": "%s: %s" % (type(exc).__name__, exc), "试算": not a.写})
            明细们.append({"记录": [], "待人工": [], "冲突": [], "姓名缺": []})
            失败 = 摘要们[-1]["失败原因"]
    if a.报告:
        Path(a.报告).parent.mkdir(parents=True, exist_ok=True)
        Path(a.报告).write_text(报告md(摘要们, 明细们, 库们), encoding="utf-8")
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps({"摘要": 摘要们, "明细": 明细们, "失败": 失败}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"摘要": 摘要们, "失败": 失败}, ensure_ascii=False))
    return 1 if 失败 else 0


if __name__ == "__main__":
    sys.exit(main())
