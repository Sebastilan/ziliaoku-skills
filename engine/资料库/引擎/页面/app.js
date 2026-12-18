// 通用库页面:只认 类别说明(kinds.json)+ 条目(entries.jsonl)。没有任何类别专用代码。
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let KINDS = [], ENTRIES = [], WHO = {}, PENDING = {};   // PENDING:{类别kind: 待核条数}
// 类别可见性:哪个类别有数据才显示哪个(标签、筛选都只为有数据的出);全空时只给一句引导
const 可见类别 = (kinds, entries) => (kinds || []).filter(k => entries.some(e => e.kind === k.kind));
const 空库引导 = '还没有内容,把论文/专利/证书发给助手,或上传压缩包';
let ui = {panel: false, more: false, open: null, full: {}};
// 仅供截图测试:?ui=panel,more,open  (open=展开列表第一条)
const T = (new URLSearchParams(location.search).get('ui') || '').split(',');
ui.panel = T.includes('panel') ? 'filter' : T.includes('disp') ? 'disp' : false; ui.more = T.includes('more');

// ---------- 链接 ----------
function parseHash() {
  const h = location.hash.replace(/^#\/?/, ''), [path, qs = ''] = h.split('?');
  const [kind, id] = path.split('/');
  const params = new URLSearchParams(qs);
  return {kind: kind || (KINDS[0] && KINDS[0].kind), id, params};
}
function setHash(kind, params, id) {
  const qs = params.toString().replace(/%2C/gi, ',');
  location.hash = '#/' + kind + (id ? '/' + id : '') + (qs ? '?' + qs : '');
}

// ---------- 筛选:来自共用模块 查询/筛选.js(页面与微信查询同一份) ----------
const {yearOf, rangeOf, valOf, fileList, hayOf, match, unsupported} = Lib;
const searchHint = spec => '搜索标题' + Object.keys(spec.attrs).filter(k => spec.attrs[k].search).map(k => '、' + spec.attrs[k].label).join('') + '…';
function sorted(list, params) {
  const s = params.get('sort') || '-date', desc = s.startsWith('-'), k = s.replace(/^-/, '');
  const g = e => k === 'title' ? e.title : k === 'date' ? yearOf(e.date) ?? -1 : Number(e.attrs[k] ?? -1);
  return [...list].sort((x, y) => (g(x) > g(y) ? 1 : g(x) < g(y) ? -1 : 0) * (desc ? -1 : 1));
}

// 分段属性(a.bucket):数值按段筛选,快捷标签/面板/筛选条按枚举渲染;显示与编辑表单仍按数字。段表优先取共用 Lib.BUCKETS
const BUCKET_DEF = {rank: {'1': '第1', '2': '第2', '3': '第3', '4+': '第4及以后', none: '未标注'}};
const enumVals = a => a.bucket ? ((typeof Lib !== 'undefined' && Lib.BUCKETS || BUCKET_DEF)[a.bucket] || {}) : (a.values || {});
const isEnumish = a => a.type === 'enum' || a.type === 'enum[]' || !!a.bucket;

// ---------- 显示 ----------
function show(spec, k, e) {
  const a = spec.attrs[k], v = valOf(e, k);
  if (v == null || v === '' || (Array.isArray(v) && !v.length)) return '';
  if (a.type === 'enum') return (a.values || {})[v] || v;
  if (a.type === 'enum[]') return v.map(x => (a.values || {})[x] || x).join('、');
  if (a.type === 'date') return /^\d{4}$/.test(v) ? v + ' 年' : v;
  if (a.type === 'people' || a.type === 'ids' || a.type === 'dates') return (Array.isArray(v) ? v : [v]).join('、');
  return a.fmt ? a.fmt.replace('{}', v) : String(v);
}
const chipLabel = (spec, k, v) => {
  const a = spec.attrs[k]; if (k === 'q') return '搜索:' + v;
  if (k === 'fund') return '基金号:' + v;
  if (isEnumish(a)) return a.label + ':' + v.split(',').map(x => enumVals(a)[x] || x).join('/');
  if (a.type === 'file') return a.label + ':' + (v === 'yes' ? '有' : '无');
  if (a.type === 'date') return a.label + ':' + v.replace('..', ' – ');
  return a.label + ':' + v;
};
function fileBtns(url, n = '') { const u = esc(url); return `<a class="lnk" href="${u}" data-act="pv" data-u="${u}" data-t="预览">预览${n}</a><a class="lnk" href="${u}" download>下载${n}</a>`; }
// 三方评价:报告入口仅 tpe_positive>0 显示(文件与属性值不删);已评价=tpe_state≠未评价,无 tpe_state 时以 tpe_date/tpe_citing 有值判
const tpeHide = (k, e) => k === 'tpe_report' && !(Number((e.attrs || {}).tpe_positive) > 0);
function tpeNote(k, e) {
  const t = e.attrs || {}; if (k !== 'tpe_positive' || Number(t.tpe_positive) > 0) return '';
  const has = x => x != null && x !== '', done = has(t.tpe_state) ? t.tpe_state !== '未评价' : (has(t.tpe_date) || has(t.tpe_citing));
  return done ? `<div class="d"><span></span>已评价,暂无正面评价(大佬施引${esc(String(has(t.tpe_expert) ? t.tpe_expert : 0))}位,多为背景性引用)</div>` : '';
}
// 引用行(10-22 资料库 p8):citations/tpe_citing 合成一句;发布时 x_ 被剥,来源靠公开字段 cit_src,编辑服务里仍可读 x_
const hasV = x => x != null && x !== '', CITE = ['citations', 'tpe_citing'];
function citeText(spec, e) {
  const a = e.attrs || {}; if (!spec.attrs.citations) return '';
  const n = hasV(a.x_gs_citations) ? a.x_gs_citations : a.citations; if (!hasV(n)) return '';
  return ((e.cit_src || a.x_cit_src) === '非谷歌' ? `引用 ${n}(非谷歌来源)` : `谷歌引用 ${n}`) + (hasV(a.tpe_citing) ? `,已获取施引 ${a.tpe_citing}` : '');
}
const safeUrl = u => /^https?:\/\//i.test(String(u).trim());
const urlLink = u => safeUrl(u) ? `<a class="lnk" style="margin:0" href="${esc(String(u).trim())}" target="_blank" rel="noopener noreferrer">${esc(u)}</a>` : esc(u);
const citeField = (spec, e) => { const c = citeText(spec, e); return c ? `<div class="d"><span>引用</span>${esc(c)}</div>` : ''; };
function field(spec, k, e) {
  if (tpeHide(k, e) || (CITE.includes(k) && citeText(spec, e))) return '';
  const a = spec.attrs[k], v = valOf(e, k); if (v == null || v === '') return '';
  let body;
  if (a.type === 'file') body = fileList(v).map((u, n, all) => fileBtns(u, all.length > 1 ? ' ' + (n + 1) : '')).join('');
  else if (a.type === 'longtext') { const f = ui.full[e.id + k]; body = `<div class="lt ${f ? 'full' : ''}">${esc(v)}</div><a class="lnk" data-act="lt" data-k="${e.id + k}">${f ? '收起' : '展开'}</a>`; }
  else if (a.type === 'id' && k === 'project_no' && Lib.fundSplit && KINDS.some(x => x.kind === 'papers')) body = Lib.fundSplit(v).map(c => `<a class="lnk fund" style="margin:0 8px 0 0" data-act="fund" data-c="${esc(c)}" title="筛出挂此基金号的论文">${esc(c)}</a>`).join('') || esc(v);
  else if (a.type === 'id' && k === 'doi') body = `<a class="lnk" style="margin:0" href="https://doi.org/${esc(v)}" target="_blank" rel="noopener">${esc(v)}</a>`;
  else if ((a.type === 'url' || k === 'source_url') && safeUrl(v)) body = urlLink(v);
  else if (k === 'also_sources' && Array.isArray(v)) body = v.map(urlLink).join('<br>');
  else body = esc(show(spec, k, e));
  return `<div class="d"><span>${esc(a.label)}</span>${body}</div>` + tpeNote(k, e);
}
// 用户勾选:哪些属性出现在小字行(存浏览器里,按类别分开)。默认=类别说明里 show:sub
const prefKey = kind => 'lib.show.' + kind;
function prefOf(spec) { try { return JSON.parse(localStorage.getItem(prefKey(spec.kind)) || 'null'); } catch (e) { return null; } }
const isFile = (spec, k) => spec.attrs[k].type === 'file', isLong = (spec, k) => spec.attrs[k].type === 'longtext';
const byOrder = (spec, ks, d) => ks.sort((x, y) => (spec.attrs[x].order || d) - (spec.attrs[y].order || d));
function shownSub(spec) {          // 小字行里的文字属性
  const on = prefOf(spec), ks = Object.keys(spec.attrs).filter(k => !isFile(spec, k) && !isLong(spec, k));
  const set = new Set(on || ks.filter(k => spec.attrs[k].show === 'sub'));
  return byOrder(spec, ks.filter(k => set.has(k)), 50);
}
function filesShown(spec) {        // 行内文件胶囊:默认 show:file;用户勾选后覆盖(首页等默认不出现)
  const on = prefOf(spec), ks = Object.keys(spec.attrs).filter(k => isFile(spec, k));
  const set = new Set(on || ks.filter(k => spec.attrs[k].show === 'file'));
  return byOrder(spec, ks.filter(k => set.has(k)), 50);
}
// 展开区 = 凡是没显示在行里的属性(长文本、没勾的文字、没勾的文件)
const keysOf = (spec, pos) => pos === 'sub' ? shownSub(spec) :
  byOrder(spec, Object.keys(spec.attrs).filter(k => !shownSub(spec).includes(k) && !filesShown(spec).includes(k)), 99);
function subLine(spec, e) {        // 小字行:勾选的文字属性 + 引用行(有引用行时不再单列 citations/tpe_citing)
  const c = citeText(spec, e);
  return keysOf(spec, 'sub').filter(k => !(c && CITE.includes(k))).map(k => show(spec, k, e)).filter(Boolean).concat(c ? [c] : []).map(esc).join(' · ');
}

const IC = {eye: '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/><circle cx="12" cy="12" r="3"/></svg>',
  down: '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12m0 0l-5-5m5 5l5-5M4 21h16"/></svg>'};
// 行内文件入口:每个 file 类型且有值的属性一组(预览+下载);没有文件就不显示
function rowFiles(spec, e) {
  return filesShown(spec).filter(k => !tpeHide(k, e) && fileList(e.attrs[k]).length).map(k => {
    const fs = fileList(e.attrs[k]), L = esc(spec.attrs[k].label);
    return fs.map((url, n) => {
      const u = esc(url), l = L + (fs.length > 1 ? ' ' + (n + 1) : '');
      return `<span class="fc f-${k}"><a class="fp" href="${u}" data-act="pv" data-u="${u}" data-t="${esc(e.title)}" title="预览${l}"><b>${l}</b></a><a class="fd" href="${u}" download title="下载${l}" aria-label="下载${l}">${IC.down}</a></span>`;
    }).join('');
  }).join('');
}
// 无数据的筛选不出现:该类别所有条目这一属性都为空就隐藏(已带这个条件的链接例外,免得条件看不见);有数据后自动出现
const unsureNote = (spec, all, params) => [...params].filter(([k]) => spec.attrs[k] && spec.attrs[k].type === 'date').map(([k, v]) => { const n = all.filter(e => match(e, spec, params, k) && Lib.dateState(valOf(e, k), v) === 'unsure').length; return n ? ` <span title="日期只记到年(或月),区间边界落在其内,无法判断,未计入" style="color:#b60">另有 ${n} ${esc(spec.unit)}日期只到年,无法判断是否在区间内</span>` : ''; }).join('');
// 待核条目不进列表和任何计数,只在列表头单列固定总数(不随筛选变)
const 分出待核 = es => { const 实 = [], 待核 = {}; for (const e of es) { if (e.deleted) continue; if (e.待核) 待核[e.kind] = (待核[e.kind] || 0) + 1; else 实.push(e); } return {实, 待核}; };
const pendingNote = (spec, n) => n ? ` <span style="color:#b60">另有 ${n} ${esc(spec.unit)}待核未计入</span>` : '';
const hasData = (spec, entries, k, params) => params.has(k) || entries.some(e => { const v = spec.attrs[k].type === 'date' ? e.date : (e.attrs || {})[k]; return Array.isArray(v) ? v.some(x => x !== '' && x != null) : v !== '' && v != null && v !== false; });
// 快捷筛选:每个 main 级的枚举直接摆成可点的小标签,第一屏就看得见;日期用下拉
function quickHtml(spec, entries, params) {
  const groups = Object.keys(spec.attrs).filter(k => spec.attrs[k].filter === 'main' && hasData(spec, entries, k, params)).map(k => {
    const a = spec.attrs[k], cur = params.get(k) || '';
    if (isEnumish(a)) {
      const on = cur ? cur.split(',') : [];
      return `<div class="qg"><i>${esc(a.label)}</i>` + Object.entries(enumVals(a)).map(([v, l]) => `<button class="qp ${on.includes(v) ? 'on' : ''}" data-act="qp" data-k="${k}" data-v="${v}">${esc(l)}</button>`).join('') + '</div>';
    }
    if (a.type === 'date') {
      const [f, t] = cur ? (cur.includes('..') ? cur.split('..') : [cur, cur]) : ['', ''], inp = (w, v) => `<input class="qs" size="9" maxlength="10" placeholder="${w === 'from' ? '起 2022-10' : '止 2026-10'}" data-date="${w}" data-k="${k}" value="${esc(v)}">`;
      return `<div class="qg"><i>${esc(a.label)}</i>${inp('from', f)}<i>–</i>${inp('to', t)}</div>`;
    }
    return '';
  }).join('');
  return groups ? `<div class="quick">${groups}</div>` : '';
}

// ---------- 渲染 ----------
function panelHtml(spec, entries, params) {
  const ctl = k => {
    const a = spec.attrs[k], cur = params.get(k) || '';
    let c = '';
    if (isEnumish(a)) {
      const on = cur ? cur.split(',') : [];
      c = '<div class="opts">' + Object.entries(enumVals(a)).map(([v, l]) => `<label><input type="checkbox" data-k="${k}" data-v="${v}" ${on.includes(v) ? 'checked' : ''}>${esc(l)}</label>`).join('') + '</div>';
    } else if (a.type === 'date') {
      const [f, t] = cur ? (cur.includes('..') ? cur.split('..') : [cur, cur]) : ['', ''], inp = (w, v) => `<input size="10" maxlength="10" placeholder="${w === 'from' ? '起 如 2022-10' : '止 如 2026-10'}" data-date="${w}" data-k="${k}" value="${esc(v)}">`;
      c = `<div class="row2">${inp('from', f)}至${inp('to', t)}</div><div style="font-size:12px;color:#888">可写 2022、2022-10 或 2022-10-05;含端点</div>`;
    } else if (a.type === 'number') {
      c = `<div class="row2">不少于 <input type="number" min="0" style="width:90px" data-num="${k}" value="${esc(cur.replace('..', ''))}"></div>`;
    } else if (a.type === 'file') {
      c = `<select data-k="${k}" data-tri="1"><option value="">全部</option><option value="yes" ${cur === 'yes' ? 'selected' : ''}>有</option><option value="no" ${cur === 'no' ? 'selected' : ''}>无</option></select>`;
    } else if (a.type === 'text' || a.type === 'url') {
      c = `<input type="search" data-txt="${k}" value="${esc(cur)}" placeholder="包含…" style="padding:6px 8px;border:1px solid var(--bd);border-radius:8px;width:100%">`;
    }
    return `<div class="fg"><label>${esc(a.label)}</label>${c}</div>`;
  };
  const by = lvl => Object.keys(spec.attrs).filter(k => spec.attrs[k].filter === lvl && hasData(spec, entries, k, params));
  const mores = by('more');
  const disp = Object.keys(spec.attrs).filter(k => !isLong(spec, k)), on = new Set([...shownSub(spec), ...filesShown(spec)]);
  const dispHtml = `<div class="fg disp"><label>列表里显示哪些信息</label><div class="opts">${disp.map(k => `<label><input type="checkbox" data-disp="${k}" ${on.has(k) ? 'checked' : ''}>${esc(spec.attrs[k].label)}</label>`).join('')}</div><button class="moreb" data-act="dispreset">恢复默认</button></div>`;
  return `<div class="sec sec-f"><div class="sec-t">筛选</div>` + by('main').map(ctl).join('') + (mores.length ? `<button class="moreb" data-act="more">${ui.more ? '收起更多筛选' : '更多筛选 ▾'}</button><div class="more" ${ui.more ? '' : 'hidden'}>${mores.map(ctl).join('')}</div>` : '') + `</div><div class="sec sec-d"><div class="sec-t">显示</div>${dispHtml}</div>`;
}

function render() {
  const oldPanel = document.querySelector('.panel'), keepTop = oldPanel ? oldPanel.scrollTop : 0;
  _render();
  const np = document.querySelector('.panel'); if (np && keepTop) np.scrollTop = keepTop;
  /* 不再锁 body 滚动:部分手机内置浏览器会因此把固定定位的弹层算偏 */
}
function _render() {
  const {kind, id, params} = parseHash(), spec = KINDS.find(k => k.kind === kind);
  const focusQ = document.activeElement && document.activeElement.id === 'q';
  if (!KINDS.length) { $('#app').innerHTML = `<div class="wrap"><div class="top"><div class="who"><b>${esc(WHO.name || '资料库')}</b><span>${esc(WHO.org || '')}</span></div></div><div class="empty">${空库引导}</div></div>`; return; }
  if (!spec) { $('#app').innerHTML = '<div class="wrap"><div class="empty">没有这个类别:' + esc(kind) + '</div></div>'; return; }
  const all = ENTRIES.filter(e => e.kind === kind);
  const tabs = KINDS.map(k => `<button class="tab ${k.kind === kind ? 'on' : ''}" data-act="tab" data-k="${k.kind}">${esc(k.label)}<i>${ENTRIES.filter(e => e.kind === k.kind).length}</i></button>`).join('');
  const head = `<div class="who"><b>${esc(WHO.name || '资料库')}</b><span>${esc(WHO.org || '')}</span></div><div class="tabs">${tabs}</div>`;
  if (id) {
    const e = all.find(x => x.id === id);
    const body = e ? `<div class="page"><h2>${esc(e.title)}</h2><div class="sub" style="white-space:normal">${subLine(spec, e)}</div><div class="detail">${citeField(spec, e)}${keysOf(spec, 'detail').concat(Object.keys(spec.attrs).filter(k => spec.attrs[k].type === 'file')).map(k => field(spec, k, e)).join('')}<div class="d"><span>编号</span>${esc(e.id)}</div><div class="d"><span>来源</span>${esc(e.source.by)} · ${esc(e.source.at)}</div><div class="acts"><a class="lnk" style="margin:0" data-act="copy">复制本条链接</a>${editActs(spec, e)}</div></div></div>` : '<div class="empty">没有这一条</div>';
    $('#app').innerHTML = `<div class="wrap"><div class="top">${head}</div><button class="back" data-act="back" data-k="${kind}">← 返回${esc(spec.label)}列表</button>${body}</div>`;
    return;
  }
  const hit = sorted(all.filter(e => match(e, spec, params)), params);
  const nf = [...params].filter(([k]) => k !== 'sort').length, bad = unsupported(spec, params);
  const chips = [...params].filter(([k]) => k !== 'sort').map(([k, v]) => `<span class="chip">${esc(chipLabel(spec, k, v))}<button data-act="rm" data-k="${k}">×</button></span>`).join('') + (nf > 1 ? '<span class="chip clear" data-act="clear">清空</span>' : '');
  const rows = hit.map(e => {
    const sub = subLine(spec, e);
    const open = ui.open === e.id || (T.includes('open') && ui.open === null && e === hit[0]);
    const fl = rowFiles(spec, e);
    return `<div class="item" data-act="open" data-id="${e.id}"><div class="t">${esc(e.title)}</div><div class="sub"><span class="st">${sub}</span>${fl ? `<span class="fcs" data-act="stop">${fl}</span>` : ''}</div>` +
      (open ? `<div class="detail" data-act="stop">${citeField(spec, e)}${keysOf(spec, 'detail').map(k => field(spec, k, e)).join('')}<div class="acts"><a class="lnk" style="margin:0" data-act="page" data-id="${e.id}">打开单条页</a><a class="lnk" data-act="copyitem" data-id="${e.id}">复制本条链接</a>${editActs(spec, e)}</div></div>` : '') + '</div>';
  }).join('');
  const sort = params.get('sort') || '-date';
  const so = [['-date', '最新在前'], ['date', '最早在前'], ...(['x_gs_citations', 'citations'].filter(c => spec.attrs[c]).slice(0, 1).map(c => ['-' + c, '谷歌引用数最多'])), ['title', '标题']].map(([v, l]) => `<option value="${v}" ${v === sort ? 'selected' : ''}>${l}</option>`).join('');
  $('#app').innerHTML = `<div class="wrap"><div class="top">${head}<div class="bar"><input id="q" type="search" placeholder="${esc(searchHint(spec))}" value="${esc(params.get('q') || '')}"><button class="btn fb" data-act="panel" data-p="filter" aria-label="筛选"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:4px"><path d="M3 5h18l-7 8v6l-4 2v-8z"/></svg>筛选${nf ? `<b>${nf}</b>` : ''}</button><button class="btn fb" data-act="panel" data-p="disp" aria-label="显示"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" style="vertical-align:-2px;margin-right:4px"><path d="M4 6h16M4 12h16M4 18h10"/></svg>显示</button></div>${chips ? `<div class="chips">${chips}</div>` : ''}${bad.length ? `<div class="warn">不支持的筛选项:${bad.map(esc).join('、')}(已忽略前先提醒,不会悄悄丢掉)</div>` : ''}</div>
  <div class="mask ${ui.panel ? 'on' : ''}" data-act="panel"></div><div class="layout"><div class="panel p-${ui.panel || 'filter'} ${ui.panel ? 'open' : ''}"><div class="sheet-h"><b>${ui.panel === 'disp' ? '显示' : '筛选'}</b><span>${ui.panel === 'disp' ? '选择列表里露出哪些信息' : '共 ' + hit.length + ' ' + esc(spec.unit)}</span><button class="btn" data-act="panel">完成</button></div>${panelHtml(spec, all, params)}<div class="sheet-f">${ui.panel === 'disp' ? `<button class="btn" data-act="dispreset">恢复默认</button><button class="btn pri" data-act="panel">完成</button>` : `<button class="btn" data-act="clear">清空条件</button><button class="btn pri" data-act="panel">查看 ${hit.length} ${esc(spec.unit)}</button>`}</div></div><div><div class="meta"><span>共 <b>${hit.length}</b> ${esc(spec.unit)}${hit.length !== all.length ? `(全部 ${all.length})` : ''}${unsureNote(spec, all, params)}${pendingNote(spec, PENDING[kind])}</span><span><select data-act="sort">${so}</select><a class="lnk" data-act="copy">复制当前链接</a></span></div><div class="list">${rows || '<div class="empty">没有符合条件的条目</div>'}</div></div></div></div>`;
  if (focusQ) { const q = $('#q'); q.focus(); q.setSelectionRange(q.value.length, q.value.length); }
}

// ---------- 交互 ----------
function toast(t) { const d = document.createElement('div'); d.className = 'toast'; d.textContent = t; document.body.appendChild(d); setTimeout(() => d.remove(), 1500); }
function copy(t) { (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(() => toast('已复制链接'), () => prompt('复制链接', t)); }
// 预览:OSS 默认域名强制下载,App 内置浏览器也不会内嵌显示 PDF。所以在页内弹查看器:图片直接显示,PDF 用 pdf.js 画。
let _pdfjs = null;
function loadPdfjs() {
  if (_pdfjs) return _pdfjs;
  const L = window.__DATA.libs;
  _pdfjs = (async () => {
    const txt = await (await fetch(L.pdf)).text();
    await new Promise((ok, no) => { const s = document.createElement('script'); s.src = URL.createObjectURL(new Blob([txt], {type: 'text/javascript'})); s.onload = ok; s.onerror = no; document.head.appendChild(s); });
    const wt = await (await fetch(L.worker)).text();
    pdfjsLib.GlobalWorkerOptions.workerSrc = URL.createObjectURL(new Blob([wt], {type: 'text/javascript'}));
    return pdfjsLib;
  })();
  _pdfjs.catch(() => { _pdfjs = null; });
  return _pdfjs;
}
// 表格预览:xlsx/csv 用 SheetJS(经 libs.xlsx 按需加载);前 TBL_MAX 行限显,>TBL_BIG 回退下载;docx/pptx/xls 明确提示。
const TBL_MAX = 2000, TBL_BIG = 10 * 1024 * 1024;
const extOf = x => { const m = /\.([a-z0-9]+)$/i.exec(String(x || '').split(/[?#]/)[0].trim()); return m ? m[1].toLowerCase() : ''; };
const KNOWN = /^(xlsx|csv|docx|doc|pptx|ppt|xls|pdf)$/;
const fileExt = (url, title) => KNOWN.test(extOf(url)) ? extOf(url) : (KNOWN.test(extOf(title)) ? extOf(title) : '');
const NOPV = {docx: 'Word 文档(docx)暂不支持页内预览,请用下载', doc: 'Word 文档(doc)暂不支持页内预览,请用下载', pptx: 'PowerPoint(pptx)暂不支持页内预览,请用下载', ppt: 'PowerPoint(ppt)暂不支持页内预览,请用下载', xls: '旧版 Excel(xls)暂不支持页内预览,请用下载,或另存为 xlsx'};
let _xlsx = null;
function loadXlsx() {
  if (_xlsx) return _xlsx;
  const u = (window.__DATA.libs || {}).xlsx; if (!u) return Promise.reject(new Error('表格组件不可用'));
  _xlsx = (async () => {
    const txt = await (await fetch(u)).text();
    await new Promise((ok, no) => { const s = document.createElement('script'); s.src = URL.createObjectURL(new Blob([txt], {type: 'text/javascript'})); s.onload = ok; s.onerror = no; document.head.appendChild(s); });
    return window.XLSX;
  })();
  _xlsx.catch(() => { _xlsx = null; });
  return _xlsx;
}
// 纯函数:工作簿 -> [{name, rows(<=max 行), total, cut}];空行尾去掉,单元格转字符串
function tableData(wb, X, max) {
  max = max || TBL_MAX;
  return wb.SheetNames.map(name => {
    const all = X.utils.sheet_to_json(wb.Sheets[name], {header: 1, raw: false, defval: '', blankrows: false});
    const rows = all.slice(0, max).map(r => r.map(c => c == null ? '' : String(c)));
    return {name, rows, total: all.length, cut: all.length > max};
  });
}
function tableHtml(t) {
  const w = Math.max(1, ...t.rows.map(r => r.length)), cell = (r, i) => esc(r[i] == null ? '' : r[i]);
  const head = t.rows[0] || [], body = t.rows.slice(1);
  const th = Array.from({length: w}, (_, i) => `<th>${cell(head, i)}</th>`).join('');
  const tr = body.map(r => '<tr>' + Array.from({length: w}, (_, i) => `<td>${cell(r, i)}</td>`).join('') + '</tr>').join('');
  return `<table><thead><tr>${th}</tr></thead><tbody>${tr}</tbody></table>`;
}
function tableView(vb, tabs) {
  if (!tabs.length) { vb.innerHTML = '<div class="vmsg">表格是空的</div>'; return; }
  vb.innerHTML = `<div class="vx"><div class="vxt"></div><div class="vxs"></div><div class="vxn"></div></div>`;
  const bar = vb.querySelector('.vxt'), sc = vb.querySelector('.vxs'), nt = vb.querySelector('.vxn');
  const show = i => {
    [...bar.children].forEach((b, j) => b.classList.toggle('on', i === j));
    const t = tabs[i]; sc.innerHTML = t.rows.length ? tableHtml(t) : '<div class="vmsg">这个工作表是空的</div>'; sc.scrollTop = 0; sc.scrollLeft = 0;
    nt.textContent = t.cut ? `共 ${t.total} 行,仅显示前 ${t.rows.length} 行,完整内容请下载` : `共 ${t.total} 行`;
  };
  tabs.forEach((t, i) => { const b = document.createElement('button'); b.textContent = t.name; b.onclick = () => show(i); bar.appendChild(b); });
  if (tabs.length < 2) bar.style.display = 'none';
  show(0);
}
function closeViewer() { const v = document.getElementById('viewer'); if (v) v.remove(); document.body.classList.remove('lock2'); }
async function preview(url, title) {
  closeViewer();
  const v = document.createElement('div'); v.id = 'viewer';
  v.innerHTML = `<div class="vh"><b>${esc(title || '预览')}</b><a class="lnk" href="${esc(url)}" download>下载</a><button class="btn" data-act="vclose">关闭</button></div><div class="vb"><div class="vmsg">正在加载…</div></div>`;
  document.body.appendChild(v); document.body.classList.add('lock2');
  const vb = v.querySelector('.vb'), msg = v.querySelector('.vmsg');
  try {
    const ext = fileExt(url, title);
    if (NOPV[ext]) { msg.textContent = NOPV[ext]; return; }
    const isTbl = ext === 'xlsx' || ext === 'csv';
    if (isTbl) {
      const hd = await fetch(url, {method: 'HEAD'}).catch(() => null), len = hd && hd.ok ? +hd.headers.get('content-length') : 0;
      if (len > TBL_BIG) { msg.textContent = `文件较大(${(len / 1048576).toFixed(1)}MB),不在页内预览,请用下载`; return; }
    }
    const r = await fetch(url); if (!r.ok) throw new Error('HTTP ' + r.status);
    const blob = await r.blob(), type = blob.type || '';
    if (isTbl) {
      if (blob.size > TBL_BIG) { msg.textContent = `文件较大(${(blob.size / 1048576).toFixed(1)}MB),不在页内预览,请用下载`; return; }
      msg.textContent = '正在加载表格组件…'; const X = await loadXlsx();
      msg.textContent = '正在解析…';
      const wb = X.read(await blob.arrayBuffer(), {type: 'array'});
      tableView(vb, tableData(wb, X, TBL_MAX)); return;
    }
    if (type.startsWith('image/')) { const u = URL.createObjectURL(blob); vb.innerHTML = `<img class="vimg" src="${u}">`; return; }
    if (type === 'application/pdf' || /\.pdf(\?|$)/i.test(url)) {
      msg.textContent = '正在加载阅读组件…'; const lib = await loadPdfjs();
      msg.textContent = '正在解析…';
      const doc = await lib.getDocument({data: new Uint8Array(await blob.arrayBuffer())}).promise;
      vb.innerHTML = ''; const w = Math.min(vb.clientWidth - 16, 900), dpr = Math.min(window.devicePixelRatio || 1, 2);
      const first = await doc.getPage(1), s1 = w / first.getViewport({scale: 1}).width;
      const io = new IntersectionObserver(es => es.forEach(en => { if (en.isIntersecting && !en.target.dataset.done) { en.target.dataset.done = 1; draw(en.target); } }), {root: vb, rootMargin: '600px 0px'});
      async function draw(box) {
        const pg = await doc.getPage(+box.dataset.n), vp = pg.getViewport({scale: s1 * dpr}), c = document.createElement('canvas');
        c.width = vp.width; c.height = vp.height; c.style.width = (vp.width / dpr) + 'px'; c.style.height = (vp.height / dpr) + 'px';
        await pg.render({canvasContext: c.getContext('2d'), viewport: vp}).promise; box.innerHTML = ''; box.appendChild(c);
      }
      for (let n = 1; n <= doc.numPages; n++) {
        const box = document.createElement('div'); box.className = 'vpg'; box.dataset.n = n;
        box.style.width = w + 'px'; box.style.height = Math.round(w * first.getViewport({scale: 1}).height / first.getViewport({scale: 1}).width) + 'px'; vb.appendChild(box); io.observe(box);
      }
      return;
    }
    msg.textContent = '这种文件不支持预览,请用下载';
  } catch (e) { msg.textContent = '预览失败(' + (e.message || e) + '),请改用下载'; }
}
const itemUrl = (kind, id) => location.href.split('#')[0] + '#/' + kind + '/' + id;
function mut(fn) { const {kind, params} = parseHash(); fn(params); setHash(kind, params); }

document.addEventListener('click', ev => {
  const t = ev.target.closest('[data-act]'); if (!t) return;
  const act = t.dataset.act, {kind, params} = parseHash();
  if (act === 'pv') { ev.preventDefault(); ev.stopPropagation(); return preview(t.dataset.u, t.dataset.t); }
  if (act === 'vclose') return closeViewer();
  if (act === 'stop') return;
  if (act === 'tab') { ui.open = null; location.hash = '#/' + t.dataset.k; }
  else if (act === 'panel') { const p = t.dataset.p; ui.panel = (p && ui.panel !== p) ? p : false; render(); }
  else if (act === 'dispreset') { localStorage.removeItem(prefKey(kind)); render(); }
  else if (act === 'more') { ui.more = !ui.more; render(); }
  else if (act === 'open') { ui.open = ui.open === t.dataset.id ? null : t.dataset.id; render(); }
  else if (act === 'lt') { ui.full[t.dataset.k] = !ui.full[t.dataset.k]; render(); }
  else if (act === 'qp') mut(p => { const k = t.dataset.k, v = t.dataset.v, st = new Set((p.get(k) || '').split(',').filter(Boolean)); st.has(v) ? st.delete(v) : st.add(v); st.size ? p.set(k, [...st].join(',')) : p.delete(k); });
  else if (act === 'rm') mut(p => p.delete(t.dataset.k));
  else if (act === 'clear') { const s = params.get('sort'); mut(p => { [...p.keys()].forEach(k => p.delete(k)); if (s) p.set('sort', s); }); }
  else if (act === 'copy') copy(location.href);
  else if (act === 'copyitem') copy(itemUrl(kind, t.dataset.id));
  else if (act === 'page') setHash(kind, new URLSearchParams(), t.dataset.id);
  else if (act === 'back') { location.hash = '#/' + t.dataset.k; }
  else if (act === 'fund') { ui.open = null; setHash('papers', new URLSearchParams({fund: t.dataset.c})); }
  else if (act === 'edit') openEdit(t.dataset.id);
  else if (act === 'hist') openHist(t.dataset.id);
  else if (act === 'upl') pickUpload(t.dataset.id);
  else if (act === 'unupl') undoUpload(t.dataset.id);
  else if (act === 'del') delEntry(t.dataset.id);
  else if (act === 'prf') pickProof(t.dataset.id);
  else if (act === 'trash') openTrash();
  else if (act === 'rest') restoreEntry(t.dataset.id);
  else if (act === 'dsave') saveEdit();
  else if (act === 'dclose') closeDlg();
  else if (act === 'undo') undoRev(t.dataset.id, t.dataset.rev);
});
document.addEventListener('change', ev => {
  const t = ev.target;
  if (t.dataset.disp) { const {kind} = parseHash(), spec = KINDS.find(k => k.kind === kind), cur = new Set([...shownSub(spec), ...filesShown(spec)]); t.checked ? cur.add(t.dataset.disp) : cur.delete(t.dataset.disp); localStorage.setItem(prefKey(kind), JSON.stringify([...cur])); return render(); }
  if (t.dataset.act === 'sort') return mut(p => p.set('sort', t.value));
  if (t.type === 'checkbox' && t.dataset.k) {
    return mut(p => { const k = t.dataset.k, s = new Set((p.get(k) || '').split(',').filter(Boolean)); t.checked ? s.add(t.dataset.v) : s.delete(t.dataset.v); s.size ? p.set(k, [...s].join(',')) : p.delete(k); });
  }
  if (t.dataset.date) return mut(p => {
    const k = t.dataset.k, [f, to] = (p.get(k) || '..').split('..'), nf = t.dataset.date === 'from' ? t.value : f, nt = t.dataset.date === 'to' ? t.value : to;
    const okD = x => !x || /^\d{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?)?$/.test(x);
    if (!okD(nf.trim()) || !okD(nt.trim())) { alert('日期写法:2022、2022-10 或 2022-10-05'); return; }
    nf.trim() || nt.trim() ? p.set(k, nf.trim() + '..' + nt.trim()) : p.delete(k);
  });
  if (t.dataset.tri) return mut(p => t.value ? p.set(t.dataset.k, t.value) : p.delete(t.dataset.k));
  if (t.dataset.num) return mut(p => t.value ? p.set(t.dataset.num, t.value + '..') : p.delete(t.dataset.num));
  if (t.dataset.txt) return mut(p => t.value ? p.set(t.dataset.txt, t.value) : p.delete(t.dataset.txt));
});
let tm; document.addEventListener('input', ev => {
  if (ev.target.id !== 'q') return; clearTimeout(tm);
  tm = setTimeout(() => mut(p => ev.target.value ? p.set('q', ev.target.value) : p.delete('q')), 250);
});
// ---------- 手动编辑 / 历史撤销 / 上传原文(接口:/api/lib/<库>/ ,由编辑服务提供;地址取 __DATA.api,没有就不出入口) ----------
const TOKEN = () => new URLSearchParams(location.search).get('t') || '';   // 不要令牌,拿到页面链接即可改;保留此函数只为兼容老的带 ?t= 链接
const API = () => { const b = (window.__DATA && window.__DATA.api) || new URLSearchParams(location.search).get('api') || ''; return b && b.replace(/\/?$/, '/'); };
async function api(path, opt) {
  try { const o = Object.assign({}, opt); o.headers = Object.assign({}, o.headers, {'X-Edit-Token': TOKEN()}); const r = await fetch(API() + path, o), j = await r.json().catch(() => null); return j || {ok: false, error: '服务返回异常(HTTP ' + r.status + ')'}; }
  catch (e) { return {ok: false, error: '连不上编辑服务,请稍后再试'}; }
}
const post = (path, body) => api(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
const errText = j => j.conflict ? '这条刚被别人改过,请关闭后刷新页面再改(你的修改没有保存)' : (j.error || j.msg || j.message || '失败');
const hasFulltext = spec => spec.attrs.fulltext && spec.attrs.fulltext.type === 'file';
let ROLE = '';   // 由 whoami 取;viewer(只读)不出任何编辑入口
function editActs(spec, e) {
  if (!API() || ROLE === 'viewer') return '';
  return `<a class="lnk" data-act="edit" data-id="${e.id}">编辑</a><a class="lnk" data-act="hist" data-id="${e.id}">历史</a>` +
    (hasFulltext(spec) && !fileList(e.attrs.fulltext).length ? `<a class="lnk" data-act="upl" data-id="${e.id}">上传原文</a>` : '') +
    (byUser(e) ? `<a class="lnk" data-act="unupl" data-id="${e.id}">撤销上传</a>` : '') +
    (proofAttr(spec) ? `<a class="lnk" data-act="prf" data-id="${e.id}">上传/替换证明</a>` : '') +
    `<a class="lnk" data-act="del" data-id="${e.id}">删除</a>`;
}
const proofAttr = spec => Object.keys(spec.attrs).find(k => isFile(spec, k) && k !== 'fulltext');
const byUser = e => e.__byUser || e.user_upload === true;
const specOf = e => KINDS.find(k => k.kind === e.kind);
const entryOf = id => ENTRIES.find(x => x.id === id);
const LIST_T = new Set(['people', 'ids', 'dates']);
// 表单值 ⇄ 条目值:同一函数两头用,"是否改动"才可靠
function toForm(t, v) {
  if (t === 'enum[]' || LIST_T.has(t)) return v == null || v === '' ? [] : Array.isArray(v) ? v.map(String) : (t === 'enum[]' ? [String(v)] : String(v).split(/[、,，;；\n]+/).map(x => x.trim()).filter(Boolean));
  if (t === 'number') return v == null || v === '' ? null : Number(v);
  return v == null ? '' : String(v);
}
const fv = (e, k) => k === 'title' ? e.title : valOf(e, k);
function editKeys(spec) { return byOrder(spec, Object.keys(spec.attrs).filter(k => !isFile(spec, k)), 99); }
function openDlg(title, body, foot) {
  closeDlg();
  const d = document.createElement('div'); d.id = 'dlg';
  d.innerHTML = `<div class="dmask" data-act="dclose"></div><div class="dbox"><div class="dh"><b>${esc(title)}</b><button class="btn" data-act="dclose">关闭</button></div><div class="db">${body}</div>${foot ? `<div class="df">${foot}</div>` : ''}</div>`;
  document.body.appendChild(d); document.body.classList.add('lock2'); return d;
}
function closeDlg() { const d = $('#dlg'); if (d) d.remove(); document.body.classList.remove('lock2'); editing = null; }
let editing = null;
function inputFor(spec, k, e) {
  const a = spec.attrs[k], t = a.type, cur = toForm(t, fv(e, k)), id = ' data-f="' + k + '" data-t="' + t + '"';
  if (t === 'longtext') return `<textarea rows="5"${id}>${esc(cur)}</textarea>`;
  if (t === 'number') return `<input type="number" step="any"${id} value="${cur ?? ''}">`;
  if (t === 'enum') return `<select${id}><option value="">(空)</option>${Object.entries(a.values || {}).map(([v, l]) => `<option value="${esc(v)}" ${v === cur ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
  if (t === 'enum[]') return `<div class="opts"${id}>${Object.entries(a.values || {}).map(([v, l]) => `<label><input type="checkbox" value="${esc(v)}" ${cur.includes(v) ? 'checked' : ''}>${esc(l)}</label>`).join('')}</div>`;
  if (LIST_T.has(t)) return `<input type="text"${id} value="${esc(cur.join('、'))}" placeholder="多个用顿号或逗号隔开">`;
  return `<input type="text"${id} value="${esc(cur)}">`;
}
function readForm(spec, box) {
  const out = {};
  box.querySelectorAll('[data-f]').forEach(el => {
    const k = el.dataset.f, t = el.dataset.t;
    out[k] = t === 'enum[]' ? [...el.querySelectorAll('input:checked')].map(x => x.value)
      : LIST_T.has(t) ? toForm(t, el.value) : t === 'number' ? toForm(t, el.value.trim()) : (t === 'text' || t === 'url' || t === 'longtext' || t === 'id' || t === 'date' || t === 'enum') ? el.value.trim() : el.value;
  });
  return out;
}
async function openEdit(id) {
  const e = entryOf(id), spec = e && specOf(e); if (!e) return;
  const base = {title: {label: '标题', type: 'text'}, date: {label: spec.attrs.date ? spec.attrs.date.label : '日期', type: 'date'}};
  // 标题、日期是条目自带字段;其余是类别说明里的全部属性(文件类走上传,不在这里改)
  const tmp = {kind: spec.kind, attrs: {title: base.title, ...(spec.attrs.date ? {} : {date: base.date}), ...spec.attrs}};
  const keys = ['title', ...(spec.attrs.date ? [] : ['date']), ...editKeys(spec)];
  const rows = keys.map(k => `<div class="fr"><label>${esc(tmp.attrs[k].label)}</label>${inputFor(tmp, k, e)}</div>`).join('');
  const d = openDlg('编辑:' + e.title, `<div class="dmsg" id="dmsg">正在读取版本…</div>${rows}<div class="note">只提交你改过的项;保存后可在「历史」里撤销。文件(证明、原文)请用「上传原文」或联系管理员。</div>`,
    `<button class="btn" data-act="dclose">取消</button><button class="btn pri" data-act="dsave" id="dsave" disabled>保存</button>`);
  editing = {id, spec: tmp, keys, rev: e.rev ?? 0};
  const sc = await api('schema?id=' + encodeURIComponent(id));
  if (!editing || editing.id !== id) return;
  const m = $('#dmsg');
  if (sc && sc.ok !== false) { editing.rev = sc.rev ?? sc.基rev ?? sc['当前rev'] ?? editing.rev; m.remove(); $('#dsave').disabled = false; }
  else m.textContent = errText(sc);
}
// 把服务回的条目并回页面里的那条(文件地址是页面签名过的,不覆盖)
function applyEntry(e, spec, c, changed) {
  Object.keys(changed || {}).forEach(k => { if (k === 'title' || k === 'date') e[k] = changed[k]; else e.attrs[k] = changed[k]; });
  if (c) {
    if (c.title != null) e.title = c.title; if (c.date != null) e.date = c.date;
    Object.keys(c.attrs || {}).forEach(k => { if (!k.startsWith('x_') && spec.attrs[k] && !isFile(spec, k)) e.attrs[k] = c.attrs[k]; });
    if (c.source) e.source = c.source; if (c.deleted) e.deleted = true;
  }
}
async function saveEdit() {
  if (!editing) return;
  const {id, spec, keys, rev} = editing, e = entryOf(id), box = $('#dlg .db'), now = readForm(spec, box), changed = {};
  keys.forEach(k => { const t = spec.attrs[k].type; if (JSON.stringify(now[k]) !== JSON.stringify(toForm(t, fv(e, k)))) changed[k] = now[k]; });
  if (!Object.keys(changed).length) return toast('没有改动');
  if ('title' in changed && !changed.title) return toast('标题不能为空');
  const b = $('#dsave'); b.disabled = true; b.textContent = '保存中…';
  const j = await post('edit', {id, 改动: changed, 基rev: rev});
  if (!j.ok) { b.disabled = j.conflict; b.textContent = '保存'; let m = $('#dmsg'); if (!m) { m = document.createElement('div'); m.id = 'dmsg'; m.className = 'dmsg'; box.prepend(m); } m.textContent = errText(j); box.scrollTop = 0; return; }
  applyEntry(e, specOf(e), j['条目'] || j.entry, changed); e.rev = j.rev ?? e.rev;
  closeDlg(); render(); toast('已保存(页面约 1 分钟内同步给所有人,刷新太早可能还是旧值)');
}
// ----- 历史 -----
const OPS = {edit: '手动修改', softdel: '删除', restore: '恢复', undo: '撤销', auto: '自动更新'};
const fmtV = v => v == null || v === '' ? '(空)' : Array.isArray(v) ? v.join('、') : typeof v === 'object' ? JSON.stringify(v) : String(v);
const clip = (s, n = 60) => s.length > n ? s.slice(0, n) + '…' : s;
// 历史里的差异:对象型旧/新值按字段展开,长文本只显示变化处,内部记录(来源标记/整理记录)合并成一句
const flatO = (o, p = '') => { const r = {}; if (o && o['$缺']) { r[p] = null; return r; } if (o && typeof o === 'object' && !Array.isArray(o)) { Object.keys(o).forEach(k => Object.assign(r, flatO(o[k], p ? p + '.' + k : k))); } else r[p] = o; return r; };
function clipPair(a, b) {
  a = fmtV(a); b = fmtV(b); if (a.length <= 60 && b.length <= 60) return [a, b];
  let i = 0; while (i < a.length && i < b.length && a[i] === b[i]) i++;
  let j = 0; while (j < a.length - i && j < b.length - i && a[a.length - 1 - j] === b[b.length - 1 - j]) j++;
  const cut = s => { const st = Math.max(0, i - 12), en = Math.min(s.length, s.length - j + 12), m = s.slice(st, en); return (st > 0 ? '…' : '') + (m.length > 80 ? m.slice(0, 80) + '…' : m) + (en < s.length ? '…' : ''); };
  return [cut(a), cut(b)];
}
function diffHtml(r, spec) {
  const o = r['旧值'], n = r['新值'], isO = v => v && typeof v === 'object' && !Array.isArray(v);
  if (!isO(o) && !isO(n)) { const [x, y] = clipPair(o, n); return `<div class="hd"><s>${esc(x)}</s> → ${esc(y)}</div>`; }
  const fa = flatO(o || {}), fb = flatO(n || {}), ks = [...new Set([...Object.keys(fa), ...Object.keys(fb)])].filter(k => JSON.stringify(fa[k]) !== JSON.stringify(fb[k]));
  const inner = k => /(^|\.)(x_|x__prov|edits$|source$)/.test(k), vis = ks.filter(k => !inner(k)), nin = ks.length - vis.length;
  const lab = k => { const b = k.replace(/^attrs\./, ''); return b === 'title' ? '标题' : b === 'date' ? '日期' : (spec.attrs[b] && spec.attrs[b].label) || b; };
  const rows = vis.slice(0, 12).map(k => { const [x, y] = clipPair(fa[k], fb[k]); return `<div class="hd">${esc(lab(k))}:<s>${esc(x)}</s> → ${esc(y)}</div>`; }).join('');
  return rows + (vis.length > 12 ? `<div class="hd">…另有 ${vis.length - 12} 项</div>` : '') + (nin ? `<div class="hd">${vis.length ? '另有 ' : ''}${nin} 项内部记录(来源标记/整理记录)同步更新</div>` : '') || '<div class="hd">无可见字段变化</div>';
}
function histRows(items, e, spec) {
  if (!items.length) return '<div class="empty">还没有修改记录</div>';
  const undoneSet = new Set(items.filter(r => r.op === 'undo' && r.of != null).map(r => +r.of));   // 已被某次「撤销」记录指向的修改号
  return items.map(r => {
    const f = r['字段'] ?? r.field, fl = Array.isArray(f) ? f : f ? [f] : [], vf = fl.filter(x => !/x__prov|^edits$|^source$/.test(x)),
      lbl = vf.length ? vf.map(x => { const b = x.replace(/^attrs\./, ''); return b === 'title' ? '标题' : b === 'date' ? '日期' : (spec.attrs[b] && spec.attrs[b].label) || b; }).join('、') : '';
    const und = r.undone || r['已撤销'] || undoneSet.has(+r.rev), can = (r.op === 'edit' || r.op === 'softdel') && !und;
    return `<div class="hr"><div><b>#${esc(r.rev)}</b> ${esc(OPS[r.op] || r.op)}${lbl ? ' · ' + esc(lbl) : ''}<span class="hm">${esc(r.at || '')} · ${esc(r.ip || r.who || '')}${und ? ' · 已撤销' : ''}</span></div>` +
      ((r['旧值'] !== undefined || r['新值'] !== undefined) ? diffHtml(r, spec) : '') +
      (can ? `<a class="lnk" style="margin:0" data-act="undo" data-id="${esc(e.id)}" data-rev="${esc(r.rev)}">撤销这次修改</a>` : '') + '</div>';
  }).join('');
}
async function openHist(id) {
  const e = entryOf(id), spec = e && specOf(e); if (!e) return;
  openDlg('历史:' + e.title, '<div class="dmsg">正在读取…</div>');
  const j = await api('history?id=' + encodeURIComponent(id)), box = $('#dlg .db'); if (!box) return;
  if (j.ok === false) { box.innerHTML = `<div class="dmsg">${esc(errText(j))}</div>`; return; }
  box.innerHTML = histRows(j.items || j['历史'] || j.records || (Array.isArray(j) ? j : []), e, spec);
}
async function undoRev(id, rev) {
  if (!confirm('撤销 #' + rev + ' 这次修改?')) return;
  const e = entryOf(id), j = await post('undo', {rev: +rev});
  if (!j.ok) return toast(errText(j));
  const c = j['条目'] || j.entry;
  if (c) { applyEntry(e, specOf(e), c); if (!c.deleted) delete e.deleted; render(); toast('已撤销'); }
  else toast('已撤销,刷新页面可看到最新');
  openHist(id);
}
// ----- 上传原文 -----
const UP_MAX = 50 * 1024 * 1024;
function pickUpload(id) {
  const inp = document.createElement('input'); inp.type = 'file'; inp.accept = '.pdf,application/pdf';
  inp.onchange = () => inp.files[0] && doUpload(id, inp.files[0]); inp.click();
}
async function doUpload(id, f) {
  const e = entryOf(id); if (!e) return;
  if (!/\.pdf$/i.test(f.name) && f.type !== 'application/pdf') return toast('只收 PDF 文件');
  if (f.size > UP_MAX) return toast('文件太大(上限 50MB)');
  const d = openDlg('上传原文:' + e.title, `<div class="dmsg">正在上传并核对「${esc(f.name)}」是否就是这篇论文,随后自动整理,约需几十秒,请不要关闭页面…</div>`);
  const fd = new FormData(); fd.append('id', id); fd.append('file', f);
  const j = await api('upload', {method: 'POST', body: fd}), box = $('#dlg .db'); if (!box) return;
  if (!j.ok) { box.innerHTML = `<div class="dmsg err">没有收下:${esc(UP_ERR[j.code] || errText(j))}</div>` + (UP_ERR[j.code] || !j.error ? '' : `<div class="note">${esc(j.error)}</div>`); return; }
  const c = j['条目'] || j.entry, spec = specOf(e); if (c) applyEntry(e, spec, c);
  if (j.url) e.attrs.fulltext = j.url;
  if (j.by_user !== false) e.__byUser = true;
  render(); box.innerHTML = `<div class="dmsg ok">已收下并整理完成。${j.url ? '' : '原文预览需等页面下次发布,刷新后可见。'}</div><div class="note">${esc(j.summary || j['摘要'] || (j['改动字段'] && j['改动字段'].length ? '整理后新增/更新了:' + j['改动字段'].join('、') : '原文已核对入库;库里已有的字段与原文一致,没有需要更新的项。'))}</div>`;
}
const UP_ERR = {not_pdf: '这不是 PDF 文件,请选择 .pdf', broken: '这个 PDF 打不开或已损坏,请换一份', empty: '文件是空的', identity: '文件的标题、作者与这条论文对不上,请确认是不是这篇', pages: '这份 PDF 页数不符合要求,请换完整的原文', too_big: '文件太大(上限 50MB)'};
async function undoUpload(id) {
  const e = entryOf(id); if (!e) return;
  if (!confirm('撤销这次上传?原文预览会移除,上传时整理出的字段会还原(之后手工改过的字段保留)。')) return;
  const j = await post('unupload', {id});
  if (!j.ok) return toast(errText(j));
  const c = j['条目'] || j.entry;
  if (c) applyEntry(e, specOf(e), c);
  if (e.attrs && (!c || (c.attrs || {}).fulltext == null)) delete e.attrs.fulltext;
  delete e.__byUser; delete e.user_upload; render(); toast('已撤销上传');
}

// ----- 删除(进回收站)/ 回收站 / 上传或替换证明 -----
async function delEntry(id) {
  const e = entryOf(id); if (!e) return;
  if (!confirm('确认删除这一条吗?\n\n' + e.title + '\n\n删除后进回收站,30 天内可以在右下角「回收站」里恢复。')) return;
  const j = await post('delete', {id});
  if (!j.ok) return toast(errText(j));
  ENTRIES = ENTRIES.filter(x => x.id !== id); if (location.hash.includes(id)) location.hash = '#/' + e.kind; render(); toast('已删除,可在回收站恢复');
}
async function openTrash() {
  const d = openDlg('回收站', '<div class="dmsg">读取中…</div>'), j = await api('trash'), box = $('#dlg .db'); if (!box) return;
  if (!j.ok) { box.innerHTML = `<div class="dmsg err">${esc(errText(j))}</div>`; return; }
  box.innerHTML = j.items.length ? j.items.map(x => `<div class="d"><span>${esc(x.删除时间 || '')}</span>${esc(x.标题)}(${esc(x.日期)})· 还剩 ${x.剩余天数 == null ? '?' : x.剩余天数} 天 <a class="lnk" data-act="rest" data-id="${esc(x.id)}">恢复</a></div>`).join('') : '<div class="dmsg">回收站是空的</div>';
}
async function restoreEntry(id) {
  const j = await post('restore', {id});
  if (!j.ok) return toast(errText(j));
  closeDlg(); toast('已恢复:' + (j.标题 || '') + '(刷新页面后显示)');
}
function pickProof(id) {
  const inp = document.createElement('input'); inp.type = 'file'; inp.accept = '.pdf,.png,.jpg,.jpeg,.webp,.doc,.docx,.xlsx,.zip,image/*,application/pdf';
  inp.onchange = () => inp.files[0] && doProof(id, inp.files[0]); inp.click();
}
async function doProof(id, f) {
  const e = entryOf(id), spec = e && specOf(e); if (!e) return;
  if (f.size > UP_MAX) return toast('文件太大(上限 50MB)');
  const 有 = !!fileList(e.attrs[proofAttr(spec)]).length, 换 = 有 && confirm('这一条已有证明文件。\n确定 = 用新文件替换;取消 = 保留旧的、再追加这一份。');
  const 证件 = confirm('这份文件是身份证、银行卡、户口本等个人证件吗?\n确定 = 是(按私有保存,不上公开主页);取消 = 不是(普通证明材料)。');
  openDlg('上传证明:' + e.title, `<div class="dmsg">正在上传「${esc(f.name)}」…</div>`);
  const fd = new FormData(); fd.append('id', id); fd.append('file', f); fd.append('replace', 换 ? '1' : '0'); fd.append('cert', 证件 ? '是' : '否');
  const j = await api('uploadproof', {method: 'POST', body: fd}), box = $('#dlg .db'); if (!box) return;
  if (!j.ok) { box.innerHTML = `<div class="dmsg err">没有收下:${esc(errText(j))}</div>`; return; }
  const p = await api('proof?id=' + encodeURIComponent(id)), 链 = (p.文件 || []).map((x, i) => `<a class="lnk" target="_blank" rel="noopener" href="${esc(x.url)}">打开证明 ${i + 1}${x.私有 ? '(私有,1 小时内有效)' : ''}</a>`).join('');
  if (j.url) e.attrs[proofAttr(spec)] = j.url; render();
  box.innerHTML = `<div class="dmsg ok">已${j.替换 ? '替换' : '补传'}。${j.权限 === 'private' ? '这份按私有保存,不会出现在公开主页。' : ''}</div><div class="note">${链}</div>`;
}
if (API()) { const b = document.createElement('a'); b.className = 'btn'; b.dataset.act = 'trash'; b.textContent = '回收站'; b.style.cssText = 'position:fixed;right:14px;bottom:14px;z-index:50;cursor:pointer'; document.addEventListener('DOMContentLoaded', () => document.body.appendChild(b)); if (document.body) document.body.appendChild(b); }
window.addEventListener('hashchange', render);

(async () => {
  if (window.__DATA) { WHO = window.__DATA.who; ENTRIES = 分出待核(window.__DATA.entries).实; PENDING = window.__DATA.待核 || {}; KINDS = 可见类别(window.__DATA.kinds, ENTRIES); return render(); }   // 打包版:数据内嵌,待核条数由发布页给
  const j = u => fetch(u).then(r => r.ok ? r.json() : null);
  const 全类别 = await j('../数据/kinds.json');
  WHO = (await j('../数据/who.json')) || {};
  ({实: ENTRIES, 待核: PENDING} = 分出待核((await fetch('../数据/entries.jsonl').then(r => r.text())).split('\n').filter(Boolean).map(JSON.parse)));
  KINDS = 可见类别(全类别, ENTRIES);
  render();
})();
