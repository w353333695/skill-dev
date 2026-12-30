#!/usr/bin/env node
'use strict';
/**
 * eo_page_probe.js —— 无头 Chrome 打开 EasyOps 页面，截图并收集证据（只读）。
 *
 * 用来回答「API 返回 code=0 之后，页面到底渲染成什么样」：
 *   · 截图（默认视口截图）
 *   · #dashboard-wrapper 的位置尺寸与缩放
 *   · 页面发出的 /next/api/ 网关 JSON 请求及其响应（判断数据源有没有返回、返回了什么）
 *   · 控制台报错与加载失败
 *   · 页面文本；页面里加载的全部脚本地址（查构件参数时用）
 *   · 可选：在页面里执行一段只读 JS 做 DOM 查询
 *
 * 用法:
 *   node eo_page_probe.js <url> <out.png> [选项]
 * 选项:
 *   --width 1920 --height 1080   视口尺寸（默认 1920×1080）
 *   --wait 12000                 页面 load 之后再等多少毫秒让数据与图表画完（默认 12000）
 *   --full-page                  截整页（默认只截视口）
 *   --eval "<js>"                页面就绪后执行的一段 JS 表达式，结果打印到 stdout
 *   --eval-file <file>           同上，从文件读（含引号时用这个，别在 shell 里嵌套）
 *   --eval-out <file>            把 --eval 的结果写入文件
 *   --net <file>                 把接口清单、控制台报错、加载失败写成 JSON
 *   --text <file>                把页面文本写入文件
 *   --resources <file>           把页面加载的脚本/样式地址列表写成 JSON 数组
 *   --profile <dir>              Chrome 配置目录（默认 ./tmp/eo-page-probe/profile）
 *   --cookie-file <file>         会话凭证文件（默认：当前环境 / 用户凭证目录下的 easyops-cookie.yaml，见下「环境变量」）
 *
 * 环境变量: CHROME_BIN（Chrome 可执行文件，默认依次找 /opt/chrome/chrome、google-chrome、chromium）
 *           API_CLI_ENV / API_CLI_USER（环境 / 用户，规则同 scripts/run.sh：不设 = 默认环境 / default 用户；
 *             凭证目录随之解析，用 scripts/run.sh env 可看是哪个）
 *           API_CLI_AUTH_D（直接指定凭证目录，设了就不看上面两个）
 *           API_CLI_DEPLOYMENT_ROOT（部署根，默认 ./.api-orchestrator）
 *
 * 约定与注意:
 *   · 只做 GET 页面和页面自身发出的请求，不点任何东西。
 *   · 会话凭证从部署根读取，只通过 CDP 注入浏览器，不打印、不写入任何输出文件。
 *   · Chrome 配置目录与 TMPDIR 一律在当前项目的 tmp/ 下；运行前建议 ulimit -c 0（崩溃时别留 core 文件）。
 *   · 必带 --no-sandbox（容器内没有可用沙箱）。
 *   · 容易误判的平台噪音（不是你的页面的问题）：「Duplicated route alias」、
 *     「_dev_only_getTemplatePackages() is deprecated」、eo-nav-menu 的 ResizeObserver TypeError、
 *     WebSocket … 502、饼图零值分片的 <g> attribute transform … NaN。
 *   · 使用前先确认会话没过期：
 *       scripts/run.sh --spec <easyops-cmdb.yaml> object_instance search USER --endpoint frontend \
 *         --body '{"fields":["instanceId"],"page":1,"page_size":1}'      有数据 = 会话有效
 *
 * 退出码: 0 = 页面打开并完成收集；1 = 启动失败或页面未能打开。控制台有报错不影响退出码，看输出自己判断。
 */
const { spawn } = require('child_process');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

