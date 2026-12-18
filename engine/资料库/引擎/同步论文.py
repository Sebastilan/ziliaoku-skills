#!/usr/bin/env python3
"""同步论文:抓一个作者的 GS 主页 → 与池比对 → 补信息 → 入池 → 回写。

成本规则(维护者):
  1. 先按 DOI / 标题查池;命中且客观字段齐 → 只加个人记录,不调任何外部 API。
  2. GS 没有 DOI:先按标题查池;未命中再 Crossref/OpenAlex 解析 DOI;拿到 DOI 复查池一次。
  3. 复查仍未命中,才补信息(Crossref 定身份,OpenAlex 定引用与摘要)并入池。
回写:只补客观字段与文件指针,**不碰个人字段**;写库前自动备份(库.save 自带)。
版本(版本.py):type/语言归一到类别枚举、期刊补分区;预印本被命中时找正式版,找到就原条升级(唯一覆盖已有值处);
会议版与期刊版同题不并。单库跑时另从 OpenAlex 补 GS 主页未收的新篇(补源.py),补入即「待核」:
不进任何计数与列表、也不当认人依据,报告单列清单,核过/撤回走 待核.py。收录 index 随分区写,只写类别定义了它的库。
默认试算:只读、只打印、只写报告;--写 才落盘。

用法:
  同步论文.py --gs /tmp/gs_liang.json --库 demo1 [--报告 /tmp/同步试算.md] [--写]
  同步论文.py --抓 --主页 <url> --作者 "Wei Zhang" --库 demo1     # 走 gs_cli CLI 现抓
  同步论文.py --check        离线自测(假 GS + 假 API,不联网不写库)
"""
import argparse, copy, json, os, re, subprocess, sys, time, urllib.parse, urllib.request
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import 库 as L
import 论文池 as P
import 撤DOI派生
import 版本 as V
import 补源

def _gs_cli():
    """GS 抓取入口:外部服务的公共件 pipelines/gs_cli/cli.py。
    模块内往上找资料库根下的 服务/(环境变量 $GS_CLI 可覆盖),不按根目录拼路径,模块挪到哪都对。"""
    p = os.environ.get("GS_CLI")
    if p:
        return Path(p)
    for up in HERE.parents:                                   # 模块内往上找:资料库根(含 服务/pipelines/gs_cli)
        c = up / "服务" / "pipelines" / "gs_cli" / "cli.py"
        if c.is_file(): return c
    raise RuntimeError("找不到 服务/pipelines/gs_cli/cli.py(可设 $GS_CLI)")

# 客观字段齐的判据:身份(doi/journal/date/authors)+ 影响力(citations)都有
齐字段 = ("doi", "journal", "authors")

# —— 每周调度的底座:状态文件、进程锁、GS 节流 ——
状态目录名 = "_同步状态"
GS_最小间隔 = 3.0           # 相邻两次 GS 主页面抓取的最小间隔(秒);单页内间隔由 gs_cli 保证
GS_冷却台账 = "gs_冷却.json"  # 记在 _同步状态/ 下的本进程抓取冷却(gs_cli 自己的台账仍照用)

def 库根():
    return Path(os.environ.get("LIB_ROOT") or (Path(os.environ.get("ZLK_DATA") or (Path.home() / ".local/share/ziliaoku")) / "资料库"))

def 状态文件(lib):
    d = 库根() / 状态目录名
    d.mkdir(parents=True, exist_ok=True)
    return d / ("%s.json" % lib)

def 读状态(lib):
    p = 状态文件(lib)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

def 写状态(lib, st):
    p = 状态文件(lib)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)

class 进程锁:
    """跨库、跨进程的真互斥锁:flock(LOCK_EX|LOCK_NB) 内核锁。
    文件内容只记「谁正持着」(pid + 起始时间);拿到锁就截断写入,退出清空。
    不残留历史时间戳——进程死了内核自动放锁,文件里有内容也只说明当时谁持过。
    拿不到锁 → 抛 RuntimeError,调用方以非 0 退出。"""
    def __init__(self, name="同步论文"):
        self.path = 库根() / 状态目录名 / (name + ".lock")
        self.fh = None
    def _持有者(self):
        try:
            t = self.path.read_text(encoding="utf-8").strip()
            return t or "内容为空"
        except OSError:
            return "未知"
    def __enter__(self):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 不用 "w":截断必须在拿到锁之后,否则会误伤正在持锁者写下的标记
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            who = self._持有者()
            self.fh.close()
            self.fh = None
            raise RuntimeError("已有一次同步在跑(锁:%s;持有者:%s),本次不启动" % (self.path, who))
        self.fh.seek(0)
        self.fh.truncate()
        self.fh.write("%d %s\n" % (os.getpid(), time.strftime("%Y-%m-%d %H:%M:%S")))
        self.fh.flush()
        return self
    def __exit__(self, *a):
        import fcntl
        if not self.fh:
            return False
        try:
            self.fh.seek(0)
            self.fh.truncate()
            self.fh.flush()
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        finally:
            self.fh.close()
            self.fh = None
        return False

class GS节流:
    """按库记上次抓取时间与冷却;间隔 < 最小间隔 就等;失败(被拦/全灭)写冷却台账。
    最小间隔默认 GS_最小间隔(3s);测试可注入小值,生产别改。"""
    def __init__(self, 台账文件=None, 最小间隔=None):
        self.最小间隔 = GS_最小间隔 if 最小间隔 is None else float(最小间隔)
        self.p = 台账文件 or (库根() / 状态目录名 / GS_冷却台账)
        try:
            self.台账 = json.loads(self.p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.台账 = {}
    def 等(self, lib, 进度=print):
        ent = self.台账.get(lib) or {}
        last = ent.get("at_ts") if ent.get("at_ts") is not None else ent.get("at")
        if last:
            import datetime
            try:
                t = float(last) if isinstance(last, (int, float)) else datetime.datetime.fromisoformat(last).timestamp()
                gap = self.最小间隔 - (time.time() - t)
                if gap > 0:
                    进度("  GS 节流:%s 距上次抓取不足 %.1fs,等 %.1fs" % (lib, self.最小间隔, gap))
                    time.sleep(gap)
            except Exception:
                pass
    def 记(self, lib, 结果, 说明=""):
        self.台账[lib] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "at_ts": time.time(),
                         "结果": 结果, "说明": 说明[:200]}
        self.p.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.台账, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.p)

# 回写时写进池条目的字段(客观);个人字段永不经这里
可回写 = ("title", "date", "doi", "journal", "authors", "abstract", "zone", "type", "language",
          "citations", "x_venue", "x_crossref_type")


def 引用字段(g, 信息):
    """citations 只取谷歌数;OpenAlex/Crossref 数存 x_citations_openalex;无谷歌数才暂用非谷歌数并标 x_cit_src=非谷歌。"""
    def 整(v):
        return isinstance(v, int) and not isinstance(v, bool)
    out = {}
    oa, gs = (g or {}).get("x_citations_openalex"), (g or {}).get("citations")
    if not 整(oa):
        oa = (信息 or {}).get("citations")      # 行里没带就用补全查到的
    if 整(oa):
        out["x_citations_openalex"] = oa
    if 整(gs):
        out.update({"x_gs_citations": gs, "citations": gs, "x_cit_src": "谷歌"})
    elif 整(oa):
        out.update({"citations": oa, "x_cit_src": "非谷歌"})
    return out


def 客观齐(条):
    a = 条.get("attrs") or {}
    if not all(a.get(f) for f in 齐字段):
        return False
    if not (条.get("date") or a.get("date")):
        return False
    return isinstance(a.get("citations"), int)


def _合并后齐(条, 信息):
    """池条现有字段 + 本次补到的信息,合起来是否达到「客观齐」。"""
    a = dict(条.get("attrs") or {})
    for k in 齐字段:
        if not a.get(k) and (信息 or {}).get(k):
            a[k] = 信息[k]
    if not (条.get("date") or a.get("date") or (信息 or {}).get("date")):
        return False
    cit = a.get("citations")
    if not isinstance(cit, int) and isinstance((信息 or {}).get("citations"), int):
        cit = 信息["citations"]
    return all(a.get(f) for f in 齐字段) and isinstance(cit, int)


class 网:
    """外部 API。所有调用都记在 self.次 里,报告要逐项给数。"""

    def __init__(self):
        self.次 = {"crossref": 0, "openalex": 0}
        self._ua = "ling-paper-sync/0.1 (mailto:you@example.com)"

    def _get(self, url):
        r = urllib.request.Request(url, headers={"User-Agent": self._ua})
        with urllib.request.urlopen(r, timeout=25) as f:
            return json.load(f)

    def crossref标题(self, title):
        self.次["crossref"] += 1
        q = urllib.parse.quote(title)
        try:
            d = self._get("https://api.crossref.org/works?rows=10&query.bibliographic=" + q)
        except Exception:
            return []
        out = []
        for it in d.get("message", {}).get("items", []):
            t = (it.get("title") or [""])[0]
            if not t or not P.标题同篇(t, title):
                continue
            c = self._规范_cr(it)
            c["近似"] = P.归标题(t) != P.归标题(title)
            out.append(c)
        return sorted(out, key=lambda x: (bool(x.get("doi")), x.get("date") or ""), reverse=True)

    def crossref(self, doi):
        self.次["crossref"] += 1
        try:
            d = self._get("https://api.crossref.org/works/" + urllib.parse.quote(doi))
        except Exception:
            return None
        return self._规范_cr(d.get("message") or {})

    def _规范_cr(self, it):
        au = it.get("author") or []
        year = ""
        for k in ("published", "published-print", "published-online", "issued"):
            dp = ((it.get(k) or {}).get("date-parts") or [[None]])[0]
            if dp and dp[0]:
                year = str(dp[0])
                break
        return {"doi": (it.get("DOI") or "").lower(), "title": (it.get("title") or [""])[0],
                "journal": (it.get("container-title") or [""])[0], "date": year,
                "_crossref_type": (it.get("type") or ""),
                "_authorships": _cr作者(au),
                "authors": ", ".join(("%s %s" % (a.get("given") or "", a.get("family") or "")).strip()
                                     for a in au if a.get("family")),
                "type": (it.get("type") or ""), "language": it.get("language") or "",
                "_issn": it.get("ISSN") or [], "_src": "crossref"}

    def openalex标题(self, title):
        self.次["openalex"] += 1
        q = urllib.parse.quote(title)
        try:
            d = self._get("https://api.openalex.org/works?per_page=10&search=" + q)
        except Exception:
            return []
        out = []
        for it in d.get("results", []):
            if not P.标题同篇(it.get("title") or "", title):
                continue
            o = self._规范_oa(it)
            o["近似"] = P.归标题(o["title"]) != P.归标题(title)
            out.append(o)
        return sorted(out, key=lambda x: (bool(x.get("doi")), x.get("citations") or 0), reverse=True)

    def openalex(self, doi):
        self.次["openalex"] += 1
        try:
            d = self._get("https://api.openalex.org/works/doi:" + urllib.parse.quote(doi))
        except Exception:
            return None
        return self._规范_oa(d)

    def openalex按doi(self, dois):
        """一次问一批 DOI(≤50),返回原始 works;取数失败 → None。"""
        self.次["openalex"] += 1
        q = urllib.parse.quote("|".join(dois), safe="|/")
        try:
            return self._get("https://api.openalex.org/works?per_page=50&select=doi,authorships&filter=doi:" + q).get("results", [])
        except Exception:
            return None

    def openalex作者作品(self, 号们, 起年, 最多页=3):
        """这些作者号自 起年 起的作品(新到旧,每页 100);取数失败 → None。"""
        出 = []
        for 页 in range(1, 最多页 + 1):
            self.次["openalex"] += 1
            try:
                d = self._get("https://api.openalex.org/works?per_page=100&page=%d&sort=publication_date:desc"
                              "&filter=authorships.author.id:%s,from_publication_date:%d-01-01" % (页, "|".join(号们), 起年))
            except Exception:
                return None
            批 = d.get("results", [])
            出 += 批
            if len(批) < 100:
                break
        return 出

    def 分区(self, 标识):
        """中科院分区:经 `zlk-ext 分区`(给 ISSN / 刊名走本地表)。命中 → 带 value;表里明确查无 → {"miss": "source_missing", …};
        调不动、说不清(同名多刊、指标冲突等)→ None。"""
        import 补全原文 as B
        try:
            d, rc, _, _ = B.跑fn("分区", [标识], 超时=30, 函数="分区")
        except OSError:
            return None
        if rc != 0 or not isinstance(d, dict):
            return None
        查无 = d.get("miss") == "source_missing" and "未命中" in str(d.get("why") or "")
        return d if d.get("value") or 查无 else None

    def _规范_oa(self, it):
        inv = it.get("abstract_inverted_index") or {}
        摘要 = ""
        if inv:
            位 = []
            for w, ps in inv.items():
                for p in ps:
                    位.append((p, w))
            摘要 = " ".join(w for _, w in sorted(位))
        au = it.get("authorships") or []
        year = str(it.get("publication_year") or "")
        return {"doi": (it.get("doi") or "").replace("https://doi.org/", "").lower(),
                "_authorships": _oa作者(au),
                "title": it.get("title") or "", "journal": ((it.get("primary_location") or {}).get("source") or {}).get("display_name") or "",
                "date": year,
                "authors": ", ".join(((a.get("author") or {}).get("display_name") or "") for a in au),
                "abstract": 摘要, "citations": it.get("cited_by_count"), "_src": "openalex"}


