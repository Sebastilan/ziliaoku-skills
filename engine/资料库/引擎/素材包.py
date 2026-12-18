#!/usr/bin/env python3
"""素材包:按库生成 Markdown 素材包(写申报书/简介用的事实底稿)。只读库,不调模型,不编造。
节:概况职务 / 教育经历 / 工作经历 / 奖项(去重) / 荣誉榜单 / 主持项目 / 授权专利 / 代表作 / 专著 / 会议与学术任职 / 通用节(任职/履历/公司/公开活动/软著,名单见 通用类别,含来源链接) / 简介300字 / 简介1000字 / 本人填表偏好(有才出);每节末「缺失:…」。
个人信息只读白名单字段(含性别/民族/籍贯/出生地/国籍/政治面貌;不含证件、电话、邮箱、地址、生日、工号、会员号);条目标 secret 的不进。
缓存:<库根>/_素材包/<库id>-<指纹16位>.md;指纹=条目.jsonl+个人信息.json+类别.json+填表偏好.json+精选口径配置(+论文池条目+要点卡目录)。
精选:顶部「精选口径」一处配置控制项目/专利/奖项三节只留重要的,每节末写口径与全量条数。
用法: 素材包.py <库id> [--刷新] [--出 文件]   正文到 stdout(或 --出),元信息到 stderr。
接口: 生成(lid, 刷新=False) -> (markdown, {'大小','耗时','命中缓存','指纹'});库根由 LIB_ROOT / 库.root() 决定。"""
import argparse, hashlib, json, os, re, sys, time
from pathlib import Path

H = Path(__file__).resolve().parent
sys.path.insert(0, str(H))
import 库 as L
import 证件加密 as Z
import 要点卡 as K

代表作条数 = 30
个人白名单 = ["性别", "民族", "籍贯", "出生地", "国籍", "政治面貌", "现从事专业", "专业技术资格", "最高学历", "最高学位", "一级学科", "二级学科", "三级学科", "省部级人才称号", "省部级奖项", "简历"]
经历跳过键 = {"src", "at"}
敏感键 = re.compile(r"身份证|手机|电话|传真|信箱|邮箱|邮政|通讯地址|地址|生日|出生|证件|工号|会员|微信|户籍|籍贯|政治面貌")
# ---------- 精选口径(维护者:只留重要的;改这里即可,指纹并入配置,改了缓存自动失效) ----------
精选口径 = {
    "项目级别": ["national", "provincial"],            # 只列主持(group=hosted)
    "专利类型": ["invention"], "专利最大排名": 1,       # 只列已授权
    "奖项排除词": ["优秀论文", "优秀学术论文", "优秀科技论文", "论文奖", "指导教师", "记功", "获奖证书", "证书"],
    "本人奖": {                                          # 级别 → 允许的等第(None=不限等第;不在表内的级别不进)
        "international": None, "national": None,
        "provincial": ["first", "second", "third"], "bureau": ["first"], "society": ["first", "second"]},
    "学会单位正则": r"^中国.+(学会|协会)$", "学会单位排除词": ["专业委员会"], "学会标题排除词": ["教学成果"],
    "学生奖级别": ["national"], "学生奖等第": ["special", "gold", "first"],
}
通用类别 = ["positions", "career", "companies", "events", "software", "profile", "courses", "mentees", "advisees"]   # 没有专门节的类别:各出一节通用表(含来源链接);只列名单内的,其他库输出不变
通用省略键 = {"fetched_at", "basis", "quote"}
区 = {"zone1": "1区", "zone2": "2区", "zone3": "3区", "zone4": "4区", "none": "无"}


# ---------- 读取 ----------
def _读(f):
    try: return Path(f).read_bytes()
    except OSError: return b""

def 个人(lid):
    try: return Z.读json(L.libdir(lid) / "个人信息.json")
    except (OSError, ValueError): return {}

def 指纹(lid):
    d = L.libdir(lid); h = hashlib.sha1()
    for n in ("条目.jsonl", "个人信息.json", "类别.json", "填表偏好.json"):
        h.update(n.encode()); h.update(_读(d / n))
    池 = L.libdir(L.POOL_ID) / "条目.jsonl"
    if 池.exists():
        st = 池.stat(); h.update(("池%d:%d" % (st.st_size, st.st_mtime_ns)).encode())
    h.update(("通用" + json.dumps([通用类别, sorted(通用省略键)], ensure_ascii=False)).encode())
    h.update(("精选" + json.dumps(精选口径, sort_keys=True, ensure_ascii=False)).encode())
    kd = K.要点卡目录()
    try: h.update(("卡%d:%d" % (len(os.listdir(kd)), kd.stat().st_mtime_ns)).encode())
    except OSError: h.update(b"kd-none")
    return h.hexdigest()

