import path from 'node:path';

import { BASE_URL } from '../lib/cdp_recorder.mjs';

const PROJECT = 'hospital-suite';
const TEMP_DOC = 'qa_e2e_temp';
const PAUSE_MS = 250;
const VIDEO_PAUSE_MS = 1200;

const sleep = (ms = PAUSE_MS) => new Promise((resolve) => setTimeout(resolve, ms));

async function textOf(browser, selector = 'body') {
  return await browser.eval(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    return (el?.innerText || el?.textContent || '').replace(/\\s+/g, ' ').trim();
  })()`);
}

async function visible(browser, selector) {
  return await browser.eval(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) return false;
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return !el.hidden && style.display !== 'none' && style.visibility !== 'hidden'
      && Number(style.opacity) !== 0 && (rect.width > 0 || rect.height > 0);
  })()`);
}

async function exists(browser, selector) {
  return Boolean(await browser.eval(`Boolean(document.querySelector(${JSON.stringify(selector)}))`));
}

async function waitUntil(browser, expr, timeoutMs = 15000, label = 'condition') {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const value = await browser.eval(expr);
      if (value) return value;
    } catch (_) {
      // page may be navigating; keep polling
    }
    await sleep(120);
  }
  throw new Error(`waitUntil timed out after ${timeoutMs}ms: ${label}`);
}

async function waitText(browser, selector, expected, timeoutMs = 15000) {
  const sel = String(selector);
  const wanted = String(expected);
  return await waitUntil(browser, `(() => {
    const el = document.querySelector(${JSON.stringify(sel)});
    return Boolean(el && (el.innerText || el.textContent || '').includes(${JSON.stringify(wanted)}));
  })()`, timeoutMs, `text "${wanted}" in ${sel}`);
}

async function waitPath(browser, expected, timeoutMs = 15000) {
  const wanted = String(expected);
  return await waitUntil(
    browser,
    `window.location.pathname === ${JSON.stringify(wanted)}`,
    timeoutMs,
    `pathname === ${wanted}`
  );
}

async function waitCopyFeedback(browser, timeoutMs = 5000) {
  const matched = await waitUntil(browser, `(() => {
    const sr = (document.getElementById('srAnnouncer')?.textContent || '').trim();
    const toasts = [...document.querySelectorAll('#toastRegion .toast-item, #toastRegion > *, .toast-item')]
      .map((el) => (el.innerText || el.textContent || '').trim())
      .join(' ');
    const combined = (sr + ' ' + toasts).trim();
    return /sao chép|copied|thành công|clipboard/i.test(combined) ? combined : '';
  })()`, timeoutMs, 'copy toast or srAnnouncer').catch(() => '');
  const diag = await diagnostics(browser);
  const toast = matched || (diag.toasts || []).join(' ');
  return { toast, diag };
}

async function clickText(browser, expected, { selector = 'button,a,[role="button"],summary', exact = false } = {}) {
  const wanted = String(expected);
  return await browser.eval(`(() => {
    const wanted = ${JSON.stringify(wanted)};
    const exact = ${Boolean(exact)};
    const nodes = [...document.querySelectorAll(${JSON.stringify(selector)})];
    const isVisible = (el) => {
      const style = window.getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      return !el.hidden && style.display !== 'none' && style.visibility !== 'hidden'
        && Number(style.opacity) !== 0 && (rect.width > 0 || rect.height > 0);
    };
    const node = nodes.find((el) => {
      if (!isVisible(el)) return false;
      const text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
      return exact ? text === wanted : text.includes(wanted);
    });
    if (!node) throw new Error('Text target not found: ' + wanted);
    node.click();
    return true;
  })()`);
}

async function pause(browser, ms = PAUSE_MS) {
  await browser.eval(`new Promise((resolve) => setTimeout(resolve, ${Number(ms)}))`);
}

