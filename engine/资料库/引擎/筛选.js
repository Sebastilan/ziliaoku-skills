// 库的筛选与回复标准——页面(浏览器)与微信查询(node)共用这一份,不得各写各的。
(function (root) {
  const yearOf = v => { const m = String(v ?? '').match(/^\d{4}/); return m ? +m[0] : null; };
  const rangeOf = s => { const [a, b] = String(s).split('..'); return [a === '' || a == null ? -Infinity : +a, b === '' || b == null ? (s.includes('..') ? Infinity : +a) : +b]; };
  // 日期:支持 YYYY / YYYY-MM / YYYY-MM-DD,区间含端点;年→全年,月→整月(到月末)。条目日期只有年或月时,按其跨度与区间比:
  // 完全落在区间内=in、完全在外=out、跨过边界(判不了)=unsure——unsure 不计入命中,answer 里单列数量。
  const DRE = '\\d{4}(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\\d|3[01]))?)?';
  const dateSpan = v => { const m = String(v ?? '').trim().match(/^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$/); if (!m) return null;
    const y = +m[1], mo = m[2] ? +m[2] : null, d = m[3] ? +m[3] : null, p2 = n => String(n).padStart(2, '0');
    const last = new Date(Date.UTC(y, (mo || 12), 0)).getUTCDate();
    return [`${m[1]}-${p2(mo || 1)}-${p2(d || 1)}`, `${m[1]}-${p2(mo || 12)}-${p2(d || last)}`]; };
  const dateRange = s => { const str = String(s), i = str.indexOf('.'), has = str.includes('..'); const [a, b] = has ? str.split('..') : [str, str];
    const lo = a ? (dateSpan(a) || [null])[0] : '0000-01-01', hi = b ? (dateSpan(b) || [null, null])[1] : '9999-12-31'; return [lo, hi]; };
  const dateState = (val, v) => { const sp = dateSpan(val); if (!sp) return 'none'; const [lo, hi] = dateRange(v);
    if (sp[0] >= lo && sp[1] <= hi) return 'in'; if (sp[1] < lo || sp[0] > hi) return 'out'; return 'unsure'; };
  const valOf = (e, k) => k === 'date' ? e.date : e.attrs[k];
  const fileList = v => Array.isArray(v) ? v.filter(Boolean) : v ? [v] : [];
  const DATE_HELP = '写法 YYYY / YYYY-MM / YYYY-MM-DD,区间含端点,用 .. 连接:「2022年10月到2026年10月」→ 2022-10..2026-10;2022-06 之前 → ..2022-06;2025年3月 → 2025-03;2025 全年 → 2025。条目日期只到年时,与区间边界月重叠的会在返回的 unsure 里单列(不算入也不排除),必须如实告诉用户这部分数。';
  const CTRL = new Set(['q', 'sort']);

  // 分段筛选:属性带 bucket:"rank" 时,数值按 1/2/3/4+/none 分段当多选枚举(校验、匹配、描述、统计同用这一份)
  const BUCKETS = {rank: {'1': '第1', '2': '第2', '3': '第3', '4+': '第4及以后', none: '未标注'}};
  const bucketOf = (kind, val) => {
    if (kind !== 'rank') return null;
    if (val == null || val === '' || typeof val === 'boolean') return 'none';
    const n = Number(val); if (!Number.isFinite(n) || n < 1) return 'none';
    return n >= 4 ? '4+' : String(Math.floor(n));
  };
  const bucketSplit = v => String(v).split(',').map(x => /^4\s+$/.test(x) ? '4+' : x.trim());   // URL 里未转义的 + 会变空格:"4 " 当 4+
  const bucketVals = a => BUCKETS[a.bucket] || null;

  // 基金号比较键——与 基金号.py 的 归一() 同一规则(NFKC → 反复去 No./Grant/Number 前缀 → 去空白与 - – — _ → 大写),改一处必改另一处,测试_基金号.py 对拍
  const FUND_PREFIX = /^\s*(?:grants?|number|no\b)\s*[.:：]?\s*(?:no\b\s*[.:：]?\s*|number\s*[.:：]?\s*)?/i;
  function fundKey(x) {
    if (x == null || typeof x === 'boolean') return '';
    let s = String(x).normalize('NFKC').trim();
    for (;;) { const t = s.replace(FUND_PREFIX, ''); if (t === s) break; s = t; }
    return s.replace(/[\s\-–—_]+/g, '').toUpperCase();
  }
  // 论文条目的基金号列表:x_grant_codes 里的 str/number 项,及 dict 项的 code/award_id/id
  function fundCodes(val) {
    const out = [];
    for (let x of (Array.isArray(val) ? val : val ? [val] : [])) {
      if (x && typeof x === 'object') x = ['code', 'award_id', 'id'].map(k => x[k]).find(Boolean);
      if ((typeof x === 'string' || typeof x === 'number') && String(x).trim()) out.push(String(x).normalize('NFKC').trim());
    }
    return out;
  }

  // 项目编号串 → [原号](按 , ， ; ； 、 / 空白 拆,只留含数字的片段;点击基金号筛论文用)
  function fundSplit(v) { return String(v ?? '').normalize('NFKC').replace(/[(\[【][^()\[\]【】\d]*[)\]】]/g, ' ').split(/[,;、\/\s]+|\band\b|和|及/i).map(x => x.replace(/^[\s.:;]+|[\s.:;]+$/g, '')).map(x => x.replace(/(结项|结题|验收)编号\s*$/, '')).filter(x => /\d/.test(x)); }

  // 搜索范围:标题 + 类别说明里标了 search 的属性(多个词须同时出现,不分大小写)
  const hayCache = new WeakMap();
  function hayOf(e, spec) {
    if (hayCache.has(e)) return hayCache.get(e);
    const parts = [e.title, ...Object.keys(spec.attrs).filter(k => spec.attrs[k].search).map(k => { const v = e.attrs[k]; return Array.isArray(v) ? v.join(' ') : v; })];
    const h = parts.filter(Boolean).join(' \n ').toLowerCase(); hayCache.set(e, h); return h;
  }

  // 单个属性条件:这条是否满足 k=v
  function one(e, spec, k, v) {
    const a = spec.attrs[k], val = valOf(e, k);
    if (a.bucket) return bucketSplit(v).includes(bucketOf(a.bucket, val));
    if (a.type === 'enum') return v.split(',').includes(val);
    if (a.type === 'enum[]') return Array.isArray(val) && val.some(x => v.split(',').includes(x));
    if (a.type === 'date') return dateState(val, v) === 'in';
    if (a.type === 'number') { const n = Number(val); const [lo, hi] = rangeOf(v); return !(val == null || isNaN(n) || n < lo || n > hi); }
    if (a.type === 'file') return (v === 'yes') === (fileList(val).length > 0);
    if (a.type === 'codes') { const k = fundKey(v); return !!k && fundCodes(val).some(c => fundKey(c) === k); }   // 基金号:按归一键相等,不是子串
    if (a.type === 'text') return String(val ?? '').toLowerCase().includes(v.toLowerCase());
    return true;
  }
  function matchQ(e, spec, q) { if (!q) return true; const hay = hayOf(e, spec); return q.toLowerCase().split(/\s+/).filter(Boolean).every(w => hay.includes(w)); }
  function match(e, spec, params, skip) {
    for (const [k, v] of params) {
      if (CTRL.has(k) || k === skip) continue;
      if (k === 'fund') { const fk = fundKey(v); if (!fk || !fundCodes(e.grants).some(c => fundKey(c) === fk)) return false; continue; }   // 基金号:论文条目内嵌的 grants(发布页生成)按归一键相等
      const a = spec.attrs[k]; if (!a || !a.filter) continue;
      if (!one(e, spec, k, v)) return false;
    }
    return matchQ(e, spec, params.get('q'));
  }
  const unsupported = (spec, params) => [...params.keys()].filter(k => !CTRL.has(k) && k !== 'fund' && !(spec.attrs[k] && spec.attrs[k].filter));

  // 参数是否合法(枚举值在表里吗、区间能解析吗)——不合法就拒绝,不让调用方(模型)编造
  function validate(spec, params) {
    const errs = [];
    for (const [k, v] of params) {
      if (CTRL.has(k)) continue;
      const a = spec.attrs[k];
      if (!a || !a.filter) { errs.push({key: k, why: '不支持的筛选项', allowed: Object.keys(spec.attrs).filter(x => spec.attrs[x].filter)}); continue; }
      if (a.bucket) { const B = bucketVals(a); if (!B) errs.push({key: k, why: '不认识的分段 ' + a.bucket, allowed: null}); else { const bad = bucketSplit(v).filter(x => !(x in B)); if (bad.length || v === '') errs.push({key: k, why: '不认识的取值 ' + (v === '' ? '(空)' : bad.join(',')), allowed: Object.keys(B)}); } }
      else if (a.type === 'enum' || a.type === 'enum[]') { const bad = v.split(',').filter(x => !(x in (a.values || {}))); if (bad.length) errs.push({key: k, why: '不认识的取值 ' + bad.join(','), allowed: Object.keys(a.values)}); }
      else if (a.type === 'date' || a.type === 'number') { if (a.type === 'date') { if (!new RegExp('^(?:' + DRE + '|(?:' + DRE + ')?\\.\\.(?:' + DRE + ')?)$').test(v) || v === '..') errs.push({key: k, why: '日期写法应为 2022-10..2026-10(到月) / 2022-10-05..2026(到日、到年) / ..2022-06 / 2025-03(单月) / 2025(全年);含端点', allowed: null}); }
        else if (!/^-?\d*(\.\d+)?(\.\.-?\d*(\.\d+)?)?$/.test(v) || v === '' || v === '..') errs.push({key: k, why: '区间写法应为 2020..2024 / ..2022 / 2025', allowed: null}); }
      else if (a.type === 'codes') { if (!fundKey(v)) errs.push({key: k, why: '基金号不能为空', allowed: null}); }
      else if (a.type === 'file') { if (!['yes', 'no'].includes(v)) errs.push({key: k, why: '应为 yes 或 no', allowed: ['yes', 'no']}); }
    }
    return errs;
  }

  // 这条在属性 k 上"没标注"吗(不能判断是否满足条件)
  function isMissing(e, spec, k) {
    const a = spec.attrs[k], v = valOf(e, k);
    if (a.missing_if) {                       // 只在另一个属性取这些值时,空才算"没标注"(例:已授权的专利才该有授权日)
      const cur = valOf(e, a.missing_if.attr);
      if (!a.missing_if.in.includes(cur)) return false;
    }
    if (a.missing && a.missing.includes(v)) return true;
    if (a.missing_empty === false) return false;
    return v == null || v === '' || (Array.isArray(v) && !v.length) && a.type !== 'enum[]';
  }

  const labelOf = (a, code) => (a.values && a.values[code]) || code;
  function describe(spec, k, v) {
    const a = spec.attrs[k];
    if (a.bucket && bucketVals(a)) return a.label + '为' + bucketSplit(v).map(c => bucketVals(a)[c] || c).join('或');
    if (a.type === 'enum' || a.type === 'enum[]') return a.label + '为' + v.split(',').map(c => labelOf(a, c)).join('或');
    if (a.type === 'date' || a.type === 'number') {
      const unit = '', [lo, hi] = String(v).split('..');
      if (!String(v).includes('..')) return a.label + '为 ' + lo + unit;
      if (lo === '' ) return a.label + '不晚于 ' + hi + unit;
      if (hi === '') return a.label + '不早于 ' + lo + unit;
      return a.label + ' ' + lo + '–' + hi + unit;
    }
    if (a.type === 'file') return v === 'yes' ? '有' + a.label : '无' + a.label;
    if (a.type === 'codes') return a.label + '含 ' + v;
    return a.label + '含「' + v + '」';
  }

  // 文字类条件零命中时的"相近取值"。缩写规则:缩写能切成几段,每一段是依次出现的某个单词的前缀
  // (TEVC = T|Ev|C → Transactions Evolutionary Computation;SWEVO = Sw|Evo → Swarm Evolutionary;ASOC = A|So|C → Applied Soft Computing)
  function chunkMatch(q, words) {
    const m = q.length, W = words.length;
    const g = Array.from({length: m + 1}, (_, i) => new Array(W + 1).fill(i === 0));
    for (let i = 1; i <= m; i++) for (let w = 1; w <= W; w++) {
      g[i][w] = g[i][w - 1];
      for (let l = 1; l <= i && !g[i][w]; l++) if (words[w - 1].startsWith(q.slice(i - l, i)) && g[i - l][w - 1]) g[i][w] = true;
    }
    return g[m][W];
  }
  function similar(entries, key, query, limit) {
    const q = String(query).toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff ]/g, ''), cnt = new Map();
    for (const e of entries) { const v = e.attrs[key]; if (v) cnt.set(v, (cnt.get(v) || 0) + 1); }
    const toks = q.split(/\s+/).filter(t => t.length >= 3 || /[\u4e00-\u9fff]/.test(t)), out = [], acro = !q.includes(' ') && q.length >= 3 && /^[a-z0-9]+$/.test(q);
    for (const [v, n] of cnt) {
      const lv = v.toLowerCase(); let score = 0;
      if (acro && chunkMatch(q, lv.split(/[^a-z0-9]+/).filter(Boolean))) score += 2;                  // 缩写
      if (toks.some(t => lv.includes(t))) score += 3;                                                 // 词片段
      if (score) out.push({value: v, count: n, score});
    }
    return out.sort((a, b) => b.score - a.score || b.count - a.count).slice(0, limit || 5).map(({value, count}) => ({value, count}));
  }

  // ===== 回复标准:数、缺失数、核对链接、人话摘要。数字一律来自这里,模型不得自己数。 =====
  function answer(kinds, entries, kind, query, opts) {
    opts = opts || {};
    const spec = kinds.find(x => x.kind === kind);
    if (!spec) return {ok: false, error: '没有这个类别', allowed: kinds.map(x => x.kind)};
    const params = new URLSearchParams(query || '');
    const errs = validate(spec, params);
    if (errs.length) return {ok: false, error: '筛选条件不合法', details: errs};
    // 待核(公开源补入、没人核过)不进任何数与列表,只单列:按同一组条件数有几条
    const all = entries.filter(e => e.kind === kind && !e.待核), hit = all.filter(e => match(e, spec, params));
    const 待核 = entries.filter(e => e.kind === kind && e.待核 && !e.deleted && match(e, spec, params)).length;
    const filters = [...params].filter(([k]) => !CTRL.has(k)), q = params.get('q');
    const parts = filters.map(([k, v]) => describe(spec, k, v)).concat(q ? ['标题等含「' + q + '」'] : []);
    // 缺失:其他条件都满足,唯独这个属性没标注 → 可能属于答案但无法判断
    const missing = [];
    for (const [k, fv] of filters) {
      const a = spec.attrs[k];
      if (a.bucket && bucketSplit(fv).includes('none')) continue;     // 选了「未标注」,空值本身就是命中,不再算缺失
      const lack = all.filter(e => match(e, spec, params, k) && isMissing(e, spec, k));
      if (!lack.length) continue;
      const hints = new Map();      // 写入口记过「为什么定不了」的(x__prov[字段].提示),按提示分组告诉用户
      for (const e of lack) { const h = ((e.attrs.x__prov || {})[k] || {})['提示']; if (h) hints.set(h, (hints.get(h) || 0) + 1); }
      missing.push({key: k, label: a.label, count: lack.length, hints: [...hints].map(([提示, count]) => ({提示, count})).sort((x, y) => y.count - x.count), note: a.note || null});
    }
    // 日期只到年/月、与区间边界重叠而判不了的:其他条件都满足,唯独日期判不了 → 单列,不算入也不排除
    const unsure = [];
    for (const [k, fv] of filters) {
      const a = spec.attrs[k]; if (a.type !== 'date') continue;
      const us = all.filter(e => match(e, spec, params, k) && dateState(valOf(e, k), fv) === 'unsure');
      if (us.length) unsure.push({key: k, label: a.label, count: us.length, sample: us.slice(0, 5).map(e => ({id: e.id, title: e.title, date: valOf(e, k)})), note: '日期只到年(或月),区间边界落在其内,无法判断是否在区间内'});
    }
    const notes = filters.map(([k]) => spec.attrs[k].note).filter(Boolean);
    const qs = [...params].filter(([k]) => k !== 'sort').map(([k, v]) => k + '=' + v).join('&');
    const link = (opts.base || '') + '#/' + kind + (qs ? '?' + qs : '');
    const sort = params.get('sort') || '-date';
    const dkey = d => String(d || '').padEnd(10, '0');                      // 按完整日期排,同年内也有先后
    const top = [...hit].sort((x, y) => dkey(y.date) < dkey(x.date) ? -1 : dkey(y.date) > dkey(x.date) ? 1 : 0).slice(0, opts.sample ?? 5).map(e => ({id: e.id, title: e.title, date: e.date}));
    const subject = (opts.owner ? opts.owner + '的' : '') + spec.label;
    // 文字类条件零命中:这不等于"库里没有"(可能是缩写/写法不同),必须带上相近取值,不能直接报 0
    const zeroHints = [];
    if (hit.length === 0) for (const [k, v] of filters) if (spec.attrs[k].type === 'text') zeroHints.push({key: k, label: spec.attrs[k].label, query: v, similar: similar(all, k, v)});
    let say = subject + (parts.length ? '(' + parts.join(',') + ')' : '') + '共 ' + hit.length + ' ' + spec.unit + '。';
    if (hit.length === 0 && q && !zeroHints.length) say = subject + (parts.length ? '(' + parts.join(',') + ')' : '') + '按这个词没有搜到任何一条。**这不等于库里没有**——标题、' + (spec.attrs && Object.keys(spec.attrs).filter(k => spec.attrs[k].search).map(k => spec.attrs[k].label).join('、') || '') + '里都没有出现「' + q + '」,可能写法不同(缩写、中英文、拼写)。请换个说法或全称再试一次,不要告诉用户"0 ' + spec.unit + '"。';
    if (zeroHints.length) {
      say = subject + (parts.length ? '(' + parts.join(',') + ')' : '') + '按这个写法没有匹配到任何一条。**这不等于库里没有**——「' + zeroHints.map(z => z.query).join('」「') + '」可能是缩写或和库里的写法不一样。';
      for (const z of zeroHints) say += z.similar.length ? '库里相近的「' + z.label + '」有:' + z.similar.map(x => x.value + '(' + x.count + ' ' + spec.unit + ')').join(';') + '。请改用其中的全称重新查,不要告诉用户"0 ' + spec.unit + '"。' : '库里也没有相近的「' + z.label + '」,可能确实没有;如实说"没查到",并请用户确认写法。';
    }
    for (const u of unsure) say += '另有 ' + u.count + ' ' + spec.unit + '的「' + u.label + '」只记到年(或月)、区间边界落在其内,日期只到年,无法判断是否在区间内,未计入(不是 0,需另行核对)。';
    for (const m of missing) say += '另有 ' + m.count + ' ' + spec.unit + '的「' + m.label + '」没有标注' + (m.hints.length ? '(其中 ' + m.hints.map(h => h.count + ' ' + spec.unit + ':' + h.提示).join(';') + ')' : '') + ',没法判断,未计入。';
    if (待核) say += '另有 ' + 待核 + ' ' + spec.unit + '待核未计入。';
    return {ok: true, kind, label: spec.label, unit: spec.unit, total: all.length, count: hit.length, summary: subject + (parts.length ? '·' + parts.join('·') : ''),
            filters: filters.map(([k, v]) => ({key: k, value: v})), missing, unsure, 待核, notes, link, sample: top, say, zeroHints};
  }

  // 给模型的"能问什么":每类有哪些可筛选项、取值代码
  function catalog(kinds) {
    return kinds.map(s => ({kind: s.kind, label: s.label, unit: s.unit, search: Object.keys(s.attrs).filter(k => s.attrs[k].search).map(k => s.attrs[k].label),
      filters: Object.keys(s.attrs).filter(k => s.attrs[k].filter).map(k => { const a = s.attrs[k]; return {key: k, label: a.label, type: a.type, format: a.type === 'date' ? DATE_HELP : undefined, values: a.bucket ? bucketVals(a) || undefined : a.values ? Object.fromEntries(Object.entries(a.values)) : undefined, note: a.note}; })}));
  }

  const Lib = {yearOf, rangeOf, valOf, fileList, hayOf, match, unsupported, validate, isMissing, answer, dateState, dateRange, catalog, fundKey, fundCodes, fundSplit, bucketOf};
  if (typeof module !== 'undefined' && module.exports) module.exports = Lib; else root.Lib = Lib;
})(typeof window !== 'undefined' ? window : globalThis);