class 假网:
    """离线自测用:按标题/DOI 查表,不发网络请求。"""

    def __init__(self, by_title=None, by_doi=None, 分区表=None, 批=None, 作品=None):
        self.by_title = by_title or {}
        self.by_doi = by_doi or {}
        self.分区表 = 分区表 or {}                 # ISSN / 刊名 → zlk-ext 分区 的返回
        self.批, self.作品 = 批, 作品             # openalex按doi / openalex作者作品 的原始 works;None=不给
        self.次 = {"crossref": 0, "openalex": 0}

    def crossref标题(self, title):
        self.次["crossref"] += 1
        return [dict(x, _src="crossref") for x in self.by_title.get(P.归标题(title), [])]

    def crossref(self, doi):
        self.次["crossref"] += 1
        x = self.by_doi.get(str(doi).lower())
        return dict(x, _src="crossref") if x else None

    def openalex标题(self, title):
        self.次["openalex"] += 1
        return [dict(x, _src="openalex") for x in self.by_title.get(P.归标题(title), [])]

    def openalex(self, doi):
        self.次["openalex"] += 1
        x = self.by_doi.get(str(doi).lower())
        return dict(x, _src="openalex") if x else None

    def openalex按doi(self, dois):
        self.次["openalex"] += 1
        return list(self.批 or [])

    def openalex作者作品(self, 号们, 起年):
        self.次["openalex"] += 1
        return list(self.作品 or [])

    def 分区(self, 标识):
        return self.分区表.get(标识)


class 抓取失败(RuntimeError):
    """GS 被拦/三线全灭/产物不可解析。显性失败:调用方以非 0 退出,不写半截库。"""
    def __init__(self, msg, kind="gs_failed"):
        super().__init__(msg)
        self.kind = kind

