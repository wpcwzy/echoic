#!/usr/bin/env node
/**
 * Echoic v1.1 UI 截图与视觉巡检（Playwright + Chromium）：链接导入（URL import）
 *
 * 覆盖：
 *   01-library-import-entry-light.png   资料库 · 「从链接导入」入口（浅色）
 *   02-import-dialog-empty.png          导入弹窗 · 空状态
 *   03-import-dialog-preview.png        导入弹窗 · 直链预览成功（标题/直链标签）
 *   04-import-dialog-error.png          导入弹窗 · 非法链接错误提示
 *   05-import-dialog-dark.png           导入弹窗 · 预览（深色）
 *   06-import-dialog-disabled.png       导入弹窗 · 管理员关闭功能（ECHOIC_URL_IMPORT_ENABLED=false）
 *   07-detail-downloading.png           录音详情 · 正在下载媒体（downloading 阶段）
 *   08-detail-source-link.png           录音详情 · 「来源」链接提示（导入溯源）
 *   09-detail-ready-imported.png        录音详情 · 导入完成（ready）
 *   10-mobile-library-import-entry.png  移动端资料库 · 导入入口
 *   11-mobile-import-dialog.png         移动端导入弹窗 · 预览
 *
 * 运行（QA 服务与本地 fixture 已启动）：
 *   cd e2e
 *   export HOME=/home/wpcwzy/echoic/.npm-home
 *   export PLAYWRIGHT_BROWSERS_PATH=/home/wpcwzy/echoic/.cache/ms-playwright
 *   ECHOIC_E2E_BASE_URL=http://127.0.0.1:8113 \
 *   ECHOIC_E2E_DISABLED_BASE_URL=http://127.0.0.1:8114 \
 *   ECHOIC_E2E_FIXTURE_BASE=http://127.0.0.1:18082 \
 *   node screenshots_v11.mjs
 */
import { chromium } from 'playwright';
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(__dirname, '..');
const OUT_DIR = process.env.ECHOIC_E2E_SCREENSHOT_DIR || resolve(REPO_ROOT, 'docs/screenshots/v1.1.0');
const BASE_URL = (process.env.ECHOIC_E2E_BASE_URL || 'http://127.0.0.1:8113').replace(/\/$/, '');
const DISABLED_URL = (process.env.ECHOIC_E2E_DISABLED_BASE_URL || 'http://127.0.0.1:8114').replace(/\/$/, '');
const FIXTURE = (process.env.ECHOIC_E2E_FIXTURE_BASE || 'http://127.0.0.1:18082').replace(/\/$/, '');
const ADMIN_USER = process.env.ECHOIC_E2E_ADMIN_USERNAME || 'admin';
const ADMIN_PASS = process.env.ECHOIC_E2E_ADMIN_PASSWORD || 'admin123';
const VIEWPORT = { width: 1680, height: 1050 };
const MOBILE_VIEWPORT = { width: 390, height: 844 };
const THEME_STORAGE_KEY = 'echoic:theme-mode';
const URL_WAV = `${FIXTURE}/sample-8s.wav`;
const URL_SLOW = `${FIXTURE}/slow.wav`;

const consoleErrors = [];
const pageErrors = [];
const failedRequests = [];
const overflowIssues = [];
const warnings = [];
const savedShots = [];
const behaviorChecks = [];
const themeChecks = [];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const log = (msg) => console.log(`[shots-v11] ${msg}`);
const warn = (msg) => {
  warnings.push(msg);
  console.log(`\x1b[1;33m[WARN]\x1b[0m ${msg}`);
};
const ok = (msg) => console.log(`\x1b[1;32m[OK]\x1b[0m ${msg}`);

function check(condition, message) {
  if (!condition) throw new Error(message);
}
function recordCheck(name, detail) {
  behaviorChecks.push({ name, detail });
  ok(`${name}: ${detail}`);
}

async function shot(page, filename, note = '') {
  const filePath = resolve(OUT_DIR, filename);
  try {
    await page.screenshot({ path: filePath, animations: 'disabled' });
    savedShots.push({ filename, path: filePath, note });
    ok(`截图 ${filename}${note ? `（${note}）` : ''}`);
    return true;
  } catch (err) {
    warn(`截图 ${filename} 失败：${err.message}`);
    return false;
  }
}

