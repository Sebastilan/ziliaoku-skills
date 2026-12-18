#!/usr/bin/env python3
"""快路径:有现成PDF的论文批处理——字节入内存→fitz解析→进程内身份核验→找页→线程池调模型(429退避)→引文校验,全程零子进程。

为什么:慢路径每篇起 4 个子进程(核验/抽页/…)且串行;批量 90 篇要几十分钟。这里整批一个进程,
逐篇只在内存里走,模型调用并发 64,目标 2 分钟量级。须由 literature-pdf 解释器运行(要 pymupdf)。

接口(补全原文调用,三方约定):
  跑批(jobs, 并发=64, 配置=None, 取字节=None, 调模型=None) -> (结果{id: 出L}, 统计)
  jobs=[{"id","url"|"path","标题","作者","key"}];url/path 二选一(path 直接读本地文件)。
  取字节(job)->bytes、调模型(文本,图列表,模型)->(txt,usage,sec) 可注入(测试用假的)。
  出L 与 llm提取 输出契约相同,另加 "身份":{"passed","why"} 与 "秒":{"下载","解析","找页","模型","校验"};
  没调到模型就失败时 秒.模型=0(调用方据此回落慢路径)。
配置键:模型 价 上限页 字上限 最大费用(每篇) 库费用上限 已花 首批在途 退避基数 最多重试 超时。
CLI: 快路径.py --jobs <json> --out <json> [--并发 N];jobs 文件可为列表,或 {"jobs":[...],"配置":{...},"并发":N}。
"""
import argparse
import json
import random
import re
import socket
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import llm提取 as L  # noqa: E402
from 页取文字 import 抽页  # noqa: E402

步骤 = ("下载", "解析", "找页", "模型", "校验")


# ───────── 进程内身份核验(判据同 全文核验:页数 2~39 + 前两页含完整标题 + 前两页命中作者) ─────────
def _归一(t):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", t or "")).casefold()


def _去标记(t):
    import html
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)
    return html.unescape(re.sub(r"<[^>]{0,200}>", "", t))


def 身份核验(n页, 前两页文, 标题, 作者):
    """返回 {"passed","why",...};库内无作者名单时退化为只核标题并写明(同 llm提取.核验)。"""
    if not (标题 or "").strip():
        return {"passed": False, "why": ["没有标题可比,拒收"]}
    head = "\n".join(前两页文)
    想 = _归一(标题)
    title_ok = bool(想) and 想 in _归一(_去标记(head)[:20000])
    名单 = 作者 if isinstance(作者, list) else re.split(r"[,，;；、\n]+", 作者 or "")
    hay = _归一(head)
    命中 = [a.strip() for a in 名单 if len(_归一(a)) >= 2 and _归一(a) in hay]
    页ok = 2 <= n页 < 40
    why = []
    if not 页ok:
        why.append("页数不在2至39页:摘要页/整本/学位论文不交")
    if not title_ok:
        why.append("前两页找不到完整标题")
    只标题 = False
    if not 命中:
        if not any(len(_归一(a)) >= 2 for a in 名单):
            只标题 = True        # 库内无作者名单
        else:
            why.append("前两页没有命中提供的作者姓名")
    v = {"passed": 页ok and title_ok and (bool(命中) or 只标题), "why": why, "n_pages": n页,
         "title": title_ok, "hit_authors": 命中}
    if v["passed"] and 只标题:
        v["only_title"] = True
        v["why"] = ["库内无作者名单,仅按标题核验通过"]
    return v


# ───────── 取字节 / 模型调用 / 退避 / 费用闸 ─────────
_直连 = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def 默认取字节(job, 超时=90):
    if job.get("path"):
        return Path(job["path"]).read_bytes()
    if not job.get("url"):
        raise ValueError("job 既无 url 也无 path")
    末 = None
    for i in range(2):
        try:
            # OSS 签名链接必须绕过系统代理(环境 https_proxy 会把下载拖到约 100KB/s,直连快百倍;同 ~/oss.py 的 trust_env=False)
            with _直连.open(job["url"], timeout=超时) as r:
                return r.read()
        except Exception as e:            # 签名 URL 偶发断连:再试一次
            末 = e
            time.sleep(1.0)
    raise 末


def _可重试(e):
    if isinstance(e, urllib.error.HTTPError):
        return e.code == 429 or e.code >= 500
    return isinstance(e, (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError))


class _费闸:
    """已花 + 在途×均价 < 上限才放行(同 补全原文 口径);首批未有完成数时最多放 首批在途 路。"""
    def __init__(self, 上限, 已花, 首批):
        self.上限, self.已花, self.首批 = 上限, 已花, max(1, int(首批))
        self.在途 = self.完成 = 0
        self.c = threading.Condition()

    def 进(self):
        with self.c:
            while True:
                if self.上限 > 0 and self.已花 >= self.上限:
                    return False
                if self.上限 <= 0 or self.在途 == 0:
                    break
                if self.完成 == 0:
                    if self.在途 < self.首批:
                        break
                elif self.已花 + self.在途 * (self.已花 / self.完成) < self.上限:
                    break
                self.c.wait(1.0)
            self.在途 += 1
            return True

    def 出(self, 花=0.0, 成=False):
        with self.c:
            self.在途 -= 1
            self.已花 += 花
            if 成:
                self.完成 += 1
            self.c.notify_all()