const argv = process.argv.slice(2);
const url = argv[0];
const outPng = argv[1];
if (!url || !outPng) {
  console.error('用法: node eo_page_probe.js <url> <out.png> [选项]（--help 见文件头注释）');
  process.exit(1);
}
function opt(name, dflt) {
  const i = argv.indexOf('--' + name);
  return i >= 0 ? argv[i + 1] : dflt;
}
const WIDTH = Number(opt('width', 1920));
const HEIGHT = Number(opt('height', 1080));
const WAIT = Number(opt('wait', 12000));
const FULL_PAGE = argv.includes('--full-page');
const NET_OUT = opt('net', null);
const TEXT_OUT = opt('text', null);
const RES_OUT = opt('resources', null);
const EVAL_JS = opt('eval', null);
const EVAL_FILE = opt('eval-file', null);
const EVAL_OUT = opt('eval-out', null);
const ROOT = process.env.API_CLI_DEPLOYMENT_ROOT || path.join(process.cwd(), '.api-orchestrator');
// 默认的会话凭证文件：当前环境 / 用户的凭证目录（scripts/run.sh 按 API_CLI_ENV / API_CLI_USER 解析）下的
// easyops-cookie.yaml。已设 API_CLI_AUTH_D 时直接用它；找不到 bash / run.sh 才退回旧位置（部署根 auth.d/）。
function defaultCookieFile() {
  let authD = process.env.API_CLI_AUTH_D || '';
  if (!authD) {
    const runSh = path.join(__dirname, '..', '..', '..', '..', '..', 'scripts', 'run.sh');   // tools → … → skill 根
    const cp = require('child_process');
    let out = '';
    try {
      out = cp.execFileSync('bash', [runSh, 'env', '--exports'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
    } catch (e) {
      if (e.code !== 'ENOENT' && e.status !== 127) {          // run.sh 自己报错了（如默认环境指针内容不对）：不退回别的环境
        console.error('取环境配置失败：\n' + String(e.stdout || '') + String(e.stderr || ''));
        process.exit(1);
      }
    }
    for (const line of out.split('\n')) {
      if (line.startsWith('API_CLI_AUTH_D=')) authD = line.slice('API_CLI_AUTH_D='.length).trim();
    }
    if (!authD) authD = path.join(ROOT, 'auth.d');
  }
  return path.join(authD, 'easyops-cookie.yaml');
}
const COOKIE_FILE = opt('cookie-file', defaultCookieFile());
const WORK = path.join(process.cwd(), 'tmp', 'eo-page-probe');
const PROFILE = opt('profile', path.join(WORK, 'profile'));
const TMPDIR = path.join(WORK, 'tmp');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function findChrome() {
  const candidates = [process.env.CHROME_BIN, '/opt/chrome/chrome', 'google-chrome', 'chromium', 'chromium-browser'].filter(Boolean);
  for (const c of candidates) {
    if (c.includes(path.sep)) {
      if (fs.existsSync(c)) return c;
    } else {
      try {
        const dir = require('child_process').execSync('command -v ' + c + ' 2>/dev/null', { encoding: 'utf8' }).trim();
        if (dir) return dir;
      } catch (e) {
        /* 继续找下一个 */
      }
    }
  }
  throw new Error('找不到 Chrome：设 CHROME_BIN，或安装后重试');
}

function readCookies(file) {
  const m = fs.readFileSync(file, 'utf8').match(/cookie:\s*(.+)/);
  if (!m) throw new Error('凭证文件里没有 cookie 行: ' + file);
  return m[1].trim().split(';').map((kv) => {
    const i = kv.indexOf('=');
    return { name: kv.slice(0, i).trim(), value: kv.slice(i + 1).trim() };
  }).filter((c) => c.name);
}

function httpJson(port, p) {
  return new Promise((resolve, reject) => {
    http.get({ host: '127.0.0.1', port, path: p }, (res) => {
      let b = '';
      res.on('data', (c) => (b += c));
      res.on('end', () => {
        try {
          resolve(JSON.parse(b));
        } catch (e) {
          reject(new Error('DevTools 返回了非 JSON: ' + b.slice(0, 120)));
        }
      });
    }).on('error', reject);
  });
}

/** 极简 CDP 客户端：Node 22 自带 WebSocket，不依赖第三方包。 */
class CDP {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.id = 0;
    this.pending = {};
    this.handlers = {};
  }
  connect() {
    return new Promise((resolve, reject) => {
      this.ws = new WebSocket(this.wsUrl);
      this.ws.onopen = () => resolve();
      this.ws.onerror = () => reject(new Error('连不上 DevTools: ' + this.wsUrl.replace(/:\d+\//, ':<port>/')));
      this.ws.onmessage = (ev) => {
        let msg;
        try {
          msg = JSON.parse(ev.data);
        } catch (e) {
          return;
        }
        if (msg.id && this.pending[msg.id]) {
          const p = this.pending[msg.id];
          delete this.pending[msg.id];
          if (msg.error) p.reject(new Error(msg.error.message + ' ' + JSON.stringify(msg.error.data || '')));
          else p.resolve(msg.result);
        } else if (msg.method) {
          (this.handlers[msg.method] || []).forEach((fn) => {
            try {
              fn(msg.params);
            } catch (e) {
              /* 处理器出错不影响主流程 */
            }
          });
        }
      };
    });
  }
  send(method, params) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending[id] = { resolve, reject };
      this.ws.send(JSON.stringify({ id, method, params: params || {} }));
    });
  }
  on(event, fn) {
    (this.handlers[event] = this.handlers[event] || []).push(fn);
  }
  close() {
    try {
      this.ws.close();
    } catch (e) {
      /* ignore */
    }
  }
}

async function main() {
  for (const d of [PROFILE, TMPDIR, path.dirname(outPng)]) {
    if (!fs.existsSync(d)) fs.mkdirSync(d, { recursive: true });
  }
  // 配置目录复用时上一次的端口文件会残留，先删，避免读到过期端口
  const portFile = path.join(PROFILE, 'DevToolsActivePort');
  try {
    fs.unlinkSync(portFile);
  } catch (e) {
    /* 不存在属正常 */
  }
  const u = new URL(url);
  const chrome = spawn(findChrome(), [
    '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    '--remote-debugging-port=0', '--user-data-dir=' + PROFILE, '--no-first-run',
    '--no-default-browser-check', '--disable-extensions', '--ignore-certificate-errors',
    '--window-size=' + WIDTH + ',' + HEIGHT, 'about:blank',
  ], { env: { ...process.env, TMPDIR }, stdio: ['ignore', 'ignore', 'pipe'] });
  let chromeErr = '';
  chrome.stderr.on('data', (c) => (chromeErr += c));
  const cleanup = () => {
    try {
      chrome.kill('SIGKILL');
    } catch (e) {
      /* ignore */
    }
  };
  process.on('exit', cleanup);

  try {
    let port = null;
    for (let i = 0; i < 150 && !port; i++) {
      if (fs.existsSync(portFile)) {
        const t = fs.readFileSync(portFile, 'utf8').split('\n');
        if (t[0]) port = Number(t[0]);
      }
      if (!port) await sleep(100);
    }
    if (!port) throw new Error('Chrome 没有就绪: ' + chromeErr.slice(0, 400));
    let targets = [];
    for (let i = 0; i < 50; i++) {
      targets = await httpJson(port, '/json/list');
      if (targets.some((t) => t.type === 'page')) break;
      await sleep(100);
    }
    const page = targets.find((t) => t.type === 'page');
    if (!page) throw new Error('DevTools 里没有页面目标');
    const cdp = new CDP(page.webSocketDebuggerUrl);
    await cdp.connect();

    const consoleErrors = [];
    const failed = [];
    const apiReqs = {};
    cdp.on('Runtime.exceptionThrown', (p) => {
      const d = p.exceptionDetails || {};
      const st = (d.exception && (d.exception.description || d.exception.value)) || d.text;
      consoleErrors.push('[exception] ' + String(st).slice(0, 600));
    });
    cdp.on('Runtime.consoleAPICalled', (p) => {
      if (['error', 'warning', 'assert'].indexOf(p.type) < 0) return;
      const text = (p.args || []).map((a) => (a.value !== undefined ? a.value : a.description || a.type)).join(' ');
      consoleErrors.push('[' + p.type + '] ' + String(text).slice(0, 600));
    });
    cdp.on('Log.entryAdded', (p) => {
      const e = p.entry || {};
      if (e.level === 'error' || e.level === 'warning') {
        consoleErrors.push('[log.' + e.level + '] ' + String(e.text).slice(0, 300) + (e.url ? ' @ ' + e.url.slice(0, 160) : ''));
      }
    });
    cdp.on('Network.loadingFailed', (p) => {
      if (p.canceled) return;
      failed.push('[loadingFailed] ' + p.errorText + ' ' + p.type);
    });
    cdp.on('Network.responseReceived', (p) => {
      const r = p.response || {};
      if (r.status >= 400) failed.push('[http ' + r.status + '] ' + r.url.slice(0, 200));
      if (r.mimeType && r.mimeType.indexOf('json') >= 0 && /\/next\/api\//.test(r.url)) apiReqs[p.requestId] = r.url;
    });

    for (const d of ['Page.enable', 'Runtime.enable', 'Log.enable', 'Network.enable', 'Security.enable']) {
      await cdp.send(d);
    }
    await cdp.send('Security.setIgnoreCertificateErrors', { ignore: true });
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false });

    if (fs.existsSync(COOKIE_FILE)) {
      for (const c of readCookies(COOKIE_FILE)) {
        const res = await cdp.send('Network.setCookie', {
          name: c.name, value: c.value, domain: u.hostname, path: '/', secure: u.protocol === 'https:',
        });
        if (!res.success) throw new Error('会话注入失败: ' + c.name);
      }
    } else {
      console.log('提示: 没找到会话凭证文件，按未登录打开（' + COOKIE_FILE + '）');
    }

    const loaded = new Promise((resolve) => cdp.on('Page.loadEventFired', resolve));
    await cdp.send('Page.navigate', { url });
    await Promise.race([loaded, sleep(30000)]);
    await sleep(WAIT);

    const evaluate = async (expression) => {
      const r = await cdp.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
      if (r.exceptionDetails) {
        throw new Error('页面内脚本出错: ' + JSON.stringify(r.exceptionDetails.exception || r.exceptionDetails.text).slice(0, 600));
      }
      return r.result.value;
    };

    const info = JSON.parse(await evaluate(`(() => {
      const w = document.querySelector('#dashboard-wrapper');
      return JSON.stringify({
        title: document.title,
        href: location.href,
        wrapper: w ? { rect: w.getBoundingClientRect().toJSON(), transform: getComputedStyle(w).transform } : null,
        bodyText: document.body.innerText
      });
    })()`));
    const resources = await evaluate(`JSON.stringify(performance.getEntriesByType('resource').map(e => e.name))`);

    const shot = await cdp.send('Page.captureScreenshot', {
      format: 'png',
      captureBeyondViewport: FULL_PAGE,
      clip: FULL_PAGE ? undefined : undefined,
    });
    fs.writeFileSync(outPng, Buffer.from(shot.data, 'base64'));

    const apis = [];
    for (const reqId of Object.keys(apiReqs)) {
      let body;
      try {
        body = (await cdp.send('Network.getResponseBody', { requestId: reqId })).body;
      } catch (e) {
        body = '<取不到响应体: ' + String(e.message).slice(0, 80) + '>';
      }
      apis.push({ url: apiReqs[reqId], bodyBytes: String(body).length, bodyHead: String(body).slice(0, 1200) });
    }

    let evalValue;
    const js = EVAL_FILE ? fs.readFileSync(EVAL_FILE, 'utf8') : EVAL_JS;
    if (js) {
      evalValue = await evaluate(js);
      const text = typeof evalValue === 'string' ? evalValue : JSON.stringify(evalValue);
      if (EVAL_OUT) {
        fs.writeFileSync(EVAL_OUT, text, 'utf8');
        console.log('eval → ' + EVAL_OUT + ' (' + text.length + ' 字符)');
      } else {
        console.log('eval: ' + text.slice(0, 4000));
      }
    }

    const report = { href: info.href, title: info.title, wrapper: info.wrapper, consoleErrors, failed, apis };
    if (NET_OUT) fs.writeFileSync(NET_OUT, JSON.stringify(report, null, 1), 'utf8');
    if (TEXT_OUT) fs.writeFileSync(TEXT_OUT, info.bodyText, 'utf8');
    if (RES_OUT) fs.writeFileSync(RES_OUT, resources, 'utf8');

    console.log('href        : ' + info.href);
    console.log('title       : ' + info.title);
    console.log('wrapper     : ' + JSON.stringify(info.wrapper));
    console.log('screenshot  : ' + outPng + ' (' + fs.statSync(outPng).size + ' 字节)');
    console.log('接口请求数  : ' + apis.length);
    apis.forEach((a) => console.log('   ' + String(a.bodyBytes).padStart(8) + ' 字节  ' + a.url.replace(/^https?:\/\/[^/]+/, '').slice(0, 150)));
    console.log('加载失败    : ' + failed.length);
    failed.slice(0, 15).forEach((f) => console.log('   ' + f));
    console.log('控制台报错/警告: ' + consoleErrors.length + '（先滤掉文件头列的平台噪音再看）');
    consoleErrors.slice(0, 30).forEach((f) => console.log('   ' + f.replace(/\s+/g, ' ')));
    if (/\/next\/auth\/login/.test(info.href)) console.log('注意: 当前停在登录页——会话已失效，截图不是目标页面。');
    cdp.close();
  } finally {
    cleanup();
  }
}

main().catch((e) => {
  console.error('eo_page_probe 失败: ' + ((e && e.stack) || e));
  process.exit(1);
});
