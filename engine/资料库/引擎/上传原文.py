#!/usr/bin/env python3
"""上传原文:用户给某条论文上传 PDF → 身份核验(标题作者对不上拒收)→存论文库并复制进本库 库/<库id>/原文/→只整理这一篇(来源=用户上传)→可撤销。

对外(编辑服务调用):
  上传(lib, id, 本地文件, ip="") -> {ok, id, key, url(签名7天), by_user, 条目, 改动字段, ...}
                                   | {ok:False, code, error, why}   code=not_pdf/broken/empty/too_big/identity/pages
  撤销上传(lib, id, ip="")       -> {ok, 还原字段, 跳过(人工值), 条目} | {ok:False, error}
补全原文下载件入库(同一入库路径,来源=补全原文下载;不整理字段、不转 MD):
  存一篇(lib, 条目, 文件, 核, 来源="", doi=None) -> {ok, 条目, x_pdf_oss_key, fulltext} | {ok:False, 跳过?, why}
      前提:条目无 x_pdf_oss_key、核.passed 为真、文件过 校验文件;存论文库(已在库只回现有键)→核存库→复制进本库→写 x_pdf_oss_key、
      fulltext(已有值不动)、x__prov.pdf_oss_key、edits 一行。只改内存条目不 save(补全原文写库阶段在 L.save 前调)。
  补存(lib, 只=None, 写=False) -> {库, 缺原文, tmp有PDF, 核验通过, 入库, 跳过[{条目,原因}], 明细[...]}
      无指针的论文找 $ZLK_DATA/补全原文/tmp/<DOI目录名或条目id>/*.pdf 逐份重核,过了存一篇;写=True 持 库写-<库> 锁、快照后 save 一次;tmp 不删。
核存库(存, 文件, doi):上传/存一篇 共用;论文库回的件须是这份文件(id==DOI 件 id,或对象 md5==本地 md5),否则不写指针(防按标题撞到别的版本)。
限:只收 .pdf(且文件头是 %PDF),≤ 50MB。撤销仅限来源=用户上传(x_upload 在且 pdf溯源 src=用户上传),
只还原本次上传动过的字段(含 x_md_oss_key),之后人工改过的字段不动;
上传成功后异步补转 MD(线程,失败只记日志);条目指针只指本库副本(查库取原文、导出签链接只认本库键);论文库与本库里的 PDF/MD 撤销都不删(删除须维护者批)。
"""
import contextlib, copy, datetime, functools, hashlib, json, os, sys, threading
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import 库 as L

最大字节 = 50 * 1024 * 1024
指针键 = ("x_pdf_oss_key", "x_md_oss_key", "x_upload", "fulltext")
溯源键 = ("pdf_oss_key", "md_oss_key")
签名秒 = 7 * 24 * 3600      # OSS 签名上限 7 天(再长工具拒收)
异步md = True            # 测试可关:关了就地同步转
转MD函数 = None          # 可注入:fn(文件, pdf的OSS键) -> {"ok","key","why"};可抛错
签名函数 = None          # 可注入:fn(key, 秒) -> url
md线程 = []              # 最近起的转 MD 线程(测试 join 用)
存库函数 = None          # 可注入(测试):fn(文件, doi, 标题) -> {"ok","key","id"}
核验函数 = None          # 可注入:fn(文件, 标题, 作者们) -> {"passed","why"}
落本库函数 = None        # 可注入(测试):fn(lib, 键) -> 本库键;缺省 库.复制进本库
取件md5函数 = None       # 可注入(测试):fn(论文库键) -> 那份对象内容 md5(小写 hex),拿不到 None;缺省 head 桶对象


def _C():
    import 补全原文 as C          # 懒加载:避免上传模块被 import 时拉起整条补全链
    return C


def _现在():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _记录路(lib, id_):
    return L.libdir(lib) / "上传" / ("%s.json" % id_)


def _找(es, id_):
    return next((e for e in es if e.get("id") == id_), None)