def _估价(usage, 价):
    tin = (usage.get("input_tokens") or 0) + (usage.get("cache_read_input_tokens") or 0) \
        + (usage.get("cache_creation_input_tokens") or 0)
    tout = usage.get("output_tokens") or 0
    return tin, tout, tin / 1e6 * 价[0] + tout / 1e6 * 价[1]


# ───────── 单篇 ─────────
def _一篇(job, ctx):
    配, 统 = ctx["配"], ctx["统"]
    秒 = {k: 0.0 for k in 步骤}
    出 = {"ok": False, "id": job.get("id"), "key": job.get("key"), "pdf": job.get("path") or job.get("url") or "",
          "notes": [], "drops": 0, "drop_detail": [], "pages": [], "model": "", "usage": {},
          "cost": None, "fields": {}, "秒": 秒, "重试": 0, "429": 0}

    def 记(k, t0):
        秒[k] = round(time.time() - t0, 3)

    # 1) 下载
    t = time.time()
    try:
        数据 = ctx["取字节"](job)
    except Exception as e:
        记("下载", t)
        出["why"] = "下载失败:%s" % type(e).__name__
        return 出
    记("下载", t)
    if not 数据 or 数据[:5] != b"%PDF-":
        出["why"] = "下载内容不是 PDF"
        return 出
    # 2) 解析
    t = time.time()
    try:
        doc = ctx["fitz"].open(stream=数据, filetype="pdf")
    except Exception as e:
        记("解析", t)
        出["why"] = "打不开 PDF:%s" % type(e).__name__
        return 出
    try:
        pg = 抽页(doc)
        # 3) 身份 + 找页(扫描版回退要渲染,须在 doc 关闭前)
        记("解析", t)
        t = time.time()
        前两 = [p["text"] for p in pg["pages"][:2]]
        ck = 身份核验(pg["n_pages"], 前两, job.get("标题"), job.get("作者"))
        出["身份"] = {"passed": ck["passed"], "why": ck["why"]}
        if not ck["passed"]:
            记("找页", t)
            L.身份不符(出, ck["why"])
            return 出
        出["n_pages_doc"], 出["has_text"], 出["hits"] = pg["n_pages"], pg["has_text"], pg["hits"]
        图 = []
        if not pg["has_text"]:
            末 = pg["n_pages"] or 1
            页码 = sorted(set([1] + list(range(max(1, 末 - 2), 末 + 1))) | set(pg["hits"][:2]))[:配["上限页"]]
            for n in 页码:
                图.append({"page": n, "png": doc[n - 1].get_pixmap(dpi=150).tobytes("png")})
            页文, 页码表 = [""] * len(图), [x["page"] for x in 图]
            说明, 文本 = "无文字层(扫描版)→ 回退截图 %s" % 页码表, "(扫描版:文字层为空,见截图)"
        else:
            页码表, 页文, 文本, 说明 = L.备页(pg, 配["上限页"], 配["字上限"])
        出["通讯标记"] = L.有通讯标记(页文)
        出["pages"], 出["page_plan"], 出["input_chars"], 出["scan_fallback"] = 页码表, 说明, len(文本), bool(图)
        记("找页", t)
    finally:
        doc.close()
    # 4) 模型(费用闸 + 429/5xx/超时 指数退避,最多 最多重试 次)
    闸 = ctx["闸"]
    if not 闸.进():
        出["why"] = "超过库费用上限 %.2f 元(快路径放行前已到)" % 闸.上限
        return 出
    t = time.time()
    出["model"] = 配["模型"]
    txt = usage = None
    末错 = None
    for 次 in range(配["最多重试"] + 1):
        try:
            txt, usage, _ = ctx["调模型"](文本, 图, 配["模型"])
            末错 = None
            break
        except Exception as e:
            末错 = e
            if isinstance(e, urllib.error.HTTPError) and e.code == 429:
                出["429"] += 1
            if not _可重试(e) or 次 >= 配["最多重试"]:
                break
            出["重试"] += 1
            time.sleep(配["退避基数"] * (2 ** 次) * (1 + random.random() * 0.5))
    记("模型", t)
    if 末错 is not None:
        闸.出()
        if isinstance(末错, urllib.error.HTTPError):
            出["why"] = "网关 HTTP %s:%s" % (末错.code, "")
        else:
            出["why"] = "调用失败:%s" % type(末错).__name__
        return 出
    tin, tout, cost = _估价(usage or {}, 配["价"])
    闸.出(cost, True)
    出.update({"usage": usage, "tokens": {"in": tin, "out": tout}, "cost": round(cost, 6),
               "sec": 秒["模型"]})
    if cost > 配["最大费用"]:
        出["why"] = "超过每篇最大费用 %.2f 元(本次 %.4f)" % (配["最大费用"], cost)
        return 出
    # 5) 校验
    t = time.time()
    raw = L.解析(txt)
    if raw is None:
        记("校验", t)
        出["why"] = "模型输出不是 JSON(前 200 字:%s)" % (txt or "")[:200]
        return 出
    L.整理字段(raw, 页文, 页码表, 配["模型"], 出)
    记("校验", t)
    return 出


