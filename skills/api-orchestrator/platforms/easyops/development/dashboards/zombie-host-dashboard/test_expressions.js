'use strict';
/**
 * test_expressions.js —— 用真实 HOST 数据 + 构造用例，在本地执行「僵尸主机监控」大屏配置里的全部 <% %> 表达式。
 *
 * 用法:
 *   node test_expressions.js <dashboard.json> <hosts_all.ndjson>
 *     dashboard.json    build_dashboard.py 的输出
 *     hosts_all.ndjson  HOST 全字段实例（api-cli：object_instance search HOST --all --format json --body '{"fields":["*"],...}'）
 *
 * 做法：把配置里的表达式原样取出，在 { DATA, CTX, QUERY, _ } 作用域里按「单个 JS 表达式」求值，
 * 与仪表盘前端的求值方式对齐（只做逻辑与形态校验；真实渲染用 eo_page_probe.js 看真实页面）。
 *
 * 内容：① 22 个构造用例逐条核对信号 / 指数 / 等级 / agent 状态归一；② 真实数据的分布与占用；
 *      ③ 每个面板的取数；④ 三个专项（占比的运算符优先级、柱图坐标轴上限、卡片值必须是带单位的字符串）。
 * 改了 build_dashboard.py 的 SIGNALS（信号名、权重、阈值）后，这里的用例期望要同步改。
 * 退出码: 0 = 全部通过；1 = 有失败或求值错误。只读本地文件，不访问网络。
 */
const fs = require('fs');
const _ = require('../../scripts/tools/lodash_path')();

function ev(expr, scope) {
  const f = new Function('scope', 'with (scope) { return (\n' + expr + '\n); }');
  return f(scope);
}

function render(str, scope, where, errors) {
  const whole = String(str).match(/^<%([\s\S]*)%>$/);
  if (whole) {
    try {
      return ev(whole[1], scope);
    } catch (e) {
      errors.push(where + ': ' + e.message);
      return '<ERR>';
    }
  }
  return String(str).replace(/<%([\s\S]*?)%>/g, (m, e) => {
    try {
      return String(ev(e, scope));
    } catch (err) {
      errors.push(where + ': ' + err.message);
      return '<ERR>';
    }
  });
}

function renderDeep(v, scope, where, errors, skipKeys) {
  if (typeof v === 'string') return render(v, scope, where, errors);
  if (Array.isArray(v)) return v.map((x, i) => renderDeep(x, scope, where + '[' + i + ']', errors, skipKeys));
  if (v && typeof v === 'object') {
    const o = {};
    for (const k of Object.keys(v)) {
      // useBrick（表格单元格）在真实前端里由表格构件按行注入 DATA，不能用面板作用域预求值
      o[k] = skipKeys && skipKeys.includes(k) ? v[k] : renderDeep(v[k], scope, where + '.' + k, errors, skipKeys);
    }
    return o;
  }
  return v;
}

function runContext(ctx, data, ctxDs, errors) {
  const scope = { DATA: data, CTX: { DS: ctxDs }, QUERY: {}, _ };
  if (!ctx.transform) return data;
  return render(ctx.transform, scope, 'ctx.' + ctx.name, errors);
}

