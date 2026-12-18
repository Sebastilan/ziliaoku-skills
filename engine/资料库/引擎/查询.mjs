#!/usr/bin/env node
// 微信查询入口:按库 id 读正式库目录,按回复标准输出 JSON。
//   node 查询.mjs --库 demo2 --类 patents --筛 "status=pending" [--base URL] [--称呼 赵敏]
//   node 查询.mjs --库 demo2 --目录          # 能问什么(类别、可筛选项、取值代码)
import fs from 'fs'; import os from 'os'; import path from 'path'; import { createRequire } from 'module';
const require = createRequire(import.meta.url); const Lib = require('./筛选.js');
const argv = process.argv.slice(2), get = k => { const i = argv.indexOf(k); return i >= 0 ? argv[i + 1] : undefined; };
const root = process.env.LIB_ROOT || path.join(process.env.ZLK_DATA || path.join(os.homedir(), '.local/share/ziliaoku'), '资料库');
// 不用 process.exit:它会截断管道里未写完的大输出;改设 exitCode 自然结束。
function main() {
  const id = get('--库'); if (!id || !/^[A-Za-z0-9_-]+$/.test(id)) { console.log(JSON.stringify({ok: false, error: '缺少或非法的库 id'})); return 2; }
  const dir = path.join(root, id);
  if (!fs.existsSync(path.join(dir, '条目.jsonl'))) { console.log(JSON.stringify({ok: false, error: '这个人还没有资料库', 库: id})); return 3; }
  const kinds = JSON.parse(fs.readFileSync(path.join(dir, '类别.json'), 'utf8'));
  // 软删条目不进任何统计(数字、缺失数、相近建议);调用方传条目文件也一样
  const entries = fs.readFileSync(get('--条目文件') || path.join(dir, '条目.jsonl'), 'utf8').split('\n').filter(Boolean).map(JSON.parse).filter(e => !e.deleted);
  if (argv.includes('--目录')) { console.log(JSON.stringify({ok: true, 目录: Lib.catalog(kinds)}, null, 1)); return 0; }
  const r = Lib.answer(kinds, entries, get('--类'), get('--筛') || '', {base: get('--base') || '', owner: get('--称呼') || '', sample: +(get('--样例') || 5)});
  console.log(JSON.stringify(r, null, 1)); return r.ok ? 0 : 1;
}
process.exitCode = main();
