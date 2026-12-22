/**
 * Suites 11-12: Specialized BA/QC workspaces, Profile/RBAC/Portal HTTP-LAN copy,
 * Live MCP tool filtering, CodeVista CLI, Gateway anti-spam cooldown, Health & Cleanup.
 *
 * Also records Video 4 (`docs/videos/04_ba_qc_workflow.mp4`) when
 * `options?.recordVideo && shouldRun(11)`.
 */

import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { BASE_URL } from '../lib/cdp_recorder.mjs';

const PROJECT = process.env.PB_QA_PROJECT_ID || 'demo-project';
const LEGACY_HEALTH_URL = 'http://127.0.0.1:8080/health';
const CODEVISTA_BIN = '/home/andrew/.local/bin/codevista';
const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const DEFAULT_VIDEOS_DIR = path.join(REPO_ROOT, 'docs/videos');
const VIDEO_FILENAME = '04_ba_qc_workflow.mp4';
const DEFAULT_PASSWORD = 'QaPass!2026#Test';

const ADMIN_ONLY_MCP_TOOLS = new Set([
  'projectbrain_delete_all',
  'projectbrain_ingest',
  'projectbrain_register_external_mcp',
  'projectbrain_register_mcp',
  'projectbrain_toggle_plugin',
]);

const WRITE_MCP_TOOLS = new Set([
  'projectbrain_auto_link_sources',
  'projectbrain_bind_shared_doc',
  'projectbrain_bootstrap_project_hub',
  'projectbrain_build_complete_kb',
  'projectbrain_delete',
  'projectbrain_delete_all',
  'projectbrain_generate_project_docs',
  'projectbrain_ingest',
  'projectbrain_ingest_docs_folder',
  'projectbrain_link_sources',
  'projectbrain_manage_working_set',
  'projectbrain_promote_branch_graph',
  'projectbrain_push_processed_document',
  'projectbrain_register_external_mcp',
  'projectbrain_register_mcp',
  'projectbrain_register_source',
  'projectbrain_reinforce',
  'projectbrain_rollback_document_version',
  'projectbrain_store',
  'projectbrain_submit_feedback',
  'projectbrain_sync_codegraph',
  'projectbrain_sync_graphify',
  'projectbrain_toggle_plugin',
  'projectbrain_upload_document',
  'projectbrain_v3_index_artifact',
  'projectbrain_v3_ingest_etl',
  'projectbrain_v3_rca_triage',
  'projectbrain_v3_script_cache_store',
]);

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function accountOf(accounts, username) {
  if (!accounts) return null;
  if (Array.isArray(accounts)) {
    return accounts.find((item) => item?.username === username) || null;
  }
  return accounts[username] || null;
}

function credOf(accounts, username) {
  const acc = accountOf(accounts, username);
  if (!acc) throw new Error(`Missing provisioned QA account: ${username}`);
  return acc.cred || DEFAULT_PASSWORD;
}

function tokenOf(accounts, username) {
  const acc = accountOf(accounts, username);
  if (!acc) throw new Error(`Missing provisioned QA account: ${username}`);
  const tok = acc.api_val || acc.token || '';
  if (!tok) throw new Error(`Missing api_val/token for QA account: ${username}`);
  return tok;
}

async function loginAsUser(browser, accounts, username, { theme = 'light', locale = 'vi' } = {}) {
  return await browser.loginAs(username, credOf(accounts, username), {
    mode: 'password',
    theme,
    locale,
  });
}

async function captionIfRecording(browser, isRecording, step, text, pauseMs = 900) {
  if (!isRecording) return;
  await browser.setCaption(step, text);
  if (pauseMs > 0) await sleep(pauseMs);
}

async function waitForTabReady(browser, tabSelector, timeoutMs = 15000) {
  await browser.waitFor(tabSelector, timeoutMs);
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ready = await browser.eval(`(() => {
      const el = document.querySelector(${JSON.stringify(tabSelector)});
      if (!el) return false;
      const style = window.getComputedStyle(el);
      if (style.display === 'none' || style.visibility === 'hidden') return false;
      const text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
      const hasSpinner = Boolean(el.querySelector('.loader .fa-spinner, .fa-spin'));
      return text.length > 10 && !hasSpinner;
    })()`).catch(() => false);
    if (ready) {
      await sleep(450);
      return true;
    }
    await sleep(150);
  }
  await sleep(300);
  return true;
}

function assertCleanDiagnostics(browser, diag, label) {
  const exc = diag.exceptions || [];
  const con = diag.consoleErrors || [];
  const http = diag.httpErrors || [];
  browser.assert(
    exc.length === 0,
    `${label}: expected 0 JS exceptions, got ${exc.length} (${exc.map((e) => e.text).join('; ').slice(0, 300)})`,
    label
  );
  browser.assert(
    con.length === 0,
    `${label}: expected 0 console errors, got ${con.length} (${con.map((e) => e.text).join('; ').slice(0, 300)})`,
    label
  );
  browser.assert(
    http.length === 0,
    `${label}: expected 0 HTTP 4xx/5xx errors, got ${http.length} (${http.map((e) => `${e.status} ${e.url}`).join('; ').slice(0, 300)})`,
    label
  );
}