def 缓存目录(): return L.root() / "_素材包"

def _枚举(kinds, kind, key):
    for k in kinds:
        if k["kind"] == kind: return (k["attrs"].get(key) or {}).get("values") or {}
    return {}


# ---------- 小工具 ----------
def _格(v):
    if v in (None, "", []): return ""
    if isinstance(v, list): v = "、".join(str(x) for x in v)
    return re.sub(r"\s*\n\s*", " / ", str(v)).replace("|", "/").strip()

def 表(头, 行):
    if not 行: return ""
    return "\n".join(["| " + " | ".join(头) + " |", "|" + "---|" * len(头)] + ["| " + " | ".join(_格(c) for c in r) + " |" for r in 行]) + "\n"

def 缺(项):
    项 = [x for x in 项 if x]
    return "\n缺失:" + ("；".join(项) if 项 else "无") + "\n"

def _数(v):
    try: return float(v)
    except (TypeError, ValueError): return None

def _引用(a):
    g = a.get("x_gs_citations")
    if _数(g) is not None: return int(_数(g)), "谷歌"
    c = a.get("citations")
    if _数(c) is not None: return int(_数(c)), (a.get("x_cit_src") or "库内")
    return None, ""

def _年(e): return str(e.get("date") or "")[:4]
def _倒(e): return str(e.get("date") or "")


# ---------- 各节 ----------
def 节_概况(info, 档案):
    f = info.get("字段") or {}
    姓名 = (f.get("姓名") or {}).get("值") or 档案.get("name") or ""
    行, 缺项 = [], []
    for k in 个人白名单:
        v = (f.get(k) or {}).get("值")
        if v: 行.append("- **%s**:%s" % (k, _格(v)))
        else: 缺项.append(k)
    工作 = info.get("工作经历") or []
    当前 = next((w for w in 工作 if "至今" in str(w.get("时间"))), 工作[0] if 工作 else None)
    if 当前:
        行.insert(0, "- **现任职务**:%s" % _格("；".join(str(当前[k]) for k in ("职务/职称", "职务", "职称", "单位/职责", "单位") if 当前.get(k))))
    else: 缺项.append("现任职务(无工作经历)")
    if not info: 缺项 = ["无个人信息表(个人信息.json)字段,概况仅取档案姓名与库内条目"]
    return "## 一、概况职务\n\n" + "\n".join(行 or ["- (无)"]) + "\n" + 缺(["缺" + "、".join(缺项) if 缺项 and info else (缺项[0] if 缺项 else "")]), 姓名, 当前

def 节_经历(info, 键, 标题, 序):
    rows = info.get(键) or []
    if not rows: return "## %s\n\n(无)\n" % 标题 + 缺(["库中无" + 键]), 0
    ks = []
    for r in rows:
        for k in r:
            if k not in 经历跳过键 and k not in ks and not 敏感键.search(k): ks.append(k)
    ks = sorted(ks, key=lambda k: k != "时间")
    缺项 = [k + "缺 %d 条" % n for k in ks if k not in ("补充", "注") for n in [sum(1 for r in rows if not r.get(k))] if n]
    return "## %s\n\n" % 标题 + 表(ks, [[r.get(k) for k in ks] for r in rows]) + 缺(缺项), len(rows)

def _单位段(a):
    o = a.get("organization")
    o = "、".join(str(x) for x in o) if isinstance(o, list) else str(o or "")
    return [x.strip() for x in re.split(r"[、,，;；/\s]+", o) if x.strip()]

def _本人精选(e):
    C = 精选口径; a = e["attrs"]; t = str(e["title"])
    if any(w in t for w in C["奖项排除词"]): return False
    lv, gr = a.get("level"), a.get("grade")
    if lv not in C["本人奖"]: return False
    允 = C["本人奖"][lv]
    if 允 is not None and gr not in 允: return False
    if lv == "society":
        if any(w in t for w in C["学会标题排除词"]): return False
        段 = _单位段(a)
        if not any(re.match(C["学会单位正则"], x) and not any(w in x for w in C["学会单位排除词"]) for x in 段): return False
    return True

