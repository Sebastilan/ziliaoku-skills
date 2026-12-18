"""要点卡:选一区一作/通讯论文,取原文,ds-flash 生成带出处与逐字引文的要点卡,引文逐字校验后输出试样。
流程:选篇(五库展开去重)→取原文(MD→PDF→仅摘要)→调模型→校验引文(找不到的条目删)→试样 md。
全量写池(x_keypoints+x__prov)的 写池 先备份、默认不执行;试样只写 ~/workspace/要点卡/。
凭证:网关 KEY 由 llm提取.读网关 从环境 ZLK_LLM_KEY 取,不打印。"""
import argparse, concurrent.futures, hashlib, json, os, re, shutil, subprocess, sys, time, unicodedata, urllib.request, urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
五库 = ("demo1", "demo2", "demo3", "zhangsan", "demo4")
节们 = ("关键数据", "方法细节", "基金归属", "研究脉络位置", "可引原句")
默认模型 = "ds-flash"
价 = (1.0, 4.0)          # 元/百万 token,同 llm提取 的假设价
最长原文 = 150000        # 字符,超出截断(尾部)
试样路径 = "~/workspace/要点卡/试样.md"
报告路径 = "~/workspace/要点卡/全量报告.json"
跳过DOI = set()
短原文 = 8000            # MD 少于此字数视为不全,退 PDF
最少原文 = 3000          # 低于此字数不当原文用,退摘要

PROMPT = """你是科研文献分析助手,为写基金申报书整理要点卡。依据下面给出的论文{来源说明}。
不要重复摘要已有的问题/方法/结论概括,只写摘要里没有、申报书用得上的内容;全卡合计 1000–2000 字(含各条"文",不含引文),每类至多 4 条,宁缺毋滥;没有就不写。{仅摘要提示}
只输出 JSON,不要解释、不要代码围栏。结构:
{{"条目":[{{"节":"…","文":"…","出处":"…","引文":"…","依据":""}}]}}
"节"只能取以下五类:
1. 关键数据:提升多少、对比哪些基线、哪些数据集/测试集、实验设置(具体数值)。
2. 方法细节:核心创新的具体做法,一两句说透(摘要没写的细节)。
3. 基金归属:致谢/基金页里的项目名称与编号(原样抄)。
4. 研究脉络位置:这篇在作者研究脉络中的位置(哪个方向、承接/开启哪条线)。这一节是推断:"引文"留空,"依据"写下面「同库论文」列表中某一篇的完整标题(必须出现在列表里),"文"里写明「推断」。
5. 可引原句:申报书可直接引用的原句(英文就摘英文原句)。
"出处":原文页码(如「第3页」,原文有[第N页]标记时必给)或小节/段落(如「3.2 节」「致谢」)。
除第 4 类外,"引文"必须是原文里连续的一小段【逐字】原句(10–200 字符,不改一字、不翻译、不省略号、不拼接),能支撑该条的"文";"依据"留空。原文里找不到支撑的内容不要写。
论文标题:{标题}
同库论文(供第 4 类判断,标题列表):
{同库}
=== 原文 ===
{原文}"""


def 归一标题(t):
    return re.sub(r"[^0-9a-z一-鿿]+", "", unicodedata.normalize("NFKC", str(t or "")).lower())


def 去重键(e):
    a = e.get("attrs") or {}
    return a.get("x_pool_key") or (("doi:" + str(a["doi"]).strip().lower()) if a.get("doi") else "") or ("t:" + 归一标题(e.get("title")))


def _真(v):
    return v is True or v in ("是", "true", "True", 1)


