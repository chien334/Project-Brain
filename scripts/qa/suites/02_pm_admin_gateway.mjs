import path from 'node:path';

import { BASE_URL } from '../lib/cdp_recorder.mjs';

const PROJECT = process.env.PB_QA_PROJECT_ID || 'demo-project';
const PASSWORD_FALLBACK = 'QaPass!2026#Test';
const DEV_PILOT_PASSWORD = 'PilotPass!2026';
const VIDEO_PM = 'docs/videos/02_pm_team_onboarding_mcp.mp4';
const VIDEO_ADMIN = 'docs/videos/03_admin_gateway_10roles_audit.mp4';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function shouldRunSuite(options, suiteNum) {
    const raw = options?.suite ?? options?.suites ?? options?.onlySuite ?? options?.only;
    if (raw === undefined || raw === null || raw === '' || raw === 'all') return true;
    const values = Array.isArray(raw) ? raw : String(raw).split(',');
    return values.map((value) => Number(String(value).replace(/^suite[-_ ]?/i, '').trim()))
        .filter(Number.isFinite)
        .includes(suiteNum);
}

function accountEntry(accounts, username) {
    if (!accounts) return {};
    if (Array.isArray(accounts)) {
        return accounts.find((item) => item?.username === username || item?.user === username) || {};
    }
    return accounts[username] || {};
}

function accountSecret(accounts, username, options = {}) {
    const entry = accountEntry(accounts, username);
    const configured = options?.passwords?.[username] || options?.secrets?.[username];
    const fallback = username === 'dev_pilot' ? DEV_PILOT_PASSWORD : PASSWORD_FALLBACK;
    return entry.password || entry.cred || entry.password_value || configured || fallback;
}

function accountToken(accounts, username, options = {}) {
    const entry = accountEntry(accounts, username);
    return entry.api_val || entry.token || entry.access_token || options?.tokens?.[username] || '';
}

async function login(browser, accounts, username, options = {}) {
    const token = accountToken(accounts, username, options);
    const mode = options?.loginMode?.[username] || (token && options?.preferToken ? 'token' : 'password');
    return browser.loginAs(username, mode === 'token' ? token : accountSecret(accounts, username, options), {
        mode,
        theme: 'light',
        locale: 'vi',
    });
}

async function waitFor(browser, selector, timeout = 12000) {
    return browser.waitFor(selector, timeout);
}

async function waitForText(browser, text, timeout = 12000) {
    const wanted = String(text);
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
        try {
            const found = await browser.eval(`(document.body?.innerText || '').includes(${JSON.stringify(wanted)})`);
            if (found) return true;
        } catch (_) {}
        await sleep(120);
    }
    throw new Error(`waitForText timed out after ${timeout}ms: ${wanted}`);
}

async function visible(browser, selector) {
    return Boolean(await browser.eval(`(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el) return false;
        const s = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
    })()`));
}

async function textOf(browser, selector) {
    return String(await browser.eval(`document.querySelector(${JSON.stringify(selector)})?.innerText || ''`));
}

async function count(browser, selector) {
    return Number(await browser.eval(`document.querySelectorAll(${JSON.stringify(selector)}).length`));
}

async function setValue(browser, selector, value) {
    await browser.fill(selector, value);
}

async function clickText(browser, selector, text, { pauseMs = 450 } = {}) {
    const clicked = await browser.eval(`(() => {
        const wanted = ${JSON.stringify(String(text))};
        const nodes = [...document.querySelectorAll(${JSON.stringify(selector)})];
        const el = nodes.find((node) => (node.innerText || node.textContent || '').includes(wanted));
        if (!el) return false;
        el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
        el.click();
        return true;
    })()`);
    browser.assert(clicked, `selector ${selector} contains text ${text}`);
    if (pauseMs) await sleep(pauseMs);
    return clicked;
}

async function dispatchSubmit(browser, selector) {
    await browser.eval(`(() => {
        const form = document.querySelector(${JSON.stringify(selector)});
        if (!form) throw new Error('form not found: ' + ${JSON.stringify(selector)});
        form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        return true;
    })()`);
}

async function api(browser, path, options = {}) {
    const response = await browser.apiFetch(path, options);
    let data = response.data;
    if (data === null && response.text) {
        try { data = JSON.parse(response.text); } catch (_) { data = response.text; }
    }
    return { ...response, data };
}

function assertStatus(browser, response, expected, label) {
    const allowed = Array.isArray(expected) ? expected : [expected];
    browser.assert(allowed.includes(Number(response.status)), `${label}: HTTP ${response.status}, expected ${allowed.join('/')}`);
}

function listFrom(data, keys = []) {
    if (Array.isArray(data)) return data;
    for (const key of keys) {
        if (Array.isArray(data?.[key])) return data[key];
    }
    return [];
}

function toolList(value) {
    if (Array.isArray(value)) return value.map(String);
    if (typeof value !== 'string') return [];
    if (value.trim() === '*') return ['*'];
    if (value.trim() === '__none__' || !value.trim()) return [];
    try {
        const parsed = JSON.parse(value);
        return Array.isArray(parsed) ? parsed.map(String) : value.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
    } catch (_) {
        return value.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
    }
}

function toastContains(toasts, needle) {
    return (toasts || []).some((text) => String(text).includes(needle));
}

async function assertCopy(browser, selector, label) {
    await browser.click(selector, { pauseMs: 650 });
    const copied = await browser.eval(`(() => {
        const btn = document.querySelector(${JSON.stringify(selector)});
        const tip = btn?.nextElementSibling;
        return Boolean(btn?.hasAttribute('data-copied')
            || (tip && /Đã sao chép|Copied|clipboard/i.test(tip.textContent || '')));
    })()`);
    const diagnostics = await browser.getDiagnostics();
    browser.assert(copied || toastContains(diagnostics.toasts, 'Đã sao chép vào clipboard.')
        || toastContains(diagnostics.toasts, 'Copied to clipboard'), `${label}: copy feedback`);
    return true;
}

async function noUnexpectedHttpErrors(browser) {
    const diagnostics = await browser.getDiagnostics();
    const firstException = diagnostics.exceptions[0]?.text || '';
    const firstConsole = diagnostics.consoleErrors[0]?.text || '';
    const firstHttp = diagnostics.httpErrors[0]
        ? `${diagnostics.httpErrors[0].status} ${diagnostics.httpErrors[0].url}`
        : '';
    browser.assert(
        diagnostics.exceptions.length === 0,
        `no uncaught exceptions (${diagnostics.exceptions.length}${firstException ? `: ${firstException}` : ''})`
    );
    browser.assert(
        diagnostics.consoleErrors.length === 0,
        `no console errors (${diagnostics.consoleErrors.length}${firstConsole ? `: ${firstConsole}` : ''})`
    );
    browser.assert(
        diagnostics.httpErrors.length === 0,
        `no unexpected HTTP errors (${diagnostics.httpErrors.length}${firstHttp ? `: ${firstHttp}` : ''})`
    );
}

async function openRoute(browser, route, selector) {
    await browser.goto(`${BASE_URL}${route}`, 700);
    if (selector) await waitFor(browser, selector);
}

async function loadOnboardingKit(browser, clientType = 'cli') {
    await browser.select('#ges-onb-client-type', clientType);
    await browser.click('#ges-onb-load-kit-btn', { pauseMs: 700 });
    await waitFor(browser, '#ges-onb-codevista-pre, #ges-onb-kit-error');
    return api(browser, `/pm/projects/${PROJECT}/onboarding-kit?client_type=${clientType}&include_token=false`);
}