def _学生精选(e):
    C = 精选口径; a = e["attrs"]
    return a.get("level") in C["学生奖级别"] and a.get("grade") in C["学生奖等第"]

def _口径行(人话, N, 类别):
    return "精选口径:%s;全量 %d 条见 导出表格 %s\n" % (人话, N, 类别)

def 节_奖项(es, kinds):
    lv, gr = _枚举(kinds, "awards", "level"), _枚举(kinds, "awards", "grade")
    见, 去 = set(), []
    for e in es:
        a = e["attrs"]; k = (L.norm_title(e["title"]), str(e.get("date")), a.get("level"), a.get("grade"))
        if k in 见: continue
        见.add(k); 去.append(e)
    n重 = len(es) - len(去)
    序 = {"international": 0, "national": 1, "provincial": 2, "bureau": 3, "society": 4, "school": 5, "other": 6, "unset": 7}
    去.sort(key=lambda e: (序.get(e["attrs"].get("level"), 9), 0 if e["attrs"].get("grade") in ("special", "first") else 1, [-ord(c) for c in _倒(e)]))
    def 行(e):
        a = e["attrs"]
        return [e["title"], lv.get(a.get("level"), a.get("level")), gr.get(a.get("grade"), a.get("grade")), a.get("organization"),
                a.get("x_rank_raw") or a.get("rank"), e.get("date"), a.get("work")]
    头 = ["奖项", "级别", "等级", "授奖单位", "排名", "日期", "项目名"]
    C = 精选口径
    名L = lambda m: "、".join(lv.get(x, x) for x in m)
    口径 = {"teacher": "国际/国家级全留;省部级仅一二三等奖;厅局级仅一等奖;学会(中国…学会/协会,非专业委员会,非教学成果)仅一二等奖;排除论文奖/指导教师/记功/证书类;无等级荣誉见荣誉榜单",
            "student": "仅%s且等第为特等/金奖/一等奖" % 名L(C["学生奖级别"])}
    选 = {"teacher": _本人精选, "student": _学生精选}
    out = "## 四、奖项\n\n"; 精 = []; 缺集 = []
    for g, 名 in (("teacher", "本人获奖"), ("student", "指导学生")):
        全 = [e for e in 去 if (e["attrs"].get("group") or "teacher") == g]
        组 = [e for e in 全 if 选[g](e)]; 精 += 组
        out += "### %s(%d 项)\n\n" % (名, len(组)) + (表(头, [行(e) for e in 组]) or "(无)\n") + "\n" + _口径行(口径[g], len(全), "awards") + "\n"
    缺项 = []
    for 名, 判 in (("授奖单位", lambda a: not a.get("organization")), ("排名", lambda a: not (a.get("x_rank_raw") or a.get("rank"))),
                   ("项目名", lambda a: not a.get("work")), ("等级", lambda a: not a.get("grade")), ("级别", lambda a: a.get("level") in (None, "", "unset"))):
        n = sum(1 for e in 精 if 判(e["attrs"]))
        if n: 缺项.append("奖项缺%s %d 条" % (名, n))
    if n重: 缺项.append("已按标题+日期+级别+等级去重 %d 条" % n重)
    return out.rstrip("\n") + "\n" + 缺(缺项), 精

def 节_荣誉(es):
    es = sorted(es, key=_倒, reverse=True)
    行 = [[e["title"], e.get("date"), e["attrs"].get("issuer"), e["attrs"].get("field"), e["attrs"].get("global_rank"),
           e["attrs"].get("subfield"), e["attrs"].get("subfield_rank"), e["attrs"].get("h_index"), e["attrs"].get("note")] for e in es]
    缺项 = []
    for k, 名 in (("issuer", "发布方"), ("global_rank", "全球排名"), ("subfield_rank", "子领域排名")):
        n = sum(1 for e in es if e["attrs"].get(k) in (None, ""))
        if n: 缺项.append("荣誉榜单缺%s %d 条" % (名, n))
    return "## 五、荣誉榜单\n\n" + (表(["榜单", "年份", "发布方", "领域", "全球排名", "子领域", "子领域排名", "h指数", "备注"], 行) or "(无)\n") + 缺(缺项), es