def 选篇(库们=五库, 取全=None):
    """五库展开 → 一区且本人一作/通讯的 papers,按 去重键 去重(先到先得)。返回 [{"key","库","条目"}]。"""
    if 取全 is None:
        import 池视图
        取全 = 池视图.展开库
    见, 出 = set(), []
    for lid in 库们:
        try:
            es = 取全(lid)
        except Exception as ex:
            print("跳过库 %s:%s" % (lid, ex), file=sys.stderr)
            continue
        for e in es:
            a = e.get("attrs") or {}
            if e.get("kind") != "papers" or a.get("zone") != "zone1":
                continue
            if not (_真(a.get("x_is_first_author")) or _真(a.get("x_is_corresponding"))):
                continue
            k = 去重键(e)
            if k in 见:
                continue
            见.add(k)
            出.append({"key": k, "库": lid, "条目": e})
    return 出


def _data():
    return Path(os.environ.get("ZLK_DATA") or (Path.home() / ".local/share/ziliaoku"))


def _pdf文本(e):
    """退路:OSS 取 PDF → 页取文字(literature-pdf 环境)。返回文本或 ''。"""
    a = e.get("attrs") or {}
    键 = a.get("x_pdf_oss_key") or a.get("pdf_oss_key")
    if not 键:
        return ""
    import 补全原文 as B, llm提取 as Lm
    目 = _data() / "补全原文" / "tmp" / "pdf"
    目.mkdir(parents=True, exist_ok=True)
    f = 目 / re.sub(r"[^A-Za-z0-9._-]", "_", 键.replace("/", "_"))
    if not f.is_file():
        d, rc, err, _ = B.跑fn("OSS", ["get", 键, str(f)], 120)
        if not f.is_file():
            return ""
    r = subprocess.run([str(Lm.PY_PDF), str(HERE / "页取文字.py"), str(f), "--上限页", "60"], capture_output=True, text=True, timeout=300)
    try:
        d = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return ""
    return "\n".join("[第%d页]\n%s" % (p["page"], p["text"]) for p in d.get("pages") or [])


def 候选md(e):
    """返回 ("md", 文本, 路径) 或 None。"""
    try:
        import 补全原文 as B
        m = B.取md(e)
        if m and Path(m["file"]).is_file():
            return ("md", Path(m["file"]).read_text(encoding="utf-8", errors="ignore"), m["file"])
    except Exception as ex:
        print("取md失败:%s" % ex, file=sys.stderr)
    return None


def 候选pdf(e):
    try:
        t = _pdf文本(e)
        if t:
            return ("pdf", t, (e.get("attrs") or {}).get("x_pdf_oss_key"))
    except Exception as ex:
        print("取pdf失败:%s" % ex, file=sys.stderr)
    return None


def 摘要原文(e):
    a = e.get("attrs") or {}
    ab = a.get("abstract") or e.get("abstract") or a.get("摘要") or ""
    return {"text": str(ab), "来源": "仅摘要", "ref": None}


def _原文(c):
    return {"text": c[1], "来源": c[0], "ref": c[2]}


def 取原文(e):
    """返回 {"text","来源":"md"|"pdf"|"仅摘要","ref"}。MD 缺或短(<8000 字)退 PDF 取更长者;都不足 3000 字则用摘要。"""
    m = 候选md(e)
    候 = [m] if m else []
    if not m or len(m[1]) < 短原文:
        p = 候选pdf(e)
        if p:
            候.append(p)
    候 = [c for c in 候 if len(c[1].strip()) >= 最少原文]
    if 候:
        return _原文(max(候, key=lambda c: len(c[1])))
    return 摘要原文(e)


