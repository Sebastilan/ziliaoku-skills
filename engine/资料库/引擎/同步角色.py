#!/usr/bin/env python3
"""同步角色:论文的一作/通讯标记(x_is_first_author / x_is_corresponding)→ 条目 role 列表(first/corresponding),src=derived。
派生前先补缺的通讯标记:通讯名单已抽到、x_is_corresponding 空的,按姓名变体+单位佐证派通讯(与署名顺序无关;一作/位次这里不派,署名表顺序可能错)。
只增不减:派生为真且 role 缺 → 新增/补第二角色;派生为假而 role 有 → 冲突只报不动;x__prov.role.src=manual、通讯判定 error(待人工)、标记未判(None)一律不写。
经 库.save 记修改日志。默认试算;--写 才落盘。用法: 同步角色.py [--库 id ...] [--写] """
import argparse, datetime, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import 库 as L

默认库 = []
序 = ['first', 'corresponding']
_键 = {'first': 'x_is_first_author', 'corresponding': 'x_is_corresponding'}

def _布(v):
    if isinstance(v, bool): return v
    if isinstance(v, str): return {'true': True, 'yes': True, '是': True, 'false': False, 'no': False, '否': False}.get(v.strip().lower())
    return None

def _现(attrs):
    r = attrs.get('role')
    return [x for x in r if isinstance(x, str)] if isinstance(r, list) else ([r] if isinstance(r, str) and r else [])

def 目标(attrs):
    """→ (新role列表|None, 状态)。状态: 新增/补/一致/冲突/manual/待人工/未判。新role=None 表示不写。"""
    attrs = attrs or {}
    现 = _现(attrs)
    src = ((attrs.get('x__prov') or {}).get('role') or {}).get('src')
    if src in ('manual', '人工'): return None, 'manual'
    派 = {r: _布(attrs.get(_键[r])) for r in 序}
    待 = attrs.get('x_corresp_status') == 'error' and 派['corresponding'] is not True
    冲 = [r for r in 序 if 派[r] is False and r in 现]
    if 冲: return None, '冲突'
    缺 = [r for r in 序 if 派[r] is True and r not in 现]
    if 缺:
        return [r for r in 序 if r in 现 or r in 缺] + [x for x in 现 if x not in 序], ('补' if 现 else '新增')
    if 待: return None, '待人工'
    if all(v is None for v in 派.values()): return None, '未判'
    return None, '一致'

def 应用(条目, 记录=None):
    a = 条目.get('attrs')
    if not isinstance(a, dict): return False
    新, 状 = 目标(a)
    if 记录 is not None: 记录.append({'条目': 条目.get('id'), '标题': (条目.get('title') or '')[:60], '状态': 状, '旧': _现(a), '新': 新})
    if 新 is None: return False
    a['role'] = 新
    a.setdefault('x__prov', {})['role'] = {'src': 'derived', 'at': str(datetime.date.today()),
        'ev': '由 x_is_first_author=%r x_is_corresponding=%r 派生' % (a.get(_键['first']), a.get(_键['corresponding']))}
    return True

def 补通讯(条目, 变体, 常用=None, 条目们=None):
    """x_is_corresponding 空且通讯名单已抽到 → 派它(src=derived)。返回写了没有。
    名单是模型推断的(llm_infer)、通讯判定 error、人工 prov、判不了(缩写无单位佐证)、派出假而 role 已标通讯 → 不写。"""
    a = 条目.get('attrs')
    if not isinstance(a, dict) or a.get('x_is_corresponding') not in (None, '') or not a.get('x_corresponding_authors_extracted'):
        return False
    pv = a.get('x__prov') or {}
    源 = lambda *ks: next(((pv[k] or {}).get('src') for k in ks if isinstance(pv.get(k), dict)), None)
    if (源('is_corresponding', 'x_is_corresponding') in ('manual', '人工') or a.get('x_corresp_status') == 'error'
            or 源('corresponding_authors_extracted', 'x_corresponding_authors_extracted') == 'llm_infer'):
        return False
    import 补全原文 as B, 论文池匹配 as M
    通 = M.匹配本人(条目, 变体, 常用=常用, 条目们=条目们)['通讯']
    if 通 is None or (not 通 and 'corresponding' in _现(a)):
        return False
    a['x_is_corresponding'] = B._布尔形态(条目们 or [], 'is_corresponding', 通)
    a.setdefault('x__prov', {})['is_corresponding'] = {'src': 'derived', 'at': str(datetime.date.today()),
        'ev': '通讯名单 %s 对姓名变体(缩写须单位佐证)' % '、'.join(map(str, a['x_corresponding_authors_extracted']))}
    return True

def _算(lib, es):
    记, 补 = [], []
    变体 = L.profile(lib).get('姓名变体') or []
    常用 = None
    if 变体:
        import 补全原文 as B
        常用 = B.常用单位(es, 变体)
    for e in es:
        if e.get('kind') == 'papers' and not e.get('deleted'):
            if 变体 and 补通讯(e, 变体, 常用, es): 补.append(e.get('id'))
            应用(e, 记)
    计 = {}
    for r in 记: 计[r['状态']] = 计.get(r['状态'], 0) + 1
    return {'库': lib, '篇数': len(记), '补通讯': len(补), '补通讯条目': 补, '新增': 计.get('新增', 0), '改动': 计.get('补', 0), '冲突': 计.get('冲突', 0),
            '待人工': 计.get('待人工', 0), '未判': 计.get('未判', 0), '人工不动': 计.get('manual', 0), '一致': 计.get('一致', 0),
            '明细': [r for r in 记 if r['状态'] in ('新增', '补', '冲突', '待人工')]}

def 试算(lib):
    """只读:对库内副本应用,返回各状态篇数与明细(不落盘)。"""
    import copy
    return _算(lib, copy.deepcopy(L.entries(lib)))

def 回填(lib):
    """对库内全部论文应用并一次 库.save;返回试算结构 + 已写篇数。"""
    with L.locked(lib):
        es = L.entries(lib)
        res = _算(lib, es)
        n = res['新增'] + res['改动']
        if n or res['补通讯']: L.save(lib, es, who='角色回填', note='role 派生回填 新增%d 补%d 补通讯标记%d' % (res['新增'], res['改动'], res['补通讯']))
    res['已写'] = n
    return res

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--库', nargs='*', default=默认库); ap.add_argument('--写', action='store_true')
    ar = ap.parse_args()
    print('| 库 | 论文 | 补通讯标记 | role新增 | 补第二角色 | 冲突(不动) | 待人工 | 未判 | manual | 一致 |\n|---|---|---|---|---|---|---|---|---|---|')
    for lib in ar.库:
        r = 回填(lib) if ar.写 else 试算(lib)
        print('| %s | %d | %d | %d | %d | %d | %d | %d | %d | %d |' % (lib, r['篇数'], r['补通讯'], r['新增'], r['改动'], r['冲突'], r['待人工'], r['未判'], r['人工不动'], r['一致']))
        for d in r['明细']:
            if d['状态'] == '冲突': print('  冲突 %s %s role=%s' % (d['条目'], d['标题'], d['旧']))
    print('(已写入)' if ar.写 else '(试算,未写;--写 落盘)')

if __name__ == '__main__': main()