def 节_项目(es, kinds):
    lv, st = _枚举(kinds, "projects", "level"), _枚举(kinds, "projects", "status")
    全 = len(es)
    主 = sorted([e for e in es if e["attrs"].get("group") == "hosted" and e["attrs"].get("level") in 精选口径["项目级别"]], key=_倒, reverse=True)
    行 = [[e["title"], lv.get(e["attrs"].get("level"), e["attrs"].get("level")), e["attrs"].get("source"), e["attrs"].get("project_no"),
           e["attrs"].get("amount"), e["attrs"].get("period"), st.get(e["attrs"].get("status"), e["attrs"].get("status")), e["attrs"].get("issuing_unit"), e["attrs"].get("x_rank")] for e in 主]
    缺项 = []
    for k, 名 in (("amount", "经费"), ("project_no", "编号"), ("period", "起止"), ("source", "来源"), ("issuing_unit", "下达单位")):
        n = sum(1 for e in 主 if e["attrs"].get(k) in (None, ""))
        if n: 缺项.append("项目缺%s %d 条" % (名, n))
    总 = sum(_数(e["attrs"].get("amount")) or 0 for e in 主)
    说 = "共 %d 项,经费合计 %s 万元(有经费数据的项相加)。\n\n" % (len(主), round(总, 2))
    口 = _口径行("主持的%s项目" % "/".join(lv.get(x, x) for x in 精选口径["项目级别"]), 全, "projects")
    return "## 六、主持项目\n\n" + 说 + (表(["项目", "级别", "来源", "编号", "经费(万元)", "起止", "状态", "下达单位", "本人排名"], 行) or "(无)\n") + "\n" + 口 + 缺(缺项), 主

def 节_专利(es, kinds):
    kt, st = _枚举(kinds, "patents", "kind_type"), _枚举(kinds, "patents", "status")
    全 = len(es)
    def 排名ok(a):
        r = a.get("my_rank")
        if isinstance(r, list): r = r[0] if r else None
        r = _数(r)
        return r is not None and r <= 精选口径["专利最大排名"]
    授 = sorted([e for e in es if e["attrs"].get("status") == "granted" and e["attrs"].get("kind_type") in 精选口径["专利类型"] and 排名ok(e["attrs"])], key=lambda e: str(e["attrs"].get("grade_date") or e["attrs"].get("grant_date") or ""), reverse=True)
    def 号(a):
        p = a.get("patent_no") or a.get("application_no")
        pn = a.get("publication_no")
        return p or (pn[-1] if isinstance(pn, list) and pn else pn)
    def 末(v): return v[-1] if isinstance(v, list) and v else v
    def 人(v): return "、".join(str(x) for x in v) if isinstance(v, list) else v
    行 = [[e["title"], kt.get(e["attrs"].get("kind_type"), e["attrs"].get("kind_type")), e["attrs"].get("patent_no"), e["attrs"].get("application_no"), 末(e["attrs"].get("publication_no")),
           e["attrs"].get("publication_date"), e["attrs"].get("grant_date"), 人(e["attrs"].get("inventors")), e["attrs"].get("my_rank")] for e in 授]
    缺项 = []
    for 名, 判 in (("专利号", lambda a: not a.get("patent_no")), ("申请号", lambda a: not a.get("application_no")), ("授权日", lambda a: not a.get("grant_date")), ("本人排名", lambda a: not a.get("my_rank"))):
        n = sum(1 for e in 授 if 判(e["attrs"]))
        if n: 缺项.append("授权专利缺%s %d 条" % (名, n))
    return "## 七、授权专利\n\n共 %d 项。\n\n" % len(授) + (表(["专利", "类型", "专利号", "申请号", "公开号", "公开日", "授权日", "发明人", "本人排名"], 行) or "(无)\n") + "\n" + _口径行("已授权的%s专利且本人排名≤%d" % ("/".join(kt.get(x, x) for x in 精选口径["专利类型"]), 精选口径["专利最大排名"]), 全, "patents") + 缺(缺项), 授

def _角色(a):
    r = a.get("role"); r = r if isinstance(r, list) else ([r] if r else [])
    return r