function main() {
  const dash = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
  const hosts = fs.readFileSync(process.argv[3], 'utf8').split('\n').filter(Boolean).map(JSON.parse);
  const errors = [];
  const ctxList = dash.context.find((c) => c.name === '主机清单');
  const ctxTotal = dash.context.find((c) => c.name === '主机总数');

  // ---------- 1. 构造用例：逐条核对信号 / 指数 / 等级 ----------
  const base = {
    instanceId: 'x', hostname: 'h', ip: '10.0.0.1', type: '弹性云服务器', osSystem: 'Linux', cpus: 8,
    memSize: 8388608, diskSize: 157286400, _agentStatus: '正常', _agentHeartBeat: 1793000000,
    isMonitor: '是', monitorStat: '监控中', status: '运营中', user: 'tom', department: 'ops', vmstatus: 'Running',
    collectedDataStatus: 'normal', agentVersion: '3.56.35',
  };
  const cases = [
    ['健康主机', {}, [], '健康'],
    ['已关机', { vmstatus: 'Stopped' }, ['已停用'], '僵尸'],
    ['运营状态=报废', { status: '报废' }, ['已停用'], '僵尸'],
    ['运营状态=下线隔离中', { status: '下线隔离中' }, ['已停用'], '僵尸'],
    ['运营状态=维修中', { status: '维修中' }, ['已停用'], '僵尸'],
    ['运营状态=未上线(不算硬证据)', { status: '未上线' }, [], '健康'],
    ['agent=异常(不重复计无心跳)', { _agentStatus: '异常', _agentHeartBeat: -1 }, ['Agent异常/采集丢失'], '僵尸'],
    ['agent=已卸载(不重复计未纳管)', { _agentStatus: '已卸载', _agentHeartBeat: -1 }, ['Agent异常/采集丢失'], '僵尸'],
    ['采集数据=lost', { collectedDataStatus: 'lost' }, ['Agent异常/采集丢失'], '僵尸'],
    ['agent=未安装', { _agentStatus: '未安装', _agentHeartBeat: -1, agentVersion: '' }, ['未纳管'], '疑似'],
    ['agent 状态空但有版本 → 已安装；心跳 -1', { _agentStatus: '', _agentHeartBeat: -1 }, ['无心跳'], '健康'],
    ['agent 状态空且无版本 → 未纳管', { _agentStatus: '', agentVersion: '', _agentHeartBeat: -1 }, ['未纳管'], '疑似'],
    ['未监控(isMonitor 否)', { isMonitor: '否', monitorStat: '' }, ['未监控'], '健康'],
    ['isMonitor 否但 monitorStat=监控中 → 不算', { isMonitor: '否' }, [], '健康'],
    ['状态未登记', { status: '' }, ['状态未登记'], '健康'],
    ['无归属(责任人与部门都空)', { user: '', department: '' }, ['无归属'], '健康'],
    ['只有部门 → 不算无归属', { user: '', department: 'ops' }, [], '健康'],
    ['信息残缺(操作系统空)', { osSystem: '' }, ['信息残缺'], '健康'],
    ['未纳管 + 未监控 + 状态未登记 + 无归属 → 僵尸', {
      _agentStatus: '', agentVersion: '', _agentHeartBeat: -1, isMonitor: '否', monitorStat: '', status: '', user: '', department: '',
    }, ['未纳管', '未监控', '状态未登记', '无归属'], '僵尸'],
    ['已安装 + 未监控 + 状态未登记 + 无归属 → 疑似', {
      _agentHeartBeat: -1, isMonitor: '否', monitorStat: '', status: '', user: '', department: '',
    }, ['无心跳', '未监控', '状态未登记', '无归属'], '疑似'],
  ];
  let failed = 0;
  const weightOf = (label) => {
    // 权重取自配置里的 transform（与规则表同源）
    const m = ctxList.transform.match(new RegExp('"' + label.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&') + '": (\\d+)'));
    return m ? Number(m[1]) : NaN;
  };
  console.log('=== 1. 构造用例 ===');
  for (const [name, patch, wantSignals, wantLevel] of cases) {
    const row = runContext(ctxList, { list: [{ ...base, ...patch }] }, {}, errors)[0];
    const score = wantSignals.reduce((s, l) => s + weightOf(l), 0);
    const ok = row && _.isEqual(row.signals, wantSignals) && row.level === wantLevel && row.score === score && row.agent;
    if (!ok) failed++;
    console.log((ok ? '  ok   ' : '  FAIL ') + name + ' → ' + (row ? row.agent + ' | ' + row.signals.join('、') + ' | 指数 ' + row.score + ' | ' + row.level : '<无结果>'));
  }
  // 空数据源
  const empty = runContext(ctxList, { list: [] }, {}, errors);
  if (!Array.isArray(empty) || empty.length !== 0) {
    failed++;
    console.log('  FAIL 空数据源应返回 []');
  } else {
    console.log('  ok   空数据源返回 []');
  }
  if (runContext(ctxList, {}, {}, errors).length !== 0) {
    failed++;
    console.log('  FAIL DATA 无 list 时应返回 []');
  } else {
    console.log('  ok   DATA 无 list 时返回 []');
  }

  // ---------- 2. 真实数据 ----------
  console.log('\n=== 2. 真实数据（HOST ' + hosts.length + ' 台）===');
  const list = runContext(ctxList, { list: hosts, total: hosts.length }, {}, errors);
  const ctxDs = { '主机清单': list, '主机总数': { code: 0, error: '', message: '', data: hosts.length } };
  const scope = { CTX: { DS: ctxDs }, QUERY: {}, _ };
  const by = (key) => _.countBy(list, key);
  console.log('  等级分布: ' + JSON.stringify(by('level')));
  console.log('  Agent 状态: ' + JSON.stringify(by('agent')));
  console.log('  成因命中(僵尸): ' + JSON.stringify(_.countBy(_.flatMap(_.filter(list, { level: '僵尸' }), 'signals'))));
  console.log('  成因命中(疑似): ' + JSON.stringify(_.countBy(_.flatMap(_.filter(list, { level: '疑似' }), 'signals'))));
  console.log('  指数分布: ' + JSON.stringify(_.orderBy(_.toPairs(by('score')), (x) => Number(x[0]))));
  console.log('  僵尸×类型: ' + JSON.stringify(_.countBy(_.filter(list, { level: '僵尸' }), 'type')));
  console.log('  疑似×类型: ' + JSON.stringify(_.countBy(_.filter(list, { level: '疑似' }), 'type')));
  console.log('  僵尸×状态: ' + JSON.stringify(_.countBy(_.filter(list, { level: '僵尸' }), 'status')));
  const zs = _.filter(list, { level: '僵尸' });
  console.log('  僵尸占用: vCPU ' + _.sumBy(zs, 'cpus') + ' 核, 内存 ' + Math.round(_.sumBy(zs, 'memGB')) + ' GB, 磁盘 ' + Math.round(_.sumBy(zs, 'diskTB') * 10) / 10 + ' TB');

    // 占比专项：防止运算符优先级回归（期望 = round(僵尸/总数*100, 1)；卡片值是「<数值>%」字符串）
  const ratioCard = dash.panels.find((p) => p.title === '僵尸占比');
  const ratioVal = Number(String(render(JSON.parse(ratioCard.brickConf).properties.value, scope, 'card.僵尸占比', errors)).replace('%', ''));
  const wantRatio = Math.round(_.size(zs) / hosts.length * 1000) / 10;
  if (Math.abs(ratioVal - wantRatio) > 1e-9) {
    failed++;
    console.log('  FAIL 僵尸占比应为 ' + wantRatio + '，实际 ' + ratioVal);
  } else {
    console.log('  ok   僵尸占比 = ' + ratioVal + '%');
  }
  // 坐标轴上限专项：必须 ≥ 数据最大值 ×1.15（给柱子右侧标签留白），且为有限数
  for (const p of dash.panels.filter((x) => x.brickId === 'chart-v2.horizontal-bar-chart')) {
    const props = renderDeep(JSON.parse(p.brickConf).properties, scope, 'axis.' + p.title, errors, ['useBrick']);
    const dataMax = _.maxBy(props.data, 'count');
    const axisMax = props.axis.yAxis.max;
    const ok = Number.isFinite(axisMax) && axisMax >= dataMax.count * 1.15;
    if (!ok) failed++;
    console.log((ok ? '  ok   ' : '  FAIL ') + '坐标轴上限 ' + p.title + '：数据最大 ' + dataMax.count + ' → 上限 ' + axisMax);
  }

  // ---------- 3. 面板表达式 ----------
  console.log('\n=== 3. 面板表达式 ===');
  const short = (v) => {
    const s = JSON.stringify(v);
    return s.length > 260 ? s.slice(0, 260) + '…' : s;
  };
  for (const p of dash.panels) {
    const conf = JSON.parse(p.brickConf);
    const props = renderDeep(conf.properties, scope, 'panel[' + (p.title || p.brickId) + ']', errors, ['useBrick']);
    const label = (p.title || p.brickId) + '';
    if (p.brickId === 'general-charts.statistic-card') {
      // 卡片值应为「<带千分位数值><空格><单位>」或「<数值>%」的字符串（数字类型会被构件缩写成 2K）
      const v = props.value;
      const isStr = typeof v === 'string';
      const numOk = isStr && Number(String(v).replace(/[^\d.]/g, '')) >= 0 && (/[^\d.\s]/.test(v));
      if (!isStr || !numOk) {
        failed++;
        console.log('  FAIL 卡片 ' + label + ' 的值应为带单位的字符串，实际 ' + JSON.stringify(v));
      }
      console.log('  [卡] ' + label + ' = ' + JSON.stringify(v) + (props.url ? '  url=' + props.url : ''));
    } else if (p.brickId === 'chart-v2.pie-chart' || p.brickId === 'chart-v2.horizontal-bar-chart') {
      console.log('  [图] ' + label + ' data=' + short(props.data) + (props.axis && props.axis.yAxis ? '  yAxis.max=' + props.axis.yAxis.max : ''));
    } else if (p.brickId === 'presentational-bricks.brick-table') {
      const l = props.dataSource.list;
      console.log('  [表] ' + label + ' rows=' + l.length + ' pageSize=' + props.dataSource.pageSize);
      const sample = l[0];
      for (const col of props.columns) {
        const cellScope = { DATA: { cellData: sample[col.dataIndex], rowData: sample }, CTX: scope.CTX, _: _, QUERY: {} };
        const ub = renderDeep(col.useBrick, cellScope, 'table.col.' + col.dataIndex, errors);
        const pr = ub.properties || {};
        console.log('       - ' + col.title + ': ' + short(pr.textContent !== undefined ? pr.textContent : pr.label) + (pr.url ? '  url=' + pr.url : '') + (pr.style && pr.style.color ? '  color=' + pr.style.color : ''));
      }
    } else if (p.brickId === 'dashboard-v2.scroll-table') {
      const usedCols = props.columns.map((c) => c.dataIndex);
      const missingKey = props.columns.filter((c) => !(c.dataIndex in (props.dataSource.list[0] || {})));
      if (missingKey.length) {
        failed++;
        console.log('  FAIL 滚动表列在数据行里不存在: ' + missingKey.map((c) => c.dataIndex).join(','));
      }
      console.log('  [滚] ' + label + ' rows=' + props.dataSource.list.length + ' 列=' + usedCols.join('|') + ' 首行=' + short(_.pick(props.dataSource.list[0], usedCols)));
    } else {
      console.log('  [' + p.brickId + '] ' + short(props));
    }
  }

  // ---------- 4. 汇总 ----------
  console.log('\n=== 4. 汇总 ===');
  console.log('  表达式求值错误: ' + errors.length);
  errors.slice(0, 20).forEach((e) => console.log('    - ' + e));
  console.log('  用例失败: ' + failed);
  process.exit(errors.length || failed ? 1 : 0);
}

main();