def 调模型(提示, 模型=默认模型, 最大token=16384):
    """唯一碰网关处。返回 (txt, usage)。"""
    import llm提取 as Lm
    base, key, _ = Lm.读网关()
    body = json.dumps({"model": 模型, "max_tokens": 最大token, "temperature": 0,
                       "messages": [{"role": "user", "content": 提示}]}).encode()
    req = urllib.request.Request(base + "/v1/messages", data=body, headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json", "anthropic-version": "2023-06-01"})
    d = None
    for 次 in range(4):
        try:
            d = json.load(urllib.request.urlopen(req, timeout=600))
            break
        except urllib.error.HTTPError as ex:
            if ex.code not in (429, 500, 502, 503, 504) or 次 == 3:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if 次 == 3:
                raise
        time.sleep(3 * (次 + 1))
    txt = "".join(b.get("text", "") for b in (d.get("content") or []) if isinstance(b, dict) and b.get("type", "text") == "text")
    return txt, (d.get("usage") or {})


def 费用(usage):
    u = usage or {}
    tin = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
    return round(tin / 1e6 * 价[0] + (u.get("output_tokens") or 0) / 1e6 * 价[1], 6)


def _解析(txt):
    s = (txt or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    try:
        return json.loads(s)
    except ValueError:
        i, j = s.find("{"), s.rfind("}")
        if i >= 0 and j > i:
            return json.loads(s[i:j + 1])
        raise


def 生成卡(e, 原文, 同库标题=()):
    提示2 = "本篇只有摘要:只写摘要之外能推出的少量内容(只可用关键数据/方法细节/可引原句三类,不要写第 3、4 类),总字数可远低于 1000。" if 原文["来源"] == "仅摘要" else ""
    说明 = "摘要(仅有摘要,无全文)" if 原文["来源"] == "仅摘要" else "全文"
    提示 = PROMPT.format(仅摘要提示=提示2, 来源说明=说明, 标题=e.get("title") or "", 同库="\n".join("- " + t for t in list(同库标题)[:40]) or "(无)", 原文=原文["text"][:最长原文])
    txt, usage = 调模型(提示)
    try:
        条 = [x for x in (_解析(txt).get("条目") or []) if isinstance(x, dict)]
    except Exception:
        条 = []
    条 = [{k: str(x.get(k) or "") for k in ("节", "文", "出处", "引文", "依据")} for x in 条]
    return {"条目": 条, "来源": 原文["来源"], "usage": usage, "同库标题": list(同库标题)[:40]}


def _规整(s):
    s = unicodedata.normalize("NFKC", str(s or "")).lower()
    s = s.replace("­", "")
    return re.sub(r"[\s\-‐‑‒–—_*`]+", "", s)


def 校验引文(卡, 原文文本):
    """逐字类:引文不在原文(忽略空白/连字符/大小写)→删。「研究脉络位置」是推断:引文不要求,
    但依据须是卡里「同库标题」之一,否则删。返回 (新卡, 删除数)。"""
    池 = _规整(原文文本)
    库题 = {_规整(t) for t in 卡.get("同库标题") or [] if t}
    留, 删 = [], 0
    for x in 卡.get("条目") or []:
        if not x.get("文"):
            删 += 1
        elif x.get("节", "").startswith("研究脉络"):
            if 卡.get("来源") == "仅摘要":
                删 += 1
            elif _规整(x.get("依据")) in 库题 and _规整(x.get("依据")):
                x = dict(x, 推断=True); 留.append(x)
            else:
                删 += 1
        else:
            q = _规整(x.get("引文"))
            if len(q) >= 6 and q in 池:
                留.append(x)
            else:
                删 += 1
    新 = dict(卡)
    新["条目"] = 留
    return 新, 删


def 渲染(e, 卡):
    a = e.get("attrs") or {}
    行 = ["## %s" % (e.get("title") or ""), "", "DOI:%s ・ 来源:%s%s" % (a.get("doi") or "—", 卡.get("来源"), "(仅摘要)" if 卡.get("来源") == "仅摘要" else ""), ""]
    for 节 in 节们:
        if 节.startswith("研究脉络") and 卡.get("来源") == "仅摘要":
            continue
        xs = [x for x in 卡.get("条目") or [] if x.get("节", "").startswith(节[:4])]
        if not xs:
            continue
        行.append("### " + 节)
        for x in xs:
            if x.get("推断"):
                行.append("- 【推断】%s(依据同库论文:%s)" % (x["文"], x.get("依据")))
            else:
                行.append("- %s(出处:%s)\n  > %s" % (x["文"], x.get("出处") or "—", x["引文"]))
        行.append("")
    return "\n".join(行)


def 备份(键=None):
    """写池前备份 _论文池 库目录 → 库/备份/要点卡前-<时间>;返回路径(无池返回 None)。"""
    import 库 as L
    if not L.exists(L.POOL_ID):
        return None
    目 = L.libdir(L.POOL_ID) / "备份" / ("要点卡前-" + time.strftime("%Y%m%d-%H%M%S"))
    目.mkdir(parents=True, exist_ok=True)
    shutil.copy2(L.libdir(L.POOL_ID) / "条目.jsonl", 目 / "条目.jsonl")
    return str(目)


def 写池(键, 卡, es=None):
    """把卡写池条目的 x_keypoints,出处/引文等放 x__prov。先备份(es 批写时由调用方备份一次)。"""
    import 论文池存储 as S
    if es is None:
        备份(键)
    prov = {"x_keypoints": {"by": "要点卡.py", "model": 默认模型, "来源": 卡.get("来源"), "t": time.strftime("%Y-%m-%d")}}
    return S.写客观(键, {"x_keypoints": 卡["条目"]}, {"by": "要点卡.py", "x__prov": prov}, es=es)


def 池键(e):
    """独立存储的键:DOI(小写)优先,无则池键,再无则归一标题。"""
    a = e.get("attrs") or {}
    if a.get("doi"):
        return "doi:" + str(a["doi"]).strip().lower()
    return a.get("x_pool_key") or ("t:" + 归一标题(e.get("title")))


def 要点卡目录():
    return Path(os.environ.get("LIB_ROOT") or (_data() / "资料库")) / "_要点卡"


def _文件(键):
    名 = re.sub(r"[^0-9A-Za-z._-]+", "_", str(键))[:80]
    return 要点卡目录() / ("%s-%s.json" % (名, hashlib.sha1(str(键).encode()).hexdigest()[:8]))


def 有要点卡(键):
    return 取要点卡(键) is not None


def 取要点卡(键):
    """读独立存储;没有或读坏返回 None。"""
    f = _文件(键)
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def 存要点卡(键, 卡, prov):
    """写 _要点卡/<键>.json:{"key","条目","x__prov"}。覆盖前备份旧版(无旧版记空标记),可 回退要点卡。"""
    f = _文件(键)
    f.parent.mkdir(parents=True, exist_ok=True)
    bk = f.parent / "备份"
    bk.mkdir(exist_ok=True)
    戳 = "%d" % time.time_ns()
    if f.is_file():
        shutil.copy2(f, bk / (f.stem + "." + 戳 + ".json"))
    else:
        (bk / (f.stem + "." + 戳 + ".none")).write_text("", encoding="utf-8")
    数据 = {"key": 键, "条目": 卡.get("条目") or [], "x__prov": prov}
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(数据, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)
    return str(f)


def 回退要点卡(键):
    """撤销最近一次 存要点卡:有旧版则还原,否则删除文件。返回 True/False(无可回退)。"""
    f = _文件(键)
    bk = f.parent / "备份"
    bs = sorted(bk.glob(f.stem + ".*"), key=lambda p: int(p.name[len(f.stem) + 1:].split(".")[0])) if bk.is_dir() else []
    if not bs:
        return False
    b = bs[-1]
    if b.suffix == ".json":
        shutil.copy2(b, f)
    else:
        f.unlink(missing_ok=True)
    b.unlink()
    return True


def _过半(生成, 删):
    return 生成 == 0 or 删 * 2 > 生成


def 处理一篇(s, 全, 重试pdf=True):
    """原文→生成→校验;MD 短/删过半则退 PDF 重做;仍不行标『原文不全』。
    返回 {"key","title","卡","状态":完整|仅摘要|原文不全,"来源","原文字数","生成","删除","usage"(累计),"重做"}。"""
    e = s["条目"]
    同库 = [t["条目"].get("title") for t in 全 if t["库"] == s["库"] and t is not s and t["条目"].get("title")]
    用量 = {"input_tokens": 0, "output_tokens": 0}
    def 试(原):
        卡 = 生成卡(e, 原, 同库)
        n = len(卡["条目"])
        卡2, 删 = 校验引文(卡, 原["text"])
        for k in 用量:
            用量[k] += (卡.get("usage") or {}).get(k) or 0
        return 卡2, n, 删
    m = 候选md(e)
    if m and len(m[1].strip()) < 最少原文:
        m = None
    p = None
    if (m is None or len(m[1]) < 短原文) and 重试pdf:
        p = 候选pdf(e)
        if p and len(p[1].strip()) < 最少原文:
            p = None
    候 = [c for c in (m, p) if c]
    重做 = False
    if not 候:
        原 = 摘要原文(e)
        卡, n, 删 = 试(原)
        状态 = "仅摘要"
    else:
        首 = max(候, key=lambda c: len(c[1]))
        原 = _原文(首)
        卡, n, 删 = 试(原)
        if _过半(n, 删) and 首[0] == "md" and p is None and 重试pdf:
            p = 候选pdf(e)
            if p and len(p[1].strip()) >= 最少原文 and p[1] != 首[1]:
                原2 = _原文(p)
                卡b, nb, 删b = 试(原2)
                重做 = True
                if len(卡b["条目"]) >= len(卡["条目"]):
                    卡, n, 删, 原 = 卡b, nb, 删b, 原2
        状态 = "原文不全" if (len(原["text"]) < 短原文 or _过半(n, 删)) else "完整"
    return {"key": s["key"], "title": e.get("title"), "doi": (e.get("attrs") or {}).get("doi"), "卡": 卡, "状态": 状态, "来源": 原["来源"],
            "原文字数": len(原["text"]), "生成": n, "删除": 删, "usage": 用量, "重做": 重做}


def 全量(选=None, 并发=16, 写=True, 出=报告路径):
    """61 篇全量:并发处理 → 写独立存储 → 报告(总 token/元/耗时/各状态篇数/跳过名单)。"""
    t0 = time.time()
    全 = 选 if 选 is not None else 选篇()
    跳, 做 = [], []
    for s in 全:
        d = str((s["条目"].get("attrs") or {}).get("doi") or "").strip().lower()
        (跳 if d in 跳过DOI else 做).append(s)
    结果, 失败 = [], []
    def 跑(s):
        try:
            return 处理一篇(s, 全)
        except Exception as ex:
            return {"key": s["key"], "title": s["条目"].get("title"), "错": "%s: %s" % (type(ex).__name__, ex)}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, 并发)) as ex:
        for r in ex.map(跑, 做):
            (失败 if "错" in r else 结果).append(r)
    总 = {"input_tokens": 0, "output_tokens": 0}
    各 = []
    for r in 结果:
        for k in 总:
            总[k] += r["usage"][k]
        元 = 费用(r["usage"])
        if 写:
            存要点卡(r["key"], r["卡"], {"模型": 默认模型, "t": time.strftime("%Y-%m-%d %H:%M:%S"), "by": "要点卡.py",
                     "校验": {"生成": r["生成"], "删除": r["删除"], "留": len(r["卡"]["条目"])},
                     "原文来源": r["来源"], "原文字数": r["原文字数"], "状态": r["状态"], "重做": r["重做"], "元": 元})
        各.append({k: r[k] for k in ("key", "title", "状态", "来源", "原文字数", "生成", "删除", "重做")} | {"留": len(r["卡"]["条目"]), "元": 元})
    from collections import Counter
    c = Counter(r["状态"] for r in 结果)
    报 = {"选篇数": len(全), "处理数": len(做), "成功": c["完整"], "失败": len(失败), "仅摘要": c["仅摘要"], "原文不全": c["原文不全"],
          "跳过": [{"key": s["key"], "title": s["条目"].get("title"), "doi": s["条目"]["attrs"].get("doi")} for s in 跳],
          "tokens": {"in": 总["input_tokens"], "out": 总["output_tokens"]}, "总元": round(费用(总), 4), "耗时秒": round(time.time() - t0, 1),
          "并发": 并发, "各篇": 各, "失败详情": 失败, "存储目录": str(要点卡目录()) if 写 else None}
    p = Path(出).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(报, ensure_ascii=False, indent=1), encoding="utf-8")
    报["文件"] = str(p)
    return 报