def 节_论文(es):
    池, 见 = [], set()
    for e in es:
        k = K.去重键(e)
        if k in 见: continue
        见.add(k); 池.append((k, e))
    def 代表(a): return bool(set(_角色(a)) & {"first", "corresponding"})
    一区 = [x for x in 池 if x[1]["attrs"].get("zone") == "zone1"]
    一作 = [x for x in 池 if "first" in _角色(x[1]["attrs"])]
    通讯 = [x for x in 池 if "corresponding" in _角色(x[1]["attrs"])]
    代 = [x for x in 池 if 代表(x[1]["attrs"])]
    代一区 = [x for x in 代 if x[1]["attrs"].get("zone") == "zone1"]
    代.sort(key=lambda x: (x[1]["attrs"].get("zone") != "zone1", -(_引用(x[1]["attrs"])[0] if _引用(x[1]["attrs"])[0] is not None else -1)))
    选 = 代[:代表作条数]
    行 = []
    for k, e in 选:
        a = e["attrs"]; c, 源 = _引用(a)
        角 = "/".join({"first": "一作", "corresponding": "通讯"}[r] for r in _角色(a) if r in ("first", "corresponding"))
        if a.get("x_is_co_first") in ("是", True): 角 += "(共一)"
        行.append([e["title"], a.get("journal"), _年(e), 区.get(a.get("zone"), a.get("zone")), 角,
                   ("%d(%s)" % (c, 源)) if c is not None else "", "有" if K.有要点卡(k) else "", a.get("doi")])
    总述 = "库内论文 %d 篇(去重后);其中一区 %d 篇,一作 %d 篇,通讯 %d 篇,一作/通讯 %d 篇,一作/通讯且一区 %d 篇。下表列一作/通讯论文,一区优先、按引用降序,前 %d 篇(共 %d 篇)。\n\n" % (
        len(池), len(一区), len(一作), len(通讯), len(代), len(代一区), len(选), len(代))
    缺项 = []
    for 名, 判 in (("谷歌引用(退用其他来源)", lambda a: _数(a.get("x_gs_citations")) is None and _数(a.get("citations")) is not None),
                   ("任何引用数", lambda a: _引用(a)[0] is None), ("分区", lambda a: a.get("zone") in (None, "", "none"))):
        n = sum(1 for k, e in 选 if 判(e["attrs"]))
        if n: 缺项.append("所列代表作中缺%s %d 篇" % (名, n))
    n卡 = sum(1 for k, e in 选 if not K.有要点卡(k))
    if n卡: 缺项.append("所列代表作中无要点卡 %d 篇" % n卡)
    总引 = sum(_数(e["attrs"].get("x_gs_citations")) or 0 for k, e in 池)
    return "## 八、代表作\n\n" + 总述 + (表(["论文", "期刊", "年", "分区", "角色", "引用(来源)", "要点卡", "DOI"], 行) or "(无)\n") + 缺(缺项), dict(总=len(池), 一区=len(一区), 一作=len(一作), 通讯=len(通讯), 代=len(代), 代一区=len(代一区), 谷歌总引=int(总引))

def 节_专著(es, kinds):
    es = sorted(es, key=_倒, reverse=True)
    行 = [[e["title"], e["attrs"].get("book_type"), e["attrs"].get("publisher"), e.get("date"), e["attrs"].get("edition"), e["attrs"].get("isbn") or e["attrs"].get("product_no"),
           e["attrs"].get("chapters"), e["attrs"].get("word_count")] for e in es]
    缺项 = []
    for k, 名 in (("publisher", "出版社"), ("isbn", "ISBN")):
        n = sum(1 for e in es if not e["attrs"].get(k))
        if n: 缺项.append("专著缺%s %d 条" % (名, n))
    return "## 九、专著\n\n" + (表(["书名", "类型", "出版社", "年", "版次", "ISBN/产品号", "本人章节", "字数(千字)"], 行) or "(无)\n") + 缺(缺项), es

def 档案经历(es, 键):
    """个人信息.json 没有时回退:profile 类 item=键 的条目 → 经历行(只留有值的列,按日期倒序)。"""
    条 = sorted([e for e in es if e["kind"] == "profile" and e["attrs"].get("item") == 键], key=_倒, reverse=True)
    行 = []
    for e in 条:
        a = e["attrs"]
        r = {"时间": e.get("date"), "标题": e.get("title"), "院校/单位": a.get("institution"), "学位": a.get("degree"), "专业": a.get("major"), "内容": a.get("content")}
        行.append({k: v for k, v in r.items() if v})
    return 行