def _默认存库(文件, doi, 标题):
    C = _C()
    参 = [文件]
    if doi:
        参.append("doi=%s" % doi)
    if 标题:
        参.append("title=%s" % 标题)
    d, rc, err, _ = C.跑fn("论文库", 参, 300, 函数="存")
    if not (d and d.get("ok")):
        return {"ok": False, "why": "论文库存入失败(rc=%s %s)" % (rc, (err or "")[-120:])}
    url = str(d.get("pdf_url") or "")
    键 = url.split("?", 1)[0]
    前缀 = L.oss_url("")
    键 = 键[len(前缀):] if 键.startswith(前缀) else 键
    return {"ok": bool(键), "key": 键, "id": d.get("id"), "why": "" if 键 else "论文库没回 pdf 链接"}


def _doi件id(doi):
    """同 论文库 doi_slug:小写、去 doi.org/doi: 前缀、/→_;不是 10. 开头 → ""。"""
    d = str(doi or "").strip().lower()
    for 前 in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        if d.startswith(前):
            d = d[len(前):]
    d = d.strip().strip("/")
    return d.replace("/", "_") if d.startswith("10.") else ""


def _默认件md5(键):
    import base64
    b = L.bucket()
    if not b:
        return None
    h = b.head_object(键).headers
    cm = h.get("Content-MD5") or h.get("content-md5")
    if cm:
        return base64.b64decode(cm).hex()
    et = str(h.get("ETag") or h.get("etag") or "").strip('"').lower()
    return et if len(et) == 32 and all(c in "0123456789abcdef" for c in et) else None   # 分片件 ETag 不是 md5


def 核存库(存, 文件, doi=""):
    """论文库 put_pdf 按 DOI→md5→标题 查重,标题撞上别的件(如会议版/期刊版同名)时不传新件、只回旧件键。
    回的件算这份文件须二者之一:给了 DOI 且回的 id == 该 DOI 的件 id;或论文库那份对象 md5 == 本地文件 md5。都不成立/核不了 → 返回原因,否则 ""。"""
    件id = str((存 or {}).get("id") or "")
    if 件id and _doi件id(doi) and 件id == _doi件id(doi):
        return ""
    with open(文件, "rb") as f:
        本 = hashlib.md5(f.read()).hexdigest()
    try:
        远 = (取件md5函数 or _默认件md5)(存["key"])
    except Exception as ex:
        远, 因 = None, "%s: %s" % (type(ex).__name__, str(ex)[:80])
    else:
        因 = "取不到对象 md5"
    if 远 and str(远).lower() == 本:
        return ""
    if 远:
        return "论文库按标题撞到别的件 %s(回件 md5 %s ≠ 本件 %s)" % (件id or 存["key"], str(远)[:8], 本[:8])
    return "论文库回件 %s 核对不了(%s;id 也不等于 DOI 件 id),不认" % (件id or 存["key"], 因)


def _快照(lib, why):
    try:
        import 修改日志 as M
        M.快照(lib, why)
    except Exception:
        pass


