#!/usr/bin/env node
'use strict';
/**
 * dashboard_expr_check.js —— 建盘前在本地执行仪表盘配置里的全部 <% %> 表达式。
 *
 * 解决什么问题：表达式写错（运算符优先级、漏了 ${}、字段名拼错、数据没到时读到 undefined）
 * 在平台上不报错，只是面板显示不对，改一次要「全量回写 → 开页面 → 截图」一轮。
 * 这个脚本把同一份表达式原样拿出来，用真实数据在本地跑一遍，把这些错误挡在建盘之前。
 *
 * 用法:
 *   node dashboard_expr_check.js <dashboard.json> [--data "<数据源名>=<文件>"]... [--brief]
 *     --data  给某个数据源喂真实数据。文件是 NDJSON（每行一条实例，api-cli search --format json 的输出）
 *             时 DATA = {list: [...], total: 行数}；是普通 JSON 文件时 DATA = 解析结果。
 *             没喂数据的数据源按「数据还没到」处理（DATA 为 undefined），正好检查空值保护。
 *     --brief 只打印错误和各面板的关键值
 *
 * 怎么拿真实数据（以 HOST 为例）:
 *   scripts/run.sh --spec $PLATFORMS_ROOT/easyops/easyops-cmdb.yaml object_instance search HOST --all \
 *     --format json --body '{"fields":["*"],"page":1,"page_size":100}' > tmp/hosts.ndjson
 *   node dashboard_expr_check.js dashboard.json --data "主机清单=tmp/hosts.ndjson"
 *
 * 求值方式与前端对齐：`<% %>` 里是单个 JS 表达式，在 { DATA, CTX, QUERY, _ } 作用域里原生求值。
 * 需要 lodash（找不到时见 lodash_path.js 的提示）。
 *
 * 能查出：语法错误、抛异常、运算符优先级导致的错值、结构不对（期望数组得到对象）、空数据下崩。
 * 查不出：构件是否支持某个参数、颜色与布局——那些要用 eo_page_probe.js 看真实页面。
 *
 * 退出码: 0 = 没有求值错误；1 = 有错误（错误明细在输出里）。
 */
const fs = require('fs');
const _ = require('./lodash_path')();

const argv = process.argv.slice(2);
if (!argv[0]) {
  console.error('用法: node dashboard_expr_check.js <dashboard.json> [--data "<数据源名>=<文件>"]... [--brief]');
  process.exit(1);
}
const dash = JSON.parse(fs.readFileSync(argv[0], 'utf8'));
const brief = argv.includes('--brief');
const dataFiles = {};
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--data' && argv[i + 1]) {
    const eq = argv[i + 1].indexOf('=');
    if (eq < 0) {
      console.error('--data 的写法应是 <数据源名>=<文件>，收到: ' + argv[i + 1]);
      process.exit(1);
    }
    dataFiles[argv[i + 1].slice(0, eq)] = argv[i + 1].slice(eq + 1);
  }
}

const errors = [];
let ctxDs = {};

function evalExpression(expr, scope) {
  return new Function('scope', 'with (scope) { return (\n' + expr + '\n); }')(scope);
}

function render(str, scope, where) {
  const whole = String(str).match(/^<%([\s\S]*)%>$/);
  try {
    if (whole) return evalExpression(whole[1], scope);
    return String(str).replace(/<%([\s\S]*?)%>/g, (m, e) => String(evalExpression(e, scope)));
  } catch (e) {
    errors.push(where + ': ' + e.message);
    return '<ERR>';
  }
}

function renderDeep(v, scope, where, skipKeys) {
  if (typeof v === 'string') return render(v, scope, where);
  if (Array.isArray(v)) return v.map((x, i) => renderDeep(x, scope, where + '[' + i + ']', skipKeys));
  if (v && typeof v === 'object') {
    const o = {};
    for (const k of Object.keys(v)) {
      o[k] = skipKeys && skipKeys.indexOf(k) >= 0 ? v[k] : renderDeep(v[k], scope, where + '.' + k, skipKeys);
    }
    return o;
  }
  return v;
}