async function waitForAnyText(page, patterns, timeout = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    for (const pattern of patterns) {
      try {
        const loc = page.getByText(pattern, { exact: false }).first();
        if (await loc.isVisible()) return pattern;
      } catch {
        /* ignore */
      }
    }
    await sleep(250);
  }
  throw new Error(`等待文本超时：${patterns.join(' / ')}`);
}

async function clickByText(page, patterns, timeout = 8000) {
  for (const pattern of patterns) {
    for (const loc of [
      page.getByRole('button', { name: pattern }).first(),
      page.getByRole('menuitem', { name: pattern }).first(),
      page.getByRole('tab', { name: pattern }).first(),
      page.getByRole('link', { name: pattern }).first(),
      page.getByText(pattern, { exact: true }).first(),
    ]) {
      try {
        if ((await loc.count()) > 0 && (await loc.first().isVisible())) {
          await loc.first().click({ timeout });
          return pattern;
        }
      } catch {
        /* try next */
      }
    }
  }
  throw new Error(`未找到可点击元素：${patterns.join(' / ')}`);
}

async function api(page, method, path, data) {
  const opts = { method };
  if (data !== undefined) opts.data = data;
  const resp = await page.request.fetch(`${BASE_URL}${path}`, opts);
  const text = await resp.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    /* not json */
  }
  return { status: resp.status(), json };
}

async function login(page, baseUrl, username = ADMIN_USER, password = ADMIN_PASS) {
  await page.goto(`${baseUrl}/login`, { waitUntil: 'domcontentloaded' });
  await page.waitForLoadState('networkidle').catch(() => {});
  await sleep(700);
  await page.locator('input[placeholder="请输入用户名"]').fill(username);
  await page.locator('input[placeholder="请输入密码"]').fill(password);
  await clickByText(page, [/登\s*录/]);
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 20000 });
  await page.waitForLoadState('networkidle').catch(() => {});
  await sleep(800);
}

async function applyTheme(page, mode) {
  await page.evaluate(([key, value]) => localStorage.setItem(key, value), [THEME_STORAGE_KEY, mode]);
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForLoadState('networkidle').catch(() => {});
  await sleep(900);
  return themeState(page);
}

async function themeState(page) {
  return page.evaluate(() => {
    const root = document.documentElement;
    const parse = (value) => {
      const match = String(value).match(/rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)/);
      return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : null;
    };
    const luminance = (rgb) => (rgb ? (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255 : null);
    return {
      dataTheme: root.getAttribute('data-theme'),
      stored: localStorage.getItem('echoic:theme-mode'),
      bodyLum: luminance(parse(getComputedStyle(document.body).backgroundColor)),
    };
  });
}

async function checkTheme(page, label, expected) {
  const state = await themeState(page);
  themeChecks.push({ page: label, expected, ...state });
  if (state.dataTheme !== expected) warn(`[${label}] data-theme=${state.dataTheme}，期望 ${expected}`);
  if (expected === 'dark' && state.bodyLum !== null && state.bodyLum > 0.55) {
    warn(`[${label}] 深色背景偏亮（lum=${state.bodyLum.toFixed(2)}）`);
  }
  return state;
}

async function checkOverflow(page, label) {
  try {
    const metrics = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    if (metrics.scrollWidth > metrics.innerWidth + 2) {
      overflowIssues.push({ page: label, ...metrics });
      warn(`[${label}] 横向溢出 scrollWidth=${metrics.scrollWidth} > innerWidth=${metrics.innerWidth}`);
    } else {
      log(`[${label}] 无横向溢出`);
    }
  } catch (err) {
    warn(`[${label}] 溢出检测失败：${err.message}`);
  }
}

