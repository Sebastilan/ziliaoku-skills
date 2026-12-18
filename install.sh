#!/bin/sh
# 把引擎装到 ~/.ziliaoku,四个技能装到 WorkBuddy(或任何认 SKILL.md 的助手)的技能目录。可重复运行。
# 环境变量: ZLK_HOME(引擎装哪,缺省 ~/.ziliaoku)  SKILLS_DIR(技能装哪,缺省 ~/.workbuddy/skills)
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
ZLK_HOME="${ZLK_HOME:-$HOME/.ziliaoku}"
SKILLS_DIR="${SKILLS_DIR:-$HOME/.workbuddy/skills}"
mkdir -p "$ZLK_HOME/libs/_模板" "$SKILLS_DIR"
rm -rf "$ZLK_HOME/engine"; cp -r "$HERE/engine" "$ZLK_HOME/engine"
cp "$HERE/.zlk-locations.json" "$ZLK_HOME/.zlk-locations.json"
cp "$HERE/engine/资料库/引擎/快照/查询导出_类别.json" "$ZLK_HOME/libs/_模板/类别.json"
for k in chaxun jianku ruku tianbiao; do
  rm -rf "$SKILLS_DIR/ziliaoku-$k"; cp -r "$HERE/skills/ziliaoku-$k" "$SKILLS_DIR/ziliaoku-$k"
done
python3 - <<PY
import importlib.util, sys
miss = [m for m in ("openpyxl", "docx", "pypinyin") if importlib.util.find_spec(m) is None]
if miss: print("还缺 Python 包:", " ".join(miss), "→ pip install openpyxl python-docx pypinyin")
PY
command -v node >/dev/null || echo "还缺 node(查询要用,>=18)"
command -v pdftotext >/dev/null || echo "建议装 poppler-utils(入库时读 PDF 首页)"
echo "装好了:引擎 $ZLK_HOME,技能 $SKILLS_DIR/ziliaoku-*。下一步见 README.md「第一次用」。"
