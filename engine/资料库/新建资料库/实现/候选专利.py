#!/usr/bin/env python3
"""候选专利:经美国中继查 Google Patents(发明人+申请人),逐条取详情页校验「发明人名单含本人、申请人=单位」,按申请号合并公开/授权版;只出候选,不写库。
用法: 候选专利.py <中文姓名> <单位>      输出 JSON"""
import hashlib, html, json, re, subprocess, sys, time, urllib.parse
sys.dont_write_bytecode = True
sys.path.insert(0, __import__("os").path.dirname(__file__))
import 定位

中继们 = ["us-sv", "us-la"]          # 本机与新加坡出口被 Google 验证码拦,美国两台实测可用;一台被限流就换另一台
UA = "Mozilla/5.0"
间隔 = 2.5                              # 相邻请求最小间隔(秒),Google 对连续请求很敏感
_上次 = [0.0]


def _取(url, 次=6):
    """经中继 curl 一个 Google Patents 地址;结果缓存到磁盘(同地址一天内不重抓);遇验证码页/空返回轮换中继并退避。"""
    缓存 = 定位.状态() / "专利缓存"
    缓存.mkdir(exist_ok=True)
    f = 缓存 / (hashlib.md5(url.encode()).hexdigest() + ".txt")
    if f.exists() and time.time() - f.stat().st_mtime < 86400:
        return f.read_text(encoding="utf-8")
    last = ""
    for i in range(次):
        time.sleep(max(0, 间隔 - (time.time() - _上次[0])))
        h = 中继们[i % len(中继们)]
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", h,
                            "curl -s --max-time 40 -A '%s' '%s'" % (UA, url)], capture_output=True, text=True, timeout=90)
        _上次[0] = time.time()
        t = r.stdout
        if t and "<title>Sorry" not in t[:600] and r.returncode == 0:
            f.write_text(t, encoding="utf-8")
            return t
        last = "%s rc=%s %s" % (h, r.returncode, t[:60])
        time.sleep(10 * (i + 1))
    raise RuntimeError("Google Patents 取不到(中继都被限流或不通): %s" % last)


def 列表(姓名, 单位):
    q = "inventor=%s" % 姓名 + (("&assignee=%s" % 单位) if 单位 else "")
    出, 页 = [], 0
    while 页 < 5:
        u = "https://patents.google.com/xhr/query?url=%s&exp=" % urllib.parse.quote(q + ("&page=%d" % 页 if 页 else ""), safe="")
        d = json.loads(_取(u))["results"]
        for c in d["cluster"][0].get("result", []):
            出.append(c["patent"]["publication_number"])
        页 += 1
        if 页 >= (d.get("total_num_pages") or 1):
            break
    return 出


def _标签(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def 详情(公开号):
    h = _取("https://patents.google.com/patent/%s/zh" % 公开号)
    g = lambda pat: re.findall(pat, h)
    标题 = _标签((g(r'<meta name="DC.title" content="([^"]*)"') or g(r"<title>([^<]*)</title>") or [""])[0])
    标题 = re.sub(r"^\s*%s\s*-\s*" % 公开号, "", 标题)
    标题 = re.sub(r"\s*-\s*Google.*$", "", 标题).strip()
    发明人 = [html.unescape(x).strip() for x in g(r'<meta name="DC.contributor" content="([^"]*)" scheme="inventor">')]
    申请人 = [html.unescape(x).strip() for x in g(r'<meta name="DC.contributor" content="([^"]*)" scheme="assignee">')]
    申请号 = (g(r'itemprop="applicationNumber">([^<]+)<') or [""])[0].strip()
    申请号 = re.sub(r"^(CN\d{12}\.[\dX])[A-Z]$", r"\1", 申请号)      # 谷歌页申请号末尾带公开种类码(…3A),专利号码一列只放申请号本身
    状态 = (g(r'itemprop="status">([^<]+)<') or [""])[0].strip()
    申请日 = (g(r'<meta name="DC.date" content="([^"]*)" scheme="dateSubmitted">') or [""])[0]
    公开日 = (g(r'<meta name="DC.date" content="(\d{4}-\d{2}-\d{2})">') or [""])[0]
    授权日 = ""
    for d, t in re.findall(r'datetime="(\d{4}-\d{2}-\d{2})">[^<]*</time>\s*<span itemprop="title">([^<]*)</span>', h):
        if re.search(r"授权|granted|Grant", t) and not re.search(r"Pre-grant|公开|publication", t, re.I):
            授权日 = 授权日 or d
    摘 = _标签((g(r'<meta name="description" content="([^"]*)"') or [""])[0])
    return {"公开号": 公开号, "标题": 标题, "发明人": 发明人, "申请人": 申请人, "申请号": 申请号, "法律状态": 状态,
            "申请日": 申请日, "公开日": 公开日, "授权日": 授权日, "摘要": 摘, "链接": "https://patents.google.com/patent/%s/zh" % 公开号}


def 校验(p, 姓名, 单位, 别名=()):
    """别名=单位的其它写法(谷歌专利页申请人常是英文,如 Zhengzhou University);申请人含单位或任一别名即过。"""
    原 = []
    名位 = [i for i, x in enumerate(p["发明人"]) if x.replace(" ", "") == 姓名.replace(" ", "")]
    if not 名位:
        原.append("发明人名单里没有「%s」" % 姓名)
    u = re.sub(r"\s", "", 单位 or "")
    名们 = [re.sub(r"\s", "", x).lower() for x in [单位, *别名] if x]
    if u and not any(n in re.sub(r"\s", "", a).lower() for a in p["申请人"] for n in 名们):
        原.append("申请人(%s)不含「%s」" % ("、".join(p["申请人"]) or "空", 单位))
    return (not 原), 原, (名位[0] + 1 if 名位 else None)


def 找候选(姓名, 单位, 别名=()):
    号们 = 列表(姓名, 单位)
    组 = {}
    for 号 in dict.fromkeys(号们):
        p = 详情(号)
        键 = p["申请号"] or 号
        老 = 组.get(键)
        if 老:        # 同一申请的公开版/授权版:合并公开号,授权版(…B/…C)优先
            老["公开号们"].append(号)
            if re.search(r"[BC]$", 号):
                老.update({k: v for k, v in p.items() if v and k != "公开号"}); 老["公开号"] = 号
            continue
        p["公开号们"] = [号]
        组[键] = p
    出 = []
    for p in 组.values():
        ok, 原, 位 = 校验(p, 姓名, 单位, 别名)
        已授权 = any(re.search(r"[BC]$", x) for x in p["公开号们"])
        p.update(校验通过=ok, 不通过原因=原, 本人排名=位, 状态="granted" if 已授权 else ("pending" if p["法律状态"] else "unknown"))
        出.append(p)
    出.sort(key=lambda x: (not x["校验通过"], x["申请日"] or "", x["公开号"]), reverse=False)
    for i, p in enumerate(出, 1):
        p["编号"] = i
    return {"姓名": 姓名, "单位": 单位, "候选": 出}


if __name__ == "__main__":
    print(json.dumps(找候选(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "", sys.argv[3].split(",") if len(sys.argv) > 3 else ()), ensure_ascii=False, indent=1))