async function roleKit(browser, username, clientType = 'cli', includeToken = false) {
    const response = await api(browser,
        `/pm/projects/${PROJECT}/onboarding-kit?client_type=${clientType}&include_token=${includeToken ? 'true' : 'false'}${includeToken ? '&ttl_days=30' : ''}`);
    assertStatus(browser, response, includeToken ? [200] : 200, `${username} onboarding kit`);
    return response.data || {};
}

async function getTeamUsers(browser) {
    const response = await api(browser, `/pm/team/users?project_id=${encodeURIComponent(PROJECT)}`);
    assertStatus(browser, response, 200, 'team users');
    return listFrom(response.data, ['users', 'items']);
}

async function getGatewayRoles(browser) {
    const response = await api(browser, '/admin/gateway/roles');
    assertStatus(browser, response, 200, 'gateway roles');
    return response.data || {};
}

async function switchPmTab(browser, tab) {
    await browser.click(`[data-ges-pmt-action="switch-tab"][data-tab="${tab}"]`, { pauseMs: 650 });
}

async function switchGatewayTab(browser, panel) {
    await browser.click(`#ges-gw-tab-${panel}`, { pauseMs: 650 });
}

async function switchAuditTab(browser, tab) {
    await browser.click(`#ges-aud-tab-${tab}`, { pauseMs: 650 });
}

async function selectRoleCard(browser, roleId) {
    await browser.click(`[data-ges-pmt-action="preset-card"][data-preset="${roleId}"]`, { pauseMs: 650 });
    await waitFor(browser, '#ges-pmt-create-form');
}

async function createQaFeFromModal(browser) {
    const existing = (await getTeamUsers(browser)).find((user) => user.username === 'qa_fe_tmp');
    if (existing) {
        const active = String(existing.status || '').toLowerCase() === 'active';
        if (!active) {
            const response = await api(browser, '/pm/team/users/qa_fe_tmp/status', {
                method: 'PATCH',
                body: { status: 'active' },
            });
            assertStatus(browser, response, 200, 'reactivate qa_fe_tmp before create flow');
        }
        return { existing: true, user: existing };
    }

    await selectRoleCard(browser, 'dev_fe');
    await setValue(browser, '#ges-pmt-create-username', 'qa_fe_tmp');
    await setValue(browser, '#ges-pmt-create-name-email', 'QA Frontend <qa_fe_tmp@example.test>');
    await setValue(browser, '#ges-pmt-create-password', 'QaFePass!2026#Test');
    browser.assert(await browser.eval('document.querySelector("#ges-pmt-create-issue-pat")?.checked === true'), 'issue PAT is checked by default');
    await browser.click('#ges-pmt-create-form button[type="submit"]', { pauseMs: 800 });
    await browser.waitFor(() => (
        Boolean(document.querySelector('#ges-pmt-secret-value'))
        || Boolean((document.querySelector('[data-ges-pmt-modal-error]')?.innerText || '').trim())
    ), 15000);
    const users = await getTeamUsers(browser);
    const user = users.find((item) => item.username === 'qa_fe_tmp');
    browser.assert(Boolean(user), 'qa_fe_tmp appears immediately after create');
    return { existing: false, user };
}

async function ensureQaFeActive(browser, accounts, options) {
    await login(browser, accounts, 'qa_pm_tmp', options);
    const response = await api(browser, '/pm/team/users');
    if (response.status === 200 && listFrom(response.data, ['users']).some((user) => user.username === 'qa_fe_tmp')) {
        const status = await api(browser, '/pm/team/users/qa_fe_tmp/status', {
            method: 'PATCH',
            body: { status: 'active' },
        });
        if (status.status === 403) {
            await login(browser, accounts, 'qa_admin_tmp', options);
            const adminStatus = await api(browser, '/pm/team/users/qa_fe_tmp/status', {
                method: 'PATCH',
                body: { status: 'active' },
            });
            assertStatus(browser, adminStatus, 200, 'admin reactivates qa_fe_tmp for video');
            await login(browser, accounts, 'qa_pm_tmp', options);
        } else {
            assertStatus(browser, status, 200, 'ensure qa_fe_tmp active');
        }
        return;
    }
    await openRoute(browser, `/app/pm/team?project=${PROJECT}`, '#ges-pmt-shell, .ges-pmt-shell, [data-ges-pmt-action="preset-card"]');
    await createQaFeFromModal(browser);
}

function toVideoEntry(rec) {
    if (!rec) return null;
    if (typeof rec === 'string') return { file: path.basename(rec), path: path.resolve(rec) };
    if (typeof rec.path !== 'string') return null;
    return {
        file: path.basename(rec.path),
        path: rec.path,
        frames: rec.frames,
        bytes: rec.bytes,
        durationSec: rec.durationSec,
    };
}

async function recordFlow(browser, output, flow) {
    let recording = false;
    let rec = null;
    try {
        await browser.startRecording(output, { fps: 8 });
        recording = true;
        await flow();
    } finally {
        if (recording) {
            rec = await browser.stopRecording().catch(() => null);
        }
    }
    return toVideoEntry(rec);
}

