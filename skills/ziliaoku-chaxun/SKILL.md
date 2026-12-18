---
name: 资料库查询
description: 用户问到自己(或他资料库里那位老师)的论文、专利、奖项、项目、专著有多少、有哪些、某年的、一作通讯的、几区的,要一张清单或 Excel,要看某篇原文、某项证书原件时加载。资料库在这台电脑本地,数字只能从这里查,不许凭记忆或上网凑。
summary: 查本机资料库:数条数、出完整清单、导 Excel、取原文和证明原件
description_en: Load whenever the user asks about papers, patents, awards, projects in their local research-record library (counts, lists, Excel export, full text, certificates). Numbers must come from this tool only.
disable: false
---

# 资料库查询(自用版)

命令都是 `python3 ~/.workbuddy/skills/ziliaoku-chaxun/资料库.py <子命令> …`(下面简写 `资料库.py`)。库默认用本机配置里那个,任一命令加 `--库 <库id>` 换库;`资料库.py 库` 看有哪些库。

## 先看库里有什么
`资料库.py 目录` —— 列出类别(论文 papers、专利 patents、项目 projects、奖项 awards、专著 books…)、每类能按什么筛、条件代码。条件不会写时先跑它。

## 常用
- 数条数:`资料库.py 查 论文 "date=2026"`;一作或通讯:`"date=2026&role=first,corresponding"`;1 区:`"zone=zone1"`;近五年:`"date=2022..2026"`。
  专利分两种「今年」:今年申请 `date=2026`,今年授权 `grant_date=2026`,两个都报,别混。
- 完整清单(全部条目,不截断):`资料库.py 清单 专利 "grant_date=2026"`,可加 `--列 标题,专利号,状态`。
- 导 Excel:`资料库.py 导出 奖项 "date=2022..2026"`,文件落当前目录,交给用户。
- 写材料要概况:`资料库.py 素材包`;挑代表作:`资料库.py 摘要 "zone=zone1&role=first" --最多 20`;某篇原文:`资料库.py 原文 <编号或DOI>`。
- 要证书、证明原件:`资料库.py 证明 <编号|专利号|标题>`,原件落当前目录,打开给用户看。编号是清单、查询结果行首那串(如 paper-xxx)。

## 规矩
1. **数字、条目只从命令输出来**,原样转述;输出里「另有 N 篇没有标注/无法判断/待核」必须一起说,不许略。
2. 查到 0 或报「这个库没有某类」:如实说库里没有,**不许上网找、不许换相近类别凑、不许编**。
3. 结果里的「核对链接」原样给用户,方便他自己点开核对。
4. 本技能只读,不改库;要入库用「资料库入库」技能。
