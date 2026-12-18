# ziliaoku-skills · 科研资料库技能(WorkBuddy 等认 SKILL.md 的助手可用)

给老师/科研人员在**自己电脑上**建一个个人科研资料库(论文、专利、项目、奖项……),让 AI 助手能:

| 技能 | 能做什么 |
|---|---|
| `ziliaoku-jianku` 建库 | 按姓名+单位找同名候选 → 你认人 → 建库;建空库 |
| `ziliaoku-ruku` 入库 | 单份材料入库;扔一个压缩包,AI 识别后列清单,**你点头才入库** |
| `ziliaoku-chaxun` 查询 | 按类别/年份/角色数条数、列清单、导出 Excel、取证明原件 |
| `ziliaoku-tianbiao` 填表 | 拿一份 Word/Markdown 模板,把 `{{数:论文:date=2025}}` `{{列表:…}}` `{{表:…}}` 按库填好 |

库、文件都在你自己的机器上(缺省 `~/.ziliaoku/libs`),不上传、不发布网页、不发消息。

## 装法
```sh
./install.sh            # 引擎 → ~/.ziliaoku;技能 → ~/.workbuddy/skills/ziliaoku-*
# 想装别处:ZLK_HOME=... SKILLS_DIR=... ./install.sh
```
需要:Linux/macOS、Python ≥3.9、`pip install openpyxl python-docx pypinyin`、node ≥18(查询用)。
可选:`pdftotext`(poppler,入库读 PDF 首页)、`tesseract`+`pdftoppm`(扫描件证件判定)。
Windows 未测(用了 `fcntl`,要 WSL)。

装完自测(不联网、临时库):
```sh
python3 ~/.workbuddy/skills/ziliaoku-chaxun/自测.py     # 应打印 "ok": true,共 7 步
```

## 第一次用
```sh
Z=~/.workbuddy/skills/ziliaoku-chaxun/资料库.py
python3 $Z 建空库 mine 张老师 某某大学      # 空库,不上网
python3 $Z 设库 mine
python3 $Z 入库 /绝对路径/某证书.pdf --类别 awards --标题 "…" --日期 2025
python3 $Z 查 奖项
python3 $Z 填Word 模板.docx --出 填好.docx
```
在 WorkBuddy 里直接对话即可,技能会自己调这些命令;每个技能的 `SKILL.md` 写了助手该怎么走流程。

## 你要自备什么(都是可选,按功能)
| 功能 | 要什么 | 怎么给 |
|---|---|---|
| 压缩包批量入库(AI 识别材料) | 一个 **Anthropic `/v1/messages` 兼容**的模型接口 | 环境变量 `ZLK_LLM_BASE`、`ZLK_LLM_KEY`;模型名 `BATCH_TEXT_MODEL`、`BATCH_VISION_MODEL`(**默认值是作者自己网关的名字,务必改成你接口上有的**) |
| 按姓名建库(找论文) | OpenAlex 免费密钥 | `OPENALEX_API_KEY`(openalex.org/settings/api 免费领;不带则同网段共用很小的每日额度,会 401) |
| 文件存放 | 无,缺省存本机 `~/.ziliaoku/libs/_files` | 想放自己的对象存储:`OSS_PY` 指向一个提供 `get_bucket()`(oss2 Bucket 接口)的文件;`ZLK_FILE_BASE` 设文件链接前缀 |

## 别人装了能跑到哪一步(作者在干净 HOME、无自家后端的环境实测)
**已实测能跑:** 自测 7 步;建空库、设库、目录、查、清单、导出 Excel、填 Markdown、入库单个文件(落本机文件夹)、批量入库的任务创建/进度(不认的扩展名会被跳过并如实写原因)、按姓名**找候选**(走公开的 OpenAlex)。

**没验证到底 / 可能跑不了(如实写):**
- **按姓名建库**(`建库`):找候选能用;取论文那步在作者测试时被 OpenAlex 返回 401(无密钥的共享日额度用完),**没有带密钥完整跑通过**。
- **建库里「补全原文」**(给论文找 PDF、转 Markdown、查期刊分区、核署名)和 **Google Scholar 同步**:原实现调作者自家工具(`zlk-ext 外部下载器/转MD/署名/摘要/分区`、外部服务的 gs_cli),**开源包里没有这些**,等于不可用,会失败或跳过。库里论文题录仍能入,只是没有原文和分区。
- **批量入库的 AI 识别**:需要你的模型接口;**没有真调过模型**(作者测试时只验到「文件被跳过」这一路)。
- **证件判定**:只读文件名与文本规则;扫描件需 tesseract,**没测**。含身份证等的文件会判私有、不进公开链接,但本包本来就不对外发布。
- Word 填表(`.docx`)自测通过;复杂模板没广泛测。
- **审阅链接**(让用户手机批注)**不在本包里**,它依赖作者自家服务器,另说。
- 个人信息表、证件加密、网页发布、微信身份认证等原系统功能已删除(`身份.py` 是单用户桩)。

## 目录
```
install.sh   LICENSE   README.md
skills/ziliaoku-{jianku,ruku,chaxun,tianbiao}/   SKILL.md + 资料库.py(四份相同的薄壳)
engine/资料库/{引擎,查库,入库,批量入库,新建资料库,个人信息(桩),服务/fields}   engine/文档底层(解压)
```
## 安全提醒
技能让 AI 助手读你的材料。批量入库会把材料文字/截图发给**你配置的**模型接口;不想外发就别用批量入库。