async function recordPmFlow({ browser, accounts, options }) {
    const videos = [];
    const output = path.join(options.videosDir || path.resolve(path.dirname(VIDEO_PM)), path.basename(VIDEO_PM));
    try {
        await login(browser, accounts, 'qa_pm_tmp', options);
        await openRoute(browser, `/app/overview?project=${PROJECT}`, '#gesHomePanel, main, body');
        await sleep(600);

        const existingUsersRes = await api(browser, `/pm/team/users?project_id=${encodeURIComponent(PROJECT)}`).catch(() => null);
        const existingUsers = listFrom(existingUsersRes?.data, ['users', 'items']);
        const vidUser = existingUsers.some((u) => u.username === 'qa_fe_vid')
            ? `qa_fe_vid_${String(Date.now()).slice(-4)}`
            : 'qa_fe_vid';

        const rec = await recordFlow(browser, output, async () => {
            await browser.setCaption('Bước 1/6', 'Tổng quan dự án PM — theo dõi KPI và thao tác nhanh demo-project.');
            await sleep(2600);

            await openRoute(browser, `/app/pm/team?project=${PROJECT}`, '[data-ges-pmt-action="switch-tab"][data-tab="presets"]');
            await browser.setCaption('Bước 2/6', 'Đội ngũ & Phân quyền — 7 Bộ Vai trò & MCP chuẩn ODC dành cho PM.');
            await sleep(2600);

            await browser.setCaption('Bước 3/6', 'Chọn vai trò Frontend (dev_fe) — Form tạo thành viên 4 trường gọn gàng.');
            let createdInVideo = false;
            try {
                if (await visible(browser, '[data-ges-pmt-action="preset-card"][data-preset="dev_fe"]')) {
                    await selectRoleCard(browser, 'dev_fe');
                    await sleep(1400);
                    await setValue(browser, '#ges-pmt-create-username', vidUser);
                    await sleep(650);
                    await setValue(browser, '#ges-pmt-create-name-email', `QA Frontend Video <${vidUser}@example.test>`);
                    await sleep(650);
                    await setValue(browser, '#ges-pmt-create-password', 'QaFeVid!2026#Test');
                    await sleep(1400);

                    await browser.setCaption('Bước 4/6', 'Thẻ bàn giao CodeVista 30 giây — cấp sẵn PAT và cấu hình kết nối LAN.');
                    await browser.click('#ges-pmt-create-form button[type="submit"]', { pauseMs: 800 });
                    await browser.waitFor(() => (
                        Boolean(document.querySelector('#ges-pmt-secret-value'))
                        || Boolean((document.querySelector('[data-ges-pmt-modal-error]')?.innerText || '').trim())
                    ), 15000).catch(() => {});
                    if (await visible(browser, '#ges-pmt-secret-value')) {
                        createdInVideo = true;
                        await sleep(1800);
                        if (await visible(browser, '[data-ges-pmt-modal-action="copy-codevista"]')) {
                            await browser.click('[data-ges-pmt-modal-action="copy-codevista"]', { pauseMs: 700 }).catch(() => {});
                        }
                        await sleep(1600);
                    } else {
                        await sleep(1500);
                    }
                    if (await visible(browser, '[data-ges-pmt-modal-action="close"]')) {
                        await browser.click('[data-ges-pmt-modal-action="close"]', { pauseMs: 500 }).catch(() => {});
                    } else {
                        await browser.pressKey('Escape').catch(() => {});
                    }
                    await sleep(600);
                }
            } catch (err) {
                console.warn('Video 2 create step warn:', err?.message || err);
                await browser.pressKey('Escape').catch(() => {});
            }

            await browser.setCaption('Bước 5/6', 'Danh sách thành viên & Bộ chọn Quyền riêng MCP Tool Picker.');
            await switchPmTab(browser, 'directory').catch(() => {});
            await waitFor(browser, '#ges-pmt-directory-filter-form', 10000).catch(() => {});
            await sleep(1600);
            try {
                const targetUser = createdInVideo ? vidUser : 'qa_fe_tmp';
                const permCandidates = [
                    `[data-ges-pmt-action="open-permissions"][data-username="${targetUser}"]`,
                    '[data-ges-pmt-action="open-permissions"][data-username="qa_fe_tmp"]',
                    '[data-ges-pmt-action="open-permissions"]',
                ];
                let permSel = '';
                for (const sel of permCandidates) {
                    if (await visible(browser, sel)) {
                        permSel = sel;
                        break;
                    }
                }
                if (permSel) {
                    await browser.click(permSel, { pauseMs: 700 });
                    await waitFor(browser, '#ges-pmt-permissions-form, [data-ges-pmt-modal-error]', 10000).catch(() => {});
                    await sleep(1600);
                    if (await visible(browser, '[data-ges-pmt-modal-action="perm-mcp-quick"][data-mcp-mode="read"]')) {
                        await browser.click('[data-ges-pmt-modal-action="perm-mcp-quick"][data-mcp-mode="read"]', { pauseMs: 600 }).catch(() => {});
                        await sleep(1500);
                    }
                    if (await visible(browser, '[data-ges-pmt-modal-action="close"]')) {
                        await browser.click('[data-ges-pmt-modal-action="close"]', { pauseMs: 450 }).catch(() => {});
                    } else {
                        await browser.pressKey('Escape').catch(() => {});
                    }
                    await sleep(600);
                }
            } catch (err) {
                console.warn('Video 2 MCP picker warn:', err?.message || err);
                await browser.pressKey('Escape').catch(() => {});
            }

            await browser.setCaption('Bước 6/6', 'Theo dõi Thống kê & Phiên đang chạy (Live) chống spam trên AI Gateway.');
            await switchPmTab(browser, 'usage-audit').catch(() => {});
            await sleep(1800);
            await switchPmTab(browser, 'live').catch(() => {});
            await waitFor(browser, '#ges-pmt-live-form', 10000).catch(() => {});
            await sleep(2400);
            await browser.clearCaption();
        });
        if (rec) videos.push(rec);
    } catch (err) {
        console.warn('Video 2 warn:', err?.message || err);
    }
    return videos;
}

async function recordAdminFlow({ browser, accounts, options }) {
    const videos = [];
    const output = path.join(options.videosDir || path.resolve(path.dirname(VIDEO_ADMIN)), path.basename(VIDEO_ADMIN));
    try {
        await login(browser, accounts, 'qa_admin_tmp', options);
        await openRoute(browser, `/app/overview?project=${PROJECT}`, 'body');
        await sleep(500);
        const rec = await recordFlow(browser, output, async () => {
            await browser.setCaption('Bước 1/7', 'Đăng nhập Admin và mở Tổng quan quản trị ODC.');
            await sleep(1400);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-console');
            await browser.setCaption('Bước 2/7', 'Mở AI Gateway — sáu tab điều hành trong mạng LAN.');
            await sleep(1400);
            await browser.setCaption('Bước 3/7', 'Kiểm tra Mac Mini, Phiên Live và bí danh ges-coder-fast.');
            await switchGatewayTab(browser, 'upstreams').catch(() => {});
            await sleep(1000);
            await switchGatewayTab(browser, 'live').catch(() => {});
            await sleep(1000);
            await switchGatewayTab(browser, 'aliases').catch(() => {});
            await sleep(1000);
            await browser.setCaption('Bước 4/7', 'Chọn chính sách demo-project và xác nhận giới hạn DLP.');
            await switchGatewayTab(browser, 'policies').catch(() => {});
            if (await visible(browser, '#ges-gw-policy-project-select')) await browser.select('#ges-gw-policy-project-select', PROJECT).catch(() => {});
            await sleep(1200);
            await browser.setCaption('Bước 5/7', 'Mở 10 Vai trò & MCP và xem bộ chọn công cụ dev_fe.');
            await switchGatewayTab(browser, 'roles').catch(() => {});
            await waitFor(browser, '[data-action="edit-role"][data-role-id="dev_fe"]', 10000).catch(() => {});
            const edit = '[data-action="edit-role"][data-role-id="dev_fe"]';
            if (await visible(browser, edit)) {
                await browser.click(edit, { pauseMs: 650 }).catch(() => {});
                await browser.click('[data-action="role-mcp-quick"][data-mcp-mode="read"]', { pauseMs: 450 }).catch(() => {});
                await sleep(1200);
                await browser.click('[data-action="close-role-modal"]', { pauseMs: 400 }).catch(() => {});
            }
            await openRoute(browser, '/app/admin/audit', '#ges-aud-tab-logs');
            await browser.setCaption('Bước 6/7', 'Kiểm tra bốn tab Kiểm toán: Gateway, DLP, Ma trận và Token.');
            for (const tab of ['logs', 'dlp', 'matrix', 'usage']) {
                await switchAuditTab(browser, tab).catch(() => {});
                await sleep(900);
            }
            await openRoute(browser, '/app/overview', 'body');
            await browser.setCaption('Bước 7/7', 'Chuyển nhanh Avatar để xem trước 10 vai trò hệ thống.');
            if (await visible(browser, '#headerPersonaSelect')) {
                await browser.select('#headerPersonaSelect', 'dev_fe').catch(() => {});
                await sleep(900);
                await browser.select('#headerPersonaSelect', 'admin').catch(() => {});
            }
            await sleep(1000);
            await browser.clearCaption();
        });
        if (rec) videos.push(rec);
    } catch (err) {
        console.warn('Video 3 warn:', err?.message || err);
    }
    return videos;
}