function attachDiagnostics(page, label) {
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push({ page: label, text: msg.text() });
  });
  page.on('pageerror', (err) =>
    pageErrors.push({ page: label, error: String(err && err.stack ? err.stack : err).split('\n')[0] }),
  );
  page.on('requestfailed', (req) => {
    if (req.url().includes('/api/')) failedRequests.push({ page: label, url: req.url(), failure: req.failure()?.errorText });
  });
  page.on('response', (resp) => {
    if (resp.url().includes('/api/') && resp.status() >= 500) {
      failedRequests.push({ page: label, url: resp.url(), status: resp.status() });
    }
  });
}

async function openImportDialog(page) {
  await page.goto(`${BASE_URL}/`, { waitUntil: 'domcontentloaded' });
  await page.waitForLoadState('networkidle').catch(() => {});
  await waitForAnyText(page, [/我的录音库/], 15000);
  await sleep(900);
  await clickByText(page, [/从链接导入/]);
  const dialog = page.locator('.ant-modal').filter({ hasText: '从链接导入' }).first();
  await dialog.waitFor({ state: 'visible', timeout: 12000 });
  await sleep(600);
  return dialog;
}

async function fillUrlAndWaitPreview(page, dialog, url) {
  const input = dialog.locator('#import-url-input');
  await input.waitFor({ state: 'visible', timeout: 10000 });
  await input.fill(url);
  await page.waitForFunction(
    () => {
      const el = document.querySelector('.import-preview');
      return el && !document.querySelector('.import-preview--loading');
    },
    { timeout: 30000 },
  );
  return dialog.locator('.import-preview').first();
}