function loadData(file) {
  const lines = fs.readFileSync(file, 'utf8').split('\n').filter((l) => l.trim());
  // 多行且每行都以 { 或 [ 开头 → NDJSON（api-cli search --format json 的输出）；否则按单个 JSON 文档解析
  if (lines.length > 1 && lines.every((l) => /^[{\[]/.test(l.trim()))) {
    const rows = lines.map((l) => JSON.parse(l));
    return { list: rows, total: rows.length };
  }
  return JSON.parse(lines.join('\n'));
}

function show(v, n) {
  const s = JSON.stringify(v);
  return s.length > n ? s.slice(0, n - 1) + '…' : s;
}

// ---- 数据源 ----
console.log('数据源:');
for (const c of dash.context || []) {
  const DATA = dataFiles[c.name] ? loadData(dataFiles[c.name]) : undefined;
  const scope = { DATA, CTX: { DS: ctxDs }, QUERY: {}, _ };
  let result;
  if (c.transform) {
    try {
      result = evalExpression(String(c.transform).replace(/^<%/, '').replace(/%>$/, ''), scope);
    } catch (e) {
      errors.push('数据源 ' + c.name + ' 的 transform: ' + e.message);
      result = undefined;
    }
  } else {
    result = DATA;
  }
  ctxDs[c.name] = result;
  const shape = Array.isArray(result) ? '数组 ' + result.length + ' 项' : result && typeof result === 'object' ? '对象 {' + Object.keys(result).slice(0, 6).join(', ') + '}' : String(result);
  console.log('  ' + c.name + '（' + c.type + (dataFiles[c.name] ? '，已喂数据' : '，未喂数据') + '）→ ' + shape);
}

// ---- 面板 ----
const scope = { CTX: { DS: ctxDs }, QUERY: {}, _ };
console.log('\n面板:');
for (const p of dash.panels || []) {
  let conf;
  try {
    conf = JSON.parse(p.brickConf);
  } catch (e) {
    errors.push('面板 ' + (p.title || p.brickId) + ' 的 brickConf 不是合法 JSON');
    continue;
  }
  const where = '面板[' + (p.title || p.brickId) + ']';
  const props = renderDeep(conf.properties || {}, scope, where, ['useBrick']);
  const label = (p.title || p.brickId) + '';
  if (p.brickId === 'general-charts.statistic-card') {
    console.log('  [指标卡] ' + label + ' = ' + show(props.value, 200));
  } else if (props.data !== undefined && (p.brickId || '').indexOf('chart-v2.') === 0) {
    console.log('  [图] ' + label + ' data=' + show(props.data, 220) + (props.axis && props.axis.yAxis && props.axis.yAxis.max !== undefined ? '  yAxis.max=' + props.axis.yAxis.max : ''));
  } else if (p.brickId === 'presentational-bricks.brick-table') {
    const list = (props.dataSource || {}).list;
    const ok = Array.isArray(list);
    if (!ok) errors.push(where + ' 的 dataSource.list 不是数组: ' + show(list, 80));
    console.log('  [表] ' + label + ' rows=' + (ok ? list.length : '?') + ' pageSize=' + (props.dataSource || {}).pageSize);
    const sample = ok && list[0];
    for (const col of props.columns || []) {
      if (!sample) break;
      const cell = { DATA: { cellData: sample[col.dataIndex], rowData: sample }, CTX: scope.CTX, _: _, QUERY: {} };
      const ub = renderDeep(col.useBrick, cell, where + '.列[' + col.title + ']');
      const pr = ub.properties || {};
      const text = pr.textContent !== undefined ? pr.textContent : pr.label;
      console.log('       - ' + col.title + ': ' + show(text, 90) + (pr.url ? '  url=' + pr.url : '') + (pr.style && pr.style.color ? '  color=' + pr.style.color : ''));
    }
  } else if (p.brickId === 'dashboard-v2.scroll-table') {
    const list = (props.dataSource || {}).list;
    console.log('  [滚动表] ' + label + ' rows=' + (Array.isArray(list) ? list.length : '?') + ' 列=' + (props.columns || []).map((c) => c.dataIndex).join('|'));
  } else if (!brief) {
    console.log('  [' + p.brickId + '] ' + label + ' ' + show(props, 160));
  }
}

console.log('\n求值错误: ' + errors.length);
errors.slice(0, 30).forEach((e) => console.log('  - ' + e));
process.exit(errors.length ? 1 : 0);