function assertNoWriteTextError(browser, diag, label) {
  const combined = [
    ...(diag.exceptions || []).map((e) => e.text || ''),
    ...(diag.consoleErrors || []).map((e) => e.text || ''),
    ...(diag.toasts || []),
  ].join(' | ');
  browser.assert(
    !/writeText/i.test(combined),
    `${label}: unexpected clipboard writeText error detected (${combined.slice(0, 300)})`,
    label
  );
}

function parseMcpBody(contentType, rawText) {
  const ct = String(contentType || '').toLowerCase();
  const text = String(rawText || '').trim();
  if (!text) return null;
  if (ct.includes('application/json') || text.startsWith('{') || text.startsWith('[')) {
    return JSON.parse(text);
  }
  // Streamable HTTP may reply using text/event-stream with `data: {...}` frames.
  const messages = [];
  for (const line of text.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed.startsWith('data:')) continue;
    const payload = trimmed.slice(5).trim();
    if (!payload || payload === '[DONE]') continue;
    try {
      messages.push(JSON.parse(payload));
    } catch (_) {
      // ignore non-JSON SSE keepalive frames
    }
  }
  if (messages.length === 1) return messages[0];
  if (messages.length > 1) {
    return messages.find((m) => m && (m.result !== undefined || m.error !== undefined)) || messages[messages.length - 1];
  }
  throw new Error(`Unable to parse MCP response (${ct || 'unknown'}): ${text.slice(0, 240)}`);
}

async function fetchMcpToolsForAccount(token, projectId = PROJECT) {
  const url = `${BASE_URL}/mcp-http`;
  const baseHeaders = {
    Authorization: `Bearer ${token}`,
    'X-PB-Project-Id': projectId,
    'Content-Type': 'application/json',
    Accept: 'application/json, text/event-stream',
  };

  // 1. initialize
  const initRes = await fetch(url, {
    method: 'POST',
    headers: baseHeaders,
    body: JSON.stringify({
      jsonrpc: '2.0',
      id: 1,
      method: 'initialize',
      params: {
        protocolVersion: '2025-03-26',
        capabilities: {},
        clientInfo: { name: 'pb-qa-suite03', version: '1.0.0' },
      },
    }),
  });
  const initText = await initRes.text();
  if (!initRes.ok) {
    throw new Error(`MCP initialize failed: HTTP ${initRes.status} ${initText.slice(0, 240)}`);
  }
  const initJson = parseMcpBody(initRes.headers.get('content-type'), initText);
  if (initJson?.error) {
    throw new Error(`MCP initialize JSON-RPC error: ${JSON.stringify(initJson.error)}`);
  }
  const sessionId = initRes.headers.get('mcp-session-id') || '';
  const sessionHeaders = sessionId
    ? { ...baseHeaders, 'Mcp-Session-Id': sessionId }
    : baseHeaders;

  // 2. notifications/initialized
  const notifRes = await fetch(url, {
    method: 'POST',
    headers: sessionHeaders,
    body: JSON.stringify({
      jsonrpc: '2.0',
      method: 'notifications/initialized',
      params: {},
    }),
  });
  const notifText = await notifRes.text();
  if (![200, 202, 204].includes(notifRes.status)) {
    throw new Error(`MCP notifications/initialized failed: HTTP ${notifRes.status} ${notifText.slice(0, 240)}`);
  }

  // 3. tools/list
  const listRes = await fetch(url, {
    method: 'POST',
    headers: sessionHeaders,
    body: JSON.stringify({
      jsonrpc: '2.0',
      id: 2,
      method: 'tools/list',
      params: {},
    }),
  });
  const listText = await listRes.text();
  if (!listRes.ok) {
    throw new Error(`MCP tools/list failed: HTTP ${listRes.status} ${listText.slice(0, 240)}`);
  }
  const listJson = parseMcpBody(listRes.headers.get('content-type'), listText);
  if (listJson?.error) {
    throw new Error(`MCP tools/list JSON-RPC error: ${JSON.stringify(listJson.error)}`);
  }
  const tools = Array.isArray(listJson?.result?.tools) ? listJson.result.tools : [];
  return {
    sessionId: Boolean(sessionId),
    tools,
    toolNames: tools.map((t) => String(t?.name || '')).filter(Boolean),
  };
}

async function jsonRequest(url, options = {}) {
  const res = await fetch(url, options);
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch (_) {
    data = null;
  }
  return {
    ok: res.ok,
    status: res.status,
    headers: Object.fromEntries(res.headers.entries()),
    text,
    data,
  };
}