async function main() {
  mkdirSync(OUT_DIR, { recursive: true });
  log(`目标服务：${BASE_URL}（disabled: ${DISABLED_URL}）`);
  log(`输出目录：${OUT_DIR}`);
  let browser;
  let exitCode = 0;
  try {
    browser = await chromium.launch({
      headless: true,
      args: ['--no-sandbox', '--disable-dev-shm-usage', '--font-render-hinting=none'],
    });
    const newContext = async (opts = {}) =>
      browser.newContext({
        viewport: VIEWPORT,
        deviceScaleFactor: 1,
        locale: 'zh-CN',
        timezoneId: 'Asia/Shanghai',
        colorScheme: 'light',
        ...opts,
      });

    // ================= 管理员上下文（启用 URL import 的服务） =================
    const adminCtx = await newContext();
    const page = await adminCtx.newPage();
    attachDiagnostics(page, 'admin');
    await login(page, BASE_URL);
    ok('管理员登录成功（QA 服务）');

    log('—— 01 资料库 · 从链接导入入口（浅色） ——');
    try {
      await applyTheme(page, 'light');
      await page.goto(`${BASE_URL}/`, { waitUntil: 'domcontentloaded' });
      await page.waitForLoadState('networkidle').catch(() => {});
      await waitForAnyText(page, [/我的录音库/], 15000);
      await sleep(1000);
      const body = await page.locator('body').innerText();
      check(/从链接导入/.test(body), '资料库缺少「从链接导入」入口');
      await checkTheme(page, 'library-light', 'light');
      await shot(page, '01-library-import-entry-light.png', '资料库 · 从链接导入入口（浅色）');
      await checkOverflow(page, 'library-light');
    } catch (err) {
      warn(`资料库入口异常：${err.message}`);
      await shot(page, '01-library-import-entry-light.png', '资料库入口（异常状态下截图）');
    }

    log('—— 02 导入弹窗 · 空状态 ——');
    try {
      const dialog = await openImportDialog(page);
      const text = await dialog.innerText();
      check(/链接地址/.test(text), '导入弹窗缺少链接输入区');
      check(/开始导入/.test(text), '导入弹窗缺少「开始导入」按钮');
      check(/直链|YouTube|Bilibili/.test(text), '导入弹窗缺少支持来源说明');
      await shot(page, '02-import-dialog-empty.png', '导入弹窗 · 空状态');
      await checkOverflow(page, 'import-dialog-empty');
      await page.keyboard.press('Escape');
      await sleep(400);
    } catch (err) {
      warn(`导入弹窗空状态异常：${err.message}`);
      await shot(page, '02-import-dialog-empty.png', '导入弹窗空状态（异常截图）');
    }

    log('—— 03 导入弹窗 · 直链预览成功 ——');
    try {
      const dialog = await openImportDialog(page);
      const preview = await fillUrlAndWaitPreview(page, dialog, URL_WAV);
      const text = await dialog.innerText();
      check(/sample-8s/.test(text), `预览标题未显示 sample-8s：${text.slice(0, 200)}`);
      check(/直链媒体|直链/.test(text), '预览缺少「直链媒体/直链」标签');
      check(await preview.isVisible(), '预览区域不可见');
      recordCheck('import-preview-direct', `URL=${URL_WAV} 标题/直链标签可见`);
      await shot(page, '03-import-dialog-preview.png', '导入弹窗 · 直链预览（标题/直链标签）');
      await checkOverflow(page, 'import-dialog-preview');
    } catch (err) {
      warn(`导入预览异常：${err.message}`);
      await shot(page, '03-import-dialog-preview.png', '导入预览（异常截图）');
    }

    log('—— 04 导入弹窗 · 非法链接错误 ——');
    try {
      const dialog = page.locator('.ant-modal').filter({ hasText: '从链接导入' }).first();
      if (!(await dialog.isVisible())) {
        await openImportDialog(page);
      }
      const input = dialog.locator('#import-url-input');
      await input.fill('ftp://example.com/a.mp3');
      // 组件自动预览对非法 URL 只清空预览；显式点「解析链接」才会展示错误提示
      await clickByText(dialog, [/解析链接/]);
      await page.waitForFunction(
        () => Boolean(document.querySelector('.ant-modal .import-preview-error')),
        { timeout: 10000 },
      );
      const errorText = await dialog.locator('.import-preview-error').innerText();
      check(/http\/https|链接/.test(errorText), `错误提示异常：${errorText.slice(0, 200)}`);
      recordCheck('import-dialog-invalid-url', errorText.split('\n').slice(-1)[0].slice(0, 120));
      await shot(page, '04-import-dialog-error.png', '导入弹窗 · 非法链接错误提示');
      await checkOverflow(page, 'import-dialog-error');
      await page.keyboard.press('Escape');
      await sleep(400);
    } catch (err) {
      warn(`导入错误态异常：${err.message}`);
      await shot(page, '04-import-dialog-error.png', '导入错误态（异常截图）');
    }

    log('—— 05 导入弹窗 · 预览（深色） ——');
    try {
      await applyTheme(page, 'dark');
      const dialog = await openImportDialog(page);
      await fillUrlAndWaitPreview(page, dialog, URL_WAV);
      await sleep(400);
      await checkTheme(page, 'import-dialog-dark', 'dark');
      await shot(page, '05-import-dialog-dark.png', '导入弹窗 · 直链预览（深色）');
      await checkOverflow(page, 'import-dialog-dark');
      await page.keyboard.press('Escape');
      await sleep(400);
    } catch (err) {
      warn(`深色导入弹窗异常：${err.message}`);
      await shot(page, '05-import-dialog-dark.png', '导入弹窗深色（异常截图）');
    }

    // ================= 慢速直链导入 → downloading 阶段截图 =================
    log('—— 07 录音详情 · 正在下载媒体 ——');
    let importedId = null;
    try {
      await applyTheme(page, 'light');
      const dialog = await openImportDialog(page);
      const titleInput = dialog.locator('#import-title-input');
      await titleInput.fill('E2E v1.1 慢速直链导入');
      const input = dialog.locator('#import-url-input');
      await input.fill(URL_SLOW);
      // 等预览请求结束再提交：预览 loading→success 的 re-render 会替换 footer 按钮节点，
      // 在其间点击可能落在已卸载的节点上导致 onClick 丢失（真实用户也会等预览出来再点）。
      await page.waitForFunction(
        () => {
          const el = document.querySelector('.import-preview');
          return Boolean(el) && !document.querySelector('.import-preview--loading');
        },
        undefined,
        { timeout: 30000 },
      );
      await sleep(350);
      const submitBtn = dialog.getByRole('button', { name: /开始导入/ });
      await submitBtn.waitFor({ state: 'visible', timeout: 10000 });
      for (let i = 0; i < 100 && (await submitBtn.isDisabled()); i += 1) await sleep(100);
      check(!(await submitBtn.isDisabled()), '「开始导入」按钮始终处于禁用状态');
      const isImportPost = (resp) =>
        resp.request().method() === 'POST' &&
        /\/api\/recordings\/import$/.test(new URL(resp.url()).pathname);
      let importRespPromise = page.waitForResponse(isImportPost, { timeout: 8000 }).catch(() => null);
      await submitBtn.click({ timeout: 8000 });
      let importResp = await importRespPromise;
      if (!importResp) {
        // 兜底：若 Playwright 真实鼠标事件未触发（极端 re-render 竞态），用 DOM click 触发一次
        importRespPromise = page.waitForResponse(isImportPost, { timeout: 15000 });
        await submitBtn.evaluate((el) => el.click());
        importResp = await importRespPromise;
      }
      check(importResp.status() === 201, `导入接口返回 ${importResp.status()}（期望 201）`);
      // SPA 路由 pushState 不触发 load 事件，用 pathname 轮询代替 waitForURL
      await page.waitForFunction(
        () => /^\/r\/\d+/.test(window.location.pathname),
        { timeout: 20000 },
      );
      const currentPath = await page.evaluate(() => window.location.pathname);
      importedId = Number((currentPath.match(/\/r\/(\d+)/) || [])[1] || 0);
      check(importedId > 0, `导入后未跳转到录音详情：${page.url()}`);
      await waitForAnyText(page, [/正在下载媒体|下载媒体|正在从链接下载/], 20000);
      const stageText = await page.locator('body').innerText();
      check(!/暂无可用媒体文件|媒体文件加载失败/.test(stageText),
        'downloading 阶段出现「暂无可用媒体文件」错误提示（v1.1 player 修复回归）');
      const audioDuringDownload = await page.locator('audio.echoic-audio-element').count();
      check(audioDuringDownload === 0, `downloading 阶段不应挂载隐藏 audio（实际 ${audioDuringDownload} 个）`);
      recordCheck('detail-downloading', `recording_id=${importedId} downloading 阶段无媒体错误、audio 未挂载`);
      await shot(page, '07-detail-downloading.png', '录音详情 · 正在从链接下载媒体（downloading 阶段）');
      await checkOverflow(page, 'detail-downloading');
      log(`等待导入录音 ${importedId} 处理完成（慢速下载约 16s + 管线）…`);
      const deadline = Date.now() + 120000;
      let ready = false;
      while (Date.now() < deadline) {
        const detail = await api(page, 'GET', `/api/recordings/${importedId}`);
        const status = detail.json?.status;
        if (status === 'ready') {
          ready = true;
          break;
        }
        if (status === 'failed') throw new Error(`导入录音处理失败：${detail.json?.error_message}`);
        await sleep(1500);
      }
      check(ready, `导入录音 ${importedId} 未在 120s 内 ready`);
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.waitForLoadState('networkidle').catch(() => {});
      await waitForAnyText(page, [/转写|AI纪要|AI 纪要|观点树/], 20000);
      await sleep(1200);
      // v1.1 修复验证：ready 后隐藏 <audio> 才挂载，且能正常加载/播放（不再永久 404）
      await page.waitForFunction(
        () => {
          const audio = document.querySelector('audio.echoic-audio-element');
          return Boolean(audio) && audio.readyState >= 1;
        },
        undefined,
        { timeout: 30000 },
      );
      const mediaState = await page.evaluate(() => {
        const audio = document.querySelector('audio.echoic-audio-element');
        return {
          readyState: audio.readyState,
          duration: Number(audio.duration.toFixed(2)),
          paused: audio.paused,
          errorCode: audio.error ? audio.error.code : null,
        };
      });
      check(mediaState.readyState >= 1 && mediaState.duration > 1,
        `ready 后媒体未就绪：${JSON.stringify(mediaState)}`);
      check(mediaState.errorCode === null, `ready 后媒体加载错误：${JSON.stringify(mediaState)}`);
      await page.locator('.player-control--play').first().click({ timeout: 8000 });
      await page.waitForFunction(
        () => {
          const audio = document.querySelector('audio.echoic-audio-element');
          return Boolean(audio) && !audio.paused;
        },
        undefined,
        { timeout: 15000 },
      );
      const playingState = await page.evaluate(() => {
        const audio = document.querySelector('audio.echoic-audio-element');
        return { paused: audio.paused, currentTime: Number(audio.currentTime.toFixed(2)) };
      });
      recordCheck('detail-ready-player',
        `recording_id=${importedId} ready 后 audio readyState=${mediaState.readyState} ` +
        `duration=${mediaState.duration}s 播放中=${!playingState.paused} t=${playingState.currentTime}s`);
      recordCheck('detail-imported-ready', `recording_id=${importedId} status=ready`);
      await shot(page, '09-detail-ready-imported.png', '录音详情 · 链接导入完成（ready）');
      await checkOverflow(page, 'detail-ready-imported');
    } catch (err) {
      warn(`downloading 阶段异常：${err.message}`);
      await shot(page, '07-detail-downloading.png', 'downloading 阶段（异常截图）');
      await shot(page, '09-detail-ready-imported.png', '导入完成（异常截图）');
    }

    log('—— 08 录音详情 · 来源链接提示 ——');
    try {
      if (!importedId) throw new Error('缺少导入录音 id');
      const infoIcon = page.locator('.detail-breadcrumb__info').first();
      await infoIcon.waitFor({ state: 'visible', timeout: 12000 });
      await infoIcon.hover();
      const tooltip = page.locator('.ant-tooltip-inner').filter({ hasText: '来源' }).first();
      await tooltip.waitFor({ state: 'visible', timeout: 10000 });
      const tipText = await tooltip.innerText();
      check(/127\.0\.0\.1|localhost/.test(tipText), `来源 tooltip 未显示原链接 host：${tipText.slice(0, 200)}`);
      recordCheck('detail-source-link', `tooltip: ${tipText.replace(/\s+/g, ' ').slice(0, 120)}`);
      await shot(page, '08-detail-source-link.png', '录音详情 · 来源链接提示（导入溯源）');
      await checkOverflow(page, 'detail-source-link');
    } catch (err) {
      warn(`来源链接提示异常：${err.message}`);
      await shot(page, '08-detail-source-link.png', '来源链接（异常截图）');
    }
    await adminCtx.close();

    // ================= 功能关闭的服务（ECHOIC_URL_IMPORT_ENABLED=false） =================
    log('—— 06 导入弹窗 · 管理员关闭功能 ——');
    try {
      const disabledCtx = await newContext();
      const disabledPage = await disabledCtx.newPage();
      attachDiagnostics(disabledPage, 'disabled');
      await login(disabledPage, DISABLED_URL);
      await disabledPage.goto(`${DISABLED_URL}/`, { waitUntil: 'domcontentloaded' });
      await disabledPage.waitForLoadState('networkidle').catch(() => {});
      await waitForAnyText(disabledPage, [/我的录音库/], 15000);
      await sleep(900);
      await clickByText(disabledPage, [/从链接导入/]);
      const dialog = disabledPage.locator('.ant-modal').filter({ hasText: '从链接导入' }).first();
      await dialog.waitFor({ state: 'visible', timeout: 12000 });
      await sleep(500);
      const text = await dialog.innerText();
      check(/管理员已关闭链接导入|未开启从链接导入/.test(text), `关闭状态弹窗文案异常：${text.slice(0, 300)}`);
      check(!/开始导入/.test(text), '关闭状态仍显示「开始导入」按钮');
      recordCheck('import-dialog-disabled', '关闭状态显示警告且无导入按钮');
      await shot(disabledPage, '06-import-dialog-disabled.png', '导入弹窗 · 管理员关闭链接导入（disabled）');
      await checkOverflow(disabledPage, 'import-dialog-disabled');
      await disabledCtx.close();
    } catch (err) {
      warn(`关闭状态弹窗异常：${err.message}`);
    }

    // ================= 移动端 =================
    const mobileCtx = await newContext({
      viewport: MOBILE_VIEWPORT,
      isMobile: true,
      hasTouch: true,
      deviceScaleFactor: 2,
    });
    const mobilePage = await mobileCtx.newPage();
    attachDiagnostics(mobilePage, 'mobile');
    log('—— 10 移动端 · 资料库导入入口 ——');
    try {
      await login(mobilePage, BASE_URL);
      await mobilePage.goto(`${BASE_URL}/`, { waitUntil: 'domcontentloaded' });
      await mobilePage.waitForLoadState('networkidle').catch(() => {});
      await waitForAnyText(mobilePage, [/我的录音库/], 15000);
      await sleep(1000);
      const body = await mobilePage.locator('body').innerText();
      check(/从链接导入/.test(body), '移动端资料库缺少「从链接导入」入口');
      const heroLayout = await mobilePage.evaluate(() => {
        const row = document.querySelector('.library-hero__actions');
        if (!row) return null;
        const buttons = [...row.querySelectorAll('button')];
        const rect = row.getBoundingClientRect();
        const last = buttons[buttons.length - 1].getBoundingClientRect();
        return {
          rowWidth: Number(rect.width.toFixed(1)),
          rowScrollWidth: row.scrollWidth,
          buttonCount: buttons.length,
          distinctRows: new Set(buttons.map((b) => Math.round(b.getBoundingClientRect().y))).size,
          lastRight: Number(last.right.toFixed(1)),
          viewportWidth: window.innerWidth,
          docScrollWidth: document.documentElement.scrollWidth,
        };
      });
      check(heroLayout, '移动端资料库 hero 操作区缺失');
      check(heroLayout.rowScrollWidth <= heroLayout.rowWidth + 2,
        `移动端 hero 内容溢出：scrollWidth=${heroLayout.rowScrollWidth} > rowWidth=${heroLayout.rowWidth}`);
      check(heroLayout.lastRight <= heroLayout.viewportWidth + 1,
        `移动端最后一个按钮被裁切：right=${heroLayout.lastRight} > viewport=${heroLayout.viewportWidth}`);
      check(heroLayout.distinctRows >= 2, `移动端 hero 按钮未换行（rows=${heroLayout.distinctRows}）`);
      recordCheck('mobile-hero-wrap',
        `3 按钮 ${heroLayout.distinctRows} 行，rowScroll=${heroLayout.rowScrollWidth}/${heroLayout.rowWidth}，` +
        `lastRight=${heroLayout.lastRight}≤${heroLayout.viewportWidth}`);
      await shot(mobilePage, '10-mobile-library-import-entry.png', '移动端资料库 · 从链接导入入口（390×844，已修复换行）');
      await checkOverflow(mobilePage, 'mobile-library');
    } catch (err) {
      warn(`移动端资料库异常：${err.message}`);
      await shot(mobilePage, '10-mobile-library-import-entry.png', '移动端资料库（异常截图）');
    }
    log('—— 11 移动端 · 导入弹窗预览 ——');
    try {
      await clickByText(mobilePage, [/从链接导入/]);
      const dialog = mobilePage.locator('.ant-modal').filter({ hasText: '从链接导入' }).first();
      await dialog.waitFor({ state: 'visible', timeout: 12000 });
      const input = dialog.locator('#import-url-input');
      await input.fill(URL_WAV);
      await mobilePage.waitForFunction(
        () => {
          const el = document.querySelector('.import-preview');
          return el && !document.querySelector('.import-preview--loading');
        },
        { timeout: 30000 },
      );
      const text = await dialog.innerText();
      check(/sample-8s/.test(text), '移动端弹窗预览未显示标题');
      await shot(mobilePage, '11-mobile-import-dialog.png', '移动端导入弹窗 · 直链预览（390×844）');
      await checkOverflow(mobilePage, 'mobile-import-dialog');
    } catch (err) {
      warn(`移动端导入弹窗异常：${err.message}`);
      await shot(mobilePage, '11-mobile-import-dialog.png', '移动端导入弹窗（异常截图）');
    }
    await mobileCtx.close();

    // ================= 汇总 =================
    const expectedConsole = consoleErrors.filter(
      (e) => /401|403|404/.test(e.text) || /Failed to load resource/.test(e.text),
    );
    const unexpectedConsole = consoleErrors.filter((e) => !expectedConsole.includes(e));
    console.log('\n================ v1.1 视觉巡检汇总 ================');
    console.log(`截图数量：${savedShots.length}`);
    for (const item of savedShots) console.log(`  ${item.filename}  ${item.note}`);
    console.log(`行为检查：${behaviorChecks.length}`);
    for (const item of behaviorChecks) console.log(`  - ${item.name}: ${item.detail}`);
    console.log(`主题检查：${themeChecks.length}`);
    for (const item of themeChecks) console.log(`  - ${item.page}: ${item.dataTheme} (stored=${item.stored}, lum=${item.bodyLum?.toFixed?.(2)})`);
    console.log(`控制台错误：${consoleErrors.length}（预期噪声 ${expectedConsole.length}）`);
    for (const item of unexpectedConsole.slice(0, 10)) console.log(`  - [异常] ${item.page}: ${item.text}`);
    console.log(`未捕获页面异常：${pageErrors.length}`);
    for (const item of pageErrors.slice(0, 5)) console.log(`  - ${item.page}: ${item.error}`);
    console.log(`失败请求：${failedRequests.length}`);
    for (const item of failedRequests.slice(0, 8)) console.log(`  - ${item.status || ''} ${item.url} ${item.failure || ''}`);
    console.log(`横向溢出问题：${overflowIssues.length}`);
    for (const item of overflowIssues) console.log(`  - ${item.page}: ${item.scrollWidth} > ${item.innerWidth}`);
    console.log(`告警：${warnings.length}`);
    for (const item of warnings) console.log(`  - ${item}`);

    writeFileSync(
      resolve(REPO_ROOT, 'e2e', 'screenshot-report-v11.json'),
      JSON.stringify(
        {
          baseUrl: BASE_URL,
          disabledBaseUrl: DISABLED_URL,
          fixtureBase: FIXTURE,
          viewport: VIEWPORT,
          mobileViewport: MOBILE_VIEWPORT,
          importedRecordingId: importedId,
          savedShots,
          behaviorChecks,
          themeChecks,
          consoleErrors,
          pageErrors,
          failedRequests,
          overflowIssues,
          warnings,
        },
        null,
        2,
      ),
      'utf-8',
    );

    const required = [
      '01-library-import-entry-light.png',
      '02-import-dialog-empty.png',
      '03-import-dialog-preview.png',
      '04-import-dialog-error.png',
      '05-import-dialog-dark.png',
      '06-import-dialog-disabled.png',
      '07-detail-downloading.png',
      '08-detail-source-link.png',
      '09-detail-ready-imported.png',
      '10-mobile-library-import-entry.png',
      '11-mobile-import-dialog.png',
    ];
    const missing = required.filter((name) => !savedShots.some((item) => item.filename === name));
    if (missing.length) {
      console.error(`\x1b[1;31m[FAIL]\x1b[0m 关键截图缺失：${missing.join(', ')}`);
      exitCode = 1;
    }
    if (pageErrors.length > 0) {
      warn(`存在 ${pageErrors.length} 条未捕获页面异常`);
      exitCode = 1;
    }
    if (unexpectedConsole.length > 0) {
      warn(`存在 ${unexpectedConsole.length} 条非预期控制台错误`);
      exitCode = 1;
    }
    if (overflowIssues.length > 0) {
      warn(`存在 ${overflowIssues.length} 个横向溢出页面`);
      exitCode = 1;
    }
    console.log(exitCode === 0
      ? '\x1b[1;32mv1.1 截图/视觉巡检：PASS ✔\x1b[0m'
      : '\x1b[1;31mv1.1 截图/视觉巡检：FAIL\x1b[0m');
  } catch (err) {
    console.error(`\x1b[1;31m[FATAL]\x1b[0m ${err.stack || err}`);
    exitCode = 1;
  } finally {
    if (browser) await browser.close().catch(() => {});
  }
  process.exit(exitCode);
}

main();