def 试样(n=5, 出=试样路径, 选=None):
    """挑 n 篇(必含仅摘要者)生成试样 md。返回 {"篇数","各卡":[…],"总元"}。"""
    全 = 选 if 选 is not None else 选篇()
    余 = []
    样 = []
    for s in 全:
        (样 if not (s["条目"].get("attrs") or {}).get("x_md_oss_key") and len(样) < 1 else 余).append(s)
    样 += 余[:max(0, n - len(样))]
    段, 统, 总 = [], [], 0.0
    for s in 样:
        e = s["条目"]
        try:
            原 = 取原文(e)
            卡 = 生成卡(e, 原, [t["条目"].get("title") for t in 全 if t["库"] == s["库"] and t is not s and t["条目"].get("title")])
            生成数 = len(卡["条目"])
            卡2, 删 = 校验引文(卡, 原["text"])
        except Exception as ex:
            统.append({"key": s["key"], "错": "%s: %s" % (type(ex).__name__, ex)})
            continue
        元 = 费用(卡.get("usage"))
        总 += 元
        u = 卡.get("usage") or {}
        统.append({"key": s["key"], "库": s["库"], "条目数": len(卡2["条目"]), "删除数": 删, "字数": sum(len(x.get("文", "")) for x in 卡2["条目"]), "来源": 原["来源"],
                   "tokens": {"in": u.get("input_tokens"), "out": u.get("output_tokens")}, "元": 元})
        段.append(渲染(e, 卡2) + "\n> 校验:生成 %d 条,删 %d,留 %d,正文约 %d 字;%s tokens in/out=%s/%s,约 %.4f 元\n" % (
            生成数, 删, len(卡2["条目"]), sum(len(x.get("文", "")) for x in 卡2["条目"]), 原["来源"], u.get("input_tokens"), u.get("output_tokens"), 元))
    p = Path(出).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("# 要点卡试样(%s)\n\n%s\n" % (time.strftime("%F %T"), "\n---\n\n".join(段)), encoding="utf-8")
    return {"篇数": len(统), "各卡": 统, "总元": round(总, 4), "文件": str(p)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="要点卡:试样(全量写池另议)")
    ap.add_argument("--试样", type=int, default=5, help="试样篇数,默认 5")
    ap.add_argument("--出", default=试样路径)
    ap.add_argument("--全量", action="store_true", help="61 篇全量:并发生成,写 _要点卡/ 独立存储")
    ap.add_argument("--并发", type=int, default=16)
    ap.add_argument("--不写", action="store_true", help="全量时不写存储,只出报告")
    ap.add_argument("--选篇", action="store_true", help="只列选篇结果,不调模型")
    a = ap.parse_args(argv)
    if a.全量:
        r = 全量(并发=a.并发, 写=not a.不写)
        r.pop("各篇", None)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0
    if a.选篇:
        s = 选篇()
        print(json.dumps({"篇数": len(s), "样": [x["key"] for x in s[:5]]}, ensure_ascii=False))
        return 0
    print(json.dumps(试样(a.试样, a.出), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