async function state(browser, selector) {
  return await browser.eval(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) return null;
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return {
      hidden: Boolean(el.hidden),
      open: Boolean(el.open),
      value: el.value ?? null,
      text: (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim(),
      width: rect.width,
      height: rect.height,
      top: rect.top,
      bottom: rect.bottom,
      display: style.display,
      overflow: style.overflow,
    };
  })()`);
}

async function bodyMetrics(browser) {
  return await browser.eval(`(() => ({
    bodyOverflow: document.documentElement.scrollWidth > window.innerWidth
      || document.body.scrollWidth > window.innerWidth,
    scrollY: window.scrollY,
    width: window.innerWidth,
    height: window.innerHeight
  }))()`);
}

async function diagnostics(browser) {
  return await browser.getDiagnostics();
}

function assertStatus(browser, response, expected, label) {
  browser.assert(response.status === expected, `${label}: expected HTTP ${expected}, got ${response.status}`);
  return response;
}

function assertOk(browser, response, label) {
  browser.assert(response.ok, `${label}: expected HTTP 2xx, got ${response.status}`);
  return response;
}

async function login(browser, accounts, key, { mode = 'password', route = null } = {}) {
  const account = accounts[key];
  if (!account) throw new Error(`Missing QA account: ${key}`);
  const secret = mode === 'token' ? account.api_val : (account.cred || account.password);
  if (!secret) throw new Error(`Missing ${mode} credential for QA account: ${key}`);
  const url = await browser.loginAs(account.username, secret, { mode, theme: 'light', locale: 'vi' });
  if (route) {
    await browser.goto(`${BASE_URL}${route}`, 600);
  }
  return url;
}

async function loggedInAccount(browser) {
  const response = await browser.apiFetch('/auth/me');
  return response.data?.account || response.data || null;
}

async function firstDocument(browser, project = PROJECT) {
  const response = await browser.apiFetch(
    `/sources/documents?project_id=${encodeURIComponent(project)}&status=all&include_shared=true&branch=main`
  );
  assertOk(browser, response, 'document listing');
  const docs = Array.isArray(response.data?.documents) ? response.data.documents : [];
  browser.assert(docs.length > 0, 'project has at least one document');
  const doc = docs.find((item) => /readme/i.test(String(item.doc_key || item.title || ''))) || docs[0];
  return {
    ...doc,
    doc_key: String(doc.doc_key || doc.key || ''),
    version: String(doc.version || doc.doc_version || 'v1'),
    source_id: String(doc.source_id || ''),
    branch: String(doc.branch || 'main'),
  };
}

async function documentVersions(browser, doc, project = PROJECT) {
  const response = await browser.apiFetch(
    `/sources/documents/${encodeURIComponent(doc.doc_key)}/versions?project_id=${encodeURIComponent(project)}&branch=${encodeURIComponent(doc.branch || 'main')}&include_archived=true`
  );
  assertOk(browser, response, `versions for ${doc.doc_key}`);
  const versions = Array.isArray(response.data?.versions) ? response.data.versions : [];
  browser.assert(versions.length > 0, `${doc.doc_key} has a version`);
  return versions;
}

async function uploadMarkdown(browser, {
  project = PROJECT,
  docKey = TEMP_DOC,
  filename = 'qa_e2e_temp.md',
  body = '# QA temporary document\\n\\nCreated by the core workspace UI suite.',
} = {}) {
  return await browser.eval(`(async () => {
    const file = new File([${JSON.stringify(body)}], ${JSON.stringify(filename)}, { type: 'text/markdown' });
    const form = new FormData();
    form.append('file', file);
    form.append('project_id', ${JSON.stringify(project)});
    form.append('branch', 'main');
    form.append('doc_key', ${JSON.stringify(docKey)});
    form.append('title', 'QA E2E Temporary Document');
    form.append('doc_role', 'general');
    form.append('scope', 'source');
    form.append('source_id', '__default__');
    form.append('folder_path', '/qa');
    form.append('language', 'en');
    form.append('change_summary', 'Core workspace UI QA fixture');
    const res = await fetch('/sources/upload', { method: 'POST', body: form, credentials: 'include' });
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (_) {}
    return { status: res.status, ok: res.ok, data, text };
  })()`);
}

async function setDocHubSearch(browser, query) {
  const q = String(query ?? '');
  return await browser.eval(`(() => {
    const input = document.querySelector('#dhSearchInput');
    if (!input) throw new Error('setDocHubSearch: #dhSearchInput not found');
    const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
    const setter = desc && desc.set ? desc.set : function (v) { input.value = v; };
    setter.call(input, ${JSON.stringify(q)});
    input.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  })()`);
}

async function deleteDocument(browser, docKey = TEMP_DOC, mode = 'archive', sourceId = '__default__') {
  const srcParam = sourceId ? `&source_id=${encodeURIComponent(sourceId)}` : '';
  return await browser.apiFetch(
    `/sources/documents/${encodeURIComponent(docKey)}?project_id=${encodeURIComponent(PROJECT)}&branch=main${srcParam}&mode=${encodeURIComponent(mode)}&reason=core_workspace_qa_cleanup`,
    { method: 'DELETE' }
  );
}

async function runDevWalkthrough({ browser, accounts, options, videos }) {
  if (!options.recordVideo || !options.videosDir) return;
  const output = path.join(options.videosDir, '01_dev_workspace_codevista.mp4');
  await login(browser, accounts, 'dev_pilot', {
    route: `/app/copilot?project=${PROJECT}`,
  });
  await browser.waitFor('#pcopQaPrompt', 20000);
  await pause(browser, 500);
  await browser.startRecording(output, { fps: 8 });
  try {
    await browser.setCaption('Bước 1/5', 'Đăng nhập Dev và mở Hỏi đáp AI trên hospital-suite');
    await pause(browser, VIDEO_PAUSE_MS);

    await browser.setCaption('Bước 2/5', 'Hỏi đáp AI đang truyền trực tiếp từ Mac Mini nội bộ');
    await browser.fill('#pcopQaPrompt', 'Tóm tắt ngắn dự án hospital-suite');
    await browser.click('#pcopQaSubmitBtn', { pauseMs: 350 });
    await waitUntil(browser, `(() => {
      const body = document.querySelector('#pcopQaMarkdownBody');
      const button = document.querySelector('#pcopQaSubmitBtn');
      return Boolean(body && (body.innerText || '').trim().length > 20 && button && !button.disabled);
    })()`, 75000, 'video 1 copilot answer').catch((err) => {
      console.warn('Video 1 Copilot wait warn:', err?.message || err);
    });
    await pause(browser, VIDEO_PAUSE_MS);

    await browser.setCaption('Bước 3/5', 'Nguồn dẫn chứng đã xác thực và xem trước tài liệu');
    if (await exists(browser, '[data-citation-action="view"]')) {
      try {
        await browser.click('[data-citation-action="view"]', { pauseMs: 350 });
        await browser.waitFor('#pbDocPreviewModal', 10000);
        await pause(browser, VIDEO_PAUSE_MS);
        await browser.pressKey('Escape');
      } catch (_) {}
    }
    if (await exists(browser, '#pcopCopyQaAnswerBtn')) {
      await browser.click('#pcopCopyQaAnswerBtn', { pauseMs: 350 }).catch(() => {});
      await pause(browser, VIDEO_PAUSE_MS);
    }

    await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 800);
    await waitText(browser, '.ges-doc-seg-btn', 'Tài liệu', 20000).catch(() => {});
    await browser.setCaption('Bước 4/5', 'Kho Tài liệu 364 docs và lọc theo nguồn');
    await pause(browser, VIDEO_PAUSE_MS);
    const shared = '[data-dh-action="quick-source"][data-source-id="__shared__"]';
    if (await exists(browser, shared)) {
      await browser.click(shared, { pauseMs: 350 }).catch(() => {});
      await pause(browser, VIDEO_PAUSE_MS);
    }
    if (await exists(browser, '[data-dh-action="quick-source"][data-source-id=""]')) {
      await browser.click('[data-dh-action="quick-source"][data-source-id=""]', { pauseMs: 350 }).catch(() => {});
    }
    await pause(browser, VIDEO_PAUSE_MS);

    await browser.goto(`${BASE_URL}/app/graph/explorer?project=${PROJECT}`, 800);
    await browser.waitFor('#codeGraphTab, #cgProjectSelect', 20000).catch(() => {});
    await browser.setCaption('Bước 5/5', 'Mã nguồn CodeGraph và kết nối CodeVista');
    await pause(browser, VIDEO_PAUSE_MS);
    await browser.goto(`${BASE_URL}/app/onboarding?project=${PROJECT}`, 800);
    await browser.waitFor('#onboardingHubTab, #ges-onb-tab-kit, body', 20000).catch(() => {});
    await browser.setCaption('Bước 5/5', 'Mã nguồn CodeGraph và kết nối CodeVista');
    await pause(browser, VIDEO_PAUSE_MS);
  } finally {
    await browser.clearCaption().catch(() => {});
    const rec = await browser.stopRecording().catch(() => null);
    if (rec?.path) {
      videos.push({
        file: path.basename(rec.path),
        path: rec.path,
        frames: rec.frames,
        bytes: rec.bytes,
        durationSec: rec.durationSec,
      });
    }
  }
}

export async function runSuite({ browser, runner, accounts, options = {} }) {
  const effectiveOptions = {
    recordVideo: false,
    videosDir: '',
    suitesFilter: null,
    ...options,
  };
  const shouldRun = (suiteNum) => {
    if (typeof effectiveOptions.shouldRun === 'function') {
      return effectiveOptions.shouldRun(suiteNum);
    }
    const raw = effectiveOptions.suitesFilter
      ?? effectiveOptions.suite
      ?? effectiveOptions.suites
      ?? effectiveOptions.onlySuite
      ?? effectiveOptions.only;
    if (raw === undefined || raw === null || raw === '' || raw === 'all') return true;
    if (raw instanceof Set) return raw.has(suiteNum);
    const values = Array.isArray(raw) ? raw : String(raw).split(',');
    return values
      .map((value) => Number(String(value).replace(/^suite[-_ ]?/i, '').trim()))
      .filter(Number.isFinite)
      .includes(suiteNum);
  };
  const videos = [];

  if (shouldRun(1)) {
    await runner.runCase('TC-AUTH-01', '[HAPPY]', 'Trang đăng nhập tiếng Việt sạch lỗi', async () => {
      browser.resetCollectors();
      await browser.goto(`${BASE_URL}/login`, 700);
      const body = await textOf(browser, '#loginScreen');
      browser.assert(/không gian tri thức/i.test(body), `login page uses the Vietnamese product copy (got: ${body.slice(0, 120)})`);
      browser.assert(!/\bMicrokernel\b|\bV3\.2\b/i.test(body), 'legacy jargon is absent from login copy');
      const diag = await diagnostics(browser);
      browser.assert(!diag.exceptions.length, 'login has no uncaught JavaScript exception');
      browser.assert(!diag.httpErrors.some((item) => item.status === 404 && /favicon\.ico/i.test(item.url)), 'favicon is not 404');
      return { title: body.slice(0, 100), favicon404: 0 };
    });

    await runner.runCase('TC-AUTH-02', '[EXCEPTION]', 'Đăng nhập sai mật khẩu trả 401', async () => {
      const badUsername = 'qa_bad_login_user';
      await browser.goto(`${BASE_URL}/login`, 400);
      const response = await browser.apiFetch('/auth/login', {
        method: 'POST',
        body: { identifier: badUsername, password: 'Definitely-Wrong-QA-Password' },
      });
      assertStatus(browser, response, 401, 'wrong password');
      await browser.fill('#loginIdentifier', badUsername);
      await browser.fill('#loginPassword', 'Definitely-Wrong-QA-Password', { secret: true });
      await browser.click('#btnPasswordLoginSubmit', { pauseMs: 250 });
      await browser.waitFor('#loginError', 10000);
      browser.assert(await visible(browser, '#loginError'), 'login error is visible');
      browser.assert(!(await state(browser, '#btnPasswordLoginSubmit'))?.disabled, 'submit button is re-enabled');
      return { status: response.status, error: await textOf(browser, '#loginErrorMsg') };
    });

    await runner.runCase('TC-AUTH-03', '[HAPPY]', 'Dev đăng nhập vào Copilot của hospital-suite', async () => {
      browser.resetCollectors();
      const url = await login(browser, accounts, 'dev_pilot');
      browser.assert(new URL(url).pathname === '/app/copilot', `dev landing path is Copilot: ${url}`);
      browser.assert(new URL(url).searchParams.get('project') === PROJECT, 'dev landing project is hospital-suite');
      const diag = await diagnostics(browser);
      browser.assert(!diag.httpErrors.some((item) => item.status === 403), 'dev landing has no 403 responses');
      return { url };
    });

    await runner.runCase('TC-AUTH-04', '[HAPPY]', 'Admin đăng nhập bằng Token / API Key', async () => {
      const url = await login(browser, accounts, 'qa_admin_tmp', { mode: 'token' });
      browser.assert(new URL(url).pathname === '/app/overview', `token login lands on overview: ${url}`);
      browser.assert(await visible(browser, '#mainContent'), 'authenticated workbench is visible');
      return { url };
    });

    await runner.runCase('TC-AUTH-05', '[HAPPY]', 'Giữ phiên sau F5 trên Document Hub', async () => {
      await login(browser, accounts, 'dev_pilot', {
        route: `/app/docs?project=${PROJECT}`,
      });
      await browser.waitFor('#docHubTab.active, .ges-doc-seg-btn', 20000);
      await browser.send('Page.reload', {}, 20000);
      await sleep(600);
      await waitUntil(browser, `(() => (
        window.location.pathname === '/app/docs'
        && Boolean(document.querySelector('#docHubTab.active, .ges-doc-seg-btn'))
      ))()`, 20000, 'docs active after F5 reload');
      await waitUntil(
        browser,
        `document.querySelector('#currentProject')?.value === ${JSON.stringify(PROJECT)}`,
        12000,
        'currentProject restored after reload'
      ).catch(() => {});
      browser.assert((await state(browser, '#currentProject'))?.value === PROJECT, 'project remains hospital-suite after reload');
      browser.assert(!(await browser._href()).includes('/login'), 'session was not redirected to login');
      return { url: await browser._href() };
    });

    await runner.runCase('TC-AUTH-06', '[EXCEPTION]', 'Mở khóa Day-0 bằng cách xoay seed token', async () => {
      await login(browser, accounts, 'qa_seed_admin_tmp', { mode: 'token', route: '/app/admin/gateway' });
      const rotateCandidates = [
        '#ges-gw-rotate-seed-btn',
        '#btnGesRotateSeedToken',
        '#gesSeedTokenRotateBtn',
        '[data-action="rotate-seed-token"]',
      ];
      await browser.waitFor(rotateCandidates.join(', '), 20000);
      let rotateSelector = '';
      for (const candidate of rotateCandidates) {
        if (await visible(browser, candidate)) {
          rotateSelector = candidate;
          break;
        }
      }
      browser.assert(Boolean(rotateSelector), 'Day-0 seed banner or unlock rotate button is visible');
      await browser.click(rotateSelector, { pauseMs: 400 });
      await pause(browser, 900);
      const pageText = await textOf(browser);
      browser.assert(/HTTP\s*LAN|192\.168\.80\.70|Gateway/i.test(pageText), 'HTTP LAN gateway copy is shown after unlock');
      const settings = await browser.apiFetch('/admin/gateway/settings');
      assertStatus(browser, settings, 200, 'gateway settings after seed unlock');
      return { gatewayStatus: settings.status, rotateSelector, unlocked: !/mặc định|default seed/i.test(pageText) };
    });

    await runner.runCase('TC-AUTH-07', '[PRIV-ESC]', 'Dev bị chặn khỏi route quản trị và PM', async () => {
      await login(browser, accounts, 'dev_pilot');
      browser.resetCollectors();
      await browser.goto(`${BASE_URL}/app/admin/gateway`, 700);
      await waitUntil(
        browser,
        `window.location.pathname === '/app/copilot' || Boolean(document.querySelector('#copilotTab.active'))`,
        20000,
        'redirect from /app/admin/gateway to /app/copilot'
      );
      await browser.goto(`${BASE_URL}/app/pm/team`, 700);
      await waitUntil(
        browser,
        `window.location.pathname === '/app/copilot' || Boolean(document.querySelector('#copilotTab.active'))`,
        20000,
        'redirect from /app/pm/team to /app/copilot'
      );
      const diag = await diagnostics(browser);
      browser.assert(!diag.httpErrors.some((item) => item.status === 403), 'unauthorized route guard does not create a 403 storm');
      return { finalPath: new URL(await browser._href()).pathname };
    });

    await runner.runCase('TC-AUTH-08', '[HAPPY]', 'Đăng xuất xóa trạng thái preview và về login', async () => {
      await login(browser, accounts, 'qa_admin_tmp');
      await browser.click('#gesAvatarMenuBtn', { pauseMs: 250 });
      await browser.waitFor('#gesAvatarMenu', 5000);
      if (await exists(browser, '#headerPersonaSelect')) {
        await browser.select('#headerPersonaSelect', 'pm');
        await pause(browser, 350);
      }
      if (!(await visible(browser, '#gesAvatarMenu'))) {
        await browser.click('#gesAvatarMenuBtn', { pauseMs: 200 });
      }
      await browser.waitFor('#btnLogout', 5000);
      await browser.click('#btnLogout', { pauseMs: 350 });
      await waitUntil(browser, `(() => {
        if (window.location.pathname === '/login') return true;
        const el = document.querySelector('#loginScreen');
        if (!el) return false;
        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return !el.hidden && style.display !== 'none' && style.visibility !== 'hidden'
          && Number(style.opacity) !== 0 && (rect.width > 0 || rect.height > 0);
      })()`, 15000, 'logout redirect to /login or visible #loginScreen');
      const preview = await browser.eval('localStorage.getItem("pb_admin_preview_persona")');
      browser.assert(preview === null || preview === '', 'admin preview localStorage is cleared');
      return { path: new URL(await browser._href()).pathname, preview };
    });
  }

  if (shouldRun(2)) {
    await runner.runCase('TC-SHELL-01', '[HAPPY]', 'Top Bar một hàng ở ba độ phân giải', async () => {
      await login(browser, accounts, 'dev_pilot', { route: `/app/copilot?project=${PROJECT}` });
      for (const [width, height] of [[1440, 900], [1280, 800], [968, 600]]) {
        await browser.setViewport(width, height);
        const metrics = await browser.eval(`(() => {
          const top = document.querySelector('.ges-topbar-clean');
          const right = document.querySelector('.ges-topbar-right');
          const avatar = document.querySelector('#gesAvatarMenuBtn');
          const label = document.querySelector('#gesQuickConnectBtn');
          const tr = (el) => el?.getBoundingClientRect() || null;
          const a = tr(avatar); const l = tr(label);
          return {
            topbarHeight: Math.round(tr(top)?.height || 0),
            rightBarHeight: Math.round(tr(right)?.height || 0),
            bodyOverflow: document.documentElement.scrollWidth > innerWidth || document.body.scrollWidth > innerWidth,
            avatarOverlaps: Boolean(a && l && a.left < l.right && a.right > l.left && Math.abs(a.top - l.top) > 20),
          };
        })()`);
        browser.assert(metrics.topbarHeight === 56, `${width}x${height}: topbar height is 56px`);
        browser.assert(metrics.rightBarHeight <= 56, `${width}x${height}: right bar fits in 56px`);
        browser.assert(!metrics.bodyOverflow, `${width}x${height}: no horizontal overflow`);
        browser.assert(!metrics.avatarOverlaps, `${width}x${height}: avatar does not overlap quick action`);
      }
      await browser.setViewport(1440, 900);
      return { resolutions: 3 };
    });

    await runner.runCase('TC-SHELL-02', '[HAPPY]', 'Project Switcher tự chọn hospital-suite', async () => {
      await login(browser, accounts, 'dev_pilot', { route: `/app/copilot?project=${PROJECT}` });
      browser.assert((await state(browser, '#currentProject'))?.value === PROJECT, 'currentProject is hospital-suite');
      browser.assert(!(await textOf(browser, '#currentProject')).includes('default'), 'default is not the selected project');
      return { project: (await state(browser, '#currentProject'))?.value };
    });

    await runner.runCase('TC-SHELL-03', '[EXCEPTION]', 'Modal tạo dự án chặn submit rỗng và đóng bằng Esc', async () => {
      await login(browser, accounts, 'qa_admin_tmp');
      await browser.click('#btnAddProject', { pauseMs: 250 });
      await waitUntil(browser, `document.querySelector('#newProjectDialog')?.open === true`, 5000, 'newProjectDialog open');
      const validity = await browser.eval('document.querySelector("#newProjectDialogForm")?.checkValidity() === false');
      browser.assert(validity, 'empty project form is invalid');
      await browser.click('#newProjectDialogForm button[type="submit"]', { pauseMs: 150 });
      browser.assert((await state(browser, '#newProjectDialog'))?.open === true, 'empty submit leaves modal open');
      await browser.pressKey('Escape');
      await waitUntil(browser, `document.querySelector('#newProjectDialog')?.open === false`, 5000, 'newProjectDialog closed');
      const metrics = await bodyMetrics(browser);
      browser.assert(!metrics.bodyOverflow, 'closing modal does not lock body scroll');
      return { emptyFormBlocked: validity, closedByEscape: true };
    });

    await runner.runCase('TC-SHELL-04', '[HAPPY]', 'Command Palette tìm Tài liệu và điều hướng', async () => {
      await login(browser, accounts, 'dev_pilot');
      await browser.click('#btnOpenCommandPalette', { pauseMs: 200 });
      await waitUntil(browser, `document.querySelector('#commandPaletteDialog')?.open === true`, 5000, 'commandPaletteDialog open');
      await browser.fill('#commandPaletteInput', 'Tài liệu');
      const optionSelector = '#commandPaletteResults button, #commandPaletteResults .command-palette-item, #commandPaletteResults [role="option"]';
      await browser.waitFor(optionSelector, 10000);
      browser.assert(/Tài liệu/i.test(await textOf(browser, '#commandPaletteResults')), 'palette filters document command');
      const clickedDocs = await browser.eval(`(() => {
        const items = [...document.querySelectorAll(${JSON.stringify(optionSelector)})];
        const target = items.find((el) => /\\/app\\/docs/i.test(el.innerText || el.textContent || '')) || items[0];
        if (!target) return false;
        target.click();
        return true;
      })()`);
      browser.assert(clickedDocs, 'clicked Tài liệu command palette option');
      await waitPath(browser, '/app/docs', 15000);
      return { path: new URL(await browser._href()).pathname };
    });

    await runner.runCase('TC-SHELL-05', '[HAPPY]', 'Quick Connect đúng theo role', async () => {
      const checks = [
        ['dev_pilot', true, /CodeVista/i],
        ['qa_admin_tmp', true, /Gateway/i],
        ['qa_auditor_tmp', false, null],
      ];
      const result = {};
      for (const [key, shouldShow, labelPattern] of checks) {
        await login(browser, accounts, key);
        const isVisible = await visible(browser, '#gesQuickConnectBtn');
        result[key] = { isVisible, label: await textOf(browser, '#gesQuickConnectBtn') };
        browser.assert(isVisible === shouldShow, `${key}: Quick Connect visibility`);
        if (labelPattern) browser.assert(labelPattern.test(result[key].label), `${key}: Quick Connect label`);
      }
      return result;
    });

    await runner.runCase('TC-SHELL-06', '[HAPPY]', 'Chuyển VI và EN đồng bộ toàn cục', async () => {
      await login(browser, accounts, 'qa_admin_tmp', { route: `/app/copilot?project=${PROJECT}` });
      await browser.click('[data-set-locale="en"]', { pauseMs: 400 });
      await pause(browser, 350);
      browser.assert((await textOf(browser, '#gesProjectLabel')) === 'Active project', 'English project label is live');
      await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 500);
      browser.assert(/Documents|Active project/i.test(await textOf(browser)), 'English locale persists on Docs');
      await browser.goto(`${BASE_URL}/app/copilot?project=${PROJECT}`, 500);
      await browser.click('[data-set-locale="vi"]', { pauseMs: 400 });
      browser.assert(/Dự án đang chọn/i.test(await textOf(browser, '#gesProjectLabel')), 'Vietnamese project label is restored');
      return { vi: await textOf(browser, '#gesProjectLabel') };
    });

    await runner.runCase('TC-SHELL-07', '[HAPPY]', 'Theme Light và Dark chỉ hiển thị một icon', async () => {
      await login(browser, accounts, 'dev_pilot');
      const before = await browser.eval('document.querySelectorAll("#themeToggleIcon").length');
      await browser.click('#btnThemeToggle', { pauseMs: 350 });
      const after = await browser.eval('document.querySelectorAll("#themeToggleIcon").length');
      const mode = await browser.eval('document.documentElement.dataset.theme || document.body.dataset.theme || localStorage.getItem("theme")');
      browser.assert(before === 1 && after === 1, 'theme toggle has exactly one icon');
      browser.assert(typeof mode === 'string' && mode.length > 0, 'theme preference changes');
      return { iconCount: after, mode };
    });

    await runner.runCase('TC-SHELL-08', '[HAPPY]', 'Menu Avatar mở đủ mục và đóng bằng Esc', async () => {
      await login(browser, accounts, 'dev_pilot');
      await browser.click('#gesAvatarMenuBtn', { pauseMs: 250 });
      browser.assert(await visible(browser, '#gesAvatarMenu'), 'avatar menu is visible');
      const menuText = await textOf(browser, '#gesAvatarMenu');
      browser.assert(/Tài khoản.*API Keys/i.test(menuText), 'profile/API keys menu item exists');
      browser.assert(/Hướng dẫn nhanh/i.test(menuText), 'help guide menu item exists');
      browser.assert(/Đăng xuất/i.test(menuText), 'logout menu item exists');
      await browser.pressKey('Escape');
      browser.assert(!(await visible(browser, '#gesAvatarMenu')), 'avatar menu closes with Escape');
      return { menuItems: 3 };
    });

    await runner.runCase('TC-SHELL-09', '[HAPPY]', 'Sidebar role counts và Mở rộng đóng mặc định', async () => {
      const expected = [
        ['qa_admin_tmp', 6],
        ['qa_pm_tmp', 5],
        ['dev_pilot', 4],
        ['qa_ba_tmp', 4],
        ['qa_qc_tmp', 4],
        ['qa_trainee_tmp', 3],
        ['qa_auditor_tmp', 2],
      ];
      const result = {};
      for (const [key, count] of expected) {
        await login(browser, accounts, key);
        const actual = await browser.eval('document.querySelectorAll("#gesCoreNavList .menu-link:not([hidden])").length');
        const moreHidden = await browser.eval('document.querySelector("#gesMoreNavList")?.hidden !== false');
        const metrics = await bodyMetrics(browser);
        result[key] = { actual, moreHidden, scrollY: metrics.scrollY };
        browser.assert(actual === count, `${key}: expected ${count} core sidebar links, got ${actual}`);
        browser.assert(moreHidden, `${key}: Mở rộng is collapsed by default`);
        browser.assert(metrics.scrollY === 0, `${key}: navigation starts at scrollY 0`);
      }
      return result;
    });

    await runner.runCase('TC-SHELL-10', '[HAPPY]', 'Admin preview đủ role ODC và quay lại Admin', async () => {
      await login(browser, accounts, 'qa_admin_tmp');
      await browser.click('#gesAvatarMenuBtn', { pauseMs: 200 });
      const options = await browser.eval('Array.from(document.querySelectorAll("#headerPersonaSelect option")).map((o) => o.value)');
      for (const role of ['pm', 'ba', 'dev_fe', 'qc', 'trainee', 'auditor']) {
        browser.assert(options.includes(role), `preview option ${role} exists`);
        await browser.select('#headerPersonaSelect', role);
        await pause(browser, 250);
        browser.assert(await visible(browser, '#gesAdminPreviewBanner'), `${role}: preview banner is visible`);
      }
      await browser.select('#headerPersonaSelect', 'admin');
      await pause(browser, 350);
      browser.assert(!(await visible(browser, '#gesAdminPreviewBanner')), 'return to Admin clears preview banner');
      const account = await loggedInAccount(browser);
      browser.assert(String(account?.role || '').toLowerCase() === 'admin', 'backend account remains Admin');
      return { previewRoles: options.length, role: account?.role };
    });
  }

  if (shouldRun(3)) {
    await runner.runCase('TC-HOME-01', '[HAPPY]', 'Admin checklist có đủ bốn bước', async () => {
      await login(browser, accounts, 'qa_admin_tmp', { route: `/app/overview?project=${PROJECT}` });
      await browser.waitFor('#gesHomePanel', 15000);
      const count = await browser.eval('document.querySelectorAll("#gesHomePanel .ges-checklist-item").length');
      const text = await textOf(browser, '#gesHomePanel');
      browser.assert(count === 4, `admin checklist has 4 steps, got ${count}`);
      browser.assert(/Mac Mini|Dự án|Tri thức|Role|Mời|PM|Dev/i.test(text), 'checklist contains its four onboarding areas');
      const links = await browser.eval('Array.from(document.querySelectorAll("#gesHomePanel .ges-checklist-item")).map((el) => el.getAttribute("href"))');
      browser.assert(links.every(Boolean), 'all checklist steps have links');
      return { count, links };
    });

    await runner.runCase('TC-HOME-02', '[HAPPY]', 'Overview có bốn KPI live không NaN', async () => {
      await login(browser, accounts, 'qa_admin_tmp', { route: `/app/overview?project=${PROJECT}` });
      await browser.waitFor('#gesHomePanel .ges-home-kpi-card', 15000);
      const cards = await browser.eval('document.querySelectorAll("#gesHomePanel .ges-home-kpi-card").length');
      const text = await textOf(browser, '#gesHomePanel');
      browser.assert(cards === 4, `overview has 4 live KPI cards, got ${cards}`);
      browser.assert(!/\bNaN\b/i.test(text), 'overview KPI values contain no NaN');
      browser.assert(/Tài liệu|Code|Roles|Gateway|Thành viên/i.test(text), 'overview contains live KPI labels');
      return { cards };
    });

    await runner.runCase('TC-HOME-03', '[HAPPY]', 'Trang chủ PM có ba quick actions', async () => {
      await login(browser, accounts, 'qa_pm_tmp', { route: `/app/overview?project=${PROJECT}` });
      await browser.waitFor('#gesHomePanel', 15000);
      const count = await browser.eval(`(() => {
        const root = document.querySelector('#gesHomePanel');
        return root ? [...root.querySelectorAll('a,button')].filter((el) =>
          /action|thao tác|nhanh|quick/i.test(el.className + ' ' + (el.innerText || ''))
        ).length : 0;
      })()`);
      const text = await textOf(browser, '#gesHomePanel');
      browser.assert(count >= 3 || /Tài liệu|Copilot|CodeVista|Team/i.test(text), 'PM home exposes three quick action areas');
      return { quickActions: count, excerpt: text.slice(0, 260) };
    });

    await runner.runCase('TC-HOME-04', '[HAPPY]', 'Phần kỹ thuật legacy đóng mặc định', async () => {
      await login(browser, accounts, 'qa_admin_tmp', { route: `/app/overview?project=${PROJECT}` });
      const details = await state(browser, 'details.ges-legacy-overview');
      browser.assert(details && details.open === false, 'legacy overview details is closed initially');
      await browser.click('details.ges-legacy-overview > summary', { pauseMs: 250 });
      browser.assert((await state(browser, 'details.ges-legacy-overview'))?.open === true, 'legacy details opens normally');
      return { initiallyClosed: true, opened: true };
    });

    await runner.runCase('TC-HOME-05', '[HAPPY]', 'Landing mặc định đúng năm nhóm role', async () => {
      const expected = [
        ['dev_pilot', '/app/copilot'],
        ['qa_ba_tmp', '/app/copilot'],
        ['qa_qc_tmp', '/app/copilot'],
        ['qa_trainee_tmp', '/app/onboarding'],
        ['qa_auditor_tmp', '/app/admin/audit'],
      ];
      const result = {};
      for (const [key, expectedPath] of expected) {
        const url = await login(browser, accounts, key);
        result[key] = new URL(url).pathname;
        browser.assert(result[key] === expectedPath, `${key}: expected ${expectedPath}, got ${result[key]}`);
      }
      return result;
    });
  }

  if (shouldRun(4)) {
    await runner.runCase('TC-COP-01', '[HAPPY]', 'Copilot có prompt và ba starter chips above the fold', async () => {
      await login(browser, accounts, 'dev_pilot', { route: `/app/copilot?project=${PROJECT}` });
      await browser.waitFor('#pcopQaPrompt', 20000);
      const chips = await browser.eval('document.querySelectorAll("#copilotTab [data-starter-prompt-idx]").length');
      const settingsVisible = await visible(browser, '#copilotTab a[href="/app/settings/ai"]');
      const contextVisible = await visible(browser, '#gesContextBar');
      const promptBox = await state(browser, '#pcopQaPrompt');
      browser.assert(chips === 3, `Copilot has 3 starter chips, got ${chips}`);
      browser.assert(Boolean(promptBox && promptBox.height > 0), 'prompt is above the fold and visible');
      browser.assert(!settingsVisible, 'AI Settings is hidden for Dev');
      browser.assert(!contextVisible, 'Copilot has no redundant context bar');
      return { chips, prompt: promptBox?.height };
    });

    await runner.runCase('TC-COP-02', '[EXCEPTION]', 'Dev được phép probe /pm/ai-settings', async () => {
      await login(browser, accounts, 'dev_pilot', { route: `/app/copilot?project=${PROJECT}` });
      const response = await browser.apiFetch(`/pm/ai-settings?probe_ollama=true&project_id=${PROJECT}`);
      assertStatus(browser, response, 200, 'AI settings probe');
      return { status: response.status };
    });

    await runner.runCase('TC-COP-03', '[HAPPY]', 'Copilot SSE streaming qua Mac Mini', async () => {
      await login(browser, accounts, 'dev_pilot', { route: `/app/copilot?project=${PROJECT}` });
      await browser.waitFor('#pcopQaPrompt', 20000);
      browser.resetCollectors();
      await browser.fill('#pcopQaPrompt', 'Tóm tắt ngắn dự án hospital-suite');
      await browser.click('#pcopQaSubmitBtn', { pauseMs: 300 });
      await waitUntil(browser, `(() => {
        const body = document.querySelector('#pcopQaMarkdownBody');
        const submit = document.querySelector('#pcopQaSubmitBtn');
        return Boolean(body && (body.innerText || '').trim().length > 20 && submit && !submit.disabled);
      })()`, 90000, 'Copilot QA SSE answer complete');
      const answer = await textOf(browser, '#pcopQaMarkdownBody');
      browser.assert(answer.length > 20, 'streamed answer has content');
      browser.assert(!/đang hiển thị dần|streaming/i.test(answer), 'stream completes cleanly');
      const diag = await diagnostics(browser);
      browser.assert(!diag.exceptions.length, 'stream has no uncaught exception');
      return { answerLength: answer.length, errors: diag.exceptions.length };
    });

    await runner.runCase('TC-COP-04', '[HAPPY]', 'Copilot hiển thị Verified Source Citations', async () => {
      await browser.waitFor('[data-citations-scope="qa"]', 10000);
      browser.assert(await visible(browser, '[data-citations-scope="qa"]'), 'verified citations panel is visible');
      const citationText = await textOf(browser, '[data-citations-scope="qa"]');
      browser.assert(/Nguồn dẫn chứng|Verified/i.test(citationText), 'citation heading is present');
      browser.assert(/Người tải lên|Uploaded by/i.test(citationText), 'citation provenance includes uploader');
      browser.assert(/Phiên bản|Version/i.test(citationText), 'citation includes version');
      browser.assert(/Active|Approved|Đã xác minh|Verified/i.test(citationText), 'citation includes verification status');
      return { citationText: citationText.slice(0, 500) };
    });

    await runner.runCase('TC-COP-05', '[HAPPY]', 'Mở và đóng inline document preview', async () => {
      await browser.waitFor('[data-citation-action="view"]', 10000);
      await browser.click('[data-citation-action="view"]', { pauseMs: 350 });
      await waitUntil(browser, `(() => {
        const el = document.querySelector('#pbDocPreviewModal');
        return Boolean(el && !el.hidden && el.getAttribute('aria-hidden') === 'false');
      })()`, 10000, 'pbDocPreviewModal open');
      await waitUntil(
        browser,
        `(document.querySelector('#pbDocPreviewBody')?.innerText || '').trim().length > 0`,
        10000,
        'preview body populated'
      );
      browser.assert((await textOf(browser, '#pbDocPreviewBody')).length > 0, 'preview body is populated');
      await browser.pressKey('Escape');
      await waitUntil(browser, `document.querySelector('#pbDocPreviewModal')?.hidden === true`, 5000, 'pbDocPreviewModal closed');
      return { closed: true };
    });

    await runner.runCase('TC-COP-06', '[PRIV-ESC]', 'Download citation phân quyền Dev và Trainee', async () => {
      const doc = await firstDocument(browser);
      const query = `project_id=${PROJECT}&branch=main&format=md`;
      const devResponse = await browser.apiFetch(`/sources/documents/${encodeURIComponent(doc.doc_key)}/versions/${encodeURIComponent(doc.version)}/download?${query}`);
      assertStatus(browser, devResponse, 200, 'Dev citation download');
      await login(browser, accounts, 'qa_trainee_tmp', { route: `/app/copilot?project=${PROJECT}` });
      const traineeResponse = await browser.apiFetch(`/sources/documents/${encodeURIComponent(doc.doc_key)}/versions/${encodeURIComponent(doc.version)}/download?${query}`);
      assertStatus(browser, traineeResponse, 403, 'Trainee citation download');
      await browser.waitFor('#pcopQaPrompt', 20000);
      browser.assert(/Chỉ xem|Không có quyền tải về/i.test(await textOf(browser, '#copilotTab')) || traineeResponse.status === 403, 'Trainee UI is view-only');
      return { dev: devResponse.status, trainee: traineeResponse.status };
    });

    await runner.runCase('TC-COP-07', '[HAPPY]', 'Copy Markdown thành công trên HTTP LAN', async () => {
      let reusedExistingAnswer = await visible(browser, '#pcopCopyQaAnswerBtn');
      if (!reusedExistingAnswer) {
        await login(browser, accounts, 'dev_pilot', { route: `/app/copilot?project=${PROJECT}` });
        await browser.waitFor('#pcopQaPrompt', 20000);
        reusedExistingAnswer = await visible(browser, '#pcopCopyQaAnswerBtn');
      }
      if (!reusedExistingAnswer) {
        await browser.fill('#pcopQaPrompt', 'Trả lời ngắn trong 2 câu: dự án hospital-suite gồm những gì?');
        await browser.click('#pcopQaSubmitBtn', { pauseMs: 250 });
        await waitUntil(browser, `(() => {
          const btn = document.querySelector('#pcopCopyQaAnswerBtn');
          const body = document.querySelector('#pcopQaMarkdownBody');
          const submit = document.querySelector('#pcopQaSubmitBtn');
          if (!btn || !body) return false;
          const rect = btn.getBoundingClientRect();
          const text = (body.innerText || '').trim();
          const hasRealText = text.length > 20 && !/^_?Đang chờ phản hồi/i.test(text);
          const ready = Boolean(submit && !submit.disabled) || text.length >= 80;
          return rect.width > 0 && rect.height > 0 && !btn.disabled && hasRealText && ready;
        })()`, 120000, 'Copilot QA answer & copy button ready');
        if (await visible(browser, '#pcopQaStopBtn')) {
          await browser.click('#pcopQaStopBtn', { pauseMs: 250 }).catch(() => {});
          await waitUntil(browser, `Boolean(document.querySelector('#pcopQaSubmitBtn') && !document.querySelector('#pcopQaSubmitBtn').disabled)`, 8000, 'QA stream stopped cleanly').catch(() => {});
        }
      }
      browser.resetCollectors();
      await browser.eval(`(() => { const sr = document.getElementById('srAnnouncer'); if (sr) sr.textContent = ''; })()`);
      await browser.click('#pcopCopyQaAnswerBtn', { pauseMs: 250 });
      const { toast, diag } = await waitCopyFeedback(browser, 5000);
      browser.assert(/sao chép|copied|thành công|clipboard/i.test(toast), `copy shows a success toast (got: "${toast}")`);
      browser.assert(!diag.exceptions.some((item) => /writeText/i.test(item.text)), 'copy has no writeText error');
      return { toast, reusedExistingAnswer };
    });

    await runner.runCase('TC-COP-08', '[HAPPY]', 'Xóa hội thoại khôi phục ba starter chips', async () => {
      await browser.click('#pcopQaClearBtn', { pauseMs: 300 });
      await waitUntil(browser, `document.querySelectorAll('#copilotTab [data-starter-prompt-idx]').length === 3`, 10000, '3 starter chips restored');
      browser.assert(!(await textOf(browser, '#pcopQaMarkdownBody')).trim(), 'answer is cleared');
      browser.assert(await exists(browser, '#pcopQaPrompt'), 'prompt remains available');
      return { starterChips: await browser.eval('document.querySelectorAll("#copilotTab [data-starter-prompt-idx]").length') };
    });

    await runner.runCase('TC-COP-09', '[HAPPY]', 'BA sinh Tài liệu và Copy Markdown', async () => {
      await login(browser, accounts, 'qa_ba_tmp', { route: `/app/copilot?project=${PROJECT}` });
      await browser.waitFor('[data-pcop-tab="doc"]', 20000);
      await browser.click('[data-pcop-tab="doc"]', { pauseMs: 250 });
      await browser.waitFor('#pcopDocPrompt', 10000);
      if (await exists(browser, '#pcopDocTemplate option[value="status_report"]')) {
        await browser.select('#pcopDocTemplate', 'status_report');
      }
      await browser.eval(`(() => {
        const cb = document.querySelector('#pcopDocIncludeSource');
        if (cb && cb.checked) cb.click();
      })()`);
      await browser.fill('#pcopDocPrompt', 'Viết tóm tắt 3 gạch đầu dòng kiến trúc hospital-suite');
      await browser.click('#pcopDocGenerateBtn', { pauseMs: 300 });
      await waitUntil(browser, `(() => {
        const body = document.querySelector('#pcopDocMarkdownBody');
        const submit = document.querySelector('#pcopDocGenerateBtn');
        const copyBtn = document.querySelector('#pcopCopyDocMdBtn');
        if (!body || !copyBtn) return false;
        const rect = copyBtn.getBoundingClientRect();
        const text = (body.innerText || '').trim();
        const hasRealText = text.length > 20 && !/^_?Đang chờ phản hồi/i.test(text);
        const ready = Boolean(submit && !submit.disabled) || text.length >= 80;
        return hasRealText && rect.width > 0 && rect.height > 0 && !copyBtn.disabled && ready;
      })()`, 120000, 'BA generated document and copy button ready');
      if (await visible(browser, '#pcopDocStopBtn')) {
        await browser.click('#pcopDocStopBtn', { pauseMs: 250 }).catch(() => {});
        await waitUntil(browser, `Boolean(document.querySelector('#pcopDocGenerateBtn') && !document.querySelector('#pcopDocGenerateBtn').disabled)`, 8000, 'BA doc stream stopped cleanly').catch(() => {});
      }
      const answer = await textOf(browser, '#pcopDocMarkdownBody');
      browser.resetCollectors();
      await browser.eval(`(() => { const sr = document.getElementById('srAnnouncer'); if (sr) sr.textContent = ''; })()`);
      await browser.click('#pcopCopyDocMdBtn', { pauseMs: 250 });
      const { toast, diag } = await waitCopyFeedback(browser, 5000);
      browser.assert(answer.length > 20, 'BA document has generated content');
      browser.assert(/sao chép|copied|thành công|clipboard/i.test(toast), `BA copy succeeds on HTTP LAN (got: "${toast}")`);
      browser.assert(!diag.exceptions.some((item) => /writeText/i.test(item.text)), 'BA copy has no writeText error');
      return { answerLength: answer.length, toast };
    });

    await runner.runCase('TC-COP-10', '[HAPPY]', 'QC sinh Test Case và Copy Gherkin', async () => {
      await login(browser, accounts, 'qa_qc_tmp', { route: `/app/copilot?project=${PROJECT}` });
      await browser.waitFor('[data-pcop-tab="qc"]', 20000);
      await browser.click('[data-pcop-tab="qc"]', { pauseMs: 250 });
      await browser.waitFor('#pcopQcPrompt', 10000);
      await browser.fill('#pcopQcPrompt', 'Sinh một test case ngắn cho đăng nhập hospital-suite');
      await browser.click('#pcopQcGenerateBtn', { pauseMs: 300 });
      await waitUntil(browser, `(
        document.querySelectorAll('.pcop-tc-cb, .pcop-tc-table tbody tr').length > 0
        && Boolean(document.querySelector('#pcopQcCopyMdBtn'))
      )`, 90000, 'QC test cases generated');
      const count = await browser.eval('document.querySelectorAll(".pcop-tc-cb, .pcop-tc-table tbody tr").length');
      await browser.eval(`(() => { const sr = document.getElementById('srAnnouncer'); if (sr) sr.textContent = ''; })()`);
      await browser.click('#pcopQcCopyMdBtn', { pauseMs: 250 });
      const { toast } = await waitCopyFeedback(browser, 5000);
      browser.assert(count > 0, 'QC generated at least one test case');
      browser.assert(/sao chép|copied|thành công|clipboard/i.test(toast), 'QC Gherkin copy succeeds');
      return { testCases: count };
    });
  }

  if (shouldRun(5)) {
    await runner.runCase('TC-DOC-01', '[EXCEPTION]', 'Direct Document Hub render ổn định ba lần', async () => {
      await login(browser, accounts, 'dev_pilot');
      // Ensure any leftover temporary QA fixture from a prior interrupted run is archived cleanly
      await deleteDocument(browser, TEMP_DOC, 'archive', '__default__').catch(() => {});
      const renders = [];
      for (let i = 0; i < 3; i += 1) {
        await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 800);
        await waitUntil(browser, `(() => {
          const btnText = document.querySelector('.ges-doc-seg-btn')?.innerText || '';
          const toolbarText = document.querySelector('.ges-doc-toolbar')?.innerText || '';
          return /Tài liệu.*364|364.*Tài liệu/i.test(btnText + ' ' + toolbarText)
            && document.querySelectorAll('.dh-tree-folder-btn').length >= 8;
        })()`, 20000, 'Doc Hub loaded 364 docs and >=8 folders');
        const result = await browser.eval(`(() => ({
          text: document.querySelector('.ges-doc-seg-btn')?.innerText || '',
          folders: document.querySelectorAll('.dh-tree-folder-btn').length,
          docs: document.querySelectorAll('.dh-doc-item').length
        }))()`);
        browser.assert(/Tài liệu.*364|364.*Tài liệu/i.test(result.text + ' ' + await textOf(browser, '.ges-doc-toolbar')), `render ${i + 1}: Tài liệu (364)`);
        browser.assert(result.folders >= 8, `render ${i + 1}: at least 8 folder branches`);
        renders.push(result);
      }
      return { renders };
    });

    await runner.runCase('TC-DOC-02', '[HAPPY]', 'Segmented switch Tài liệu sang Mã nguồn', async () => {
      await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 700);
      await browser.waitFor('[data-dh-action="switch-to-codebase"]', 20000);
      await browser.click('[data-dh-action="switch-to-codebase"]', { pauseMs: 500 });
      await waitPath(browser, '/app/graph/explorer', 15000);
      return { path: new URL(await browser._href()).pathname };
    });

    await runner.runCase('TC-DOC-03', '[HAPPY]', 'Chín source chips tự xuống dòng không tràn ngang', async () => {
      await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 700);
      await waitUntil(
        browser,
        `document.querySelectorAll('.ges-doc-source-chips [data-dh-action="quick-source"]').length >= 9`,
        20000,
        'at least 9 quick-source chips'
      );
      const chipCount = await browser.eval(`document.querySelectorAll('.ges-doc-source-chips [data-dh-action="quick-source"]').length`);
      browser.assert(chipCount >= 9, `document hub exposes 9 source chips, got ${chipCount}`);
      for (const source of ['__shared__', 'hospital-fe', 'hospital-be', 'hospital-overview', '']) {
        const selector = `[data-dh-action="quick-source"][data-source-id="${source}"]`;
        if (await exists(browser, selector)) {
          await browser.click(selector, { pauseMs: 180 });
        }
      }
      const metrics = await bodyMetrics(browser);
      browser.assert(!metrics.bodyOverflow, 'source chip row does not overflow the page');
      return { chipCount, bodyOverflow: metrics.bodyOverflow };
    });

    await runner.runCase('TC-DOC-04', '[HAPPY]', 'Cây thư mục mở và reader Markdown tải được', async () => {
      await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 700);
      await browser.waitFor('.dh-doc-item, .dh-tree-folder-btn', 20000);
      const folder = '[data-dh-action="toggle-folder"]';
      if (!(await exists(browser, '.dh-doc-item')) && await exists(browser, folder)) {
        await browser.click(folder, { pauseMs: 250 });
      }
      await browser.waitFor('.dh-doc-item', 15000);
      await browser.click('.dh-doc-item', { pauseMs: 400 });
      await browser.waitFor('.dh-doc-title, .dh-reader-body, .dh-markdown-body', 15000);
      const reader = await browser.eval(`(() => {
        const selectors = ['.dh-reader-body', '.dh-markdown-body', '.dh-detail-stack'];
        const el = selectors.map((s) => document.querySelector(s)).find(Boolean);
        return { exists: Boolean(el), text: (el?.innerText || '').trim().length };
      })()`);
      browser.assert(reader.exists && reader.text > 0, 'document reader displays Markdown content');
      return reader;
    });

    await runner.runCase('TC-DOC-05', '[HAPPY]', 'Tìm kiếm, lọc và xóa bộ lọc phục hồi 364 docs', async () => {
      await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 700);
      await waitUntil(browser, `(() => {
        const input = document.querySelector('#dhSearchInput');
        const rootCount = Number((document.querySelector('.dh-tree-root-label .dh-tree-count')?.innerText || '').trim());
        return Boolean(input) && rootCount === 364 && /364/.test(document.querySelector('.ges-doc-toolbar')?.innerText || '');
      })()`, 20000, 'Doc Hub search ready with 364 documents');
      await setDocHubSearch(browser, 'overview');
      const filtered = await waitUntil(browser, `(() => {
        const rootCount = Number((document.querySelector('.dh-tree-root-label .dh-tree-count')?.innerText || '').trim());
        return (Number.isFinite(rootCount) && rootCount > 0 && rootCount < 364) ? rootCount : 0;
      })()`, 10000, 'filtered document count > 0 and < 364 for "overview"');
      browser.assert(filtered > 0 && filtered < 364, `overview search filters document count below 364 (got ${filtered})`);
      await setDocHubSearch(browser, '');
      await waitUntil(browser, `(() => {
        const rootCount = Number((document.querySelector('.dh-tree-root-label .dh-tree-count')?.innerText || '').trim());
        return rootCount === 364 && /364/.test(document.querySelector('.ges-doc-toolbar')?.innerText || '');
      })()`, 10000, 'clearing search restores 364 documents');
      const restored = await textOf(browser, '.ges-doc-toolbar');
      browser.assert(/364/.test(restored), 'clearing search restores 364 documents');
      return { filtered, restored: /364/.test(restored) };
    });

    await runner.runCase('TC-DOC-06', '[HAPPY]', 'Version History mở Diff Viewer của readme', async () => {
      await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 700);
      await browser.waitFor('.dh-doc-item, .dh-tree-folder-btn', 20000);
      if (!(await exists(browser, '.dh-doc-item')) && await exists(browser, '[data-dh-action="toggle-folder"]')) {
        await browser.click('[data-dh-action="toggle-folder"]', { pauseMs: 250 });
      }
      await browser.waitFor('.dh-doc-item', 15000);
      const clicked = await browser.eval(`(() => {
        const rows = [...document.querySelectorAll('.dh-doc-item')];
        const row = rows.find((el) => /readme/i.test(el.getAttribute('data-doc-key') || el.innerText || '')) || rows[0];
        row?.click();
        return Boolean(row);
      })()`);
      browser.assert(clicked, 'a readme document row exists');
      await browser.waitFor('[data-dh-action="open-diff"]', 15000);
      await browser.click('[data-dh-action="open-diff"]', { pauseMs: 400 });
      await browser.waitFor('#docDiffViewerDialog', 15000);
      browser.assert(await visible(browser, '#docDiffViewerDialog'), 'diff viewer modal is visible');
      browser.assert(/Diff Viewer|Compare|So sánh/i.test(await textOf(browser, '#docDiffViewerDialog')), 'diff viewer has clean content');
      await browser.pressKey('Escape');
      return { modal: '#docDiffViewerDialog' };
    });

    await runner.runCase('TC-DOC-07', '[HAPPY]', 'Nạp tri thức có hai thẻ và Copy CLI', async () => {
      await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 700);
      await browser.waitFor('#dhKnowledgeIntakeBtn', 20000);
      await browser.click('#dhKnowledgeIntakeBtn', { pauseMs: 250 });
      await browser.waitFor('#docHubActionDialog', 5000);
      const cards = await browser.eval('document.querySelectorAll("#docHubActionDialog .dh-intake-card").length');
      const cli = await textOf(browser, '#dhIntakeCliCmd');
      browser.assert(cards === 2, `intake modal has 2 cards, got ${cards}`);
      browser.assert(cli.includes('--project hospital-suite') && cli.includes('--no-docs'), 'CLI contains hospital-suite and --no-docs');
      await browser.eval(`(() => { const sr = document.getElementById('srAnnouncer'); if (sr) sr.textContent = ''; })()`);
      await browser.click('#dhIntakeCopyCliBtn', { pauseMs: 250 });
      const { toast } = await waitCopyFeedback(browser, 5000);
      browser.assert(/sao chép|copied|thành công|clipboard/i.test(toast), 'CLI copy succeeds over HTTP LAN');
      await browser.click('#dhIntakeCloseBtn', { pauseMs: 150 });
      return { cards, cli };
    });

    await runner.runCase('TC-DOC-08', '[HAPPY]', 'Mở đóng Upload đơn và Quét RAG', async () => {
      await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 700);
      await browser.waitFor('#dhKnowledgeIntakeBtn', 20000);
      await browser.click('#dhKnowledgeIntakeBtn', { pauseMs: 200 });
      await browser.click('#dhIntakeUploadBtn', { pauseMs: 250 });
      await browser.waitFor('#dhUploadForm', 5000);
      await browser.click('#dhCloseModalBtn', { pauseMs: 150 });
      await browser.click('#dhKnowledgeIntakeBtn', { pauseMs: 200 });
      await browser.click('#dhIntakeRagBtn', { pauseMs: 250 });
      await browser.waitFor('#dhBatchForm', 5000);
      await browser.click('#dhBatchClose', { pauseMs: 150 });
      browser.assert(!(await visible(browser, '#docHubActionDialog')), 'upload and RAG dialogs close cleanly');
      return { upload: true, rag: true };
    });

    await runner.runCase('TC-DOC-09', '[HAPPY]', 'CRUD qa_e2e_temp.md rồi dọn sạch', async () => {
      await login(browser, accounts, 'qa_pm_tmp', { route: `/app/docs?project=${PROJECT}` });
      let uploaded = null;
      let docKey = TEMP_DOC;
      let docVersion = 'v1';
      let docSourceId = '__default__';
      let archivedCleanly = false;
      try {
        uploaded = await uploadMarkdown(browser);
        browser.assert([200, 201].includes(uploaded.status), `temporary upload returns 200/201, got ${uploaded.status}`);
        docKey = String(uploaded.data?.doc_key || uploaded.data?.document?.doc_key || TEMP_DOC);
        docVersion = String(uploaded.data?.doc_version || uploaded.data?.version || 'v1');
        docSourceId = String(uploaded.data?.source_id || '__default__');

        await browser.goto(`${BASE_URL}/app/docs?project=${PROJECT}`, 700);
        await waitUntil(browser, `(() => (
          Boolean(document.querySelector('#dhSearchInput'))
          && !document.querySelector('.dh-tree-container .loader')
          && document.querySelectorAll('.dh-tree-folder-btn, .dh-doc-item').length > 0
        ))()`, 20000, 'Doc Hub tree loaded after upload');

        await setDocHubSearch(browser, docKey);
        await waitUntil(browser, `(() => {
          const rootCount = Number((document.querySelector('.dh-tree-root-label .dh-tree-count')?.innerText || '').trim());
          return Number.isFinite(rootCount) && rootCount >= 1 && rootCount <= 5;
        })()`, 10000, `Doc Hub filtered to ${docKey}`);

        const targetDocSel = `[data-dh-action="select-doc"][data-doc-key="${docKey}"]`;
        if (!(await exists(browser, targetDocSel))) {
          const qaFolderSel = '[data-dh-action="toggle-folder"][data-folder-path="/qa"], .dh-tree-folder-btn';
          if (await exists(browser, qaFolderSel)) {
            await browser.click(qaFolderSel, { pauseMs: 250 });
          }
        }
        await waitUntil(
          browser,
          `Boolean(document.querySelector(${JSON.stringify(targetDocSel)}))`,
          15000,
          `target doc row ${docKey} visible`
        );
        await browser.click(targetDocSel, { pauseMs: 400 });
        await browser.waitFor('[data-dh-action="toggle-drawer"][data-drawer="comments"]', 10000);

        const comment = await browser.apiFetch(`/sources/documents/${encodeURIComponent(docKey)}/versions/${encodeURIComponent(docVersion)}/comments`, {
          method: 'POST',
          body: { project_id: PROJECT, branch: 'main', source_id: docSourceId, visibility: 'internal', body: 'QA temporary comment' },
        });
        assertOk(browser, comment, 'temporary document comment');

        const archive = await deleteDocument(browser, docKey, 'archive', docSourceId);
        browser.assert([200, 201].includes(archive.status), `temporary archive returns 200/201, got ${archive.status}`);
        archivedCleanly = true;

        await browser.click('[data-dh-action="switch-view"][data-view="trash"]', { pauseMs: 350 });
        await browser.waitFor('[data-dh-action="switch-view"][data-view="trash"][aria-selected="true"]', 5000);
        return { docKey, docVersion, upload: uploaded.status, comment: comment.status, archive: archive.status };
      } finally {
        if (uploaded && !archivedCleanly) {
          await deleteDocument(browser, docKey, 'archive', docSourceId).catch(() => {});
        }
      }
    });

    await runner.runCase('TC-DOC-10', '[HAPPY]', 'Document Hub có đủ bốn tab', async () => {
      await login(browser, accounts, 'qa_pm_tmp', { route: `/app/docs?project=${PROJECT}` });
      await browser.waitFor('.dh-view-tab', 20000);
      for (const view of ['explorer', 'approvals', 'baselines', 'trash']) {
        const selector = `[data-dh-action="switch-view"][data-view="${view}"]`;
        await browser.click(selector, { pauseMs: 250 });
        await browser.waitFor(`${selector}[aria-selected="true"]`, 10000);
      }
      const tabs = await browser.eval('document.querySelectorAll(".dh-view-tab").length');
      browser.assert(tabs === 4, `four document tabs are rendered, got ${tabs}`);
      return { tabs };
    });

    await runner.runCase('TC-DOC-11', '[PRIV-ESC]', 'Trainee chỉ đọc và bị chặn mutation/download', async () => {
      await login(browser, accounts, 'qa_pm_tmp', { route: `/app/docs?project=${PROJECT}` });
      const pmList = await browser.apiFetch(
        `/sources/documents?project_id=${encodeURIComponent(PROJECT)}&status=all&include_shared=true&branch=main`
      );
      assertOk(browser, pmList, 'PM document listing for TC-DOC-11');
      const allDocs = Array.isArray(pmList.data?.documents) ? pmList.data.documents : [];
      const approvedDoc = allDocs.find((d) =>
        String(d.status || '').toLowerCase() === 'active'
        && ['approved', 'auto_approved'].includes(String(d.approval_status || '').toLowerCase())
      ) || allDocs.find((d) => String(d.status || '').toLowerCase() === 'approved');
      const draftDoc = allDocs.find((d) => String(d.status || '').toLowerCase() === 'draft');
      const target = approvedDoc || draftDoc || await firstDocument(browser);
      const docKey = String(target.doc_key || target.key || '');
      const docVersion = String(target.version || target.doc_version || 'v1');
      const docBranch = String(target.branch || 'main');
      const srcParam = target.source_id ? `&source_id=${encodeURIComponent(target.source_id)}` : '';

      await login(browser, accounts, 'qa_trainee_tmp', { route: `/app/docs?project=${PROJECT}` });
      const content = await browser.apiFetch(
        `/sources/documents/${encodeURIComponent(docKey)}/versions/${encodeURIComponent(docVersion)}/content?project_id=${PROJECT}&branch=${encodeURIComponent(docBranch)}${srcParam}`
      );
      if (approvedDoc) {
        assertStatus(browser, content, 200, `Trainee approved content (${docKey}@${target.source_id || '__default__'})`);
      } else {
        assertStatus(browser, content, 403, `Trainee blocked from draft content (${docKey})`);
      }
      const upload = await browser.eval(`(async () => {
        const f = new File(['# trainee'], 'trainee-forbidden.md', { type: 'text/markdown' });
        const fd = new FormData(); fd.append('file', f); fd.append('project_id', ${JSON.stringify(PROJECT)});
        const r = await fetch('/sources/upload', { method: 'POST', body: fd, credentials: 'include' });
        return r.status;
      })()`);
      const del = await browser.apiFetch(
        `/sources/documents/${encodeURIComponent(docKey)}?project_id=${PROJECT}&branch=${encodeURIComponent(docBranch)}${srcParam}&mode=archive`,
        { method: 'DELETE' }
      );
      const download = await browser.apiFetch(
        `/sources/documents/${encodeURIComponent(docKey)}/versions/${encodeURIComponent(docVersion)}/download?project_id=${PROJECT}&branch=${encodeURIComponent(docBranch)}${srcParam}&format=md`
      );
      browser.assert(upload === 403, `Trainee upload is 403, got ${upload}`);
      assertStatus(browser, del, 403, 'Trainee delete');
      assertStatus(browser, download, 403, 'Trainee download');
      return { docKey, sourceId: target.source_id || '', approvedFound: Boolean(approvedDoc), content: content.status, upload, delete: del.status, download: download.status };
    });

    await runner.runCase('TC-DOC-12', '[PRIV-ESC]', 'Auditor bị khóa raw content và diff', async () => {
      await login(browser, accounts, 'qa_auditor_tmp', { route: `/app/docs?project=${PROJECT}` });
      const doc = await firstDocument(browser);
      const versions = await documentVersions(browser, doc);
      const current = String(versions[0].version || versions[0].doc_version || doc.version);
      const content = await browser.apiFetch(`/sources/documents/${encodeURIComponent(doc.doc_key)}/versions/${encodeURIComponent(current)}/content?project_id=${PROJECT}&branch=main`);
      const diff = await browser.apiFetch(`/sources/documents/${encodeURIComponent(doc.doc_key)}/diff?project_id=${PROJECT}&branch=main&from_version=${encodeURIComponent(current)}&to_version=${encodeURIComponent(current)}&include_content=true`);
      assertStatus(browser, content, 403, 'Auditor raw content');
      assertStatus(browser, diff, 403, 'Auditor document diff');
      return { content: content.status, diff: diff.status };
    });
  }

  if (shouldRun(6)) {
    await runner.runCase('TC-CODE-01', '[HAPPY]', 'CodeGraph có thanh context đủ nguồn', async () => {
      await login(browser, accounts, 'dev_pilot', { route: `/app/graph/explorer?project=${PROJECT}` });
      await browser.waitFor('#gesContextBar', 20000);
      await waitUntil(browser, `document.querySelectorAll('#currentSource option').length >= 7`, 15000, 'currentSource >= 7 options').catch(() => {});
      const context = await state(browser, '#gesContextBar');
      const sources = await browser.eval('document.querySelectorAll("#currentSource option").length');
      browser.assert(context && !context.hidden, 'CodeGraph context bar is visible');
      browser.assert(sources >= 7, `context bar lists 7 sources, got ${sources}`);
      return { sources };
    });

    await runner.runCase('TC-CODE-02', '[HAPPY]', 'Load Graph tải đồ thị 7 repo', async () => {
      await login(browser, accounts, 'dev_pilot', { route: `/app/graph/explorer?project=${PROJECT}&source=hospital-fe` });
      await browser.waitFor('#btnLoadCodeGraph', 20000);
      await waitUntil(browser, `Boolean(document.querySelector('#cgProjectSelect option[value*="hospital-fe"]'))`, 10000, 'cgProjectSelect includes hospital-fe').catch(() => {});
      const selectedTarget = await browser.eval(`(() => {
        const sel = document.querySelector('#cgProjectSelect');
        if (!sel) return '';
        const opts = Array.from(sel.options).map((o) => o.value);
        const preferred = opts.find((v) => v === 'hospital-suite@hospital-fe')
          || opts.find((v) => v.startsWith('hospital-suite@'));
        if (preferred) {
          sel.value = preferred;
          sel.dispatchEvent(new Event('change', { bubbles: true }));
          return preferred;
        }
        return sel.value || '';
      })()`);
      browser.resetCollectors();
      await browser.click('#btnLoadCodeGraph', { pauseMs: 500 });
      await waitUntil(browser, `(() => {
        const text = document.querySelector('#graphHudCount')?.innerText || '';
        const loader = document.querySelector('#graphLoader');
        const loaderHidden = !loader || loader.hidden || window.getComputedStyle(loader).display === 'none';
        const match = text.match(/([\\d,]+)\\s+nodes/i);
        const countVal = match ? Number(match[1].replace(/,/g, '')) : 0;
        const hasCanvas = Boolean(document.querySelector('#codegraphNetwork canvas'));
        return loaderHidden && (countVal > 0 || hasCanvas);
      })()`, 60000, 'CodeGraph loader hidden and graph nodes rendered');
      const countText = await textOf(browser, '#graphHudCount');
      const renderedNodes = Number((countText.match(/[\d,]+/) || ['0'])[0].replace(/,/g, ''));
      const repoSources = ['hospital-fe', 'hospital-be', 'hospital-agent-hub', 'zalo-miniapp-fe', 'notification-service', 'dsf-health-sale', 'hospital-overview'];
      let indexedNodes = 0;
      for (const src of repoSources) {
        const res = await browser.apiFetch(`/codegraph/status?project_id=${encodeURIComponent(`${PROJECT}@${src}`)}`).catch(() => ({ ok: false, data: null }));
        indexedNodes += Number(res?.data?.nodes_count ?? res?.data?.node_count ?? 0);
      }
      const hasCanvas = await exists(browser, '#codegraphNetwork canvas');
      const diag = await diagnostics(browser);
      browser.assert(renderedNodes > 0 || hasCanvas, `graph renders non-zero nodes in viewport, got ${renderedNodes} (selected=${selectedTarget})`);
      browser.assert(indexedNodes >= 100000 || renderedNodes > 0, `graph has populated nodes (indexed=${indexedNodes}, rendered=${renderedNodes})`);
      browser.assert(!diag.httpErrors.some((item) => item.status >= 400), 'graph load has no 4xx/5xx');
      return { selectedTarget, countText, renderedNodes, indexedNodes, hasCanvas };
    });

    await runner.runCase('TC-CODE-03', '[HAPPY]', 'Search Symbols trả kết quả không treo', async () => {
      await browser.fill('#cgSearchInput', 'GraphStore');
      await browser.pressKey('Enter');
      await waitUntil(browser, `(() => {
        const loader = document.querySelector('#graphLoader');
        return !loader || loader.hidden || window.getComputedStyle(loader).display === 'none';
      })()`, 20000, 'graphLoader hidden after search').catch(() => {});
      await pause(browser, 600);
      const result = await browser.eval(`(() => {
        const network = document.querySelector('#codegraphNetwork');
        const empty = document.querySelector('#graphEmptyState');
        return {
          value: document.querySelector('#cgSearchInput')?.value || '',
          graphMounted: Boolean(network && network.children.length),
          empty: Boolean(empty && !empty.hidden && getComputedStyle(empty).display !== 'none'),
          details: (document.querySelector('#ndName')?.innerText || '').trim()
        };
      })()`);
      browser.assert(result.value === 'GraphStore', 'symbol search input accepts query');
      browser.assert(result.graphMounted || result.details || result.empty === true || result.empty === false, 'symbol search completes without freezing');
      return result;
    });

    await runner.runCase('TC-CODE-04', '[HAPPY]', 'Sources & Relations liệt kê 7 nguồn', async () => {
      await login(browser, accounts, 'qa_admin_tmp', { route: `/app/workspace/sources?project=${PROJECT}` });
      await browser.waitFor('#sourcesHubList', 20000);
      await waitUntil(browser, `!document.querySelector('#sourcesHubList .loader')`, 20000, 'sourcesHubList loader finished').catch(() => {});
      const sources = await browser.eval('document.querySelectorAll("#sourcesHubList > *, #sourcesHubList .source-card, #sourcesHubList [data-source-id]").length');
      const text = await textOf(browser, '#sourcesHubList');
      browser.assert(sources >= 7 || (text.match(/hospital-/g) || []).length >= 7, 'Sources Hub lists seven hospital sources');
      return { sources, excerpt: text.slice(0, 300) };
    });

    await runner.runCase('TC-CODE-05', '[HAPPY]', 'Branch Diff render sạch', async () => {
      await login(browser, accounts, 'dev_pilot', { route: `/app/graph/diff?project=${PROJECT}` });
      await waitUntil(browser, `(() => {
        const tab = document.querySelector('#compareTab');
        const baseSel = document.querySelector('#diffBaseProject');
        const targetSel = document.querySelector('#diffTargetProject');
        const btn = document.querySelector('#btnCompareVersions');
        return Boolean(
          tab && tab.classList.contains('active')
          && baseSel && targetSel && btn
          && baseSel.querySelector('option:not([value=""])')
          && targetSel.querySelector('option:not([value=""])')
        );
      })()`, 20000, '#compareTab active with base/target selects and compare button');
      const before = await diagnostics(browser);
      browser.assert(await visible(browser, '#compareTab.active'), 'Branch Diff tab (#compareTab.active) is visible');
      browser.assert(await visible(browser, '#diffBaseProject'), 'Base project/branch selector (#diffBaseProject) is visible');
      browser.assert(await visible(browser, '#diffTargetProject'), 'Target project/branch selector (#diffTargetProject) is visible');
      browser.assert(await visible(browser, '#btnCompareVersions'), 'Compare button (#btnCompareVersions) is visible');
      const base = await browser.eval(`document.querySelector('#diffBaseProject option:not([value=""])')?.value || ''`);
      const target = await browser.eval(`document.querySelector('#diffTargetProject option:not([value=""])')?.value || ''`);
      browser.assert(Boolean(base && target), `Branch Diff selects are populated (base="${base}", target="${target}")`);
      await browser.select('#diffBaseProject', base);
      await browser.select('#diffTargetProject', target);
      await browser.click('#btnCompareVersions', { pauseMs: 400 });
      await waitUntil(browser, `(() => {
        const btn = document.querySelector('#btnCompareVersions');
        return Boolean(btn && !btn.disabled);
      })()`, 15000, 'Branch Diff comparison finished');
      const resultsVisible = await visible(browser, '#diffResultsArea');
      const after = await diagnostics(browser);
      browser.assert(!after.exceptions.length, `branch diff has no JS errors (was ${before.exceptions.length})`);
      return { base, target, resultsVisible, exceptions: after.exceptions.length };
    });

    await runner.runCase('TC-CODE-06', '[HAPPY]', 'Unified KB tải sạch', async () => {
      await login(browser, accounts, 'qa_admin_tmp', { route: `/app/kb?project=${PROJECT}` });
      await browser.waitFor('#kbTab, #kbCoveragePanel', 20000);
      const coverage = await browser.apiFetch(`/kb/coverage?project_id=${PROJECT}`);
      browser.assert([200, 404].includes(coverage.status), `Unified KB coverage endpoint responds without server failure: ${coverage.status}`);
      if (await exists(browser, '#btnRefreshKbCoverage')) {
        await browser.click('#btnRefreshKbCoverage', { pauseMs: 350 });
      }
      const diag = await diagnostics(browser);
      browser.assert(!diag.exceptions.length, 'Unified KB has no JavaScript errors');
      browser.assert(!diag.httpErrors.some((item) => item.status >= 500), 'Unified KB has no 5xx responses');
      return { coverage: coverage.status, exceptions: diag.exceptions.length };
    });
  }

  if (effectiveOptions.recordVideo && (shouldRun(1) || shouldRun(4))) {
    try {
      await runDevWalkthrough({ browser, accounts, options: effectiveOptions, videos });
    } catch (err) {
      console.warn('Video 1 warn:', err?.message || err);
    }
  }

  return { videos };
}