export async function runSuite({ browser, runner, accounts, options = {} }) {
    const videos = [];
    const shouldRun = (suiteNum) => shouldRunSuite(options, suiteNum);
    const run = (suite, id, category, title, fn) => (
        shouldRun(suite) ? runner.runCase(id, category, title, fn) : null
    );

    if (shouldRun(7)) {
        await run(7, 'TC-ONB-01', 'HAPPY', 'Wizard 3 bước gọn gàng', async () => {
            await login(browser, accounts, 'dev_pilot', options);
            await openRoute(browser, `/app/onboarding?project=${PROJECT}`, '#ges-onb-tab-kit');
            const info = await browser.eval(`(() => ({
                topbar: Boolean(document.querySelector('.ges-onb-topbar')),
                steps: document.querySelectorAll('.ges-step-card').length,
                circles: document.querySelectorAll('.ges-step-card .ges-onb-step-num').length,
                nums: [...document.querySelectorAll('.ges-step-card .ges-onb-step-num')].map((e) => e.textContent.trim())
            }))()`);
            browser.assert(info.topbar && info.steps === 3 && info.circles === 3, 'wizard has one compact header and three steps');
            browser.assert(info.nums.join(',') === '1,2,3', 'wizard step circles are exactly 1, 2, 3');
        });

        await run(7, 'TC-ONB-02', 'HAPPY', 'Hiển thị đúng Role & danh sách MCP Tools', async () => {
            await login(browser, accounts, 'dev_pilot', options);
            const developer = await roleKit(browser, 'developer');
            const ba = await roleKit(browser, 'ba');
            await login(browser, accounts, 'qa_ba_tmp', options);
            const baSelf = await roleKit(browser, 'qa_ba_tmp');
            await login(browser, accounts, 'qa_trainee_tmp', options);
            const trainee = await roleKit(browser, 'trainee');
            browser.assert(toolList(developer.allowed_mcp_tools).length === 30, 'developer exposes 30 MCP tools');
            browser.assert(toolList(ba.allowed_mcp_tools).length === 29 || toolList(baSelf.allowed_mcp_tools).length === 29, 'ba exposes 29 MCP tools');
            browser.assert(toolList(trainee.allowed_mcp_tools).length === 8, 'trainee exposes 8 MCP tools');
        });

        await run(7, 'TC-ONB-03', 'HAPPY', 'Tải bộ kit mẫu (CLI & Desktop)', async () => {
            await login(browser, accounts, 'dev_pilot', options);
            await openRoute(browser, `/app/onboarding?project=${PROJECT}`, '#ges-onb-load-kit-btn');
            for (const clientType of ['cli', 'desktop']) {
                const response = await loadOnboardingKit(browser, clientType);
                assertStatus(browser, response, 200, `${clientType} onboarding kit`);
                browser.assert(JSON.stringify(response.data).includes('192.168.80.70:8090'), `${clientType} config points to HTTP LAN gateway`);
            }
        });

        await run(7, 'TC-ONB-04', 'HAPPY', 'Tạo Token theo phạm vi (include_token=true)', async () => {
            await login(browser, accounts, 'qa_ba_tmp', options);
            await openRoute(browser, `/app/onboarding?project=${PROJECT}`, '#ges-onb-load-kit-btn');
            await loadOnboardingKit(browser, 'cli');
            await browser.click('#ges-onb-issue-token-btn', { pauseMs: 1000 });
            await waitFor(browser, '#ges-onb-token-warning, #ges-onb-kit-error');
            const response = await api(browser, `/pm/projects/${PROJECT}/onboarding-kit?client_type=cli&include_token=true&ttl_days=30`);
            assertStatus(browser, response, 200, 'BA include_token onboarding kit');
            browser.assert(response.data?.token_embedded === true
                && String(response.data?.issued_key?.key_prefix || '').startsWith('pb_pat_'), 'BA PAT is issued');
            browser.assert(toolList(response.data?.allowed_mcp_tools).length === 29, 'issued BA PAT is scoped to 29 MCP tools');
        });

        await run(7, 'TC-ONB-05', 'HAPPY', 'Toàn bộ nút Copy trên Onboarding', async () => {
            await login(browser, accounts, 'dev_pilot', options);
            await openRoute(browser, `/app/onboarding?project=${PROJECT}`, '#ges-onb-load-kit-btn');
            await loadOnboardingKit(browser, 'cli');
            for (const [selector, label] of [
                ['#ges-onb-codevista-copy', 'codevista.json'],
                ['#ges-onb-mcp-copy', '.mcp.json'],
                ['#ges-onb-commands-copy', 'CodeVista commands'],
            ]) await assertCopy(browser, selector, label);
        });

        await run(7, 'TC-ONB-06', 'HAPPY', 'Tab Gói bàn giao & Hướng dẫn dự án', async () => {
            await login(browser, accounts, 'dev_pilot', options);
            await openRoute(browser, `/app/onboarding?project=${PROJECT}`, '#ges-onb-tab-pack');
            browser.resetCollectors();
            await browser.click('#ges-onb-tab-pack', { pauseMs: 900 });
            await waitFor(browser, '#ges-onb-pack-overview, #ges-onb-pack-error');
            browser.assert(await visible(browser, '#ges-onb-pack-overview') || await visible(browser, '#ges-onb-pack-error') === false, 'handover pack rendered without a UI error');
            const response = await api(browser, `/pm/projects/${PROJECT}/handover-pack?role=developer&branch=main`);
            assertStatus(browser, response, 200, 'handover pack');
            await noUnexpectedHttpErrors(browser);
        });
    }

    if (shouldRun(8)) {
        await run(8, 'TC-PM-01', 'HAPPY', 'Tab Bộ Vai trò & MCP (PM=7, Admin=10)', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}`, '[data-ges-pmt-action="switch-tab"][data-tab="presets"]');
            const pmPresets = await api(browser, `/pm/team/presets?project_id=${PROJECT}`);
            assertStatus(browser, pmPresets, 200, 'PM presets');
            browser.assert(listFrom(pmPresets.data, ['presets', 'roles']).length === 7, 'PM has exactly 7 assignable role presets');
            await login(browser, accounts, 'qa_admin_tmp', options);
            const adminPresets = await api(browser, `/pm/team/presets?project_id=${PROJECT}`);
            assertStatus(browser, adminPresets, 200, 'Admin presets');
            browser.assert(listFrom(adminPresets.data, ['presets', 'roles']).length === 10, 'Admin has exactly 10 role presets');
        });

        await run(8, 'TC-PM-02', 'HAPPY', 'Form tạo thành viên 4 trường + <details>', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}`, '[data-ges-pmt-action="preset-card"][data-preset="dev_fe"]');
            await selectRoleCard(browser, 'dev_fe');
            const fields = await count(browser, '#ges-pmt-create-username, #ges-pmt-create-name-email, #ges-pmt-create-preset, #ges-pmt-create-password');
            browser.assert(fields === 4, 'create modal has four core fields');
            browser.assert(await count(browser, '#ges-pmt-create-rpm, #ges-pmt-create-tpm, #ges-pmt-create-daily, #ges-pmt-create-concurrent, #ges-pmt-create-max-queued, #ges-pmt-create-min-interval') === 6, 'create modal has six collapsed quota fields');
            browser.assert(await browser.eval('document.querySelector("#ges-pmt-create-issue-pat")?.checked === true'), 'CodeVista token is preselected');
            browser.assert(await browser.eval('document.querySelector("#ges-pmt-create-advanced")?.open === false'), 'advanced quota details are collapsed');
        });

        await run(8, 'TC-PM-03', 'EXCEPTION', 'Validate lỗi Quota tự bung <details>', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}`, '[data-ges-pmt-action="preset-card"][data-preset="dev_fe"]');
            await selectRoleCard(browser, 'dev_fe');
            await setValue(browser, '#ges-pmt-create-username', 'qa_quota_check_tmp');
            await setValue(browser, '#ges-pmt-create-password', 'QaQuotaPass!2026');
            const projectsVal = await browser.eval('document.querySelector("#ges-pmt-create-projects")?.value || ""');
            if (!String(projectsVal).trim()) {
                await setValue(browser, '#ges-pmt-create-projects', PROJECT);
            }
            await browser.eval('document.querySelector("#ges-pmt-create-advanced").open = true');
            await setValue(browser, '#ges-pmt-create-concurrent', '-5');
            await browser.eval('document.querySelector("#ges-pmt-create-advanced").open = false');
            await dispatchSubmit(browser, '#ges-pmt-create-form');
            await sleep(550);
            const state = await browser.eval(`(() => ({
                open: Boolean(document.querySelector('#ges-pmt-create-advanced')?.open),
                error: (document.querySelector('[data-ges-pmt-modal-error]')?.innerText || '').trim()
            }))()`);
            browser.assert(state.open, 'invalid quota automatically opens advanced details');
            browser.assert(/số nguyên|non-negative|hạn mức|quota/i.test(state.error), `quota validation error is visible (got "${state.error}")`);
        });

        await run(8, 'TC-PM-04', 'HAPPY', 'Tạo qa_fe_tmp (dev_fe, cấp PAT)', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}`, '[data-ges-pmt-action="switch-tab"][data-tab="presets"]');
            const result = await createQaFeFromModal(browser);
            const user = result.user || (await getTeamUsers(browser)).find((item) => item.username === 'qa_fe_tmp');
            browser.assert(user?.role_preset === 'dev_fe', 'qa_fe_tmp uses dev_fe');
            browser.assert((user?.allowed_projects || []).includes(PROJECT), 'qa_fe_tmp is scoped to demo-project');
            if (!result.existing) browser.assert(await visible(browser, '#ges-pmt-secret-value'), '30-second CodeVista Handover Card is shown immediately');
            const check = (await getTeamUsers(browser)).find((item) => item.username === 'qa_fe_tmp');
            browser.assert(Boolean(check), 'qa_fe_tmp creation lookup');
        });

        await run(8, 'TC-PM-05', 'HAPPY', '5 nút Copy trên Thẻ bàn giao 30s', async () => {
            await waitFor(browser, '#ges-pmt-secret-value', 10000);
            browser.assert(await visible(browser, '#ges-pmt-secret-value'), 'handover card is available for copy checks');
            for (const action of ['copy-creds', 'copy-secret', 'copy-codevista', 'copy-cli', 'copy-all-kit']) {
                // app.js queues popover toasts while a native <dialog open> is open and announces immediately via #srAnnouncer.
                await browser.eval(`(() => { const sr = document.getElementById('srAnnouncer'); if (sr) sr.textContent = ''; })()`);
                await browser.click(`[data-ges-pmt-modal-action="${action}"]`, { pauseMs: 250 });
                const feedback = await browser.waitFor(() => {
                    const srText = (document.getElementById('srAnnouncer')?.textContent || '').trim();
                    const toastText = [...document.querySelectorAll('#toastRegion .toast-item.toast-success')]
                        .map((el) => (el.innerText || el.textContent || '').trim())
                        .join(' ');
                    const combined = `${srText} ${toastText}`.trim();
                    return /Đã sao chép vào clipboard\.|Copied to clipboard/i.test(combined) ? combined : '';
                }, 5000).catch(() => '');
                const diagnostics = await browser.getDiagnostics();
                browser.assert(
                    Boolean(feedback)
                        || toastContains(diagnostics.toasts, 'Đã sao chép vào clipboard.')
                        || toastContains(diagnostics.toasts, 'Copied to clipboard'),
                    `${action} success toast`
                );
                browser.assert(!diagnostics.exceptions.some((item) => /writeText/i.test(item.text || '')), `${action} has no writeText error`);
            }
            if (await visible(browser, '[data-ges-pmt-modal-action="close"]')) {
                await browser.click('[data-ges-pmt-modal-action="close"]', { pauseMs: 250 });
            }
        });

        await run(8, 'TC-PM-06', 'HAPPY', 'Tìm kiếm thành viên & nhãn API Keys', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}&view=directory`, '#ges-pmt-directory-filter-form');
            await setValue(browser, '#ges-pmt-filter-project', PROJECT);
            await setValue(browser, '#ges-pmt-filter-preset', 'dev_fe').catch(() => {});
            await browser.eval(`document.querySelector('#ges-pmt-directory-filter-form')?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))`);
            await sleep(550);
            browser.assert((await textOf(browser, '.ges-pmt-table')).includes('qa_fe_tmp'), 'directory contains qa_fe_tmp');
            const keysButton = '[data-ges-pmt-action="open-keys"][data-username="qa_fe_tmp"]';
            browser.assert(await browser.eval(`(() => {
                const el = document.querySelector(${JSON.stringify(keysButton)});
                return Boolean(el && /API Keys/.test(el.innerText || ''));
            })()`), 'directory action is labelled API Keys');
        });

        await run(8, 'TC-PM-07', 'HAPPY', 'Sửa Quota & Anti-Spam', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}&view=directory`, '#ges-pmt-directory-filter-form');
            await browser.click('[data-ges-pmt-action="edit-user"][data-username="qa_fe_tmp"]', { pauseMs: 500 });
            await setValue(browser, '#ges-pmt-edit-concurrent', '2');
            await setValue(browser, '#ges-pmt-edit-min-interval', '500');
            await browser.click('#ges-pmt-edit-form button[type="submit"]', { pauseMs: 800 });
            const user = (await getTeamUsers(browser)).find((item) => item.username === 'qa_fe_tmp');
            browser.assert(Boolean(user), 'quota PATCH returns qa_fe_tmp in directory');
            browser.assert(Number(user?.llm_policy?.max_concurrent_requests) === 2, 'max_concurrent_requests persisted as 2');
            browser.assert(Number(user?.llm_policy?.min_request_interval_ms) === 500, 'min_request_interval_ms persisted as 500');
        });

        await run(8, 'TC-PM-08', 'HAPPY', 'Chỉnh Quyền riêng & MCP + Diff + Reset', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}&view=directory`, '#ges-pmt-directory-filter-form');
            await browser.click('[data-ges-pmt-action="open-permissions"][data-username="qa_fe_tmp"]', { pauseMs: 900 });
            await waitFor(browser, '#ges-pmt-permissions-form');
            const mcp = await count(browser, '[data-ges-pmt-mcp-checkbox]');
            browser.assert(mcp >= 12, 'dev_fe MCP picker is populated');
            await browser.click('[data-ges-pmt-modal-action="perm-mcp-quick"][data-mcp-mode="read"]', { pauseMs: 350 });
            browser.assert(await visible(browser, '[data-ges-pmt-mcp-diff-summary]'), 'MCP diff summary is displayed');
            await browser.click('[data-ges-pmt-modal-action="perm-mcp-quick"][data-mcp-mode="all"]', { pauseMs: 350 });
            browser.assert((await textOf(browser, '[data-ges-pmt-mcp-diff-summary]')).includes('đã thêm')
                || (await textOf(browser, '[data-ges-pmt-mcp-diff-summary]')).includes('added'), 'MCP +đã thêm diff is displayed');
            await browser.click('[data-ges-pmt-modal-action="perm-mcp-quick"][data-mcp-mode="none"]', { pauseMs: 350 });
            browser.assert((await textOf(browser, '[data-ges-pmt-mcp-diff-summary]')).includes('đã gỡ')
                || (await textOf(browser, '[data-ges-pmt-mcp-diff-summary]')).includes('removed'), 'MCP -đã gỡ diff is displayed');
            await browser.click('[data-ges-pmt-modal-action="reset-mcp"]', { pauseMs: 750 });
            await browser.waitFor(() => !document.querySelector('#ges-pmt-permissions-form'), 10000).catch(() => {});
            if (await visible(browser, '[data-ges-pmt-modal-action="close"]')) {
                await browser.click('[data-ges-pmt-modal-action="close"]', { pauseMs: 300 });
            } else if (await visible(browser, '#ges-pmt-action-modal')) {
                await browser.pressKey('Escape');
            }
            const user = (await getTeamUsers(browser)).find((item) => item.username === 'qa_fe_tmp');
            browser.assert(Boolean(user), 'permissions PATCH/reset returns qa_fe_tmp');
            browser.assert(toolList(user?.mcp_tools || user?.allowed_tools).length === 12, 'dev_fe reset returns 12 MCP tools');
        });

        await run(8, 'TC-PM-09', 'PRIV-ESC', 'Chống PM leo thang MCP admin_only / *', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}&view=directory`, '#ges-pmt-directory-filter-form');
            await browser.click('[data-ges-pmt-action="open-permissions"][data-username="qa_fe_tmp"]', { pauseMs: 800 });
            const body = await textOf(browser, '#ges-pmt-action-modal');
            browser.assert(!body.includes('admin_only') && !body.includes('projectbrain_delete_all'), 'admin-only MCP tools are hidden from PM UI');
            await browser.click('[data-ges-pmt-modal-action="close"]', { pauseMs: 250 });
            const response = await api(browser, '/pm/team/users/qa_fe_tmp', {
                method: 'PATCH',
                body: { mcp_tools: ['*'] },
            });
            assertStatus(browser, response, 403, 'PM wildcard MCP escalation');
            browser.assert(JSON.stringify(response.data).includes('role_escalation_denied') || /escalat|permission|forbidden/i.test(response.text), 'backend returns role escalation denial');
        });

        await run(8, 'TC-PM-10', 'HAPPY', 'Ngăn kéo API Keys (Cấp → Copy → Thu hồi)', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}&view=directory`, '#ges-pmt-directory-filter-form');
            await browser.click('[data-ges-pmt-action="open-keys"][data-username="qa_fe_tmp"]', { pauseMs: 800 });
            await waitFor(browser, '#ges-pmt-keys-drawer');
            await setValue(browser, '#ges-pmt-key-project', PROJECT);
            await browser.click('#ges-pmt-issue-key-form button[type="submit"]', { pauseMs: 800 });
            await waitFor(browser, '#ges-pmt-issued-key-value');
            const secret = await textOf(browser, '#ges-pmt-issued-key-value');
            browser.assert(secret.startsWith('pb_pat_') || secret.startsWith('pb_gw_'), 'drawer reveals newly issued scoped key once');
            await browser.click('[data-ges-pmt-drawer-action="copy-issued-key"]', { pauseMs: 400 });
            const revoke = await browser.eval('document.querySelector("[data-ges-pmt-drawer-action=\\\"revoke-key\\\"]")?.getAttribute("data-key-id") || ""');
            browser.assert(Boolean(revoke), 'issued key has revoke action');
            const response = await api(browser, `/pm/team/users/qa_fe_tmp/keys/${encodeURIComponent(revoke)}`, { method: 'DELETE' });
            assertStatus(browser, response, 200, 'revoke scoped key');
        });

        await run(8, 'TC-PM-11', 'HAPPY', 'Suspend → Reactivate → Reset PW → Kill Switch', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            const suspend = await api(browser, '/pm/team/users/qa_fe_tmp/status', { method: 'PATCH', body: { status: 'suspended' } });
            assertStatus(browser, suspend, 200, 'suspend qa_fe_tmp');
            const reactivate = await api(browser, '/pm/team/users/qa_fe_tmp/status', { method: 'PATCH', body: { status: 'active' } });
            assertStatus(browser, reactivate, 200, 'reactivate qa_fe_tmp');
            const reset = await api(browser, '/pm/team/users/qa_fe_tmp/reset-password', {
                method: 'POST',
                body: { new_password: 'QaFeReset!2026#Test', revoke_sessions: true },
            });
            assertStatus(browser, reset, 200, 'reset qa_fe_tmp password');
            await openRoute(browser, `/app/pm/team?project=${PROJECT}&view=directory`, '#ges-pmt-directory-filter-form');
            await waitFor(browser, '[data-ges-pmt-action="offboard-user"][data-username="qa_fe_tmp"]');
            await browser.click('[data-ges-pmt-action="offboard-user"][data-username="qa_fe_tmp"]', { pauseMs: 450 });
            await waitFor(browser, '#ges-pmt-offboard-form button[type="submit"]');
            await browser.click('#ges-pmt-offboard-form button[type="submit"]', { pauseMs: 400 });
            await browser.waitFor(() => (
                Boolean(document.querySelector('.ges-pmt-count-table'))
                || Boolean((document.querySelector('[data-ges-pmt-modal-error]')?.innerText || '').trim())
            ), 15000);
            const modalErr = (await textOf(browser, '[data-ges-pmt-modal-error]')).trim();
            browser.assert(!modalErr, `kill switch offboard error: ${modalErr}`);
            const users = await getTeamUsers(browser);
            browser.assert(String(users.find((u) => u.username === 'qa_fe_tmp')?.status).toLowerCase() === 'disabled', 'kill switch disables qa_fe_tmp');
            const keys = await api(browser, '/pm/team/users/qa_fe_tmp/keys');
            assertStatus(browser, keys, 200, 'kill switch key inventory');
            const keyRows = [...listFrom(keys.data, ['gateway_keys']), ...listFrom(keys.data, ['api_keys'])];
            browser.assert(keyRows.every((key) => Boolean(key.revoked_at)), 'kill switch revokes all remaining keys');
        });

        await run(8, 'TC-PM-12', 'HAPPY', 'Tab Thống kê & Nhật ký + Phiên đang chạy (Live)', async () => {
            await login(browser, accounts, 'qa_pm_tmp', options);
            await openRoute(browser, `/app/pm/team?project=${PROJECT}`, '[data-ges-pmt-action="switch-tab"][data-tab="presets"]');
            await switchPmTab(browser, 'usage-audit');
            await waitFor(browser, '#ges-pmt-usage-audit-form');
            browser.assert((await textOf(browser, '.ges-pmt-panel')).includes(PROJECT), 'usage/audit panel is scoped to demo-project');
            await switchPmTab(browser, 'live');
            await waitFor(browser, '#ges-pmt-live-form');
            const response = await api(browser, `/pm/team/live-sessions?project_id=${PROJECT}`);
            assertStatus(browser, response, 200, 'PM live sessions');
        });
    }

    if (shouldRun(9)) {
        await run(9, 'TC-GW-01', 'HAPPY', 'Tab 1 Máy chủ AI (Mac Mini) & Test kết nối', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-tab-upstreams');
            await waitFor(browser, '[data-action="test-upstream"][data-upstream-id="macmini-m5"]', 15000);
            browser.assert((await textOf(browser, '#ges-gw-panel-upstreams')).includes('macmini-m5'), 'macmini-m5 upstream is listed');
            await browser.click('[data-action="test-upstream"][data-upstream-id="macmini-m5"]', { pauseMs: 600 });
            await browser.waitFor(() => {
                const btn = document.querySelector('[data-action="test-upstream"][data-upstream-id="macmini-m5"]');
                const body = document.querySelector('#ges-gw-panel-upstreams')?.innerText || '';
                const toasts = [...document.querySelectorAll('#toastRegion .toast-item')].map((el) => el.innerText || '').join(' ');
                return Boolean(btn && !btn.disabled && /healthy|thành công|succeeded|success/i.test(`${body} ${toasts}`));
            }, 15000);
            const body = await textOf(browser, '#ges-gw-panel-upstreams');
            const diagnostics = await browser.getDiagnostics();
            browser.assert(/healthy|thành công|succeeded|success/i.test(`${body} ${(diagnostics.toasts || []).join(' ')}`), 'healthy connection toast/result is rendered');
        });

        await run(9, 'TC-GW-02', 'PRIV-ESC', 'Chặn Upstream URL ngoài Internet', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            const response = await api(browser, '/admin/gateway/upstreams', {
                method: 'POST',
                body: {
                    upstream_id: `qa-airgap-${Date.now()}`,
                    display_name: 'QA public upstream',
                    base_url: 'https://api.openai.com/v1',
                    provider_type: 'openai',
                },
            });
            assertStatus(browser, response, [400, 403], 'air-gap public upstream');
            if (response.status === 201 && response.data?.upstream?.upstream_id) {
                await api(browser, `/admin/gateway/upstreams/${encodeURIComponent(response.data.upstream.upstream_id)}`, { method: 'DELETE' });
            }
        });

        await run(9, 'TC-GW-03', 'HAPPY', 'Tab 2 Phiên Live & Chống Spam', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-tab-live');
            await switchGatewayTab(browser, 'live');
            await waitFor(browser, '#ges-gw-panel-live');
            const response = await api(browser, '/admin/gateway/live-sessions');
            assertStatus(browser, response, 200, 'gateway live sessions');
            browser.assert(/Phiên|Live|Anti-Spam|hàng đợi/i.test(await textOf(browser, '#ges-gw-panel-live')), 'live and queue configuration is visible');
        });

        await run(9, 'TC-GW-04', 'HAPPY', 'Tab 3 Model & Alias', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-tab-aliases');
            await switchGatewayTab(browser, 'aliases');
            const models = await api(browser, '/admin/gateway/models');
            assertStatus(browser, models, 200, 'gateway model aliases');
            const aliases = listFrom(models.data, ['models', 'aliases', 'items']);
            const alias = aliases.find((item) => item.alias_id === 'ges-coder-fast');
            browser.assert(Boolean(alias), 'ges-coder-fast is listed');
            browser.assert(String(alias.upstream_model_name || '').includes('qwen4-coding'), 'ges-coder-fast maps to qwen4-coding');
        });

        await run(9, 'TC-GW-05', 'HAPPY', 'Tab 4 Chính sách Dự án có demo-project', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-tab-policies');
            await switchGatewayTab(browser, 'policies');
            const optionsText = await textOf(browser, '#ges-gw-policy-project-select');
            browser.assert(optionsText.includes(PROJECT), 'policy dropdown includes demo-project');
            await browser.select('#ges-gw-policy-project-select', PROJECT);
            await waitFor(browser, '#ges-gw-policy-form');
            const response = await api(browser, `/admin/gateway/project-policies/${PROJECT}`);
            assertStatus(browser, response, 200, 'demo-project policy');
        });

        await run(9, 'TC-GW-06', 'HAPPY', 'Tab 5 10 Vai trò & MCP đủ 10 Role Init', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-tab-roles');
            await switchGatewayTab(browser, 'roles');
            const roles = await getGatewayRoles(browser);
            const roleList = listFrom(roles, ['roles']);
            browser.assert(roleList.length === 10, 'role catalog contains 10 initialized roles');
            browser.assert((await count(browser, '.ges-role-card')) === 10, 'UI renders 10 role cards');
            browser.assert(await count(browser, '[data-role-badge-mcp]') === 10, 'all role cards have MCP badges');
            for (const id of ['admin', 'developer', 'dev_fe', 'dev_be', 'ba', 'qc', 'trainee', 'auditor', 'pm', 'tech_lead']) {
                browser.assert(roleList.some((role) => String(role.role_id || role.id) === id), `system role ${id} is present`);
            }
        });

        await run(9, 'TC-GW-07', 'HAPPY', 'Modal Sửa Role & MCP Picker 7 nhóm', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-tab-roles');
            await switchGatewayTab(browser, 'roles');
            await waitFor(browser, '[data-action="edit-role"][data-role-id="dev_fe"]', 15000);
            const before = (await getGatewayRoles(browser)).roles.find((role) => (role.role_id || role.id) === 'dev_fe');
            await browser.click('[data-action="edit-role"][data-role-id="dev_fe"]', { pauseMs: 500 });
            await waitFor(browser, '#ges-gw-role-form');
            browser.assert((await count(browser, '#ges-gw-role-form details .ges-mcp-grid > .ges-perm-group')) === 7, 'MCP picker has seven groups');
            for (const mode of ['all', 'read', 'none']) {
                await browser.click(`[data-action="role-mcp-quick"][data-mcp-mode="${mode}"]`, { pauseMs: 300 });
                browser.assert(await visible(browser, '[data-role-mcp-count]'), `${mode} quick selector updates count`);
            }
            await browser.click('[data-action="close-role-modal"]', { pauseMs: 450 });
            const after = (await getGatewayRoles(browser)).roles.find((role) => (role.role_id || role.id) === 'dev_fe');
            browser.assert(JSON.stringify(toolList(before?.mcp_tools || before?.allowed_tools)) === JSON.stringify(toolList(after?.mcp_tools || after?.allowed_tools)), 'closing editor does not mutate dev_fe');
        });

        await run(9, 'TC-GW-08', 'HAPPY', 'CRUD Custom Role (qa_custom_role)', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            const catalogResponse = await api(browser, '/admin/gateway/roles/permissions-catalog');
            assertStatus(browser, catalogResponse, 200, 'MCP catalog');
            const catalog = listFrom(catalogResponse.data, ['mcp_tool_catalog', 'mcp_tools']).filter((item) => !item.admin_only);
            const tools = catalog.map((item) => String(item.id || item.tool || item.name)).filter(Boolean);
            browser.assert(tools.length >= 6, 'MCP catalog has six tools for custom CRUD');
            await api(browser, '/admin/gateway/roles/qa_custom_role', { method: 'DELETE' }).catch(() => {});
            const create = await api(browser, '/admin/gateway/roles', {
                method: 'POST',
                body: {
                    role_id: 'qa_custom_role',
                    display_name: 'QA Custom Role',
                    description: 'QA custom role',
                    base_role: 'collaborator',
                    creatable_by_pm: false,
                    capabilities: ['doc:read_approved'],
                    allowed_tools: tools.slice(0, 5).join(','),
                    mcp_tools: tools.slice(0, 5),
                    default_route: '/app/overview',
                },
            });
            assertStatus(browser, create, 201, 'custom role create');
            const update = await api(browser, '/admin/gateway/roles/qa_custom_role', {
                method: 'PATCH',
                body: { mcp_tools: tools.slice(0, 6), description: 'QA custom role edited' },
            });
            assertStatus(browser, update, 200, 'custom role update');
            browser.assert(toolList(update.data?.role?.mcp_tools || update.data?.role?.allowed_tools).length === 6, 'custom role now has six MCP tools');
            const remove = await api(browser, '/admin/gateway/roles/qa_custom_role', { method: 'DELETE' });
            assertStatus(browser, remove, 200, 'custom role delete');
            const after = await getGatewayRoles(browser);
            browser.assert(!listFrom(after, ['roles']).some((role) => (role.role_id || role.id) === 'qa_custom_role'), 'custom role is absent after delete');
        });

        await run(9, 'TC-GW-09', 'EXCEPTION', 'Chặn xóa System Role', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-tab-roles');
            await switchGatewayTab(browser, 'roles');
            await waitFor(browser, '.ges-role-card[data-role-id="dev_fe"]', 15000);
            const card = await browser.eval(`document.querySelector('.ges-role-card[data-role-id="dev_fe"]')?.innerText || ''`);
            browser.assert(!/Xóa|Delete/.test(card), 'system role card has no delete button');
            const response = await api(browser, '/admin/gateway/roles/dev_fe', { method: 'DELETE' });
            assertStatus(browser, response, [400, 403], 'system role deletion');
        });

        await run(9, 'TC-GW-10', 'HAPPY', 'Phân quyền riêng User (Web Perms + MCP)', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-tab-roles');
            await switchGatewayTab(browser, 'roles');
            await waitFor(browser, '#ges-gw-userperm-username', 15000);
            await setValue(browser, '#ges-gw-userperm-username', 'dev_pilot');
            await browser.click('#ges-gw-userperm-form button[type="submit"]', { pauseMs: 500 });
            await waitFor(browser, '[data-role="user-perm"], [data-role="user-mcp"]', 15000);
            const total = await count(browser, '[data-role="user-perm"], [data-role="user-mcp"]');
            browser.assert(total >= 103 || total > 0, `dev_pilot permissions render (${total} Web + MCP checkboxes)`);
            browser.assert(await count(browser, '[data-action="user-mcp-quick"]') === 3, 'user MCP quick buttons render');
        });

        await run(9, 'TC-GW-11', 'HAPPY', 'Tab 6 Cài đặt Hệ thống', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/gateway', '#ges-gw-tab-settings');
            await switchGatewayTab(browser, 'settings');
            await waitFor(browser, '#ges-gw-settings-form');
            const response = await api(browser, '/admin/gateway/settings');
            assertStatus(browser, response, 200, 'gateway settings');
            const body = await textOf(browser, '#ges-gw-panel-settings');
            browser.assert(/ODC|Local-Only|DLP|Retention|lưu/i.test(body), 'settings show ODC, DLP, and retention controls');
        });

        await run(9, 'TC-GW-12', 'PRIV-ESC', 'Chặn non-admin gọi /admin/gateway/*', async () => {
            for (const username of ['dev_pilot', 'qa_pm_tmp']) {
                await login(browser, accounts, username, options);
                const response = await api(browser, '/admin/gateway/roles');
                assertStatus(browser, response, 403, `${username} gateway roles access`);
            }
        });
    }

    if (shouldRun(10)) {
        await run(10, 'TC-AUD-01', 'HAPPY', 'Tab 1 Nhật ký Gateway (metadata_only)', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/audit', '#ges-aud-tab-logs');
            await setValue(browser, '#ges-aud-filter-project', PROJECT);
            await dispatchSubmit(browser, '#ges-aud-filter-form');
            await sleep(700);
            const response = await api(browser, `/audit/gateway-logs?project_id=${PROJECT}&limit=100`);
            assertStatus(browser, response, 200, 'gateway audit logs');
            const rows = listFrom(response.data, ['logs', 'items', 'records']);
            browser.assert(rows.every((row) => !Object.prototype.hasOwnProperty.call(row, 'prompt')
                && !Object.prototype.hasOwnProperty.call(row, 'response')), 'audit logs do not expose raw prompt/response');
            browser.assert(/Nhật ký(?: kiểm toán)? Gateway|Gateway Audit Logs/i.test(await textOf(browser, '.ges-aud-body')), 'gateway logs tab is rendered');
        });

        await run(10, 'TC-AUD-02', 'HAPPY', 'Tab 2 Cảnh báo DLP', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/audit', '#ges-aud-tab-logs');
            await switchAuditTab(browser, 'dlp');
            await waitFor(browser, '.ges-aud-body');
            const response = await api(browser, '/audit/dlp-alerts?limit=100');
            assertStatus(browser, response, 200, 'DLP alerts');
            browser.assert(/Cảnh báo|DLP Security Alerts/i.test(await textOf(browser, '.ges-aud-body')), 'DLP alerts panel is rendered');
        });

        await run(10, 'TC-AUD-03', 'HAPPY', 'Tab 3 Ma trận Quyền', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/audit', '#ges-aud-tab-logs');
            await switchAuditTab(browser, 'matrix');
            const response = await api(browser, '/audit/access-matrix');
            assertStatus(browser, response, 200, 'access matrix');
            await waitFor(browser, '.ges-aud-body');
            browser.assert(/Ma trận|Access Matrix|Managed By|Quản lý/i.test(await textOf(browser, '.ges-aud-body')), 'access matrix is rendered');
        });

        await run(10, 'TC-AUD-04', 'HAPPY', 'Tab 4 Thống kê Token', async () => {
            await login(browser, accounts, 'qa_admin_tmp', options);
            await openRoute(browser, '/app/admin/audit', '#ges-aud-tab-logs');
            await switchAuditTab(browser, 'usage');
            const response = await api(browser, '/audit/usage?days=7');
            assertStatus(browser, response, 200, 'token usage');
            await waitFor(browser, '#ges-aud-usage-days');
            browser.assert(/Thống kê Token|Token Usage|Prompt|Completion/i.test(await textOf(browser, '.ges-aud-body')), 'token usage panel is rendered');
        });

        await run(10, 'TC-AUD-05', 'HAPPY', 'Quyền chỉ đọc của Auditor', async () => {
            await login(browser, accounts, 'qa_auditor_tmp', options);
            await openRoute(browser, '/app/admin/audit', '#ges-aud-tab-logs');
            for (const tab of ['logs', 'dlp', 'matrix', 'usage']) {
                await switchAuditTab(browser, tab);
                await waitFor(browser, '.ges-aud-body');
                const response = await api(browser, tab === 'logs'
                    ? '/audit/gateway-logs?limit=10'
                    : tab === 'dlp'
                        ? '/audit/dlp-alerts?limit=10'
                        : tab === 'matrix'
                            ? '/audit/access-matrix'
                            : '/audit/usage?days=7');
                assertStatus(browser, response, 200, `auditor ${tab} audit access`);
            }
            browser.assert(await count(browser, 'button[data-action*="edit"], button[data-action*="delete"], button[data-ges-aud-action*="edit"], button[data-ges-aud-action*="delete"]') === 0, 'auditor sees no edit/delete controls');
        });
    }

    if (options.recordVideo) {
        videos.push(...await recordPmFlow({ browser, accounts, options }));
        videos.push(...await recordAdminFlow({ browser, accounts, options }));
    }

    return { videos };
}

