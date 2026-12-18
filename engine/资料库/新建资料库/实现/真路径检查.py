"""巡检真路径:跑一遍「找候选→取库id(建库出口前一步)」,逐步报错,不写真库。"""
import json, os, subprocess, sys, tempfile, traceback
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 定位


def _搜索池空():
    """只读 probe(不耗额度):Serper 池全死返回原因,否则 None;探不了也当没空(不挡检查)。"""
    try:
        根 = os.environ.get("ZLK_ROOT") or os.path.expanduser("~/zlk")
        for ln in open(os.path.join(根, ".cards.index"), encoding="utf-8"):
            f = ln.rstrip("\n").split("\t")
            if f and f[0] == "网络搜索":
                py = os.path.join(根, f[-1][:-3], "实现", "serper_pool.py")
                r = subprocess.run([sys.executable, "-B", py], capture_output=True, text=True, timeout=20)
                return r.stdout.strip() if r.returncode and "池空" in r.stdout else None
    except Exception:
        pass
    return None


def _步骤():
    import 候选作者, 开库
    名, 单位 = "示例作者", "示例大学"      # 示例
    变体 = 候选作者.拼音变体(名)
    yield "拼音变体", bool(变体) and "Ban" in " ".join(变体), "变体=%s" % 变体
    try:
        rs = 候选作者._get("%s/authors?search=%s&per-page=1" % (候选作者.OA, 变体[0].replace(" ", "%20")))["results"]
        yield "OpenAlex找作者", bool(rs), "无结果" if not rs else rs[0]["display_name"]
    except RuntimeError as e:     # 429 额度耗尽也在这里现形(业务代码会静默吞掉,用户只看到残缺候选)
        yield "OpenAlex找作者", False, str(e)[:200]
    空 = _搜索池空()
    if 空:      # 池全死:搜索必败且徒耗调用,跳过;根因由网络搜索自己的灯报
        yield "谷歌学术主页(网络搜索)", True, "跳过(未搜):" + 空
    else:
        try:
            gs = 候选作者.搜GS(变体[:1], 单位)
            yield "谷歌学术主页(网络搜索)", bool(gs), "命中%d条" % len(gs)
        except RuntimeError as e:     # 搜索降级(如 Serper key 耗尽):根因在网络搜索,不在本节点
            yield "谷歌学术主页(网络搜索)", False, "命中0条;" + str(e)[:200]
    库id = 开库.取库id(名)
    yield "取库id(建库前一步,不建库)", bool(库id) and bool(开库.L.ID_RE.match(库id)), 库id
    with tempfile.NamedTemporaryFile(dir=str(定位.状态()), prefix=".check") as f:
        yield "状态目录可写(候选/任务存放处)", True, str(定位.状态())


def main():
    ok = True
    for 名, 过, 说 in _步骤():
        print(("✓ " if 过 else "✗ ") + 名 + ":" + 说)
        ok = ok and 过
    return ok


if __name__ == "__main__":
    try:
        ok = main()
    except Exception as e:
        print("✗ 异常中断:%s: %s\n%s" % (type(e).__name__, e, traceback.format_exc()[-400:]))
        ok = False
    print(json.dumps({"ok": ok}))
    sys.exit(0 if ok else 1)