任职类 = ("appointments", "editorial_boards", "society_membership")
任职列 = {"appointments": ("聘任职务", "position", "聘任单位", "issuer"), "editorial_boards": ("职务", "position", "出版方", "issuer"), "society_membership": ("会员类型", "member_type", "有效期", "valid_until")}

def 节_任职(conf, talk, kinds, info, es=()):
    有类 = {k["kind"] for k in kinds}
    角 = _枚举(kinds, "conferences", "role")
    out = "## 十、会议与学术任职\n\n"
    缺项 = []
    if "conferences" in 有类:
        c = sorted(conf, key=_倒, reverse=True)
        out += "### 会议(%d)\n\n" % len(c) + (表(["会议", "角色", "地点", "年"], [[e["title"], 角.get(e["attrs"].get("role"), e["attrs"].get("role")), e["attrs"].get("location"), e.get("date")] for e in c]) or "(无)\n") + "\n"
        n = sum(1 for e in c if not e["attrs"].get("role"))
        if n: 缺项.append("会议缺角色 %d 条" % n)
    if "talks" in 有类:
        t = sorted(talk, key=_倒, reverse=True)
        out += "### 学术报告(%d)\n\n" % len(t) + (表(["报告", "场合", "年"], [[e["title"], e["attrs"].get("venue"), e.get("date")] for e in t]) or "(无)\n") + "\n"
    有任职 = False
    标 = {k["kind"]: k.get("label") or k["kind"] for k in kinds}
    for 类 in 任职类:
        条 = sorted([e for e in es if e["kind"] == 类], key=_倒, reverse=True)
        if not 条: continue
        有任职 = True
        c1, k1, c2, k2 = 任职列[类]
        out += "### %s(%d)\n\n" % (标[类], len(条)) + 表([标[类], "日期", c1, c2], [[e["title"], e.get("date"), e["attrs"].get(k1), e["attrs"].get(k2)] for e in 条]) + "\n"
        for k, c in ((k1, c1), (k2, c2)):
            n = sum(1 for e in 条 if not e["attrs"].get(k))
            if n: 缺项.append("%s缺%s %d 条" % (标[类], c, n))
    if not 有任职: 缺项.append("库无学术任职类别(如学会/期刊任职),见简历与会议")
    return out.rstrip("\n") + "\n" + 缺(缺项)

def _短职称(s):
    s = re.split(r"[，,；;(（]", str(s or ""))[0].strip()
    return s

def 简介(姓名, info, 档案, 当前, 统计, 奖, 项目, 专利, 书, 荣誉, 限):
    f = info.get("字段") or {}
    g = lambda k: (f.get(k) or {}).get("值")
    句 = []   # (优先级, 文)
    职 = _格("，".join(str(当前[k]) for k in ("职务/职称", "职务", "职称", "单位/职责", "单位") if 当前 and 当前.get(k))) if 当前 else ""
    称 = _短职称(g("专业技术资格"))
    头 = 姓名 + ("，" + 职 if 职 else "") + ("，" + 称 if 称 and 称 not in 职 else "") + "。"
    句.append((0, 头))
    方向 = g("现从事专业") or g("三级学科") or g("二级学科") or g("一级学科")
    if 方向: 句.append((1, "研究方向为%s。" % 方向))
    if g("最高学历") or g("最高学位"): 句.append((6, "最高学历%s，学位%s。" % (g("最高学历") or "", g("最高学位") or "")))
    才 = [x.strip() for x in re.split(r"[；;]", g("省部级人才称号") or "") if x.strip()]
    if 才: 句.append((2, "入选%s。" % "、".join(才[:3 if 限 < 500 else 99])))
    if 项目:
        国 = sum(1 for e in 项目 if e["attrs"].get("level") == "national")
        总 = round(sum(_数(e["attrs"].get("amount")) or 0 for e in 项目), 2)
        s = "主持科研项目%d项" % len(项目) + ("，其中国家级%d项" % 国 if 国 else "") + ("，经费合计%s万元" % 总 if 总 else "")
        句.append((3, s + "。"))
    if 统计 and 统计["总"]:
        s = "发表论文%d篇，其中一区%d篇，一作/通讯%d篇（其中一区%d篇）" % (统计["总"], 统计["一区"], 统计["代"], 统计["代一区"])
        if 统计["谷歌总引"]: s += "，谷歌学术引用合计约%d次" % 统计["谷歌总引"]
        句.append((3, s + "。"))
    要 = [e for e in 奖 if (e["attrs"].get("group") or "teacher") == "teacher" and e["attrs"].get("level") in ("international", "national", "provincial")]
    if 要:
        名 = "、".join(list(dict.fromkeys(e["title"] for e in 要))[:3 if 限 < 500 else 8])
        句.append((4, "获%s等奖项%d项。" % (名, len(要)) if len(要) > 3 else "获%s。" % 名))
    if 专利: 句.append((5, "获授权专利%d项。" % len(专利)))
    if 书: 句.append((7, "参编著作教材%d部（%s）。" % (len(书), "、".join(e["title"] for e in 书[:3]))))
    if 荣誉: 句.append((6, "入选%s。" % "、".join(e["title"] for e in 荣誉[:3])))
    s2 = g("省部级奖项")
    if s2 and 限 >= 500: 句.append((7, "省部级奖项:%s。" % s2))
    if 限 >= 500 and g("简历"): 句.append((8, "简历:%s%s" % (g("简历"), "" if str(g("简历")).endswith("。") else "。")))
    用 = []
    当长 = 0
    for p, t in sorted(enumerate(句), key=lambda x: (x[1][0], x[0])):
        if 当长 + len(t[1]) <= 限: 用.append(p); 当长 += len(t[1])
    正 = "".join(句[p][1] for p in sorted(用))
    return 正


