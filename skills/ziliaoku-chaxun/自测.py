#!/usr/bin/env python3
"""资料库技能薄壳离线自测:临时库(假条目)+临时配置,走 设库(只读)→查→清单→填Word(md、docx)→只读拒写→库里没有的类别写待补;
不碰真库、不联网、不发东西。打印 JSON,ok=true 才算过;失败写哪一步。用法: python3 自测.py"""
import json, os, re, subprocess, sys, tempfile
from pathlib import Path
Z = str(Path(__file__).resolve().parent / '资料库.py')   # 自测.py 放在 ziliaoku-chaxun 目录里
DOCPY = os.path.expanduser(os.environ.get('DOC_READ_PY') or sys.executable)
步 = []
def 败(名, why): print(json.dumps({'ok': False, 'failed_step': 名, 'error': str(why)[:300], 'passed': 步}, ensure_ascii=False)); sys.exit(1)
def 跑(env, *a):
    p = subprocess.run([sys.executable, '-B', Z] + list(a), capture_output=True, text=True, env=env, timeout=300)
    return p.returncode, p.stdout + p.stderr
with tempfile.TemporaryDirectory(prefix='zlk自测-') as td:
    td = Path(td); lib = td / 'lib' / 'zt'; lib.mkdir(parents=True)
    root = Path(os.environ.get('ZLK_HOME') or Path.home() / '.ziliaoku')
    ks = json.loads((root / json.loads((root / '.zlk-locations.json').read_text(encoding='utf-8'))['资料库'] / '引擎/快照/查询导出_类别.json').read_text(encoding='utf-8'))   # 引擎自带的类别快照
    ks = [k for k in ks if k['kind'] in ('papers', 'patents')]
    (lib / '类别.json').write_text(json.dumps(ks, ensure_ascii=False), encoding='utf-8')
    (lib / '档案.json').write_text(json.dumps({'name': '自测老师'}, ensure_ascii=False), encoding='utf-8')
    es = [{'id': 'paper-t%d' % i, 'kind': 'papers', 'title': '自测论文%d' % i, 'date': '2026' if i < 3 else '2025', 'attrs': {'journal': '自测期刊', 'zone': 'zone1' if i % 2 else 'zone2'}, 'source': {'by': 'check'}, 'secret': False} for i in range(5)]
    es += [{'id': 'patent-t1', 'kind': 'patents', 'title': '自测专利', 'date': '2026-03-01', 'attrs': {'patent_no': 'ZL2026000001.0', 'status': 'granted'}, 'source': {'by': 'check'}, 'secret': False}]
    (lib / '条目.jsonl').write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in es), encoding='utf-8')
    env = dict(os.environ, LIB_ROOT=str(td / 'lib'), ZLK_CONFIG=str(td / 'cfg' / '配置.json'), LIB_PUBLISH='0')
    env.pop('MB_VAULT', None)
    rc, o = 跑(env, '设库', 'zt', '--只读', '是')
    if rc or '只读' not in o: 败('1 设库只读', o)
    步.append('1 设库只读')
    rc, o = 跑(env, '查', '论文', 'date=2026')
    if rc or '共 3 篇' not in o: 败('2 查(2026 应 3 篇)', o)
    步.append('2 查')
    rc, o = 跑(env, '清单', '专利')
    if rc or 'ZL2026000001.0' not in o or '共 1 条' not in o: 败('3 清单', o)
    步.append('3 清单')
    md = td / '总结模板.md'
    md.write_text('今年论文 {{数:论文:date=2026}} 篇。\n\n{{列表:论文:date=2026&zone=zone1}}\n\n| 序号 | 专利名称 | 专利号 | 影响因子 |\n|---|---|---|---|\n| {{表:专利:}} | | | |\n\n兼职:{{列表:学术兼职:}}\n', encoding='utf-8')
    rc, o = 跑(env, '填Word', str(md))
    out = md.with_name('总结(初版).md')
    if rc or not out.exists(): 败('4 填md', o)
    t = out.read_text(encoding='utf-8')
    if '今年论文 3 篇' not in t or t.count('自测论文') != 1 or '| 1 | 自测专利 | ZL2026000001.0 |  |' not in t or '库里没有这一类,待补' not in t or '影响因子' not in o: 败('4 填md 内容', t + o)
    步.append('4 填md(数、列表、表、缺列留空、缺类待补)')
    if os.path.exists(DOCPY):
        dx = td / '总结模板.docx'
        subprocess.run([DOCPY, '-c', 'import docx,sys\nd=docx.Document();d.add_paragraph("论文 {{数:论文:date=2026}} 篇");d.add_paragraph("{{列表:论文:date=2026}}")\nt=d.add_table(rows=2,cols=3);[setattr(t.rows[0].cells[i],"text",h) for i,h in enumerate(["序号","专利名称","专利号"])];t.rows[1].cells[0].text="{{表:专利:}}";d.save(sys.argv[1])', str(dx)], check=True)
        rc, o = 跑(env, '填Word', str(dx))
        ox = dx.with_name('总结(初版).docx')
        if rc or not ox.exists(): 败('5 填docx', o)
        r = subprocess.run([DOCPY, '-c', 'import docx,sys\nd=docx.Document(sys.argv[1]);print("\\n".join(p.text for p in d.paragraphs));print([[c.text for c in r.cells] for r in d.tables[0].rows])', str(ox)], capture_output=True, text=True).stdout
        if '论文 3 篇' not in r or r.count('自测论文') != 3 or "['1', '自测专利', 'ZL2026000001.0']" not in r: 败('5 填docx 内容', r)
        步.append('5 填docx')
    rc, o = 跑(env, '入库', '-', '--类别', 'papers', '--标题', 'x')
    if rc == 0 or '只读' not in o: 败('6 只读库拒写', o)
    步.append('6 只读拒写')
    if (lib / '条目.jsonl').read_text(encoding='utf-8').count('\n') != len(es): 败('7 库未被改', '条目数变了')
    步.append('7 库未被改')
print(json.dumps({'ok': True, 'passed': 步, 'note': '临时库+临时配置,不碰真库、不联网'}, ensure_ascii=False))