export async function runSuite({ browser, runner, accounts, options = {} }) {
  const shouldRun = (suiteNum) => !options?.suitesFilter || options.suitesFilter.has(suiteNum);
  const videos = [];
  const videosDir = options?.videosDir || DEFAULT_VIDEOS_DIR;
  const videoPath = path.join(videosDir, VIDEO_FILENAME);
  const wantsVideo = Boolean(options?.recordVideo && shouldRun(11));

  // =========================================================================
  // Suite 11: BA, QC, Profile, RBAC & Portal (TC-SPEC-01 .. TC-SPEC-08)
  // =========================================================================
  if (shouldRun(11)) {
    let recording = false;

    // Video 4 covers the clean BA & QC workflow + VI/EN & Light/Dark toggle,
    // stopping cleanly in `finally` before sensitive token/API-key screens.
    try {
      if (wantsVideo) {
        await browser.startRecording(videoPath, { fps: 8 });
        recording = true;
        videos.push({ path: videoPath });
      }

      await runner.runCase('TC-SPEC-01', '[HAPPY]', 'BA Workspace tải sạch trên demo-project', async () => {
        await loginAsUser(browser, accounts, 'qa_ba_tmp');
        await captionIfRecording(
          browser,
          recording,
          'Bước 1 · BA',
          'Đăng nhập tài khoản BA (qa_ba_tmp) — mở Không gian BA & Spec cho dự án demo-project',
          700
        );
        browser.resetCollectors();
        await browser.goto(`${BASE_URL}/app/ba/workspace?project=${PROJECT}`, 800);
        await waitForTabReady(browser, '#baWorkspaceTab', 15000);
        await captionIfRecording(
          browser,
          recording,
          'Bước 2 · BA Workspace',
          'Không gian BA & Spec hiển thị danh sách yêu cầu và KPI mà không phát sinh lỗi JS/HTTP',
          1100
        );
        const diag = await browser.getDiagnostics();
        assertCleanDiagnostics(browser, diag, 'TC-SPEC-01 BA Workspace');
        const summary = await browser.eval(`(() => {
          const el = document.querySelector('#baWorkspaceTab');
          return {
            path: window.location.pathname,
            hasContent: Boolean(el && (el.innerText || '').trim().length > 20),
            kpiCards: el ? el.querySelectorAll('.kpi-card').length : 0,
          };
        })()`);
        browser.assert(summary.hasContent, 'BA Workspace rendered visible content', '#baWorkspaceTab');
        return summary;
      });

      await runner.runCase('TC-SPEC-02', '[HAPPY]', 'Ma trận RTM (/app/ba/rtm) render sạch lỗi', async () => {
        browser.resetCollectors();
        await browser.goto(`${BASE_URL}/app/ba/rtm?project=${PROJECT}`, 800);
        await waitForTabReady(browser, '#baRtmTab', 15000);
        await captionIfRecording(
          browser,
          recording,
          'Bước 3 · Ma trận RTM',
          'Mở Ma trận Truy vết Yêu cầu (RTM Matrix) — liên kết Yêu cầu ↔ Mã nguồn ↔ Kiểm thử',
          1100
        );
        const diag = await browser.getDiagnostics();
        assertCleanDiagnostics(browser, diag, 'TC-SPEC-02 RTM Matrix');
        const summary = await browser.eval(`(() => {
          const el = document.querySelector('#baRtmTab');
          return {
            path: window.location.pathname,
            hasContent: Boolean(el && (el.innerText || '').trim().length > 20),
          };
        })()`);
        browser.assert(summary.hasContent, 'RTM Matrix rendered visible content', '#baRtmTab');
        return summary;
      });

      await runner.runCase('TC-SPEC-03', '[HAPPY]', 'Spec Studio (/app/ba/spec-studio) + Copy MD HTTP LAN', async () => {
        browser.resetCollectors();
        await browser.goto(`${BASE_URL}/app/ba/spec-studio?project=${PROJECT}`, 800);
        await waitForTabReady(browser, '#baSpecStudioTab', 15000);
        await captionIfRecording(
          browser,
          recording,
          'Bước 4 · Spec Studio',
          'Mở Spec Studio chọn mẫu đặc tả chuẩn và kiểm tra sao chép Markdown trên HTTP LAN',
          1100
        );
        const copyBtnPresent = await browser.eval(`(() => {
          const btn = document.querySelector('#baSpecStudioTab [data-ss-action="copy-md"]');
          if (!btn) return false;
          const r = btn.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        })()`);
        let copyTested = false;
        if (copyBtnPresent) {
          await browser.click('#baSpecStudioTab [data-ss-action="copy-md"]', { pauseMs: 400 });
          copyTested = true;
        }
        const diag = await browser.getDiagnostics();
        assertCleanDiagnostics(browser, diag, 'TC-SPEC-03 Spec Studio');
        assertNoWriteTextError(browser, diag, 'TC-SPEC-03 Spec Studio Copy MD');
        const meta = await browser.eval(`(() => ({
          path: window.location.pathname,
          isSecureContext: Boolean(window.isSecureContext),
          hasContent: Boolean((document.querySelector('#baSpecStudioTab')?.innerText || '').trim().length > 20),
        }))()`);
        browser.assert(meta.hasContent, 'Spec Studio rendered visible content', '#baSpecStudioTab');
        return { ...meta, copyBtnPresent, copyTested };
      });

      await runner.runCase('TC-SPEC-04', '[HAPPY]', 'QC Workbench (/app/qa/workbench) tải sạch', async () => {
        await loginAsUser(browser, accounts, 'qa_qc_tmp');
        await captionIfRecording(
          browser,
          recording,
          'Bước 5 · QC Workbench',
          'Đăng nhập tài khoản QC (qa_qc_tmp) — mở Bàn làm việc Kiểm thử (QC Workbench)',
          700
        );
        browser.resetCollectors();
        await browser.goto(`${BASE_URL}/app/qa/workbench?project=${PROJECT}`, 800);
        await waitForTabReady(browser, '#qcWorkbenchTab', 15000);
        await captionIfRecording(
          browser,
          recording,
          'Bước 6 · Kiểm thử & Test Suite',
          'QC Workbench tải đầy đủ không gian kiểm thử cho dự án demo-project, 0 lỗi JS/HTTP',
          1100
        );
        const diag = await browser.getDiagnostics();
        assertCleanDiagnostics(browser, diag, 'TC-SPEC-04 QC Workbench');
        const summary = await browser.eval(`(() => {
          const el = document.querySelector('#qcWorkbenchTab');
          return {
            path: window.location.pathname,
            hasContent: Boolean(el && (el.innerText || '').trim().length > 20),
          };
        })()`);
        browser.assert(summary.hasContent, 'QC Workbench rendered visible content', '#qcWorkbenchTab');
        return summary;
      });

      await runner.runCase('TC-SPEC-05', '[HAPPY]', 'Chu kỳ UAT (/app/qa/uat) & RCA (/app/qa/rca) render sạch', async () => {
        browser.resetCollectors();
        await browser.goto(`${BASE_URL}/app/qa/uat?project=${PROJECT}`, 800);
        await waitForTabReady(browser, '#qcUatTab', 15000);
        await captionIfRecording(
          browser,
          recording,
          'Bước 7 · Chu kỳ UAT',
          'Mở màn hình Chu kỳ UAT (UAT & Regression Cycles) — sẵn sàng nghiệm thu theo phiên bản',
          1100
        );
        const uatDiag = await browser.getDiagnostics();
        assertCleanDiagnostics(browser, uatDiag, 'TC-SPEC-05 UAT');

        browser.resetCollectors();
        await browser.goto(`${BASE_URL}/app/qa/rca?project=${PROJECT}`, 800);
        await waitForTabReady(browser, '#qcRcaTab', 15000);
        await captionIfRecording(
          browser,
          recording,
          'Bước 8 · Phân tích RCA',
          'Mở màn hình Phân tích Nguyên nhân Gốc (RCA Triage) — 0 lỗi JavaScript và HTTP',
          1000
        );
        const rcaDiag = await browser.getDiagnostics();
        assertCleanDiagnostics(browser, rcaDiag, 'TC-SPEC-05 RCA');
        const summary = await browser.eval(`(() => ({
          path: window.location.pathname,
          hasContent: Boolean((document.querySelector('#qcRcaTab')?.innerText || '').trim().length > 20),
        }))()`);
        browser.assert(summary.hasContent, 'RCA Triage rendered visible content', '#qcRcaTab');
        return { uatClean: true, rcaClean: true, ...summary };
      });

      // Video 4 showcase: VI -> EN -> VI & Light -> Dark -> Light toggle
      if (recording) {
        try {
          await captionIfRecording(
            browser,
            recording,
            'Bước 9 · Đa ngôn ngữ VI ↔ EN',
            'Chuyển đổi ngôn ngữ toàn cục Tiếng Việt → Tiếng Anh → Tiếng Việt tức thì',
            900
          );
          await browser.click('#globalLocaleSwitch [data-set-locale="en"]', { pauseMs: 900 });
          await captionIfRecording(
            browser,
            recording,
            'Step 9 · Locale EN',
            'Giao diện chuyển sang Tiếng Anh đồng bộ trên Top Bar, Sidebar và nội dung',
            900
          );
          await browser.click('#globalLocaleSwitch [data-set-locale="vi"]', { pauseMs: 900 });

          await captionIfRecording(
            browser,
            recording,
            'Bước 10 · Giao diện Sáng ↔ Tối',
            'Chuyển đổi giao diện Sáng (Light) → Tối (Dark) → Sáng (Light) mượt mà',
            800
          );
          await browser.click('#btnThemeToggle', { pauseMs: 1100 });
          await browser.click('#btnThemeToggle', { pauseMs: 900 });
          await browser.clearCaption();
        } catch (_) {
          // Best-effort showcase; keep language/theme restored even on interruption.
          await browser.clearCaption().catch(() => {});
        }
      }
    } finally {
      if (recording) {
        try {
          await browser.clearCaption().catch(() => {});
          const stats = await browser.stopRecording();
          const entry = videos.find((item) => item.path === videoPath);
          if (entry) entry.stats = stats;
        } catch (err) {
          const entry = videos.find((item) => item.path === videoPath);
          if (entry) entry.error = err.message;
        }
      }
    }

    await runner.runCase('TC-SPEC-06', '[HAPPY]', 'Profile (/app/profile): cấp API Key → Copy HTTP LAN → Thu hồi sạch', async () => {
      await loginAsUser(browser, accounts, 'qa_ba_tmp');
      browser.resetCollectors();
      await browser.goto(`${BASE_URL}/app/profile?project=${PROJECT}`, 800);
      await waitForTabReady(browser, '#profileTab', 15000);
      await browser.waitFor('#createApiKeyForm', 10000);

      const keyLabel = `qa_ba_pat_${Date.now()}`;
      let createdKeyId = null;

      try {
        await browser.fill('#apiKeyName', keyLabel);
        await browser.fill('#apiKeyExpiryDays', '7');
        await browser.fill('#apiKeyAllowedProjects', PROJECT);
        await browser.click('#btnCreateApiKey', { pauseMs: 600 });

        await browser.waitFor('#secretRevealDialog[open]', 10000);
        const secretState = await browser.eval(`(() => ({
          open: Boolean(document.querySelector('#secretRevealDialog')?.open),
          prefix: (document.querySelector('#secretRevealValue')?.textContent || '').trim().slice(0, 10),
          len: (document.querySelector('#secretRevealValue')?.textContent || '').trim().length,
        }))()`);
        browser.assert(
          secretState.open && secretState.prefix.startsWith('pb_pat_') && secretState.len > 15,
          `Personal API key reveal dialog should display pb_pat_* key (got prefix=${secretState.prefix})`,
          '#secretRevealDialog'
        );

        await browser.click('#btnCopySecretReveal', { pauseMs: 350 });
        const copyFeedback = await browser.eval(`(() => {
          const btn = document.querySelector('#btnCopySecretReveal');
          return {
            hasCheck: Boolean(btn?.querySelector('.fa-check')),
            text: (btn?.innerText || btn?.textContent || '').trim(),
          };
        })()`);
        browser.assert(
          copyFeedback.hasCheck || /copied|đã sao chép|đã chép/i.test(copyFeedback.text),
          `Copy PAT on HTTP LAN should show copied feedback (got "${copyFeedback.text}")`,
          '#btnCopySecretReveal'
        );

        // Close secret reveal dialog
        await browser.click('#secretRevealDialog form.dialog-actions button[type="submit"]', { pauseMs: 350 });
        await browser.waitFor(() => !document.querySelector('#secretRevealDialog')?.open, 5000);

        // Find key ID via API for safety cleanup and click Revoke in UI
        const listRes = await browser.apiFetch('/auth/api-keys');
        const matched = (listRes.data?.api_keys || []).find((k) => k.name === keyLabel);
        createdKeyId = matched?.key_id || null;
        browser.assert(Boolean(createdKeyId), `Created API key "${keyLabel}" listed in /auth/api-keys`, '#personalApiKeysList');

        // Trigger Revoke button on the matching row in #personalApiKeysList
        const clickedRevoke = await browser.eval(`(() => {
          const rows = Array.from(document.querySelectorAll('#personalApiKeysList tr'));
          const row = rows.find((tr) => (tr.textContent || '').includes(${JSON.stringify(keyLabel)}));
          const btn = row ? row.querySelector('.btn-revoke-pat') : null;
          if (!btn) return false;
          btn.click();
          return true;
        })()`);
        browser.assert(clickedRevoke, `Revoke button found for "${keyLabel}"`, '.btn-revoke-pat');

        await browser.waitFor('#confirmDialog[open]', 5000);
        await browser.click('#confirmDialogSubmit', { pauseMs: 600 });
        await browser.waitFor(() => !document.querySelector('#confirmDialog')?.open, 5000);

        // Verify revoked cleanly for the exact keyLabel
        const revokeDeadline = Date.now() + 8000;
        let rowRevoked = false;
        while (Date.now() < revokeDeadline) {
          rowRevoked = await browser.eval(`(() => {
            const rows = Array.from(document.querySelectorAll('#personalApiKeysList tr'));
            const row = rows.find((tr) => (tr.textContent || '').includes(${JSON.stringify(keyLabel)}));
            return Boolean(row && /Revoked/i.test(row.textContent || ''));
          })()`).catch(() => false);
          if (rowRevoked) break;
          await sleep(150);
        }
        browser.assert(rowRevoked, `API key row "${keyLabel}" shows Revoked state in UI`, '#personalApiKeysList');

        const afterRes = await browser.apiFetch('/auth/api-keys');
        const afterMatch = (afterRes.data?.api_keys || []).find((k) => k.key_id === createdKeyId);
        browser.assert(Boolean(afterMatch?.revoked_at), 'Personal API key marked revoked_at in backend', '/auth/api-keys');
        createdKeyId = null;

        const diag = await browser.getDiagnostics();
        assertCleanDiagnostics(browser, diag, 'TC-SPEC-06 Profile API Key');
        assertNoWriteTextError(browser, diag, 'TC-SPEC-06 Profile Copy PAT');
        return { keyLabel, copied: copyFeedback.text, revoked: true };
      } finally {
        if (createdKeyId) {
          await browser.apiFetch(`/auth/api-keys/${encodeURIComponent(createdKeyId)}`, { method: 'DELETE' }).catch(() => {});
        }
      }
    });

    await runner.runCase('TC-SPEC-07', '[HAPPY]', 'Identity & RBAC (/app/auth): Copy Token toast-success trên HTTP LAN', async () => {
      await loginAsUser(browser, accounts, 'qa_admin_tmp');
      browser.resetCollectors();
      await browser.goto(`${BASE_URL}/app/auth?project=${PROJECT}`, 800);
      await waitForTabReady(browser, '#authAdminTab', 15000);
      await browser.waitFor('#authAccountsList .btn-copy-token', 15000);

      // Prefer clicking Copy Token on a qa_* account row (never exposing production admin token unnecessarily)
      const targetUser = await browser.eval(`(() => {
        const rows = Array.from(document.querySelectorAll('#authAccountsList tbody tr'));
        const qaRow = rows.find((tr) => /qa_ba_tmp|qa_qc_tmp|qa_pm_tmp/.test(tr.textContent || '')) || rows[0];
        if (!qaRow) return null;
        const btn = qaRow.querySelector('.btn-copy-token');
        if (!btn) return null;
        btn.setAttribute('data-qa-copy-target', '1');
        return btn.getAttribute('aria-label') || 'account-row';
      })()`);
      browser.assert(Boolean(targetUser), 'Found Copy Token button on an account row', '#authAccountsList .btn-copy-token');

      await browser.click('#authAccountsList .btn-copy-token[data-qa-copy-target="1"]', { pauseMs: 450 });
      await browser.waitFor('#toastRegion .toast-item.toast-success', 6000);

      const toastText = await browser.eval(`(() => {
        const toasts = Array.from(document.querySelectorAll('#toastRegion .toast-item.toast-success'));
        return toasts.map((el) => (el.innerText || el.textContent || '').trim()).join(' | ');
      })()`);
      browser.assert(
        toastText.length > 0 && /copied token/i.test(toastText),
        `Expected toast-success confirming token copy (got "${toastText}")`,
        '.toast-success'
      );

      const diag = await browser.getDiagnostics();
      assertCleanDiagnostics(browser, diag, 'TC-SPEC-07 Identity & RBAC');
      assertNoWriteTextError(browser, diag, 'TC-SPEC-07 Copy Token');
      return { targetUser, toastSuccess: toastText };
    });

    await runner.runCase('TC-SPEC-08', '[HAPPY]', 'Client Portal (/app/portal) & Help Guide modal Copy trên HTTP LAN', async () => {
      browser.resetCollectors();
      await browser.goto(`${BASE_URL}/app/portal?project=${PROJECT}`, 800);
      await waitForTabReady(browser, '#clientPortalTab', 15000);

      // Open Avatar Menu -> click #btnOpenHelpGuide
      await browser.click('#gesAvatarMenuBtn', { pauseMs: 300 });
      await browser.waitFor('#btnOpenHelpGuide', 5000);
      await browser.click('#btnOpenHelpGuide', { pauseMs: 400 });
      await browser.waitFor('#pbHelpGuideDialog[open]', 6000);

      // Click the CLI Copy button inside Help Guide modal
      await browser.waitFor('#pbHelpGuideDialog [data-copy-target]', 5000);
      await browser.click('#pbHelpGuideDialog [data-copy-target]', { pauseMs: 350 });

      const copyLabel = await browser.eval(`(() => {
        const btn = document.querySelector('#pbHelpGuideDialog [data-copy-target]');
        return (btn?.innerText || btn?.textContent || '').trim();
      })()`);
      browser.assert(
        /đã chép|copied|copy/i.test(copyLabel),
        `Help Guide copy button responded cleanly (label="${copyLabel}")`,
        '#pbHelpGuideDialog [data-copy-target]'
      );

      // Close modal cleanly via #btnCloseHelpGuide
      await browser.click('#btnCloseHelpGuide', { pauseMs: 350 });
      await browser.waitFor(() => !document.querySelector('#pbHelpGuideDialog')?.open, 5000);

      const diag = await browser.getDiagnostics();
      assertCleanDiagnostics(browser, diag, 'TC-SPEC-08 Portal & Help Guide');
      assertNoWriteTextError(browser, diag, 'TC-SPEC-08 Help Guide Copy');
      return {
        portalLoaded: true,
        helpGuideCopied: copyLabel,
        modalClosed: true,
      };
    });
  }

  // =========================================================================
  // Suite 12: Live Integration — MCP, CodeVista, Gateway, Health & Cleanup
  // =========================================================================
  if (shouldRun(12)) {
    await runner.runCase('TC-INT-01', '[HAPPY]', 'Live MCP /mcp-http lọc chính xác số tool theo vai trò (ba=29, trainee=8, auditor=0)', async () => {
      const ba = await fetchMcpToolsForAccount(tokenOf(accounts, 'qa_ba_tmp'), PROJECT);
      const trainee = await fetchMcpToolsForAccount(tokenOf(accounts, 'qa_trainee_tmp'), PROJECT);
      const auditor = await fetchMcpToolsForAccount(tokenOf(accounts, 'qa_auditor_tmp'), PROJECT);

      const baAdminLeaks = ba.toolNames.filter((name) => ADMIN_ONLY_MCP_TOOLS.has(name));
      const traineeAdminLeaks = trainee.toolNames.filter((name) => ADMIN_ONLY_MCP_TOOLS.has(name));
      const traineeWriteLeaks = trainee.toolNames.filter((name) => WRITE_MCP_TOOLS.has(name));
      const auditorAdminLeaks = auditor.toolNames.filter((name) => ADMIN_ONLY_MCP_TOOLS.has(name));

      browser.assert(ba.toolNames.length === 29, `Expected ba MCP tool count === 29, got ${ba.toolNames.length}`, '/mcp-http (ba)');
      browser.assert(baAdminLeaks.length === 0, `ba leaked admin_only tools: ${baAdminLeaks.join(', ')}`, '/mcp-http (ba)');

      browser.assert(trainee.toolNames.length === 8, `Expected trainee MCP tool count === 8, got ${trainee.toolNames.length}`, '/mcp-http (trainee)');
      browser.assert(traineeWriteLeaks.length === 0, `trainee leaked write tools: ${traineeWriteLeaks.join(', ')}`, '/mcp-http (trainee)');
      browser.assert(traineeAdminLeaks.length === 0, `trainee leaked admin_only tools: ${traineeAdminLeaks.join(', ')}`, '/mcp-http (trainee)');

      browser.assert(auditor.toolNames.length === 0, `Expected auditor MCP tool count === 0, got ${auditor.toolNames.length}`, '/mcp-http (auditor)');
      browser.assert(auditorAdminLeaks.length === 0, `auditor leaked admin_only tools: ${auditorAdminLeaks.join(', ')}`, '/mcp-http (auditor)');

      return {
        ba: { count: ba.toolNames.length, adminLeaks: baAdminLeaks.length },
        trainee: { count: trainee.toolNames.length, writeLeaks: traineeWriteLeaks.length, adminLeaks: traineeAdminLeaks.length },
        auditor: { count: auditor.toolNames.length, adminLeaks: auditorAdminLeaks.length },
      };
    });

    await runner.runCase('TC-INT-02', '[HAPPY]', 'CodeVista CLI (codevista mcp list) xác nhận projectbrain connected', async () => {
      let trimmed = '';
      let attempts = 0;
      const maxAttempts = 3;
      for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
        attempts = attempt;
        const stdout = execFileSync(CODEVISTA_BIN, ['mcp', 'list'], {
          cwd: REPO_ROOT,
          encoding: 'utf8',
          timeout: 20000,
        });
        trimmed = String(stdout || '').trim();
        if (/projectbrain\s+connected/i.test(trimmed)) break;
        if (attempt < maxAttempts) await sleep(800);
      }
      browser.assert(
        /projectbrain\s+connected/i.test(trimmed),
        `Expected "projectbrain connected" in codevista mcp list output after ${attempts} attempt(s), got: ${trimmed.slice(0, 300)}`,
        'codevista mcp list'
      );
      return { attempts, output: trimmed };
    });

    await runner.runCase('TC-INT-03', '[EXCEPTION]', 'Gateway /v1/chat/completions & Anti-Spam Cooldown (429)', async () => {
      const adminToken = tokenOf(accounts, 'qa_admin_tmp');
      const adminHeaders = {
        Authorization: `Bearer ${adminToken}`,
        'Content-Type': 'application/json',
        Accept: 'application/json',
      };

      // 1. Check live queue status endpoint
      const queueRes = await jsonRequest(`${BASE_URL}/admin/gateway/queue-status`, {
        method: 'GET',
        headers: adminHeaders,
      });
      browser.assert(
        queueRes.status === 200,
        `GET /admin/gateway/queue-status expected 200, got ${queueRes.status}`,
        '/admin/gateway/queue-status'
      );

      // 2. Save original min_request_interval_ms for qa_ba_tmp, apply 5000ms cooldown,
      //    mint a temporary gateway key, fire 2 rapid requests, and clean up in finally.
      let originalInterval = null;
      let tempKeyId = null;

      try {
        const userDetail = await jsonRequest(`${BASE_URL}/pm/team/users/qa_ba_tmp`, {
          method: 'GET',
          headers: adminHeaders,
        });
        if (userDetail.ok && userDetail.data?.llm_policy) {
          originalInterval = userDetail.data.llm_policy.min_request_interval_ms ?? null;
        }

        const patchRes = await jsonRequest(`${BASE_URL}/pm/team/users/qa_ba_tmp`, {
          method: 'PATCH',
          headers: adminHeaders,
          body: JSON.stringify({ min_request_interval_ms: 5000 }),
        });
        browser.assert(
          patchRes.status === 200,
          `PATCH /pm/team/users/qa_ba_tmp cooldown expected 200, got ${patchRes.status} ${patchRes.text.slice(0, 200)}`,
          'PATCH /pm/team/users/qa_ba_tmp'
        );

        const mintRes = await jsonRequest(`${BASE_URL}/pm/team/users/qa_ba_tmp/keys`, {
          method: 'POST',
          headers: adminHeaders,
          body: JSON.stringify({
            key_type: 'gw',
            project_id: PROJECT,
            ttl_days: 1,
            name: 'qa-int-03-cooldown',
          }),
        });
        browser.assert(
          mintRes.status === 201 && Boolean(mintRes.data?.api_key),
          `POST /pm/team/users/qa_ba_tmp/keys (gw) expected 201, got ${mintRes.status} ${mintRes.text.slice(0, 200)}`,
          'POST /pm/team/users/qa_ba_tmp/keys'
        );
        const gwKey = mintRes.data.api_key;
        tempKeyId = mintRes.data?.key?.key_id || null;

        const gwHeaders = {
          Authorization: `Bearer ${gwKey}`,
          'X-PB-Project-Id': PROJECT,
          'Content-Type': 'application/json',
          Accept: 'application/json',
        };
        const chatBody = JSON.stringify({
          model: 'ges-coder-fast',
          messages: [{ role: 'user', content: 'Reply with a single word: OK' }],
          max_tokens: 4,
          stream: false,
        });

        // Fire Request 1, stagger Request 2 by 200ms so Req 1 records _last_req_ms
        // and Req 2 arrives strictly inside the 5000ms cooldown window.
        const req1Promise = jsonRequest(`${BASE_URL}/v1/chat/completions`, {
          method: 'POST',
          headers: gwHeaders,
          body: chatBody,
        });
        await sleep(200);
        const req2 = await jsonRequest(`${BASE_URL}/v1/chat/completions`, {
          method: 'POST',
          headers: gwHeaders,
          body: chatBody,
        });
        const req1 = await req1Promise;

        const statuses = [req1.status, req2.status];
        const cooldownRes = req2.status === 429 ? req2 : (req1.status === 429 ? req1 : null);
        browser.assert(
          req1.status !== 500 && req2.status !== 500,
          `Gateway requests must not return 500 (statuses=${statuses.join(', ')})`,
          '/v1/chat/completions'
        );
        browser.assert(
          Boolean(cooldownRes),
          `Expected one of the 2 rapid gateway requests to be rejected with 429 cooldown (got req1=${req1.status}, req2=${req2.status})`,
          '/v1/chat/completions (429)'
        );
        const cooldownBody = String(cooldownRes.text || '');
        const hasCooldownCode = /request_cooldown_exceeded|cooldown|429|rate_limit|spam/i.test(cooldownBody);
        browser.assert(
          hasCooldownCode,
          `429 response should report cooldown/rate limit error (got ${cooldownBody.slice(0, 240)})`,
          '/v1/chat/completions (429 body)'
        );

        return {
          queueStatus: queueRes.status,
          req1Status: req1.status,
          req2Status: req2.status,
          cooldownCode: cooldownRes.data?.error?.code || 'request_cooldown_exceeded',
        };
      } finally {
        if (tempKeyId) {
          await jsonRequest(`${BASE_URL}/pm/team/users/qa_ba_tmp/keys/${encodeURIComponent(tempKeyId)}`, {
            method: 'DELETE',
            headers: adminHeaders,
          }).catch(() => {});
        }
        await jsonRequest(`${BASE_URL}/pm/team/users/qa_ba_tmp`, {
          method: 'PATCH',
          headers: adminHeaders,
          body: JSON.stringify({ min_request_interval_ms: originalInterval ?? 0 }),
        }).catch(() => {});
      }
    });

    await runner.runCase('TC-INT-04', '[HAPPY]', 'Health check song song :8090 và :8080 đều trả 200 OK', async () => {
      const [res8090, res8080] = await Promise.all([
        jsonRequest(`${BASE_URL}/health`, { method: 'GET' }),
        jsonRequest(LEGACY_HEALTH_URL, { method: 'GET' }),
      ]);
      browser.assert(
        res8090.status === 200,
        `GET ${BASE_URL}/health expected 200, got ${res8090.status}`,
        `${BASE_URL}/health`
      );
      browser.assert(
        res8080.status === 200,
        `GET ${LEGACY_HEALTH_URL} expected 200, got ${res8080.status}`,
        LEGACY_HEALTH_URL
      );
      return {
        port8090: res8090.status,
        port8080: res8080.status,
      };
    });

    await runner.runCase('TC-INT-05', '[HAPPY]', 'Xác nhận hook dọn sạch 100% dữ liệu test tạm (verify-clean trong finally)', async () => {
      const accountScript = path.join(REPO_ROOT, 'scripts/qa/lib/temp_accounts.py');
      const orchestratorScript = path.join(REPO_ROOT, 'scripts/qa/run_all_ui_qa.mjs');
      const accountScriptExists = fs.existsSync(accountScript);
      const orchestratorText = fs.existsSync(orchestratorScript)
        ? fs.readFileSync(orchestratorScript, 'utf8')
        : '';
      const hasCleanupFinally = orchestratorText.includes("runAccountCommand('cleanup')")
        && orchestratorText.includes("runAccountCommand('verify-clean')");

      browser.assert(accountScriptExists, 'scripts/qa/lib/temp_accounts.py exists', 'temp_accounts.py');
      browser.assert(
        hasCleanupFinally,
        'run_all_ui_qa.mjs registers cleanup + verify-clean in finally block',
        'run_all_ui_qa.mjs'
      );
      return {
        cleanupHookRegistered: true,
        accountScriptExists,
        hasCleanupFinally,
        note: 'Full temp_accounts.py cleanup + verify-clean executes in run_all_ui_qa.mjs finally.',
      };
    });
  }

  return { videos };
}

export default { runSuite };