def 节_通用(es, kinds, 已用=()):
    """名单内类别各出一节:标题/日期/各字段(标签取类别定义,枚举转中文),含来源与来源链接;无条目的类别不出。"""
    out, 序 = "", 0
    for 类 in 通用类别:
        k = next((x for x in kinds if x["kind"] == 类), None)
        条 = sorted([e for e in es if e["kind"] == 类 and e["id"] not in 已用], key=_倒, reverse=True)
        if not k or not 条: continue
        序 += 1
        属 = k.get("attrs") or {}
        键 = sorted([a for a in 属 if a not in 通用省略键 and a != "date" and 属[a].get("type") != "file"], key=lambda a: 属[a].get("order") or 99)
        首 = (属.get("date") or {}).get("label") or "日期"
        def 值(e, a):
            v = e["attrs"].get(a); m = 属[a].get("values")
            if m: v = [m.get(x, x) for x in v] if isinstance(v, list) else m.get(v, v)
            return v
        头 = [k.get("label") or 类, 首] + [属[a].get("label") or a for a in 键]
        行 = [[e["title"], e.get("date")] + [值(e, a) for a in 键] for e in 条]
        缺项 = []
        for a in ("source_url",):
            n = sum(1 for e in 条 if not e["attrs"].get(a))
            if n and a in 属: 缺项.append("%s缺%s %d 条" % (k.get("label") or 类, 属[a].get("label") or a, n))
        out += "\n## 附%s、%s(%d %s)\n\n" % ("一二三四五六七八九"[序 - 1] if 序 <= 9 else 序, k.get("label") or 类, len(条), k.get("unit") or "条") + 表(头, 行) + 缺(缺项)
    return out

def 节_偏好(lid):
    """读 库目录/填表偏好.json 的 条目[].内容/id;无条目返回空串(整节不出)。"""
    try: 条 = json.loads(_读(L.libdir(lid) / "填表偏好.json").decode("utf-8") or "{}").get("条目") or []
    except (ValueError, AttributeError): return ""
    行 = []
    for t in 条:
        if not isinstance(t, dict): continue
        c = str(t.get("内容") or "").strip()
        if c: 行.append("- %s%s" % (c, "  [%s]" % t["id"] if t.get("id") else ""))
    if not 行: return ""
    return "\n## 十三、本人填表偏好\n\n" + "\n".join(行) + "\n\n(用户自己提的长期写法要求，写稿时遵守)\n"