def 抓主页(url, author, out):
    """走外部服务的 gs_cli CLI(三线热备 + 冷却台账)。返回 (产物dict, 参数)。
    失败抛 抓取失败;绝不返回半截数据。"""
    cli = _gs_cli()
    if not cli.exists():
        raise 抓取失败("找不到 GS 抓取入口(设 $GS_CLI 指向 gs_cli/cli.py):%s" % cli, kind="no_cli")
    cmd = [sys.executable, str(cli), "fetch", "--url", url, "--author", author or "", "--out", out]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise 抓取失败("GS 抓取失败(rc=%d):%s" % (r.returncode, (r.stderr or r.stdout)[-400:]))
    try:
        产物 = json.loads(Path(out).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise 抓取失败("GS 产物不可解析:%s" % e)
    if not isinstance(产物, dict) or not isinstance(产物.get("papers"), list):
        raise 抓取失败("GS 产物缺 papers 清单")
    return 产物, {"线": (产物.get("_fetch_meta") or {}).get("line", ""), "始": r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""}


def 不收键(x):
    """不收清单的一条 → 归一键集合。元素可以是字符串(标题或 doi)或 {"title"/"doi"/"原因"}。
    归一与论文池同一套:doi → doi:<小写>;标题 → t:<归一头尾缀后的归一标题>。"""
    出 = set()
    if isinstance(x, str):
        v = x.strip()
        if v:
            出.add(("doi:" + v.lower()) if v.lower().startswith("10.") else ("t:" + P.归标题(v)))
        return 出
    if isinstance(x, dict):
        d = str(x.get("doi") or "").strip().lower()
        t = x.get("title") or x.get("标题") or ""
        if d:
            出.add("doi:" + d)
        if t:
            出.add("t:" + P.归标题(t))
    return 出


def 不收集合(档案):
    """从一个库的 档案.json 取「不收论文」→ 键集合与明细。字段缺失/形态怪都不报错。"""
    键, 明细 = set(), []
    if not isinstance(档案, dict):
        return 键, 明细
    v = 档案.get("不收论文")
    if isinstance(v, (str, dict)):
        v = [v]
    if not isinstance(v, list):
        return 键, 明细
    for x in v:
        k = 不收键(x)
        键 |= k
        明细.append({"条": x, "键": sorted(k)})
    return 键, 明细


def 各库不收(库们):
    """多库共用一份不收集合(命中任一库的不收清单即跳过)。返回 (键集合, 明细list)。"""
    键, 明细 = set(), []
    for lib in 库们:
        k, d = 不收集合(L.profile(lib))
        键 |= k
        for x in d:
            明细.append(dict(x, 库=lib))
    return 键, 明细


def 被不收(g, 键):
    """这篇 GS 行是否命中不收清单。返回命中的键(便于报告),未命中返回空串。"""
    d = str(g.get("doi") or "").strip().lower()
    if d and ("doi:" + d) in 键:
        return "doi:" + d
    t = "t:" + P.归标题(g.get("title"))
    if t != "t:" and t in 键:
        return t
    return ""


补过不齐_重试天数 = 30

def _note们(p):
    return [((s.get("来源") or {}).get("note") or "") for s in (p.get("来源") or [])]

def _补过不齐未过期(p):
    """来源 note 里有「补过不齐@YYYY-MM-DD」且未过重试天数 → 本周不再花 API 重补。"""
    import datetime, re as _re
    今 = datetime.date.today()
    for note in _note们(p):
        for m in _re.finditer(r"补过不齐@(\d{4}-\d{2}-\d{2})", note):
            try:
                d = datetime.date.fromisoformat(m.group(1))
            except ValueError:
                continue
            if (今 - d).days < 补过不齐_重试天数:
                return True
    return False

def _查无正式版未过期(p):
    """来源 note 里有「查过无正式版@YYYY-MM-DD」且未过重试天数 → 本周不再为这条预印本搜正式版。"""
    import datetime
    今 = datetime.date.today()
    for note in _note们(p):
        for m in re.finditer(r"查过无正式版@(\d{4}-\d{2}-\d{2})", note):
            try:
                if (今 - datetime.date.fromisoformat(m.group(1))).days < 补过不齐_重试天数:
                    return True
            except ValueError:
                continue
    return False

def 标无DOI(池, 查过=None):
    """池里打两种省查标记(都不改内容,只标记,本周省下 API):
      - 「查过无DOI」:上次查过、确认没有 DOI 的条,不再反复按标题解析。
      - 「补过不齐」:有 DOI 但客观字段补不满的条(多为中文刊/预印本库缺卷期),30 天内不再重补。"""
    for p in 池:
        有 = any("查过无DOI" in n for n in _note们(p))
        p["_查过无DOI"] = 有 and not (p.get("attrs") or {}).get("doi")
        p["_补过不齐"] = bool((p.get("attrs") or {}).get("doi")) and _补过不齐未过期(p)
        p["_查过无正式版"] = _查无正式版未过期(p)


def 建索引(池):
    按标题, 按doi, 近似表 = {}, {}, {}
    for p in 池:
        按标题.setdefault(P.归标题(p["title"]), []).append(p)
        d = str((p["attrs"] or {}).get("doi") or "").lower()
        if d:
            按doi.setdefault(d, []).append(p)
        # 近似表:按标题「前缀桶」建索引——GS 标题常是库标题 + 卷期/会议尾巴(或反之),
        # 只靠等键查不到。取标题全部 24 字前缀作桶键,查时用候选标题的前缀键去捞。
        for x in 近似键们(p["title"]):
            近似表.setdefault(x, []).append(p)
    return 按标题, 按doi, 近似表


_桶长 = 24


def 近似键们(t):
    """一个标题的所有近似桶键:归一标题的每个前缀(24…len),加上整串。
    短于 24 字的标题只有整串一个键,也照样能命中(见 近似候选)。"""
    z = P.归标题(t)
    if not z:
        return set()
    keys = {z}
    for n in range(_桶长, len(z) + 1, _桶长):
        keys.add(z[:n])
    return keys


def 近似候选(近似表, t):
    """按前缀桶表捞近似候选,再用 标题同篇 终判(精确等键已由调用方先查,这里只补近似)。
    两个方向:GS 长、库短 → 用 GS 的前缀桶;GS 短、库长 → GS 整串本身就是库标题的前缀桶,
    但库那次建索引只把 24/48… 的切片当键,短的整串未必在;所以这里对表做「键以 GS 串为前缀」的扫,
    只扫表里键长度 ≤ GS 串长度 + 60 的(代价表最多几千键,每周一次可接受)。"""
    z = P.归标题(t)
    if not z:
        return []
    out, 见过 = [], set()
    键们 = {z} | {z[:n] for n in range(_桶长, len(z) + 1, _桶长)}
    # 反向:表里任何「以 z 开头」的键(库标题比 GS 长)
    上 = z[:max(0, min(len(z), _桶长))]
    for k, ps in 近似表.items():
        if k != 上 and not (len(k) > len(z) and k.startswith(z)):
            continue
        for p in ps:
            if p["id"] in 见过:
                continue
            见过.add(p["id"])
            if P.标题同篇(p["title"], t):
                out.append(p)
    for k in 键们:
        for p in 近似表.get(k) or []:
            if p["id"] in 见过:
                continue
            见过.add(p["id"])
            if P.标题同篇(p["title"], t):
                out.append(p)
    return out


def 条对(g, p, 严格=False):
    """GS 行 g 与池条 p 是不是同一篇。严格 = 作者列表一致/子集(近似的必核);
    非严格 = 作者一致、或一方缺作者、或作者至少有一人相同(合并的兜底)。"""
    r = 作者关系(g, p.get("attrs") or {})
    if 严格:
        return r in ("一致", "子集")
    if r in ("一致", "子集"):
        return True
    a, b = P.归作者(g.get("authors")), P.归作者((p.get("attrs") or {}).get("authors"))
    return not a or not b or bool(set(a) & set(b))


def 查池(按标题, 按doi, g):
    """先按 DOI(若 GS 给了),再按标题。返回第一条命中。"""
    d = str(g.get("doi") or "").lower()
    if d and d in 按doi:
        return 按doi[d][0], "doi"
    hits = 按标题.get(P.归标题(g.get("title")), [])
    return (挑版本(g, hits), "标题") if hits else (None, "")


def 挑版本(g, 条们):
    """同题多条时取与 GS 行版本最合的:不是另一版本 > 不拿预印本顶正式版 > 年份近;并列取先出现的。"""
    形, 年 = V.行形(g), _年(g.get("year") or g.get("date"))
    def 差(p):
        他, 他年 = V.条形(p.get("attrs")), _年(p.get("date"))
        return (V.版本不同(形, 他), 他 == "preprint" and 形 != "preprint",
                abs(年 - 他年) if 年 and 他年 else 9)
    return min(条们, key=差)


def 作者关系(g, c):
    """两串作者是什么关系:一致 / 子集(GS 常漏列末位作者) / 不一致。"""
    a, b = P.归作者(g.get("authors")), P.归作者(c.get("authors"))
    if not a or not b:
        return "空"
    if a == b:
        return "一致"
    短, 长 = (a, b) if len(a) <= len(b) else (b, a)
    if len(短) >= 2 and set(短) <= set(长):
        return "子集"
    return "不一致"


def _姓们(v):
    """作者串 → 姓集合(英文取末词小写,中文整串)。GS 截断的「...」丢掉。"""
    out = set()
    for x in re.split(r"[,;，；、]", str(v or "")):
        x = re.sub(r"[^\w一-鿿\- ]", " ", x)
        w = [y for y in x.split() if y and y != "..."]
        if not w:
            continue
        out.add("".join(w) if all(ord(ch) > 127 for ch in "".join(w)) else w[-1].lower())
    return out


def _年(v):
    m = re.search(r"(19|20)\d\d", str(v or ""))
    return int(m.group(0)) if m else None


def 核年作者(g, c, 底=None):
    """标题检索候选定身份前核年份与作者(10-31 资料库 p24:GECCO 2018/2025 同名 tutorial 误挂 DOI)。
    年份:两边都有才核,差 ≤1。作者:GS 有作者 → GS 姓至少一半在候选姓里;GS 作者缺 → 本人变体须在候选署名里
    (档案无变体则核不了、放行)。返回 (过?, 理由)。"""
    gy, cy = _年(g.get("year") or g.get("date")), _年(c.get("date"))
    if gy and cy and abs(gy - cy) > 1:
        return False, "年份不符(GS %d / 候选 %d)" % (gy, cy)
    gs姓 = _姓们(g.get("authors"))
    if gs姓:
        候姓 = _姓们(c.get("authors"))
        中 = len(gs姓 & 候姓)
        if 中 * 2 < len(gs姓):
            return False, "作者姓重合 %d/%d" % (中, len(gs姓))
        return True, ""
    变体 = (底 or {}).get("变体") or []
    if not 变体:
        return True, ""
    import 补全原文 as B
    名们 = [a.get("姓名") or "" for a in (c.get("_authorships") or [])] or \
        [n.strip() for n in re.split(r"[,;，；、]", str(c.get("authors") or "")) if n.strip()]
    if any(B.同一人(v, n) for v in 变体 for n in 名们):
        return True, ""
    return False, "GS 无作者且候选署名里没有本人"


def 可采纳(g, c, 底=None, 拒=None):
    """一条标题检索结果能不能用来定这篇的身份:年份作者核过,且标题精确或(近似且作者一致/子集)。
    拒 = 列表时,核年作者没过的候选追加进去(报告「DOI 待人工」)。"""
    if not c.get("doi"):
        return False
    过, 因 = 核年作者(g, c, 底)
    if not 过:
        if 拒 is not None and not any(x["doi"] == c["doi"] and x["标题"] == g.get("title") for x in 拒):
            拒.append({"标题": g.get("title"), "gs年": g.get("year") or "", "gs作者": g.get("authors") or "",
                      "doi": c["doi"], "年": c.get("date") or "", "作者": c.get("authors") or "",
                      "来源": c.get("_src") or "", "理由": 因, "citation_id": g.get("citation_id")})
        return False
    if not c.get("近似"):
        return True
    return 作者关系(g, c) in ("一致", "子集")


def 采纳依据(g, c):
    if not c.get("近似"):
        return "标题精确"
    return "标题近似+作者" + 作者关系(g, c)


def _cr作者(au):
    """Crossref 原始作者 → [{姓名, 单位[]}],单位名取 name。"""
    out = []
    for a in au or []:
        n = ("%s %s" % (a.get("given") or "", a.get("family") or "")).strip()
        if not n and not a.get("name"):
            continue
        units = [x.get("name") for x in (a.get("affiliation") or []) if x.get("name")]
        if a.get("name") and not n:
            out.append({"姓名": a["name"], "单位": units})
        else:
            out.append({"姓名": n, "单位": units})
    return out


def _oa作者(au):
    """OpenAlex authorships → [{姓名, 单位[]}],单位从 institutions 取。"""
    out = []
    for a in au or []:
        n = ((a.get("author") or {}).get("display_name") or "").strip()
        units = [i.get("display_name") for i in (a.get("institutions") or []) if i.get("display_name")]
        if n:
            out.append({"姓名": n, "单位": units})
    return out


def 本库底子(库们):
    """核本人要的底子:姓名变体、常用单位、常合作者(≥2 篇同署名的非本人作者)。只读 档案.json 与库内条目。"""
    import 补全原文 as B   # 延迟导入:补全原文 顶层已 import 本文件
    变体 = []
    for lib in 库们:
        for v in B.姓名们(None, L.profile(lib)):
            if v not in 变体:
                变体.append(v)
    条目们 = [e for lib in 库们 if L.exists(lib) for e in L.entries(lib) if not e.get("待核")]
    常用 = B.常用单位(条目们, 变体)
    计 = {}
    for e in 条目们:
        if (e.get("kind") or "") != "papers":
            continue
        for n in {n.strip() for n in re.split(r"[,;，；、]", str((e.get("attrs") or {}).get("authors") or "")) if n.strip()}:
            if len(n.split()) >= 2 and not any(B.同一人(v, n) for v in 变体):
                计[n] = 计.get(n, 0) + 1
    return {"变体": 变体, "常用": 常用, "合作者": [n for n, c in 计.items() if c >= 2]}


def 核本人(g, 信息, 底):
    """新篇入库前核本人。返回 (放行?, 理由)。无姓名变体或库里无单位/合作者可对照 → 核不了,放行(理由标「未核」)。"""
    import 补全原文 as B
    if not 底["变体"]:
        return True, "未核:档案无姓名变体"
    if not 底["常用"] and not 底["合作者"]:
        return True, "未核:本库无常用单位/常合作者可对照"
    项们 = 信息.get("_authorships") or []
    if not 项们:
        项们 = [{"姓名": n.strip(), "单位": []}
              for n in re.split(r"[,;，；、]", str(信息.get("authors") or g.get("authors") or "")) if n.strip()]
    本人 = [x for x in 项们 if any(B.同一人(v, x.get("姓名") or "") for v in 底["变体"])]
    if not 本人:
        return False, "署名里找不到本人"
    for x in 本人:
        低 = [str(u).lower() for u in (x.get("单位") or [])]
        if any(u in s for u in 底["常用"] for s in 低):
            return True, "单位命中常用单位"
    别人 = [x.get("姓名") or "" for x in 项们 if x not in 本人]
    for n in 别人:
        if len(n.split()) >= 2 and any(B.同一人(c, n) for c in 底["合作者"]):
            return True, "有本库常合作者:" + n
    单位 = "；".join(sorted({str(u) for x in 本人 for u in (x.get("单位") or [])}))[:80]
    return False, "同名作者单位对不上常用单位、也无常合作者(其单位:%s)" % (单位 or "无")


def 补信息(网_, g, doi=None, cs=None, 底=None, 拒=None):
    """Crossref 定身份,OpenAlex 定引用/摘要。
    cs = 已取到的 Crossref 标题检索结果:能从中直接拿到这条记录就不再按 DOI 查一遍(省一次调用)。
    返回 (规范dict, 步记录)。"""
    步 = []
    out = {}
    if doi:
        c = next((x for x in (cs or []) if str(x.get("doi") or "").lower() == str(doi).lower()
                  and 可采纳(g, x, 底)), None)
        if c is None:
            c = 网_.crossref(doi)
            步.append("crossref(doi)")
        if c:
            out.update({k: v for k, v in c.items() if v})
    if not out.get("doi"):
        # 无 DOI:先 Crossref 标题解析(返回空也算一次调用,计数不能漏)
        if cs is None:
            cs = 网_.crossref标题(g["title"])
            步.append("crossref(标题)")
        for c in cs:
            if 可采纳(g, c, 底, 拒):
                out.update({k: v for k, v in c.items() if v})
                out["采纳依据"] = 采纳依据(g, c)
                break
    d2 = out.get("doi") or doi
    if d2:
        o = 网_.openalex(d2)
        步.append("openalex(doi)")
    else:
        rs = 网_.openalex标题(g["title"])
        步.append("openalex(标题)")
        o = next((x for x in rs if 可采纳(g, x, 底, 拒)), None)
    if o:
        for k in ("citations", "abstract", "date"):
            if o.get(k) not in (None, "", []) and not out.get(k):
                out[k] = o[k]
        out.setdefault("doi", o.get("doi"))
    # 作者原始列表(姓名+单位):取单位最全的那份
    if not out.get("_authorships") or (o and len(o.get("_authorships") or []) > len(out.get("_authorships") or [])):
        if o and o.get("_authorships"):
            out["_authorships"] = o["_authorships"]
    if out.get("_authorships") and not out.get("authors"):
        out["authors"] = ", ".join(a["姓名"] for a in out["_authorships"] if a.get("姓名"))
    V.归类(out, g.get("title"), 网_)
    return out, 步


def 同步(gs行们, 库们, 网_=None, 试算=True, 日志=print, 进度=None, 进度每=50, 不收=None):
    """主流程。返回 (报告dict, 待写清单)。
    进度:每 进度每 篇一行(默认打给 日志);进度=None 时用 日志。
    不收=None 时从各库 档案.json 的「不收论文」按库现取(只读,工具不改它):
    全体库都不收 → 整篇跳过;只部分库不收 → 该篇照常处理,但回写时那几库不写(报告单列「部分库不收」)。
    显式传 不收= 保持原义:对全部库生效。"""
    网_ = 网_ or 网()
    进度 = 进度 or 日志
    库不收 = {}
    if 不收 is None:
        不收明细录 = []
        for lib in 库们:
            k, d = 不收集合(L.profile(lib))
            库不收[lib] = k
            不收明细录 += [dict(x, 库=lib) for x in d]
    else:
        不收 = set(不收)
        库不收 = {lib: 不收 for lib in 库们}
        不收明细录 = []
    计数 = {"gs条": sum(1 for g in gs行们 if not g.get("_src")), "补源行": sum(1 for g in gs行们 if g.get("_src")),
            "预印本升级": 0, "同题异版": 0, "查池": 0, "local命中": 0, "复查命中": 0, "补信息": 0, "新增": 0,
            "crossref": 0, "openalex": 0, "齐只记个人": 0, "本批重复": 0, "刷新引用": 0, "近似合并": 0,
            "省查": 0, "不收跳过": 0, "部分库不收": 0, "疑似非本人": 0, "DOI待人工": 0}
    行们 = []
    for lib in 库们:
        rs, _ = P.读库(lib)
        行们 += rs
    池 = P.并池(行们)
    标无DOI(池)
    按标题, 按doi, 近似表 = 建索引(池)
    用近似 = bool(近似表)

    部分不收明细 = []  # 只有部分库不收的 GS 行(照常处理,回写绕开那几库)
    不收跳过明细 = []  # 按「不收论文」清单跳过的 GS 行
    复查明细 = []      # 解析 DOI 后命中池的:要人核,防误并
    合并明细 = []      # 标题近似命中池的:要人核
    个人记录 = []      # 库里已有:只记 GS 的个人信息
    待补 = []          # (gs, 池条)
    新条 = []
    疑似 = []
    非本人 = []       # 新篇核本人没过:不入库,待人定
    拒 = []           # 标题检索到的 DOI 年份/作者核不过:不采纳,待人工
    升级 = []         # 预印本找到正式版:原条升级
    查无正式 = []     # 预印本搜过没有(或多个说不准):打标,30 天内不再搜
    正式待人工 = []
    异版明细 = []     # 同题但是另一版本(会议↔期刊):不并
    底 = 本库底子(库们)

    def 记步(步):
        计数["crossref"] += 步.count("crossref(doi)") + 步.count("crossref(标题)")
        计数["openalex"] += 步.count("openalex(doi)") + 步.count("openalex(标题)")

    def 试升级(g, 条):
        """命中的是预印本 → 搜一次正式版;定下升级返回 True。"""
        a = 条.get("attrs") or {}
        if not V.是预印本(a) or 条.get("_查过无正式版") or 条.get("_正式版已搜"):
            return False
        条["_正式版已搜"] = True
        cs = 网_.crossref标题(条["title"])
        计数["crossref"] += 1
        c, 因 = V.挑正式版(条["title"], a.get("doi"), cs,
                       lambda c: 核年作者(g, c, 底)[0] and 作者关系(a, c) in ("一致", "子集"))
        if c is None:
            if cs:                                  # 空结果多半是检索失败,下周再搜
                查无正式.append({"池": 条, "gs": g})
            if 因:
                正式待人工.append({"标题": 条["title"], "池": 条["id"], "理由": 因})
            return False
        信息, 步 = 补信息(网_, g, c["doi"], cs=cs, 底=底, 拒=拒)
        记步(步)
        计数["预印本升级"] += 1
        升级.append({"gs": g, "池": 条, "信息": 信息})
        return True

    def 查(g):
        """先 DOI,再精确标题;都未中再(允许时)近似标题。返回 (条, 路)。"""
        条, 路 = 查池(按标题, 按doi, g)
        if 条 is not None or not 用近似:
            return 条, 路
        候选 = 近似候选(近似表, g.get("title"))
        if not 候选:
            return None, ""
        好 = [p for p in 候选 if 条对(g, p, 严格=True)]
        if not 好:
            好 = [p for p in 候选 if 条对(g, p)]
        return (好[0], "近似") if 好 else (None, "")

    for i, g in enumerate(gs行们, 1):
        if 进度每 and (i % 进度每 == 0 or i == len(gs行们)):
            进度("  [%d/%d] 池命中 %d · 补信息 %d · 新增 %d"
                 % (i, len(gs行们), 计数["local命中"], 计数["补信息"], 计数["新增"]))
        t = P.归标题(g.get("title"))
        if not t:
            continue
        命库 = {lib: 被不收(g, 库不收[lib]) for lib in 库们}
        命库 = {lib: k for lib, k in 命库.items() if k}
        if 库们 and len(命库) == len(库们):   # 全体库都标了不收:直接跳过,连池都不查、不花 API
            计数["不收跳过"] += 1
            不收跳过明细.append({"标题": g.get("title"), "命中键": next(iter(命库.values())),
                               "citation_id": g.get("citation_id"), "doi": g.get("doi") or ""})
            continue
        if 命库:                       # 部分库不收:照常处理,打标让回写绕开
            计数["部分库不收"] += 1
            部分不收明细.append({"标题": g.get("title"), "不收库": sorted(命库), "命中键": sorted(set(命库.values())),
                               "citation_id": g.get("citation_id"), "doi": g.get("doi") or ""})
            g = dict(g, _不收库=sorted(命库))
        计数["查池"] += 1
        条, 路 = 查(g)
        cs, doi = None, None
        if 条 is not None and 路 != "doi" and V.版本不同(V.行形(g), V.条形(条.get("attrs"))):
            # 同题但像另一版本:拿得出另一个 DOI 才分开,拿不出仍按命中处理(不造无 DOI 的重复条)
            旧doi = str((条.get("attrs") or {}).get("doi") or "").lower()
            doi = str(g.get("doi") or "").lower() or None
            if doi is None:
                cs = 网_.crossref标题(g["title"])
                计数["crossref"] += 1
                doi = next((c["doi"] for c in cs if c.get("doi") and c["doi"].lower() != 旧doi
                            and V.行形(c) == V.行形(g) and P.归标题(c.get("title")) in (t, P.归标题(条["title"]))
                            and 可采纳(g, c, 底)), None)
            if doi:
                计数["同题异版"] += 1
                异版明细.append({"gs": g.get("title"), "doi": doi, "池": 条["id"],
                               "依据": "%s版,库内同题条是%s版(%s)" % (V.行形(g), V.条形(条.get("attrs")), 旧doi or "无DOI")})
                条 = None
        if 条 is not None and not 条.get("来源"):     # 假条:本批刚按同一篇定下的,同篇重复出现,跳过
            计数["本批重复"] += 1
            continue
        if 条 is not None:
            计数["local命中"] += 1
            if 路 == "近似":
                # 「合并」= 库里同一篇被拆成多条(两条及以上),或 GS 与库里写法不同且这次要补库。
                # 单条近似匹配且无需改动 → 不算合并(时间线稳定,第二周零合并)。
                # 「查过无 DOI」的条不算不齐(它每篇都稳定地没有 DOI,再查也是没有)
                需动 = ((not 客观齐(条)) and not 条.get("_查过无DOI")) or _要补个人(条, g)
                源库们 = {s2["库"] for s2 in (条.get("来源") or [])}
                if len(源库们) > 1:          # 跨库并池才算合并;同库两副本是库里重复,不在这里报
                    需动 = True
                if 需动:
                    计数["近似合并"] += 1
                    if not 条.get("_近似已记"):          # 同一池条本批只记一次
                        条["_近似已记"] = True
                        合并明细.append({"gs": g.get("title"), "池": 条["id"], "池标题": 条["title"],
                                         "来源": ["%s/%s" % (s2["库"], s2["条目"]) for s2 in 条["来源"]],
                                         "依据": "标题近似(前缀/同键归一)+" + 作者关系(g, 条.get("attrs") or {})})
            if 试升级(g, 条):
                个人记录.append({"池": 条["id"], "gs": g})
            elif 客观齐(条):
                计数["齐只记个人"] += 1
                个人记录.append({"池": 条["id"], "gs": g})
            elif 条.get("_补过不齐") and not 客观齐(条):
                # 有 DOI 但上轮补过仍不齐(30 天内):不再花 API 重补,照旧记进待补
                计数["省查"] += 1
                待补.append({"gs": g, "池": 条, "信息": {}, "步": [], "省查": True, "补过不齐": True})
            elif not (条.get("attrs") or {}).get("doi") and 条.get("_查过无DOI"):
                # 上次已确认查不到 DOI(多是技术报告/中文刊/会议):不再花 API 重查,仍记进待补
                计数["省查"] += 1
                待补.append({"gs": g, "池": 条, "信息": {}, "步": [], "省查": True})
            else:
                # 命中但不齐:只补缺的(已有 DOI 就按 DOI 查,没有先按标题解析)
                信息, 步 = 补信息(网_, g, str((条.get("attrs") or {}).get("doi") or "") or None, 底=底, 拒=拒)
                计数["补信息"] += 1
                记步(步)
                待补.append({"gs": g, "池": 条, "信息": 信息, "步": 步,
                             "补后不齐": not _合并后齐(条, 信息)})
            continue
        # 未命中:先解析 DOI 再复查池一次(成本规则第 2 条);行自带 DOI 的直接用
        doi = doi or str(g.get("doi") or "").lower() or None
        if doi is None:
            cs = 网_.crossref标题(g["title"])
            计数["crossref"] += 1
            doi = next((c["doi"] for c in cs if 可采纳(g, c, 底, 拒)), None)
        if doi:
            计数["查池"] += 1
            if doi in 按doi:
                计数["复查命中"] += 1
                条 = 按doi[doi][0]
                复查明细.append({"gs": g.get("title"), "doi": doi, "池": 条["id"], "池标题": 条["title"],
                                 "来源": ["%s/%s" % (s2["库"], s2["条目"]) for s2 in 条["来源"]],
                                 "依据": 采纳依据(g, next((c for c in cs or [] if c["doi"] == doi), {}))})
                if 条.get("来源") and 试升级(g, 条):
                    个人记录.append({"池": 条["id"], "gs": g})
                elif 客观齐(条):
                    计数["齐只记个人"] += 1
                    个人记录.append({"池": 条["id"], "gs": g})
                else:
                    信息, 步 = 补信息(网_, g, doi, 底=底, 拒=拒)
                    计数["补信息"] += 1
                    记步(步)
                    待补.append({"gs": g, "池": 条, "信息": 信息, "步": 步,
                                 "补后不齐": not _合并后齐(条, 信息)})
                continue
        # 仍未命中:补信息 → 新条
        信息, 步 = 补信息(网_, g, doi, cs=cs, 底=底, 拒=拒)
        计数["补信息"] += 1
        记步(步)
        if g.get("_src") and 信息.get("type") == "preprint":     # 补源只收正式版
            continue
        放行, 理由 = (True, g["_已核本人"]) if g.get("_已核本人") else 核本人(g, 信息, 底)
        if not 放行:
            计数["疑似非本人"] += 1
            非本人.append({"标题": g.get("title"), "作者": 信息.get("authors") or g.get("authors"),
                          "doi": 信息.get("doi") or g.get("doi") or "", "理由": 理由,
                          "citation_id": g.get("citation_id")})
            continue
        新条.append({"gs": g, "信息": 信息, "步": 步, "搜过": cs is not None})
        计数["新增"] += 1
        假条 = {"id": L.sid("pool", "doi:" + 信息["doi"]) if 信息.get("doi") else L.sid("pool", "t:" + P.归标题(g["title"])),
                "attrs": {"doi": 信息.get("doi") or "", "type": 信息.get("type") or "",
                          "journal": 信息.get("journal") or _venue期刊(g.get("venue"))},
                "date": 信息.get("date") or g.get("year") or "", "title": 信息.get("title") or g["title"], "来源": []}
        if 信息.get("doi"):
            按doi.setdefault(信息["doi"].lower(), []).append(假条)
        按标题.setdefault(P.归标题(假条["title"]), []).append(假条)

    # 疑似同名:同一归标题、库里多于一条且没并(作者不一致)
    for t, v in P.疑似同篇(池).items():
        疑似.append({"标题": v[0]["title"], "条": [x["id"] for x in v], "作者": [(x["attrs"] or {}).get("authors") for x in v]})

    计数["DOI待人工"] = len(拒)
    报告 = {"计数": 计数, "池条数": len(池), "个人记录": len(个人记录), "待补": len(待补),
            "不收跳过": 计数["不收跳过"], "不收跳过明细": 不收跳过明细, "不收清单": 不收明细录,
            "部分库不收": 计数["部分库不收"], "部分库不收明细": 部分不收明细,
            "复查明细": 复查明细, "合并明细": 合并明细,
            "待补补到": sum(1 for x in 待补 if (x.get("信息") or {}).get("doi")),
            "待补明细": [{"标题": x["gs"].get("title"), "doi": (x.get("信息") or {}).get("doi"),
                        "依据": (x.get("信息") or {}).get("采纳依据")} for x in 待补],
            "新条": len(新条), "疑似非本人": 非本人, "DOI待人工": 拒, "疑似": 疑似[:20], "试算": 试算,
            "升级明细": [{"标题": x["池"]["title"], "旧doi": x["池"]["attrs"].get("doi") or "", "doi": x["信息"].get("doi"),
                       "刊": x["信息"].get("journal") or "", "来源": ["%s/%s" % (s["库"], s["条目"]) for s in x["池"]["来源"]]}
                      for x in 升级],
            "正式版待人工": 正式待人工, "异版明细": 异版明细}
    清单 = {"个人记录": 个人记录, "待补": 待补, "新条": 新条, "池": 池, "合并明细": 合并明细,
            "升级": 升级, "查无正式": 查无正式}
    return 报告, 清单


def _是人工值(条, k):
    """人工值 = attrs.x__prov[字段].src 为「人工」(兼容 manual/人)。与编辑.py 的 是人工值 同义,本地等价,免循环依赖。"""
    pv = ((条.get("attrs") or {}).get("x__prov") or {}).get(k)
    return isinstance(pv, dict) and str(pv.get("src") or "").strip() in ("人工", "人", "manual")


def 回写(清单, 库们, 日志=print):
    """落盘:个人记录写进原条目;补信息写进原条目(只补空、不覆盖);预印本按版本.升级 改挂正式版;新条入库。
    写库前库.save 自带备份(只留最近 30 份)。个人字段不碰。"""
    改 = {}      # lib -> {id: {"attrs":{...}, "date":..., "title":...}}
    池条 = {p["id"]: p for p in 清单["池"]}

    for x in 清单["个人记录"]:
        p = 池条.get(x["池"])
        if not p:
            continue
        g = x["gs"]
        for s in _挑代表来源(p, g):
            if s["库"] in (g.get("_不收库") or ()):
                continue
            a = 改.setdefault(s["库"], {}).setdefault(s["条目"], {"attrs": {}, "日期": None, "标题": None})
            if g.get("citation_id"):
                a["attrs"]["x_gs_citation_id"] = g["citation_id"]
            if isinstance(g.get("citations"), int):
                a["attrs"].update(引用字段(g, {}))      # 池里 citations 也取 GS 的数(回写时谷歌优先、同源取大)
            if g.get("is_first_author") is not None:
                a["attrs"]["x_gs_is_first_author"] = bool(g["is_first_author"])

    待打标 = {}          # 补过仍不齐的 (库, 条目id):下周起 30 天内不再花 API
    for x in 清单["待补"]:
        if x.get("补后不齐"):
            p = x.get("池") or {}
            if (p.get("attrs") or {}).get("doi"):
                for src in p.get("来源") or []:
                    if src["库"] in (x["gs"].get("_不收库") or ()):
                        continue
                    待打标.setdefault(src["库"], set()).add(src["条目"])

    for x in 清单["待补"]:
        p, g, 信息 = x["池"], x["gs"], (x.get("信息") or {})
        for s in _挑代表来源(p, g):
            if s["库"] in (g.get("_不收库") or ()):
                continue
            a = 改.setdefault(s["库"], {}).setdefault(s["条目"], {"attrs": {}, "日期": None, "标题": None})
            if g.get("citation_id"):
                a["attrs"]["x_gs_citation_id"] = g["citation_id"]
            a["attrs"].update(引用字段(g, 信息))
            for k in 可回写:
                if k in ("title", "date", "citations") or k in P.个人字段:
                    continue
                v = 信息.get(k)
                if v not in (None, "", [], {}):
                    a["attrs"][k] = v
            if 信息.get("_分区"):
                a["分区"] = (信息.get("journal"), 信息["_分区"])

    # 文件指针统一:各库都指向池里那份(不删任何重复副本)
    for p in 清单["池"]:
        f = p.get("文件") or {}
        if not f.get("oss_key"):
            continue
        for s in p["来源"]:
            a = 改.setdefault(s["库"], {}).setdefault(s["条目"], {"attrs": {}, "日期": None, "标题": None})
            a["attrs"]["x_pdf_oss_key"] = f["oss_key"]
            a["attrs"]["fulltext"] = L.oss_url(f["oss_key"])

    新, 新分区 = {}, {}
    for x in 清单["新条"]:
        g, 信息 = x["gs"], x["信息"]
        doi = str(信息.get("doi") or "").lower()
        title = 信息.get("title") or g.get("title") or ""
        eid = L.sid("paper", doi or title or json.dumps(g, sort_keys=True))
        attrs = {}
        for k in 可回写:
            v = 信息.get(k) if k not in ("title", "date", "citations") else None
            if v not in (None, "", [], {}):
                attrs[k] = v
        if not attrs.get("authors"):
            attrs["authors"] = g.get("authors") or ""
        if not attrs.get("journal"):
            attrs["journal"] = _venue期刊(g.get("venue") or "")
        if not attrs.get("language"):
            言 = V.语言("", title)
            if 言:
                attrs["language"] = 言
        # (h) 作者与单位存全:原始作者列表(姓名+单位)照存,同名误收后面用「单位+姓名」判
        if 信息.get("_authorships"):
            attrs["x_authorships"] = 信息["_authorships"]
            units = sorted({u for a in 信息["_authorships"] for u in (a.get("单位") or []) if u})
            if units:
                attrs["x_affiliations_unique"] = units
        # 预印本:SSRN/arXiv 等。类别.json 有 preprint=预印本 就标它;类型只在缺省时补,不覆盖
        pres = 预印本标记(g, 信息)
        if pres and attrs.get("type") in (None, "preprint"):
            有 = 有预印本取值(库们)
            attrs["type"] = pres["type"] if 有 else _最接近类型(库们)
            说明 = "来源:%s,预印本" % pres["原"]
            if not 有:
                说明 = "类别.json 无 preprint 取值,按最接近的「%s」标;原为%s" % (attrs["type"], pres["原"])
            # 同一篇的正式版已在库里(GS 标题/作者与正式版不同、按规则不能并):注明,免下周重复认新
            正式 = _找正式版(库们, title, g)
            if 正式:
                说明 += ";正式版已在库(%s/paper,%s)" % (正式[0], 正式[1])
            attrs["note"] = (attrs.get("note") or "") + (";" if attrs.get("note") else "") + 说明
        attrs["x_gs_citation_id"] = g.get("citation_id") or ""
        attrs.update(引用字段(g, 信息))
        if g.get("is_first_author") is not None:
            attrs["x_gs_is_first_author"] = bool(g["is_first_author"])
        条 = {"id": eid, "kind": "papers", "title": title,
              "date": 信息.get("date") or g.get("year") or "",
              "attrs": {k: v for k, v in attrs.items() if v not in (None, "", [], {})},
              "source": {"by": g.get("_src") or "gs", "from": "同步论文", "at": time.strftime("%Y-%m-%d")}, "secret": False}
        if g.get("_src"):
            条["source"]["note"] = "公开源补入(GS 主页未收);" + str(g.get("_已核本人") or "")
            条["待核"] = L.待核记号(g.get("_已核本人"))      # 同名作者可能误收:核过才计入
        if x.get("搜过") and V.是预印本(条["attrs"]):     # 刚搜过标题、只有预印本:30 天内不再搜正式版
            note = 条["source"].get("note") or ""
            条["source"]["note"] = (note + ";" if note else "") + "同步论文:查过无正式版@%s" % time.strftime("%Y-%m-%d")
        V.写分区(条, 信息.get("_分区"))
        新分区[eid] = 信息.get("_分区")
        for lib in 库们:
            if lib in (g.get("_不收库") or ()):
                continue
            新.setdefault(lib, []).append(条)

    升, 查无版 = {}, {}
    for x in 清单.get("升级") or []:
        for s in _挑代表来源(x["池"], x["gs"]):
            if s["库"] not in (x["gs"].get("_不收库") or ()):
                升.setdefault(s["库"], []).append((s["条目"], x["信息"]))
    for x in 清单.get("查无正式") or []:
        for s in x["池"].get("来源") or []:
            if s["库"] not in (x["gs"].get("_不收库") or ()):
                查无版.setdefault(s["库"], set()).add(s["条目"])

    动了 = {}
    # 查过仍无 DOI 的:给来源条目打标,下次不再花 API(幂等的最后一块)
    查过无 = {}
    for x in 清单["待补"]:
        p = x.get("池") or {}
        if (p.get("attrs") or {}).get("doi") or (x.get("信息") or {}).get("doi"):
            continue
        for src in p.get("来源") or []:
            if src["库"] in (x["gs"].get("_不收库") or ()):
                continue
            查过无.setdefault(src["库"], set()).add(src["条目"])

    建占用表(库们)          # 占用表按本次库重建(跨库共用一个进程时不串)
    动了 = {}
    for lib in set(list(改) + list(新) + [l for l in 查过无 if l in 库们]
                   + [l for l in list(待打标) + list(升) + list(查无版) if l in 库们]):
        with L.locked(lib):
            es = L.entries(lib)
            位 = {e.get("id"): e for e in es}
            收 = V.收录取值(L.kinds(lib))
            动 = 0
            for eid, u in (改.get(lib) or {}).items():
                e = 位.get(eid)
                if not e:
                    continue
                a = e.setdefault("attrs", {})
                本改 = 0
                旧源 = a.get("x_cit_src")
                新源 = u["attrs"].get("x_cit_src")
                新doi = u["attrs"].get("doi")
                if 新doi and str(新doi).lower() != str(a.get("doi") or "").lower() and not _是人工值(e, "doi"):
                    if 撤DOI派生.撤(e, 新doi)["旧值"]:   # DOI 改挂:旧 DOI 派生的书目元数据一并撤(旧值由 库.save 记账进修改日志)
                        本改 += 1
                for k, v in u["attrs"].items():
                    if k in P.个人字段 or k == "x__prov":
                        continue
                    if k == "x_cit_src":
                        if a.get(k) != v and not (v == "非谷歌" and 旧源 == "谷歌"):
                            a[k] = v
                            本改 += 1
                        continue
                    if k == "citations" and isinstance(v, (int, float)) and not _是人工值(e, k):
                        if 新源 == "谷歌" and 旧源 != "谷歌":
                            if a.get(k) != v:
                                a[k] = v          # 谷歌数顶掉非谷歌/无来源标记的旧数
                                本改 += 1
                            continue
                        if 新源 == "非谷歌" and 旧源 == "谷歌":
                            continue              # 已有谷歌数,非谷歌数不进 citations
                    if _是人工值(e, k):
                        # 人工值一律不动;自动值与人工不同才在 edits 记一笔(同一自动值不重复记,幂等)
                        if not _同值(a.get(k), v):
                            ed = e.setdefault("edits", [])
                            if not any(x.get("by") == "同步论文" and x.get("字段") == k
                                       and _同值(x.get("自动值"), v) for x in ed):
                                ed.append({"at": time.strftime("%Y-%m-%d %H:%M"), "by": "同步论文",
                                           "why": "自动值与人工不同", "字段": k, "自动值": v})
                                本改 += 1
                        continue
                    if k in ("citations", "x_gs_citations", "x_citations_openalex") and isinstance(v, (int, float)) \
                            and isinstance(a.get(k), (int, float)) and not isinstance(a.get(k), bool):
                        if v > a[k]:
                            a[k] = v
                            本改 += 1
                        continue          # 引用数只增取大(每周刷新)
                    if (a.get(k) not in (None, "", [], {}) and not str(k).startswith("x_gs_")
                            and k not in P.指针字段):
                        continue          # 客观字段只补空,不覆盖已有值;文件指针强制统一到池里那份
                    if _同值(a.get(k), v):
                        continue          # 值没变不算改动(幂等:第二次跑必须零改动)
                    if k == "x_gs_citation_id" and _GS_ID被占(lib, eid, v):
                        continue          # 这个 GS 标识已被库里另一条占用(同篇两副本),不跨条抢
                    a[k] = v
                    本改 += 1
                if u.get("分区"):
                    刊, 块 = u["分区"]
                    if L.norm_title(a.get("journal")) == L.norm_title(刊) and V.写分区(e, 块, 收录=收):
                        本改 += 1
                if 本改:
                    动 += 1
            for eid, 信息 in 升.get(lib) or []:
                e = 位.get(eid)
                if not e:
                    continue
                成, 说 = V.升级(e, 信息, es, 收录=收)
                if 成:
                    动 += 1
                if 说:
                    日志("  %s/%s:%s" % (lib, eid, 说))
            for eid in 查无版.get(lib) or set():
                e = 位.get(eid)
                if not e or not V.是预印本(e.get("attrs")):
                    continue
                旧 = (e.get("source") or {}).get("note") or ""
                标 = "同步论文:查过无正式版@%s" % time.strftime("%Y-%m-%d")
                if "查过无正式版@" in 旧:
                    新note = re.sub(r"同步论文:查过无正式版@\d{4}-\d{2}-\d{2}", 标, 旧)
                else:
                    新note = (旧 + ";" if 旧 else "") + 标
                if 新note != 旧:
                    e.setdefault("source", {})["note"] = 新note
                    动 += 1
            for 条 in 新.get(lib) or []:
                if 条["id"] in 位:
                    continue
                条 = dict(条, attrs=copy.deepcopy(条["attrs"]))      # 多库各一份:收录按库定义写
                V.写收录(条, 新分区.get(条["id"]), 收)
                es.append(条)
                位[条["id"]] = 条
                动 += 1
            for eid in 查过无.get(lib) or set():
                e = 位.get(eid)
                if not e:
                    continue
                旧 = (e.get("source") or {}).get("note") or ""
                if "查过无DOI" in 旧:
                    continue
                e.setdefault("source", {})["note"] = (旧 + ";" if 旧 else "") + "同步论文:查过无DOI"
                动 += 1
            for eid in 待打标.get(lib) or set():
                e = 位.get(eid)
                if not e:
                    continue
                旧 = (e.get("source") or {}).get("note") or ""
                标 = "同步论文:补过不齐@%s" % time.strftime("%Y-%m-%d")
                if "补过不齐@" in 旧:
                    import re as _re
                    旧 = _re.sub(r"同步论文:补过不齐@\d{4}-\d{2}-\d{2}", 标, 旧)
                else:
                    旧 = (旧 + ";" if 旧 else "") + 标
                e.setdefault("source", {})["note"] = 旧
                动 += 1
            if 动 == 0:
                日志("  %s:零改动,不写不备份" % lib)
                continue
            L.save(lib, es)
            L.log(lib, by="同步论文", 动=动, 改=len(改.get(lib) or {}), 新=len(新.get(lib) or []))
            动了[lib] = 动
            日志("  %s:动 %d 条(改 %d / 新 %d)" % (lib, 动, len(改.get(lib) or {}), len(新.get(lib) or [])))
    return 动了


def 有预印本取值(库们):
    for lib in 库们:
        try:
            for k in L.kinds(lib):
                if k.get("kind") == "papers" and "preprint" in ((k.get("attrs") or {}).get("type") or {}).get("values", {}):
                    return True
        except Exception:
            continue
    return False


def _找正式版(库们, title, g):
    """库里有没有这条预印本的「正式版」:同作者集、标题互相是前缀(仅去卷期尾巴不同)。
    返回 (库, 条目 id) 或 None。只用于在 note 里点名,不合并。"""
    au = P.归作者(g.get("authors"))
    if not au:
        return None
    for lib in 库们:
        rs, _ = P.读库(lib)
        for r in rs:
            if P.归作者(r["attrs"].get("authors")) != au:
                continue
            if r["title"] == title:
                continue
            if P.标题同篇(r["title"], title):
                return lib, r["条目"]
    return None


def _最接近类型(库们):
    """类别.json 里没有 preprint 时,优先用 journal,没有就用第一个类型值。"""
    for lib in 库们:
        try:
            for k in L.kinds(lib):
                if k.get("kind") != "papers":
                    continue
                vals = ((k.get("attrs") or {}).get("type") or {}).get("values", {})
                if vals:
                    return "journal" if "journal" in vals else next(iter(vals))
        except Exception:
            continue
    return "journal"


def 预印本标记(g, 信息):
    """判是不是预印本:venue 含 SSRN / arXiv / bioRxiv / Research Square / Preprints / TechRxiv,
    或 Crossref type 为 posted-content。是就返回说明。"""
    v = ((g.get("venue") or "") + " " + (信息.get("journal") or "")).lower()
    for tag in ("ssrn", "arxiv", "biorxiv", "medrxiv", "research square", "preprints", "techrxiv"):
        if tag in v:
            return {"原": v.split(",")[0].strip()[:40], "type": "preprint"}
    if str(信息.get("_crossref_type") or "").lower() == "posted-content":
        return {"原": "crossref posted-content", "type": "preprint"}
    return None


def _要补个人(条, g):
    """这条池条要写的 GS 个人字段(x_gs_*)与库里现值是否不同(只看代表来源;同库副本不重复写)。
    库里没有这条 / 查不到时保守算要动。"""
    for src in _挑代表来源(条, g):
        try:
            e = next((x for x in L.entries(src["库"]) if x.get("id") == src["条目"]), None)
        except Exception:
            return True
        if not e:
            return True
        a = e.get("attrs") or {}
        cid = g.get("citation_id")
        要 = {"x_gs_citations": g.get("citations"), "x_citations_openalex": g.get("x_citations_openalex"), "x_gs_is_first_author": g.get("is_first_author")}
        if cid and not _GS_ID被占(src["库"], src["条目"], cid):
            要["x_gs_citation_id"] = cid       # GS 给了这行没占用的 id 才要补;被别的条占着说明是同篇分片,不追
        if any(v is not None and not _同值(a.get(k), v) for k, v in 要.items()):
            return True
    return False


def _挑代表来源(p, g):
    """池条里同库有多条副本时,只挑一条写 GS 个人信息(标题与 GS 最接近的那条),防止两条互相抢同一个 GS 标识。
    跨库多来源时各库各写一条(各库都该有这份个人记录)。"""
    来源 = p.get("来源") or []
    按库 = {}
    for s in 来源:
        按库.setdefault(s["库"], []).append(s)
    out = []
    for lib, ss in 按库.items():
        if len(ss) == 1:
            out.append(ss[0])
            continue
        # 同库多条:取标题与 GS 归标题最接近的(最长公共前缀)
        z = P.归标题(g.get("title"))
        def 近(s2):
            e = next((x for x in L.entries(lib) if x.get("id") == s2["条目"]), None)
            t = P.归标题((e or {}).get("title"))
            n = 0
            while n < min(len(z), len(t)) and z[n] == t[n]:
                n += 1
            return n
        out.append(max(ss, key=近))
    return out


_GS_ID占用表 = None

def _GS_ID被占(lib, eid, cid):
    """库里是否有另一条已用这个 citation_id。有 → 不跨条改写(防两条同篇副本互相抢 GS 标识)。"""
    if not cid:
        return False
    m = 表()
    return any(x != eid for x in (m.get((lib, cid)) or set()))

def 表():
    """(库, citation_id) → {条目 id}。首次调用时建,按库全量重建。"""
    global _GS_ID占用表
    if _GS_ID占用表 is None:
        _GS_ID占用表 = {}
        for lib in (库们缓存 or []):
            try:
                for e in L.entries(lib):
                    c = (e.get("attrs") or {}).get("x_gs_citation_id")
                    if c:
                        _GS_ID占用表.setdefault((lib, c), set()).add(e.get("id"))
            except Exception:
                pass
        _GS_ID占用表["_建过"] = True
    return _GS_ID占用表

库们缓存 = []

def 建占用表(库们):
    global _GS_ID占用表
    _GS_ID占用表 = None
    库们缓存[:] = list(库们)
    表()


def _同值(a, b):
    """a 与 b 是不是同一个值(json 等价,忽略 bool/int 的坑)。"""
    try:
        return json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(b, ensure_ascii=False, sort_keys=True)
    except Exception:
        return a == b


def _venue期刊(v):
    """GS 的 venue 是「期刊 卷 (期), 页, 年」,只取期刊名。"""
    return (v or "").split(",")[0].strip()


def 报告md(报告, 清单, 库们):
    c = 报告["计数"]
    Ls = ["# 同步论文试算报告" if 报告["试算"] else "# 同步论文报告", "",
          "库:%s。GS 条 %d。%s" % ("、".join(库们), c["gs条"],
                              "只读试算,未写任何库。" if 报告["试算"] else "已落盘(写前备份)。")
          + (" 按不收清单跳过 %d 条。" % c["不收跳过"] if c.get("不收跳过") else ""), "",
          "## 池命中", "",
          "- 先查池命中 %d 条(其中客观字段齐、只加个人记录 %d 条)" % (c["local命中"], c["齐只记个人"]),
          "- 解析 DOI 后复查池又命中 %d 条" % c["复查命中"],
          "- 待补信息(命中但不齐)%d 条" % 报告["待补"],
          "- 开始时池里共 %d 条" % 报告["池条数"], "",
          "## 各步调用次数", "",
          "| 步 | 次数 |", "|---|---|",
          "| 查池(本地,不计费) | %d |" % c["查池"],
          "| Crossref | %d |" % c["crossref"],
          "| OpenAlex | %d |" % c["openalex"],
          "| 补信息(走完 API 的) | %d |" % c["补信息"],
          "| 新增入池(不含待核) | %d |" % (c["新增"] - sum(1 for x in 清单["新条"] if x["gs"].get("_src"))), "",
          "## 成本", "",
          "- 实际外部调用 %d 次(Crossref %d + OpenAlex %d),平均每篇 %.2f 次"
          % (c["crossref"] + c["openalex"], c["crossref"], c["openalex"],
             (c["crossref"] + c["openalex"]) / max(1, c["gs条"]))]

    if c["local命中"] == 0:
        Ls += ["- 池里没有这个人的论文(全新用户):每篇必须至少 1 次 Crossref 定身份 + 1 次 OpenAlex 定引用,",
               "  这就是下限,没有可省的;下次再同步这个人才开始省。"]
    else:
        Ls += ["- 有池可查时,每篇若全量补信息要 ≈2 次 API;实际 %d 次,省 %.0f%%"
               % (c["crossref"] + c["openalex"],
                  100.0 * (1 - (c["crossref"] + c["openalex"]) / max(1, c["gs条"] * 2))),
               "- 命中且客观字段齐的 %d 条一次 API 都没调" % c["齐只记个人"]]
    Ls.append("")
    if 报告.get("待核清单"):
        Ls += ["## 待核 %d 条(公开源补入、没人核过是不是本人;不进任何计数与列表)" % len(报告["待核清单"]), "",
               "核过:`zlk-ext 资料库引擎 待核 <库> 核过 值=<id,id>`;不是本人:同一命令把「核过」换成「撤回」。", ""]
        for x in 报告["待核清单"]:
            Ls.append("- %s | %s | %s | %s | doi=%s | %s" % (x["id"] or "(试算,未入库)", (x["标题"] or "")[:70], x["日期"] or "?",
                                                           (x["刊"] or "?")[:30], x["doi"] or "无", x["理由"]))
        Ls.append("")
    if 报告.get("不收跳过"):
        Ls += ["## 按不收清单跳过 %d 条(人写的不收论文,不入池不入库、不花 API)" % 报告["不收跳过"], ""]
        for x in 报告.get("不收跳过明细") or []:
            Ls.append("- %s | 命中 %s" % ((x["标题"] or "")[:70], x["命中键"]))
        Ls.append("")
    if 报告.get("部分库不收"):
        Ls += ["## 部分库不收 %d 条(该篇照常处理,但那几库不写个人记录/补信息/新条)" % 报告["部分库不收"], ""]
        for x in 报告.get("部分库不收明细") or []:
            Ls.append("- %s | 不收库 %s" % ((x["标题"] or "")[:70], "、".join(x["不收库"])))
        Ls.append("")
    for 键, 题, 行 in (
            ("升级明细", "预印本升级为正式版(原条改挂,旧值进 edits;人工值不动)",
             lambda x: "- %s | %s → %s · %s | %s" % (x["标题"][:60], x["旧doi"] or "无DOI", x["doi"], x["刊"][:40], "、".join(x["来源"]))),
            ("正式版待人工", "预印本的正式版说不准(未动)", lambda x: "- %s(%s)| %s" % (x["标题"][:60], x["池"], x["理由"])),
            ("异版明细", "同题异版,没并(要人核)",
             lambda x: "- %s → doi=%s;库内 %s | %s" % ((x["gs"] or "")[:60], x["doi"], x["池"], x["依据"])),
            ("补源待人定", "公开源里 GS 未收、核本人不够硬的篇(未入库)",
             lambda x: "- %s | doi=%s | %s" % (x["标题"][:70], x["doi"], x["理由"]))):
        if 报告.get(键):
            Ls += ["## %s %d 条" % (题, len(报告[键])), ""] + [行(x) for x in 报告[键]] + [""]
    if 报告.get("补源说明"):
        Ls += ["公开源补篇:" + 报告["补源说明"], ""]
    if 报告.get("复查明细"):
        Ls += ["## 解析 DOI 后命中池里已有条(要人核,防误并)", ""]
        for x in 报告["复查明细"]:
            Ls.append("- %s → doi=%s → %s「%s」(%s)| %s"
                      % ((x["gs"] or "")[:60], x["doi"], x["池"], (x["池标题"] or "")[:50],
                         "、".join(x["来源"]), x.get("依据") or ""))
        Ls.append("")
    if 报告.get("待补明细"):
        Ls += ["## 待补 %d 条:补到 DOI %d 条,其余补不到(多为中文刊/技术报告/会议)" % (报告["待补"], 报告.get("待补补到", 0)), ""]
        for x in 报告["待补明细"][:25]:
            Ls.append("- %s | doi=%s%s" % ((x["标题"] or "")[:70], x["doi"] or "无",
                                           ("| " + x["依据"]) if x.get("依据") else ""))
        Ls.append("")
    if 报告.get("疑似非本人"):
        Ls += ["## 疑似非本人 %d 条(新篇核本人没过,未入库,待人定;要收请从档案补常用信息或手工入)" % len(报告["疑似非本人"]), ""]
        for x in 报告["疑似非本人"]:
            Ls.append("- %s | 作者:%s | doi=%s | %s" % ((x["标题"] or "")[:70], str(x["作者"] or "")[:80], x["doi"] or "无", x["理由"]))
        Ls.append("")
    if 报告.get("DOI待人工"):
        Ls += ["## DOI 待人工 %d 条(标题检索到的 DOI 年份/作者对不上,未采纳其 DOI 与字段)" % len(报告["DOI待人工"]), ""]
        for x in 报告["DOI待人工"]:
            Ls.append("- %s(GS %s · %s)→ 候选 doi=%s · %s · %s | %s"
                      % ((x["标题"] or "")[:70], x["gs年"] or "?", str(x["gs作者"] or "无作者")[:50],
                         x["doi"], x["年"] or "?", str(x["作者"] or "无作者")[:60], x["理由"]))
        Ls.append("")
    if 报告["疑似"]:
        Ls += ["## 疑似同名(作者不一致或多 DOI,没并)", ""]
        for x in 报告["疑似"]:
            Ls.append("- %s ← %s | 作者:%s" % (x["标题"][:60], " / ".join(x["条"]), " ‖ ".join(str(a)[:60] for a in x["作者"])))
        Ls.append("")
    计入新条 = [x for x in 清单["新条"] if not x["gs"].get("_src")]      # 公开源补入的在「待核」节单列
    if 计入新条:
        Ls += ["## 新增 %d 条(逐条)" % len(计入新条), ""]
        for x in 计入新条[:60]:
            g, 信息 = x["gs"], x["信息"]
            Ls.append("- %s | %s | %s | doi=%s | 步:%s"
                      % ((信息.get("title") or g.get("title") or "")[:70],
                         (信息.get("journal") or _venue期刊(g.get("venue")) or "?")[:30],
                         信息.get("date") or g.get("year") or "?",
                         信息.get("doi") or "无", ",".join(x["步"])))
        Ls.append("")
    return "\n".join(Ls) + "\n"


def 自测():
    """离线:假 GS 快照 + 假 API。验命中/复查命中/待补/新增/计数/回写不碰个人字段。"""
    import tempfile
    ok = True

    def 一(name, cond, extra=""):
        nonlocal ok
        ok = ok and bool(cond)
        print(("✓ " if cond else "✗ ") + name + (("  " + str(extra)) if extra and not cond else ""))

    with tempfile.TemporaryDirectory() as root:
        os.environ["LIB_ROOT"] = root
        d = Path(root) / "libA"
        d.mkdir()
        rows = [
            # 齐:有 doi/journal/date/authors/citations → 应只记个人
            {"id": "p1", "kind": "papers", "title": "The theory of matrix calculus and its applications", "date": "2023",
             "attrs": {"doi": "10.1/aaa", "journal": "J1", "authors": "Wei Zhang, San Zhang", "citations": 7,
                       "role": ["first"], "x_is_main_author": "是"}, "source": {"by": "import"}, "secret": False},
            # 不齐:缺 doi → 待补
            {"id": "p2", "kind": "papers", "title": "A study on evolutionary multitasking", "date": "2021",
             "attrs": {"journal": "J2", "authors": "Wei Zhang"}, "source": {"by": "import"}, "secret": False},
            # 无 DOI,同标题同作者 → 应补 DOI 并进 p4
            {"id": "p3", "kind": "papers", "title": "Multi objective optimization method.", "date": "2022",
             "attrs": {"journal": "J3", "authors": "Wei Zhang, San Zhang"}, "source": {"by": "import"}, "secret": False},
            {"id": "p4", "kind": "papers", "title": "Multi objective optimization method", "date": "2022",
             "attrs": {"doi": "10.1/bbb", "journal": "J3", "authors": "Wei Zhang, San Zhang", "citations": 3},
             "source": {"by": "import"}, "secret": False},
        ]
        (d / "条目.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        (d / "类别.json").write_text(json.dumps([{"kind": "papers", "attrs": {}}], ensure_ascii=False), encoding="utf-8")
        before = (d / "条目.jsonl").read_bytes()

        gs = [
            {"title": "The theory of matrix calculus and its applications: W. Zhang et al.", "authors": "W Zhang, S Zhang",
             "year": "2023", "citations": 12, "is_first_author": True, "citation_id": "CID1"},
            {"title": "A study on evolutionary multitasking", "authors": "W Zhang", "year": "2021",
             "citations": 5, "is_first_author": True, "citation_id": "CID2"},
            {"title": "Multi objective optimization method", "authors": "W Zhang, S Zhang", "year": "2022",
             "citations": 9, "is_first_author": True, "citation_id": "CID3"},
            {"title": "A brand new paper on surrogate models", "authors": "W Zhang, Q Wang", "year": "2024",
             "citations": 1, "is_first_author": True, "citation_id": "CID4"},
            {"title": "A paper that pools already know by doi", "authors": "W Zhang", "year": "2020",
             "citations": 2, "is_first_author": True, "citation_id": "CID5", "doi": "10.1/ccc"},
        ]
        # 池里另有一条 doi 10.1/ccc(只在另一个库?这里同库造一条)
        rows2 = rows + [{"id": "p5", "kind": "papers", "title": "A paper that pools already know by doi", "date": "2020",
                         "attrs": {"doi": "10.1/ccc", "journal": "J5", "authors": "Wei Zhang", "citations": 4},
                         "source": {"by": "import"}, "secret": False}]
        (d / "条目.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows2) + "\n", encoding="utf-8")
        before = (d / "条目.jsonl").read_bytes()

        假 = 假网(
            by_title={P.归标题("A brand new paper on surrogate models"): [
                {"doi": "10.1/ddd", "title": "A brand new paper on surrogate models", "journal": "J9", "date": "2024",
                 "authors": "Wei Zhang, Qiang Wang", "citations": 1}]},
            by_doi={"10.1/ddd": {"doi": "10.1/ddd", "title": "A brand new paper on surrogate models", "journal": "J9",
                                 "date": "2024", "authors": "Wei Zhang, Qiang Wang", "citations": 1},
                    "10.1/aaa": {"doi": "10.1/aaa", "title": "The theory of matrix calculus and its applications",
                                 "journal": "J1", "date": "2023", "authors": "Wei Zhang, San Zhang", "citations": 30}})
        报告, 清单 = 同步(gs, ["libA"], 假, 试算=True)
        c = 报告["计数"]
        一("试算不动库一个字节", (d / "条目.jsonl").read_bytes() == before)
        一("齐的走「只记个人」3 条(标题命中 2 + doi 命中 1)", c["齐只记个人"] == 3, c)
        一("不齐的进待补 1 条", 报告["待补"] == 1, c)
        一("新增 1 条", c["新增"] == 1, c)
        # 成本规则第 1 条单验:只喂客观字段齐的几条,API 必须 0 次
        假2 = 假网()
        报2, _ = 同步([gs[0], gs[2], gs[4]], ["libA"], 假2, 试算=True)
        一("命中且齐 → 零 API 调用", 假2.次["crossref"] + 假2.次["openalex"] == 0, 假2.次)
        一("这三种都只记个人", 报2["计数"]["齐只记个人"] == 3 and 报2["计数"]["新增"] == 0, 报2["计数"])
        一("同标题同作者无 DOI(p3)并进 p4 且有 DOI", any(p["id"] and (p["attrs"] or {}).get("doi") == "10.1/bbb"
                                                 for p in 清单["池"] if len(p["来源"]) == 2))
        回写(清单, ["libA"], 日志=lambda *a: None)
        after = [json.loads(l) for l in (d / "条目.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        位 = {e["id"]: e for e in after}
        一("回写后个人字段 role 未被改", 位["p1"]["attrs"].get("role") == ["first"])
        一("回写后 x_is_main_author 未被改", 位["p1"]["attrs"].get("x_is_main_author") == "是")
        一("GS 个人记录已写进 p1", 位["p1"]["attrs"].get("x_gs_citation_id") == "CID1")
        一("新条已入库(with doi)", any((e["attrs"] or {}).get("doi") == "10.1/ddd" for e in after))
        一("备份目录已生", (d / "备份").exists())
        一("引用字段:有谷歌数只取谷歌,OA 数另存", 引用字段({"citations": 5}, {"citations": 30}) ==
           {"x_gs_citations": 5, "citations": 5, "x_cit_src": "谷歌", "x_citations_openalex": 30})
        一("引用字段:无谷歌数暂用 OA 并标非谷歌", 引用字段({}, {"citations": 30}) ==
           {"x_citations_openalex": 30, "citations": 30, "x_cit_src": "非谷歌"})
        一("引用字段:行里的 x_citations_openalex 优先于补全值,不进 citations",
           引用字段({"citations": 5, "x_citations_openalex": 8}, {"citations": 30}) ==
           {"x_gs_citations": 5, "citations": 5, "x_cit_src": "谷歌", "x_citations_openalex": 8})
        一("引用字段:都没有则空", 引用字段({}, {}) == {})
        一("谷歌数(2)顶掉旧的非谷歌数(4)", 位["p5"]["attrs"].get("citations") == 2
           and 位["p5"]["attrs"].get("x_cit_src") == "谷歌", 位["p5"]["attrs"])
        一("待补条 citations 是谷歌数 5 不是 OA 数,OA 数另存",
           位["p2"]["attrs"].get("citations") == 5 and 位["p2"]["attrs"].get("x_cit_src") == "谷歌", 位["p2"]["attrs"])
        一("新条 citations 取谷歌 1 且带 x_cit_src", next(e for e in after if (e["attrs"] or {}).get("doi") == "10.1/ddd")
           ["attrs"].get("x_cit_src") == "谷歌")
        ok = ok and True
    print(json.dumps({"ok": ok, "note": "同步论文 离线自测"}, ensure_ascii=False))
    return 0 if ok else 1


def 全部库():
    """--库 all:库根下每个有 条目.jsonl 与 类别.json 的目录。"""
    r = 库根()
    out = []
    if r.exists():
        for d in sorted(r.iterdir()):
            if d.is_dir() and not d.name.startswith("_") and (d / "条目.jsonl").exists() and (d / "类别.json").exists():
                out.append(d.name)
    return out


def 一库(lib, 产物, 网_, 写, 进度=print, 报告路径=""):
    """跑一个库的完整流程:读状态 → 同步 → 写库 → 回写状态 → 摘要。
    返回 {"库","抓到","命中","新增","合并","刷新引用","失败原因","外部调用数", ...}。"""
    st = 读状态(lib)
    上次 = st.get("gs") or {}          # 上次抓到的 GS 清单:标题键 → {引用数, 抓取时间}
    gs行们 = 产物.get("papers") if isinstance(产物, dict) else 产物
    gs行们 = [g for g in (gs行们 or []) if P.归标题(g.get("title"))]
    # GS 清单(本次):标题键 → citation_id / 引用数 / 时间
    本次 = {}
    for g in gs行们:
        本次[P.归标题(g.get("title"))] = {"citation_id": g.get("citation_id"), "citations": g.get("citations")}
    # 本周只处理「差异」:上次没见过的优先走完整成本路径;见过的照旧走「齐→只记个人」。
    差异 = [g for g in gs行们 if P.归标题(g.get("title")) not in 上次]
    进度("  %s:GS %d 篇(上次 %d,新增 %d)" % (lib, len(gs行们), len(上次), len(差异)))

    网_ = 网_ or 网()
    前 = 网_.次["openalex"]
    补 = 补源.找(L.entries(lib), 网_, 本库底子([lib]))          # GS 主页未收的新篇
    补次 = 网_.次["openalex"] - 前
    报告, 清单 = 同步(gs行们 + 补["行"], [lib], 网_=网_, 试算=not 写, 进度=进度, 进度每=50)
    报告["补源待人定"], 报告["补源说明"] = 补["待人定"], 补["说明"]
    c = 报告["计数"]
    c["openalex"] += 补次
    刷新 = sum(1 for x in (清单.get("个人记录") or []) if isinstance(x["gs"].get("citations"), int))
    动 = {}
    if 写:
        动 = 回写(清单, [lib], 日志=进度)
    # 状态文件:每库记上次抓到的 GS 清单与上次结果
    if 写:
        st["gs"] = {k: {"citations": v["citations"], "at": time.strftime("%Y-%m-%dT%H:%M:%S")} for k, v in 本次.items()}
        st["上次"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "计数": c, "动": 动.get(lib, 0),
                     "池条数": 报告["池条数"]}
        写状态(lib, st)
    补新 = [x for x in 清单["新条"] if x["gs"].get("_src") and lib not in (x["gs"].get("_不收库") or ())]
    报告["待核清单"] = L.待核清单(lib) if L.exists(lib) else []
    if not 写:                                   # 试算:本次将补入的也列出来
        报告["待核清单"] += [{"id": "", "标题": x["信息"].get("title") or x["gs"].get("title"), "日期": x["信息"].get("date") or x["gs"].get("year"),
                          "刊": x["信息"].get("journal") or x["gs"].get("venue"), "doi": x["信息"].get("doi") or x["gs"].get("doi"),
                          "理由": x["gs"].get("_已核本人") or ""} for x in 补新]
    摘要 = {"库": lib, "抓到": len(gs行们), "命中": c["local命中"] + c["复查命中"],
            "新增": c["新增"] - len(补新), "待核": len(报告["待核清单"]), "合并": c.get("近似合并", 0), "刷新引用": 刷新,
            "失败原因": None, "外部调用数": c["crossref"] + c["openalex"],
            "crossref": c["crossref"], "openalex": c["openalex"],
            "待补": 报告["待补"], "复查命中": c["复查命中"],
            "按不收清单跳过": c.get("不收跳过", 0), "疑似非本人": c.get("疑似非本人", 0),
            "DOI待人工": c.get("DOI待人工", 0),
            "预印本升级": c["预印本升级"], "同题异版": c["同题异版"],
            "补源新增": len(补新), "补源待人定": len(补["待人定"]),
            "库内改动": 动.get(lib, 0), "试算": not 写}
    return 摘要, 报告, 清单


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gs", default="", help="GS 抓取产物 JSON(--库 all 时不必给,自动现抓)")
    ap.add_argument("--抓", nargs="?", const="1", default="", help="现抓(写 1 或单独 --抓):配 --主页/--作者,走 gs_cli CLI;卡函数传空=不抓")
    ap.add_argument("--主页", default="")
    ap.add_argument("--作者", default="")
    ap.add_argument("--库", required=False, default="", help="逗号分隔库 id;all = 全部库(从档案.json 读 scholar_id 现抓)")
    ap.add_argument("--报告", default="", help="人读报告;--库 all 时为目录前缀")
    ap.add_argument("--摘要", default="", help="机器可读摘要 JSON 路径")
    ap.add_argument("--写", nargs="?", const="1", default="", help="真正落盘(写 1 或单独 --写;默认只试算;--库 all 默认全部只试算,用 --写库 指定写哪些;传空=不写)")
    ap.add_argument("--写库", default="", help="逗号分隔:这些库落盘,其余只试算(不给 = 跟 --写 走)")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    _真 = lambda v: bool(str(v or "").strip()) and str(v).strip().lower() not in ("0", "no", "false", "否")
    a.写 = _真(a.写)
    a.抓 = _真(a.抓)
    if a.check:
        return 自测()

    if a.库 == "all":
        库们 = 全部库()
        if not 库们:
            sys.exit("库根下没有任何库")
    else:
        if not a.库:
            sys.exit("要给 --库(逗号分隔)或 --库 all")
        库们 = [x.strip() for x in a.库.split(",") if x.strip()]
    写库集 = {x.strip() for x in a.写库.split(",") if x.strip()} or (set(库们) if a.写 else set())
    节流 = GS节流()
    摘要s, 失败 = [], None

    try:
        with 进程锁():
            if a.gs:
                产物 = json.loads(Path(a.gs).read_text(encoding="utf-8"))
            elif a.抓 and a.主页:
                产物, _ = 抓主页(a.主页, a.作者, "/tmp/gs_同步_%d.json" % int(time.time()))
            elif a.抓 or a.库 == "all":
                产物 = None                       # 每库现抓
            else:
                sys.exit("要给 --gs <抓取产物>、--抓 --主页 <url> 或 --库 all(现抓)")

            网_ = 网()
            for lib in 库们:
                报告路径 = ""
                if a.报告:
                    报告路径 = (a.报告 + ("/%s.md" % lib)) if a.库 == "all" else a.报告
                this = 产物
                if this is None:                  # --库 all:从档案.json 取 scholar_id 现抓
                    档案 = L.profile(lib)
                    sid_ = (档案 or {}).get("scholar_id")
                    作者 = (档案 or {}).get("name") or ""
                    if not sid_:
                        失败 = 失败 or "%s:档案.json 无 scholar_id" % lib
                        摘要s.append({"库": lib, "抓到": 0, "命中": 0, "新增": 0, "合并": 0, "刷新引用": 0,
                                    "失败原因": "档案.json 无 scholar_id", "外部调用数": 0})
                        print("  [跳过] %s:档案.json 无 scholar_id" % lib)
                        continue
                    节流.等(lib)
                    url = "https://scholar.google.com.hk/citations?hl=zh-CN&user=%s&view_op=list_works&sortby=pubdate" % sid_
                    try:
                        this, _ = 抓主页(url, 作者, "/tmp/gs_同步_%s_%d.json" % (lib, int(time.time())))
                        节流.记(lib, "ok")
                    except 抓取失败 as e:
                        失败 = str(e)
                        节流.记(lib, "fail", str(e))
                        摘要s.append({"库": lib, "抓到": 0, "命中": 0, "新增": 0, "合并": 0, "刷新引用": 0,
                                    "失败原因": str(e), "外部调用数": 0})
                        print("  [失败] %s:%s" % (lib, e))
                        continue
                写 = lib in 写库集
                try:
                    with 进程锁("库写-" + lib):     # 按库锁:与补全原文互斥同库,不同库可并行
                        摘要, 报告, 清单 = 一库(lib, this, 网_, 写, 报告路径=报告路径)
                except Exception as e:            # 单库炸不拖垮其它库;显性记
                    失败 = 失败 or "%s:%s" % (lib, e)
                    摘要s.append({"库": lib, "抓到": 0, "命中": 0, "新增": 0, "合并": 0, "刷新引用": 0,
                                "失败原因": repr(e), "外部调用数": 0})
                    print("  [失败] %s:%r" % (lib, e))
                    continue
                摘要s.append(摘要)
                md = 报告md(报告, 清单, [lib])
                if 报告路径:
                    Path(报告路径).parent.mkdir(parents=True, exist_ok=True)
                    Path(报告路径).write_text(md, encoding="utf-8")
                print(md)
    except RuntimeError as e:                     # 拿不到锁
        sys.exit(str(e))

    if a.摘要:
        Path(a.摘要).parent.mkdir(parents=True, exist_ok=True)
        Path(a.摘要).write_text(json.dumps({"摘要": 摘要s, "失败": 失败}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"摘要": 摘要s, "失败": 失败}, ensure_ascii=False))
    return 0 if not 失败 else 1


if __name__ == "__main__":
    sys.exit(main())