# ───────── 批 ─────────
def 跑批(jobs, 并发=64, 配置=None, 取字节=None, 调模型=None):
    配 = {"模型": L.默认模型, "价": L.默认价, "上限页": 8, "字上限": 120000, "最大费用": 1.0,
          "库费用上限": 5.0, "已花": 0.0, "首批在途": 8, "退避基数": 1.0, "最多重试": 4, "超时": 300}
    配.update({k: v for k, v in (配置 or {}).items() if v not in (None, "")})
    if isinstance(配["价"], str):
        配["价"] = tuple(float(x) for x in 配["价"].split(","))
    t0 = time.time()
    统 = {"并发": 并发, "任务数": len(jobs), "总秒": 0.0, "各步合计秒": {k: 0.0 for k in 步骤},
          "429数": 0, "重试数": 0, "调用数": 0, "费用": 0.0, "成功数": 0, "失败数": 0}
    try:
        try:
            import pymupdf as fz
        except ImportError:
            import fitz as fz
    except ImportError:
        结果 = {j["id"]: {"ok": False, "id": j["id"], "why": "该解释器没有 pymupdf", "秒": {k: 0 for k in 步骤}, "fields": {}}
                for j in jobs}
        统["失败数"] = len(jobs)
        return 结果, 统
    if 调模型 is None:
        base, key, 注 = L.读网关()
        if not key:
            结果 = {j["id"]: {"ok": False, "id": j["id"], "why": "没有网关凭证", "秒": {k: 0 for k in 步骤}, "fields": {}}
                    for j in jobs}
            统["失败数"] = len(jobs)
            return 结果, 统
        ok, ids, _v, why = L.查模型(base, key, 配["模型"])
        if not ok:
            结果 = {j["id"]: {"ok": False, "id": j["id"], "why": "模型 %s 不在网关目录(%s)" % (配["模型"], why or "未登记"),
                              "秒": {k: 0 for k in 步骤}, "fields": {}} for j in jobs}
            统["失败数"] = len(jobs)
            return 结果, 统

        def 调模型(文本, 图, 模型, _b=base, _k=key, _超=配["超时"]):
            return L.调模型(_b, _k, 模型, 文本, 图, 最大token=6000)
    ctx = {"配": 配, "统": 统, "fitz": fz, "取字节": 取字节 or 默认取字节, "调模型": 调模型,
           "闸": _费闸(float(配["库费用上限"]), float(配["已花"]), 配["首批在途"])}

    def 守(job):
        try:
            return _一篇(job, ctx)
        except Exception as e:                      # 单篇异常不连累整批
            return {"ok": False, "id": job.get("id"), "why": "快路径异常:%s:%s" % (type(e).__name__, str(e)[:120]),
                    "秒": {k: 0.0 for k in 步骤}, "fields": {}, "重试": 0, "429": 0}

    with ThreadPoolExecutor(max_workers=max(1, int(并发))) as ex:
        列 = list(ex.map(守, jobs))                   # map 保序 → 产物与并发数无关
    结果 = {}
    for j, 出 in zip(jobs, 列):
        结果[j["id"]] = 出
        统["成功数" if 出.get("ok") else "失败数"] += 1
        统["429数"] += int(出.get("429") or 0)
        统["重试数"] += int(出.get("重试") or 0)
        if 出.get("tokens"):
            统["调用数"] += 1
        统["费用"] += float(出.get("cost") or 0)
        for k in 步骤:
            统["各步合计秒"][k] += float((出.get("秒") or {}).get(k) or 0)
    统["费用"] = round(统["费用"], 6)
    统["各步合计秒"] = {k: round(v, 2) for k, v in 统["各步合计秒"].items()}
    统["总秒"] = round(time.time() - t0, 2)
    return 结果, 统


def 主(argv=None):
    ap = argparse.ArgumentParser(description="快路径:有现成 PDF 的论文整批提取(literature-pdf 解释器运行)")
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--并发", type=int, default=0)
    a = ap.parse_args(argv)
    d = json.loads(Path(a.jobs).read_text(encoding="utf-8"))
    jobs, 配, 并 = (d, {}, 64) if isinstance(d, list) else (d.get("jobs") or [], d.get("配置") or {}, d.get("并发") or 64)
    结果, 统 = 跑批(jobs, a.并发 or 并, 配)
    Path(a.out).write_text(json.dumps({"results": 结果, "stats": 统}, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(统, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(主())