def 校验文件(文件):
    p = Path(os.path.expanduser(str(文件)))
    if not p.is_file():
        return None, "文件不存在", "broken"
    if p.suffix.lower() != ".pdf":
        return None, "只收 .pdf 文件", "not_pdf"
    n = p.stat().st_size
    if n <= 0:
        return None, "文件是空的", "empty"
    if n > 最大字节:
        return None, "文件大小超过 %dMB 上限" % (最大字节 // 1024 // 1024), "too_big"
    with open(p, "rb") as f:
        if f.read(5) != b"%PDF-":
            return None, "文件已损坏或不是真正的 PDF(文件头不对)", "broken"
    return p, "", ""


@contextlib.contextmanager
def _库写锁(lib, 等=60):
    """库写进程锁(同步论文.进程锁)是非阻塞的;上传/撤销/异步补 MD 之间会短暂相撞,这里等它放开再拿。"""
    import time
    from 同步论文 import 进程锁
    止 = time.time() + 等
    while True:
        try:
            锁 = 进程锁("库写-" + lib)
            锁.__enter__()
            break
        except RuntimeError:
            if time.time() > 止:
                raise
            time.sleep(0.05)
    try:
        yield
    finally:
        锁.__exit__(None, None, None)


def _签名(键):
    if 签名函数:
        return 签名函数(键, 签名秒)
    d, rc, err, _ = _C().跑fn("OSS", ["sign", 键, 签名秒], 60)
    return str((d or {}).get("url") or "") if d and d.get("ok") else ""


def _拒因(核):
    """核验不过 → (code, 文案)。页数/页面问题归 pages,其余(标题作者对不上、核验跑不起来)归 identity。"""
    if 核.get("code") in ("pages", "identity"):
        码 = 核["code"]
        return 码, ("这份 PDF 页数不合适或读不出文字(摘要页、整本书、扫描件不收),请换成论文全文 PDF" if 码 == "pages"
                  else "身份不符:这份 PDF 的标题或作者与这篇论文对不上,已拒收")
    why = [str(x) for x in (核.get("why") or [])]
    if any(("页数" in x) or ("扫描" in x) or ("没有文字" in x) or ("无文字" in x) for x in why):
        return "pages", "这份 PDF 页数不合适或读不出文字(摘要页、整本书、扫描件不收),请换成论文全文 PDF"
    if any(("核验" in x and ("超时" in x or "无 JSON" in x or "不可用" in x)) for x in why):
        return "identity", "暂时无法核对这份 PDF 是不是这篇论文(核验服务异常),请稍后再试"
    return "identity", "身份不符:这份 PDF 的标题或作者与这篇论文对不上,已拒收"


def 上传(lib, id_, 本地文件, ip="", 方式=None):
    """方式:整理用的提取方式(默认 llm,模块不可用则规则)。"""
    if not L.exists(lib):
        return {"ok": False, "error": "库不存在"}
    p, 错, 码 = 校验文件(本地文件)
    if not p:
        return {"ok": False, "code": 码, "error": 错}
    es0 = L.entries(lib)
    e0 = _找(es0, id_)
    if not e0 or e0.get("deleted"):
        return {"ok": False, "error": "条目不存在"}
    if (e0.get("kind") or "") != "papers":
        return {"ok": False, "error": "只有论文条目能传原文"}
    C = _C()
    标题 = e0.get("title") or ""
    作者们 = C.库内作者们(e0)
    doi = str((e0.get("attrs") or {}).get("doi") or "").strip()
    核 = (核验函数 or C.身份核验)(str(p), 标题, 作者们)
    if not 核.get("passed"):
        码, 文案 = _拒因(核)
        return {"ok": False, "code": 码, "error": 文案, "why": (核.get("why") or [])[:3]}
    存 = (存库函数 or _默认存库)(str(p), doi, 标题)
    if not 存.get("ok"):
        return {"ok": False, "code": "store", "error": "存入论文库失败", "why": 存.get("why")}
    撞 = 核存库(存, str(p), doi)
    if 撞:
        return {"ok": False, "code": "store", "error": "论文库没收下这份文件(回的是别的件),未挂原文", "why": 撞}
    try:
        键 = (落本库函数 or L.复制进本库)(lib, 存["key"])
    except Exception as ex:
        return {"ok": False, "code": "store", "error": "存入本库目录失败", "why": str(ex)[:120]}
    sha = hashlib.sha1(p.read_bytes()).hexdigest()
    with _库写锁(lib):
        es = L.entries(lib)
        e = _找(es, id_)
        if not e:
            return {"ok": False, "error": "条目不存在"}
        前 = _取状态(C, e)
        _快照(lib, "上传原文前 %s" % id_)
        起 = _现在()
        摘要 = _整理一篇(C, lib, id_, str(p), 方式)
        with L.locked(lib):
            es = L.entries(lib)
            e = _找(es, id_)
            动 = _改动字段(C, 前, e)
            a = e.setdefault("attrs", {})
            a["x_pdf_oss_key"] = 键
            a["fulltext"] = L.oss_url(键)      # 库内存永久地址;页面用的是返回的签名 url(桶私有)
            a["x_upload"] = {"at": 起, "ip": ip, "key": 键, "sha1": sha, "name": p.name}
            pv = a.setdefault("x__prov", {})
            pv["pdf_oss_key"] = {"src": "用户上传", "at": 起, "ip": ip, "sha1": sha, "note": "用户在页面上传原文,身份核验通过"}
            for f in 动:
                if isinstance(pv.get(f), dict):
                    pv[f]["via"] = "用户上传"
                    pv[f]["upload_at"] = 起
            e.setdefault("edits", []).append({"at": 起, "by": "上传原文", "ip": ip, "why": "用户上传原文,整理字段:%s" % (",".join(动) or "无变化")})
            L.save(lib, es, who="上传原文", ip=ip, note="用户上传原文 %s" % id_)   # 库.save 自动记修改日志(真实旧新值,可按时间回退)
        rec = {"at": 起, "ip": ip, "id": id_, "key": 键, "sha1": sha, "name": p.name, "前": 前, "改动字段": 动}
        d = L.libdir(lib) / "上传"
        d.mkdir(exist_ok=True)
        _记录路(lib, id_).write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        条目 = _页面条目(lib, id_)
    _起转md(lib, id_, str(p), 键, 起, sha, doi, 标题)
    return {"ok": True, "id": id_, "key": 键, "url": 条目["attrs"].get("fulltext"), "by_user": True, "条目": 条目,
            "改动字段": 动, "身份核验": {"only_title": bool(核.get("only_title"))},
            "llm费用": (摘要 or {}).get("llm费用"), "待人工": (摘要 or {}).get("待人工")}


def _页面条目(lib, id_):
    """整理后该条完整条目(深拷贝),fulltext 换成签名链接,供页面当场刷新。"""
    e = copy.deepcopy(_找(L.entries(lib), id_))
    a = e.setdefault("attrs", {})
    k = a.get("x_pdf_oss_key")
    if k and a.get("fulltext"):
        u = _签名(k)
        if u:
            a["fulltext"] = u
    return e


def _起转md(lib, id_, 文件, 键, 起, sha, doi, 标题):
    """上传成功后补转 MD:线程里跑,任何失败只记日志,不影响上传结果。"""
    import shutil, tempfile
    副本 = None
    if 异步md:        # 调用方(编辑服务)响应后会删临时文件,线程用自己的副本
        try:
            fd, 副本 = tempfile.mkstemp(suffix=".pdf", prefix="上传md-"); os.close(fd); shutil.copyfile(文件, 副本)
        except OSError as ex:
            print("[上传原文] 转MD失败 %s/%s: 留副本失败 %s" % (lib, id_, ex), file=sys.stderr); return
    def 干():
        try:
            _转md并写回(lib, id_, 副本 or 文件, 键, 起, sha, doi, 标题)
        except Exception as ex:
            print("[上传原文] 转MD失败 %s/%s: %s" % (lib, id_, ex), file=sys.stderr)
        finally:
            if 副本 and os.path.exists(副本): os.unlink(副本)
    if not 异步md:
        干()
        return
    t = threading.Thread(target=干, daemon=True)
    md线程.append(t)
    t.start()


def _默认转md(文件, 键, doi="", 标题=""):
    C = _C()
    out = Path(os.environ.get("ZLK_DATA") or (Path.home() / ".local" / "share" / "ling")) / "补全原文" / "tmp" / "md" / ("up-" + hashlib.sha1(str(文件).encode()).hexdigest()[:10])
    d, rc, err, 诊 = C.跑fn("转MD", [文件, "out=%s" % out], 1500)
    r = None
    for x in ((d or {}).get("results") or []):
        if x.get("ok") and x.get("md_path") and Path(x["md_path"]).is_file():
            r = {"file": x["md_path"]}
    if not r:
        return {"ok": False, "why": "转MD没出结果(rc=%s 输入%s字节 首行=%s err=%s)" % (rc, os.path.getsize(文件) if os.path.isfile(文件) else "不在", 诊.get("首行"), (err or "")[-150:])}
    参 = [r["file"], "pdf=%s" % 文件]
    if doi:
        参.append("doi=%s" % doi)
    if 标题:
        参.append("title=%s" % 标题)
    d, rc, err, _ = C.跑fn("论文库", 参, 300, 函数="存")
    if not (d and d.get("ok")):
        return {"ok": False, "why": "MD 存库失败(rc=%s)" % rc}
    url = str(d.get("md_url") or d.get("url") or "")
    键 = url.split("?", 1)[0]
    前缀 = L.oss_url("")
    键 = 键[len(前缀):] if 键.startswith(前缀) else 键
    return {"ok": bool(键), "key": 键, "why": "" if 键 else "论文库没回 md 链接"}


def _转md并写回(lib, id_, 文件, 键, 起, sha, doi, 标题):
    r = (转MD函数 or functools.partial(_默认转md, doi=doi, 标题=标题))(文件, 键)
    if not (r and r.get("ok") and r.get("key")):
        raise RuntimeError((r or {}).get("why") or "转MD失败")
    md键 = (落本库函数 or L.复制进本库)(lib, r["key"])
    with _库写锁(lib):
        rp = _记录路(lib, id_)
        if not rp.is_file():                       # 期间已撤销:不写
            return
        rec = json.loads(rp.read_text(encoding="utf-8"))
        if rec.get("sha1") != sha:                 # 期间又传了别的版本:不写
            return
        with L.locked(lib):
            es = L.entries(lib)
            e = _找(es, id_)
            if not e:
                return
            a = e.setdefault("attrs", {})
            a["x_md_oss_key"] = md键
            e.setdefault("attrs", {}).setdefault("x__prov", {})["md_oss_key"] = {"src": "用户上传", "at": _现在(), "sha1": sha, "note": "用户上传原文后异步转 MD"}
            L.save(lib, es, who="上传原文", note="上传原文后补 MD %s" % id_)


def _取状态(C, e):
    """上传前的快照:被整理可能动到的键(内容字段、其溯源、指针、edits 条数)。"""
    a = e.get("attrs") or {}
    pv = a.get("x__prov") if isinstance(a.get("x__prov"), dict) else {}
    属 = {}
    for f in C.内容字段 + ["pdf_first_author_is_me", "pdf_corresponding_is_me", "author_position"]:
        k = C.字段键(e, f)
        属[f] = {"键": k, "有": k in a, "值": copy.deepcopy(a.get(k)), "prov": copy.deepcopy(pv.get(f)), "有prov": f in pv}
    return {"字段": 属, "指针": {k: copy.deepcopy(a.get(k)) for k in 指针键}, "指针有": [k for k in 指针键 if k in a],
            "pdf溯源": copy.deepcopy(pv.get("pdf_oss_key")), "有pdf溯源": "pdf_oss_key" in pv,
            "md溯源": copy.deepcopy(pv.get("md_oss_key")), "有md溯源": "md_oss_key" in pv,
            "edits数": len(e.get("edits") or [])}


def _改动字段(C, 前, e):
    a = e.get("attrs") or {}
    出 = []
    for f, s in 前["字段"].items():
        if json.dumps(a.get(s["键"]), sort_keys=True, ensure_ascii=False) != json.dumps(s["值"], sort_keys=True, ensure_ascii=False):
            出.append(f)
    return 出


def _整理一篇(C, lib, id_, 文件, 方式):
    """只跑这一篇:取原文换成用户上传的文件,关快路径(它按 OSS key/DOI 另取),写库。"""
    旧 = (C._取源, C._快可用, dict(C.提取配置))
    try:
        C._取源 = lambda e, doi=None, 题名模式=False: (None, {"ok": True, "doi": doi, "file": 文件, "format": "pdf", "source": "user_upload", "bytes": os.path.getsize(文件)}, [])
        C._快可用 = lambda: False
        m = 方式 or ("llm" if C._LLM is not None else "规则")
        C.提取配置.update({"方式": m, "核验": False, "强制": True})
        规范 = C.A.载入规范()
        摘要, _ = C.跑一库(lib, 规范, 写=True, 只={id_}, 重补=True, 日志=lambda *a: None, 用锁=False)
        return 摘要
    finally:
        C._取源, C._快可用 = 旧[0], 旧[1]
        C.提取配置.clear()
        C.提取配置.update(旧[2])


def 撤销上传(lib, id_, ip=""):
    if not L.exists(lib):
        return {"ok": False, "error": "库不存在"}
    rp = _记录路(lib, id_)
    if not rp.is_file():
        return {"ok": False, "error": "这条没有可撤销的上传"}
    rec = json.loads(rp.read_text(encoding="utf-8"))
    C = _C()
    with _库写锁(lib):
        with L.locked(lib):
            es = L.entries(lib)
            e = _找(es, id_)
            if not e:
                return {"ok": False, "error": "条目不存在"}
            a = e.setdefault("attrs", {})
            pv = a.setdefault("x__prov", {})
            po = pv.get("pdf_oss_key") if isinstance(pv.get("pdf_oss_key"), dict) else {}
            if not (a.get("x_upload") and po.get("src") == "用户上传"):
                return {"ok": False, "code": "not_user_upload", "error": "这条的原文不是用户上传的(来源=%s),不能撤销上传" % (po.get("src") or "无")}
            _快照(lib, "撤销上传前 %s" % id_)
            还, 跳 = [], []
            for f in rec["改动字段"]:
                s = rec["前"]["字段"].get(f)
                if not s:
                    continue
                now = pv.get(f) if isinstance(pv.get(f), dict) else {}
                if now.get("src") == "人工":
                    跳.append(f)
                    continue
                if s["有"]:
                    a[s["键"]] = copy.deepcopy(s["值"])
                else:
                    a.pop(s["键"], None)
                if s["有prov"]:
                    pv[f] = copy.deepcopy(s["prov"])
                else:
                    pv.pop(f, None)
                还.append(f)
            for k in 指针键:
                if k in rec["前"]["指针有"]:
                    a[k] = copy.deepcopy(rec["前"]["指针"][k])
                else:
                    a.pop(k, None)
            for 名, 溯 in (("pdf", "pdf_oss_key"), ("md", "md_oss_key")):
                if rec["前"].get("有%s溯源" % 名):
                    pv[溯] = copy.deepcopy(rec["前"]["%s溯源" % 名])
                else:
                    pv.pop(溯, None)
            t = _现在()
            e.setdefault("edits", []).append({"at": t, "by": "上传原文", "ip": ip, "why": "撤销上传:还原 %s%s" % (",".join(还) or "无", ";人工值保留 " + ",".join(跳) if 跳 else "")})
            L.save(lib, es, who="上传原文", ip=ip, note="撤销上传 %s" % id_)
        d = L.libdir(lib) / "上传"
        (d / "已撤销").mkdir(exist_ok=True)
        os.replace(rp, d / "已撤销" / ("%s-%s.json" % (id_, t.replace(":", "").replace(" ", "-"))))
        条目 = _页面条目(lib, id_)
    return {"ok": True, "id": id_, "还原字段": 还, "跳过(人工值)": 跳, "条目": 条目, "说明": "论文库里的 PDF/MD 是共享唯一一份,不删"}


# ---------- 补全原文下载件入库(p17):补全原文下载、身份核验通过的 PDF 走同一入库路径,来源=补全原文下载 ----------
下载来源名 = "补全原文下载"


def 存一篇(lib, 条目, 文件, 核, 来源="", doi=None):
    """doi:迁池库瘦条目没 DOI 时由调用方给展开后的 DOI(只用于存库与溯源,不写进条目)。"""
    a = 条目.setdefault("attrs", {})
    eid = 条目.get("id")
    if str(a.get("x_pdf_oss_key") or "").strip():
        return {"ok": False, "跳过": True, "条目": eid, "why": "已有原文指针"}
    if not (isinstance(核, dict) and 核.get("passed") is True):
        return {"ok": False, "跳过": True, "条目": eid, "why": "身份核验未明确通过"}
    p, 错, _码 = 校验文件(文件)
    if not p:
        return {"ok": False, "条目": eid, "why": "文件不合格:%s" % 错}
    doi = str(doi if doi is not None else (a.get("doi") or "")).strip()
    try:
        存 = (存库函数 or _默认存库)(str(p), doi, 条目.get("title") or "")
    except Exception as ex:
        存 = {"ok": False, "why": "%s: %s" % (type(ex).__name__, str(ex)[:120])}
    if not (存 and 存.get("ok") and 存.get("key")):
        return {"ok": False, "条目": eid, "why": "存论文库失败:%s" % ((存 or {}).get("why") or "无键")}
    撞 = 核存库(存, str(p), doi)
    if 撞:
        return {"ok": False, "条目": eid, "why": 撞}
    try:
        键 = (落本库函数 or L.复制进本库)(lib, 存["key"])
    except Exception as ex:
        return {"ok": False, "条目": eid, "why": "复制进本库失败:%s" % str(ex)[:120]}
    sha = hashlib.sha1(p.read_bytes()).hexdigest()
    at = _现在()
    a["x_pdf_oss_key"] = 键
    if not str(a.get("fulltext") or "").strip():
        a["fulltext"] = L.oss_url(键)
    pv = a.get("x__prov") if isinstance(a.get("x__prov"), dict) else {}
    a["x__prov"] = pv
    pv["pdf_oss_key"] = {"src": 下载来源名, "at": at, "sha1": sha, "doi": doi, "source": str(来源 or ""),
                         "note": "补全原文下载的原文,身份核验通过,存论文库并复制进本库"}
    条目.setdefault("edits", []).append({"at": at, "by": "补全原文", "why": "原文入库:%s → %s" % (p.name, 键)})
    return {"ok": True, "条目": eid, "x_pdf_oss_key": 键, "fulltext": a.get("fulltext")}


def tmp候选(e, doi=""):
    """该条在补全原文 tmp 里的 PDF(DOI 目录、条目 id 目录;同 取原文 的目录名规则),按名排序。"""
    C = _C()
    出, 见 = [], set()
    for 名 in [x for x in (doi, e.get("id")) if x]:
        d = C.原文目录(名)
        if d in 见 or not d.is_dir():
            continue
        见.add(d)
        出 += sorted(x for x in d.glob("*.pdf") if x.is_file())
    return 出


def _补存(lib, 只, 写):
    C = _C()
    es = L.entries(lib)
    基 = copy.deepcopy(es)
    全 = {e.get("id"): e for e in L.entries_full(lib, 含待核=True)}   # 迁池库的题名/DOI/作者在池里
    出 = {"库": lib, "试算": not 写, "缺原文": 0, "tmp有PDF": 0, "核验通过": 0, "入库": 0, "跳过": [], "明细": []}
    for e in es:
        if (e.get("kind") or "") != "papers" or e.get("deleted"):
            continue
        if 只 and e.get("id") not in 只:
            continue
        if str((e.get("attrs") or {}).get("x_pdf_oss_key") or "").strip():
            continue
        出["缺原文"] += 1
        ef = 全.get(e.get("id")) or e
        doi = str((ef.get("attrs") or {}).get("doi") or "").strip()
        pdfs = tmp候选(e, doi)
        if not pdfs:
            continue
        出["tmp有PDF"] += 1
        标题, 作者们 = ef.get("title") or "", C.库内作者们(ef)
        过, 因 = None, []
        for f in pdfs:
            p, 错, _ = 校验文件(f)
            if not p:
                因.append("%s:%s" % (f.name, 错))
                continue
            try:
                核 = (核验函数 or C.身份核验)(str(p), 标题, 作者们)
            except Exception as ex:
                核 = {"passed": False, "why": ["核验异常 %s" % ex]}
            if 核.get("passed") is True:
                过 = (p, 核)
                break
            因.append("%s:身份不符(%s)" % (f.name, ";".join(str(x) for x in (核.get("why") or [])[:2])))
        if not 过:
            出["跳过"].append({"条目": e.get("id"), "原因": ";".join(因)[:300] or "无可用 PDF"})
            continue
        出["核验通过"] += 1
        if not 写:
            continue
        r = 存一篇(lib, e, str(过[0]), 过[1], 来源="tmp补存", doi=doi)
        if r.get("ok"):
            出["入库"] += 1
            出["明细"].append({"条目": r["条目"], "x_pdf_oss_key": r["x_pdf_oss_key"], "fulltext": r["fulltext"]})
        else:
            出["跳过"].append({"条目": e.get("id"), "原因": r.get("why")})
    if 写 and 出["入库"]:
        import 修改日志 as M
        M.快照(lib, "补存原文前")
        L.合并存(lib, 基, es, who="原文入库", note="补存原文 %d 篇" % 出["入库"])
    return 出


def 补存(lib, 只=None, 写=False):
    if not L.exists(lib):
        return {"库": lib, "失败": "库不存在"}
    只 = set(只) if 只 else None
    if not 写:
        return _补存(lib, 只, False)
    from 同步论文 import 进程锁
    with 进程锁("库写-" + lib):
        return _补存(lib, 只, True)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("op", choices=["上传", "撤销", "check"])
    ap.add_argument("--库"); ap.add_argument("--id"); ap.add_argument("--文件"); ap.add_argument("--ip", default="")
    a = ap.parse_args()
    if a.op == "check":
        import 测试_上传原文 as T, 测试_原文入库 as T2
        sys.exit(T.主() or T2.主())
    r = 上传(a.库, a.id, a.文件, a.ip) if a.op == "上传" else 撤销上传(a.库, a.id)
    print(json.dumps(r, ensure_ascii=False))
    sys.exit(0 if r.get("ok") else 1)