# ---------- 总装 ----------
def 构建(lid):
    es = [e for e in L.entries_full(lid) if not e.get("secret") and not e.get("deleted")]
    kinds = L.kinds(lid)
    info, 档案 = 个人(lid), L.profile(lid)
    按 = lambda k: [e for e in es if e["kind"] == k]
    概信 = info
    教行, 工行 = 档案经历(es, "教育经历"), 档案经历(es, "工作经历")
    已用 = {e["id"] for e in es if e["kind"] == "profile" and e["attrs"].get("item") in ("教育经历", "工作经历")}
    if not info.get("工作经历") and 工行: 概信 = dict(info, 工作经历=工行)
    if not 概信:
        现 = sorted([e for e in 按("positions") if e["attrs"].get("status") == "current"], key=lambda e: str(e["attrs"].get("last_seen") or ""), reverse=True)
        if 现: 概信 = {"工作经历": [{"时间": "至今", "职务": e["attrs"].get("role"), "单位": e["attrs"].get("org")} for e in 现[:1]]}
    概, 姓名, 当前 = 节_概况(概信, 档案)
    教, _ = 节_经历(info if info.get("教育经历") else {"教育经历": 教行}, "教育经历", "二、教育经历", 0)
    工, _ = 节_经历(info if info.get("工作经历") else {"工作经历": 工行}, "工作经历", "三、工作经历", 0)
    奖节, 奖 = 节_奖项(按("awards"), kinds)
    荣节, 荣 = 节_荣誉(按("honors"))
    项节, 项 = 节_项目(按("projects"), kinds)
    专节, 专 = 节_专利(按("patents"), kinds)
    论节, 统 = 节_论文(按("papers"))
    书节, 书 = 节_专著(按("books"), kinds)
    待 = sum(1 for e in L.待核条目(lid, "papers") if not e.get("secret"))
    if 待: 论节 = 论节.rstrip("\n") + "\n\n%s(公开源补入、还没核过是不是本人;本节各数与表都不含)。\n" % L.待核话(待)
    任节 = 节_任职(按("conferences"), 按("talks"), kinds, info, es)
    简 = lambda 限: 简介(姓名, info, 档案, 当前, 统, 奖, 项, 专, 书, 荣, 限)
    s300, s1000 = 简(300), 简(1000)
    尾 = lambda s, n: "\n\n(%d 字;由库内事实按模板拼接，未用模型，无事实处不写)\n" % len(s)
    md = "# %s 素材包\n\n> 库:%s。由库内数据按模板生成，只读，不含证件/电话/邮箱/地址等个人敏感信息。各节末「缺失」列出库里没有的项。\n\n" % (姓名 or lid, lid)
    md += "\n".join([概, 教, 工, 奖节, 荣节, 项节, 专节, 论节, 书节, 任节]) + 节_通用(es, kinds, 已用 if (教行 and not info.get("教育经历")) or (工行 and not info.get("工作经历")) else ())
    md += "\n## 十一、简介(300字内)\n\n%s%s\n## 十二、简介(1000字内)\n\n%s%s" % (s300, 尾(s300, 300), s1000, 尾(s1000, 1000))
    md += 节_偏好(lid)
    # 兜底:任何敏感字段的值若意外出现在正文,隐去
    for k, v in (info.get("字段") or {}).items():
        if 敏感键.search(k) and k not in 个人白名单 and isinstance(v, dict):
            val = str(v.get("值") or "").strip()
            if len(val) >= 6: md = md.replace(val, "【已隐去】")
    return md

def 生成(lid, 刷新=False):
    t0 = time.time()
    if not L.exists(lid): raise ValueError("库不存在: " + str(lid))
    fp = 指纹(lid)[:16]
    目 = 缓存目录(); f = 目 / ("%s-%s.md" % (lid, fp))
    if f.exists() and not 刷新:
        md = f.read_text(encoding="utf-8")
        return md, {"大小": len(md.encode()), "耗时": round(time.time() - t0, 3), "命中缓存": True, "指纹": fp}
    md = 构建(lid)
    目.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp%d" % os.getpid()); tmp.write_text(md, encoding="utf-8"); os.replace(tmp, f)
    旧 = re.compile(r"^%s-[0-9a-f]{16}\.md$" % re.escape(lid))
    for p in 目.iterdir():
        if p != f and 旧.match(p.name):
            try: p.unlink()
            except OSError: pass
    return md, {"大小": len(md.encode()), "耗时": round(time.time() - t0, 3), "命中缓存": False, "指纹": fp}

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="按库生成 Markdown 素材包(只读库)")
    ap.add_argument("lid"); ap.add_argument("--刷新", action="store_true"); ap.add_argument("--出", default="")
    a = ap.parse_args()
    md, m = 生成(a.lid, a.刷新)
    if a.出: Path(a.出).write_text(md, encoding="utf-8")
    else: sys.stdout.write(md)
    print(json.dumps(m, ensure_ascii=False), file=sys.stderr)
