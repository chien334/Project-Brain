#!/usr/bin/env node
/**
 * Reusable UI QA orchestrator.
 *
 * It intentionally owns orchestration/reporting only.  Test behavior remains
 * in suite files and production code is never patched by this runner.
 */

import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

import {
  launchChrome,
  TestRunner,
} from './lib/cdp_recorder.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const QA_DIR = path.join(ROOT, 'docs/qa');
const VIDEO_DIR = path.join(ROOT, 'docs/videos');
const ACCOUNT_SCRIPT = path.join(ROOT, 'scripts/qa/lib/temp_accounts.py');
const PYTHON = path.join(ROOT, '.venv/bin/python');
const DEFAULT_BASE_URL = 'http://192.168.80.70:8090';
const SUITE_FILES = [
  ['01', '01_core_workspace.mjs'],
  ['02', '02_pm_admin_gateway.mjs'],
  ['03', '03_ba_qc_integration.mjs'],
  ['04', '04_security_ai_exceptions.mjs'],
];

function parseArgs(argv) {
  const args = {
    noVideo: false,
    suites: null,
    onlyVideo: null,
    replay: null,
  };
  for (const arg of argv) {
    if (arg === '--no-video') args.noVideo = true;
    else if (arg.startsWith('--suite=')) {
      args.suites = arg.slice('--suite='.length).split(',').map((item) => Number(item.trim())).filter(Number.isInteger);
    } else if (arg.startsWith('--only-video=')) {
      args.onlyVideo = String(arg.slice('--only-video='.length)).padStart(2, '0');
    } else if (arg.startsWith('--replay=')) {
      args.replay = arg.slice('--replay='.length);
    }
  }
  return args;
}

function shouldRunFactory(args, replaySuiteNumbers = []) {
  const selected = args.suites?.length
    ? new Set(args.suites)
    : (replaySuiteNumbers.length
      ? new Set(replaySuiteNumbers)
      : (args.onlyVideo ? new Set([Number(args.onlyVideo)]) : null));
  return (suiteNumber) => !selected || selected.has(Number(suiteNumber));
}

function sanitize(value, key = '') {
  const secretKey = /pass(?:word|wd|code)?|secret|token|api[_-]?key|authorization|cookie|session|cred(?:ential)?/i.test(key);
  if (secretKey) return '***';
  if (Array.isArray(value)) return value.map((item) => sanitize(item));
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([name, item]) => [name, sanitize(item, name)]));
  }
  if (typeof value === 'string') {
    return value
      .replace(/pb_(?:tok|pat|sess)_[A-Za-z0-9_-]+/g, 'pb_***')
      .replace(/Bearer\s+[A-Za-z0-9._~-]+/gi, 'Bearer ***');
  }
  return value;
}

function parseJsonOutput(result, label) {
  const stdout = String(result.stdout || '').trim();
  if (!stdout) return { error: `${label} produced no JSON`, exitCode: result.status };
  try {
    return JSON.parse(stdout);
  } catch (error) {
    return {
      error: `${label} JSON parse failed: ${error.message}`,
      exitCode: result.status,
      output: stdout.slice(-2000),
    };
  }
}

function runAccountCommand(command) {
  const result = spawnSync(PYTHON, [ACCOUNT_SCRIPT, command], {
    cwd: ROOT,
    encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: path.join(ROOT, 'src') },
    timeout: 120000,
  });
  return {
    command,
    exitCode: result.status,
    signal: result.signal || null,
    result: parseJsonOutput(result, `temp_accounts.py ${command}`),
    stderr: String(result.stderr || '').trim().slice(-2000),
  };
}

function ensureDevPilot() {
  const code = String.raw`
import json, os, secrets, time
from pathlib import Path
import sys
root = Path.cwd()
sys.path.insert(0, str(root / "src"))
try:
    import dotenv
    dotenv.load_dotenv(root / ".env.ges")
except Exception:
    pass
from projectbrain.core.db import db
from projectbrain.gateway import role_catalog
from projectbrain.server.routes.auth import _hash_password, ensure_auth_schema
ensure_auth_schema()
username = "dev_pilot"
password = "PilotPass!2026"
row = db.fetchone("SELECT username, token FROM mcp_accounts WHERE username = ?", (username,))
now = int(time.time())
if row:
    token = str(row.get("token") or "")
    db.execute(
        "UPDATE mcp_accounts SET failed_login_count = 0, locked_until = 0 WHERE username = ?",
        (username,),
    )
else:
    token = f"pb_tok_qa_{secrets.token_hex(16)}"
    password_hash = _hash_password(password)
    try:
        role_spec = role_catalog.resolve_role_spec("developer") or {}
    except Exception:
        role_spec = {}
    allowed_tools = str(role_spec.get("allowed_tools") or "*")
    db.execute("""
    INSERT INTO mcp_accounts (
      username, token, role, allowed_tools, created_at, password_hash, status,
      allowed_projects, role_preset, primary_project_id, display_name, updated_at
    ) VALUES (?, ?, 'collaborator', ?, ?, ?, 'active', ?, 'developer', ?, 'QA dev pilot', ?)
    """, (username, token, allowed_tools, now, password_hash, os.environ.get("PB_QA_PROJECT_ID", "demo-project"), os.environ.get("PB_QA_PROJECT_ID", "demo-project"), now))
db.commit()
print(json.dumps({"username": username, "cred": password, "api_val": token}))
`;
  const result = spawnSync(PYTHON, ['-c', code], {
    cwd: ROOT,
    encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: path.join(ROOT, 'src') },
    timeout: 120000,
  });
  return {
    exitCode: result.status,
    result: parseJsonOutput(result, 'dev_pilot provisioning'),
    stderr: String(result.stderr || '').trim().slice(-2000),
  };
}

function resetDevPilotLockout() {
  const code = String.raw`
import json
from pathlib import Path
import sys
root = Path.cwd()
sys.path.insert(0, str(root / "src"))
try:
    import dotenv
    dotenv.load_dotenv(root / ".env.ges")
except Exception:
    pass
from projectbrain.core.db import db
db.execute("UPDATE mcp_accounts SET failed_login_count = 0, locked_until = 0 WHERE username = ?", ("dev_pilot",))
db.commit()
print(json.dumps({"username": "dev_pilot", "lockout_reset": True}))
`;
  const result = spawnSync(PYTHON, ['-c', code], {
    cwd: ROOT,
    encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: path.join(ROOT, 'src') },
    timeout: 60000,
  });
  return {
    exitCode: result.status,
    result: parseJsonOutput(result, 'dev_pilot lockout reset'),
    stderr: String(result.stderr || '').trim().slice(-2000),
  };
}

function normalizeVideoPath(video) {
  if (typeof video === 'string') return video;
  if (typeof video?.path === 'string') return video.path;
  if (typeof video?.path?.path === 'string') return video.path.path;
  return '';
}

function probeVideo(file) {
  if (!fs.existsSync(file)) return { path: file, exists: false };
  const probe = spawnSync('/usr/bin/ffprobe', [
    '-v', 'error',
    '-show_entries', 'stream=codec_name,width,height,nb_frames,avg_frame_rate',
    '-show_entries', 'format=duration,size',
    '-of', 'json',
    file,
  ], { encoding: 'utf8', timeout: 15000 });
  try {
    return { path: file, exists: true, ...JSON.parse(probe.stdout || '{}') };
  } catch (_) {
    return { path: file, exists: true, probeError: String(probe.stderr || 'invalid ffprobe output').trim() };
  }
}

function addOrUpdateCleanupCase(runner, cleanup, verify) {
  const existing = runner.cases.find((item) => item.id === 'TC-INT-05');
  const evidence = {
    cleanupExitCode: cleanup.exitCode,
    verifyExitCode: verify.exitCode,
    cleanup: sanitize(cleanup.result),
    verifyClean: sanitize(verify.result),
    verdict: verify.exitCode === 0 && verify.result?.clean === true ? 'PASS' : 'FAIL',
  };
  if (existing) {
    existing.evidence = { ...(existing.evidence || {}), cleanup: evidence };
    if (evidence.verdict === 'FAIL') {
      existing.status = 'FAIL';
      existing.error = 'Ephemeral QA cleanup did not verify clean.';
    }
    return;
  }
  runner.cases.push({
    id: 'TC-INT-05',
    category: '[HAPPY]',
    title: 'Tự động dọn sạch 100% dữ liệu test tạm',
    status: evidence.verdict,
    ms: 0,
    evidence,
    error: evidence.verdict === 'PASS' ? null : 'Ephemeral QA cleanup did not verify clean.',
  });
}

function reportMarkdown(runner, videos, diagnostics, args) {
  const summary = runner.summary();
  const lines = [
    '# UI QA Report — Security, AI & Exceptions',
    '',
    `- Chạy lúc: ${new Date().toISOString()}`,
    `- CLI: \`node scripts/qa/run_all_ui_qa.mjs${args.noVideo ? ' --no-video' : ''}\``,
    `- Tổng case đã đăng ký: **${summary.total}** | Pass: **${summary.passed}** | Fail: **${summary.failed}**`,
    '',
    '## Bảng Pass/Fail',
    '',
    '| ID | Nhóm | Trạng thái | Thời gian | Ghi chú |',
    '|---|---|---:|---:|---|',
  ];
  for (const item of runner.cases) {
    const note = item.error ? String(item.error).split('\n')[0].replace(/\|/g, '\\|') : '—';
    lines.push(`| ${item.id} | ${item.category} | **${item.status}** | ${item.ms}ms | ${note} |`);
  }
  lines.push('', '## Video', '');
  if (!videos.length) lines.push('- Không ghi video (đã dùng `--no-video`).');
  else for (const video of videos) {
    const vPath = normalizeVideoPath(video);
    if (!vPath) continue;
    const relative = path.relative(ROOT, vPath);
    lines.push(`- [${relative}](${relative.replaceAll(' ', '%20')})`);
  }
  lines.push('', '## Chẩn đoán', '', '```json', JSON.stringify(sanitize(diagnostics), null, 2), '```', '');
  return `${lines.join('\n')}\n`;
}

async function importSuite(suiteNumber, filename) {
  const fullPath = path.join(ROOT, 'scripts/qa/suites', filename);
  if (!fs.existsSync(fullPath)) {
    return { module: null, missing: fullPath };
  }
  return { module: await import(pathToFileURL(fullPath).href), missing: null };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  fs.mkdirSync(QA_DIR, { recursive: true });
  fs.mkdirSync(VIDEO_DIR, { recursive: true });

  let replay = null;
  let replayPath = null;
  if (args.replay) {
    replayPath = path.resolve(args.replay);
    if (!fs.existsSync(replayPath)) replayPath = path.join(ROOT, 'docs/qa/recorded_actions.json');
    if (!fs.existsSync(replayPath)) throw new Error(`Replay file not found: ${args.replay}`);
    replay = JSON.parse(fs.readFileSync(replayPath, 'utf8'));
    if (!Array.isArray(replay)) throw new Error('Replay file must contain an action array.');
    console.log(`Replay validation: ${replay.length} sanitized steps from ${replayPath}`);
  }
  const replaySuiteNumbers = [...new Set((replay || []).map((item) => Number(String(item.suite || '').replace(/^0+/, ''))).filter(Number.isInteger))];
  const shouldRun = shouldRunFactory(args, replaySuiteNumbers);
  const recordVideo = !args.noVideo && (!args.onlyVideo || args.onlyVideo === '01' || args.onlyVideo === '02' || args.onlyVideo === '03' || args.onlyVideo === '04');
  const options = {
    recordVideo,
    videosDir: VIDEO_DIR,
    onlyVideo: args.onlyVideo,
    suite: args.suites,
    replay: replay ? { path: replayPath, steps: replay.length } : null,
    shouldRun,
  };

  const timings = { startedAt: new Date().toISOString(), provisionMs: 0, browserMs: 0, suites: {} };
  const diagnostics = { args, missingSuites: [], provisioning: {}, browser: null, errors: [] };
  const runner = new TestRunner(null, { suite: 'ui-qa' });
  let browser = null;
  let accounts = {};
  const videos = [];

  const provisionStarted = Date.now();
  try {
    const provision = runAccountCommand('provision');
    diagnostics.provisioning.provision = sanitize(provision);
    if (provision.exitCode !== 0 || provision.result?.error) throw new Error(`Account provision failed: ${provision.stderr || provision.result?.error}`);
    accounts = provision.result || {};
    const dev = ensureDevPilot();
    diagnostics.provisioning.dev_pilot = sanitize(dev);
    if (dev.exitCode !== 0 || dev.result?.error) throw new Error(`dev_pilot provision failed: ${dev.stderr || dev.result?.error}`);
    accounts.dev_pilot = dev.result;
  } catch (error) {
    diagnostics.errors.push(`provision: ${error.stack || error.message}`);
  } finally {
    timings.provisionMs = Date.now() - provisionStarted;
  }

  try {
    const browserStarted = Date.now();
    browser = await launchChrome({ port: 9235, width: 1440, height: 900 });
    runner.browser = browser;
    timings.browserMs = Date.now() - browserStarted;
    diagnostics.browser = { launched: true, port: 9235, width: 1440, height: 900 };

    for (const [number, filename] of SUITE_FILES) {
      const suiteNumber = Number(number);
      if (!shouldRun(suiteNumber)) continue;
      const started = Date.now();
      try {
        const imported = await importSuite(suiteNumber, filename);
        if (!imported.module) {
          diagnostics.missingSuites.push(imported.missing);
          continue;
        }
        if (typeof imported.module.runSuite !== 'function') {
          throw new Error(`${filename} does not export runSuite({ browser, runner, accounts, options })`);
        }
        const result = await imported.module.runSuite({ browser, runner, accounts, options });
        if (Array.isArray(result?.videos)) videos.push(...result.videos);
      } catch (error) {
        diagnostics.errors.push(`suite ${number}: ${error.stack || error.message}`);
      } finally {
        timings.suites[number] = Date.now() - started;
      }
    }
  } catch (error) {
    diagnostics.errors.push(`browser: ${error.stack || error.message}`);
  } finally {
    if (browser) {
      try {
        diagnostics.browser = {
          ...(diagnostics.browser || {}),
          finalUrl: browser.currentUrl,
          actionCount: browser.getActionLog().length,
          diagnostics: await browser.getDiagnostics().catch((error) => ({ error: error.message })),
        };
      } catch (error) {
        diagnostics.errors.push(`browser diagnostics: ${error.message}`);
      }
      await browser.close().catch((error) => diagnostics.errors.push(`browser close: ${error.message}`));
    }
    const cleanup = runAccountCommand('cleanup');
    const devUnlock = resetDevPilotLockout();
    const verify = runAccountCommand('verify-clean');
    diagnostics.provisioning.cleanup = sanitize(cleanup);
    diagnostics.provisioning.devPilotUnlock = sanitize(devUnlock);
    diagnostics.provisioning.verifyClean = sanitize(verify);
    addOrUpdateCleanupCase(runner, cleanup, verify);
  }

  const actionLog = browser ? browser.getActionLog() : [];
  const sanitizedActions = sanitize(actionLog);
  const summary = runner.summary();
  const normalizedVideos = videos
    .map((video) => {
      const vPath = normalizeVideoPath(video);
      if (!vPath) return null;
      const resolved = path.resolve(ROOT, vPath);
      if (video && typeof video === 'object' && video.stats) {
        return { ...video, path: resolved, stats: sanitize(video.stats) };
      }
      if (video && typeof video === 'object' && typeof video.frames === 'number') {
        return {
          file: path.basename(resolved),
          path: resolved,
          frames: video.frames,
          bytes: video.bytes,
          durationSec: video.durationSec,
          stats: sanitize({
            path: resolved,
            frames: video.frames,
            bytes: video.bytes,
            durationSec: video.durationSec,
          }),
        };
      }
      return probeVideo(resolved);
    })
    .filter(Boolean);
  const seenVideoPaths = new Set(normalizedVideos.map((item) => item.path));
  const videoStats = [
    ...normalizedVideos,
    ...fs.readdirSync(VIDEO_DIR, { withFileTypes: true })
      .filter((entry) => entry.isFile() && entry.name.endsWith('.mp4'))
      .map((entry) => probeVideo(path.join(VIDEO_DIR, entry.name)))
      .filter((item) => !seenVideoPaths.has(item.path)),
  ];
  const report = {
    generatedAt: new Date().toISOString(),
    baseUrl: process.env.PB_QA_BASE_URL || DEFAULT_BASE_URL,
    cli: process.argv.slice(2),
    summary: sanitize(summary),
    timings,
    videos: videoStats,
    diagnostics: sanitize(diagnostics),
    replay: replay ? { path: replayPath, steps: replay.length, validated: true } : null,
  };
  fs.writeFileSync(path.join(QA_DIR, 'qa_report.json'), `${JSON.stringify(report, null, 2)}\n`);
  fs.writeFileSync(path.join(QA_DIR, 'recorded_actions.json'), `${JSON.stringify(sanitizedActions, null, 2)}\n`);
  fs.writeFileSync(path.join(QA_DIR, 'ui_test_results.md'), reportMarkdown(runner, videoStats, diagnostics, args));
  fs.writeFileSync(path.join(QA_DIR, 'automation_replay.md'), [
    '# Automation replay',
    '',
    `Recorded **${sanitizedActions.length}** sanitized CDP actions.`,
    '',
    '## Chạy lại',
    '',
    '```bash',
    'node scripts/qa/run_all_ui_qa.mjs --replay=docs/qa/recorded_actions.json',
    '```',
    '',
    'Replay chỉ dùng trace để validate số bước và chọn các suite tương ứng; mỗi suite vẫn tự provision account và tự kiểm tra assertion để tránh tin tưởng mù vào trạng thái cũ.',
    '',
    '## Suite trong trace',
    '',
    [...new Set(sanitizedActions.map((item) => item.suite).filter(Boolean))].map((suite) => `- ${suite}`).join('\n') || '- (không có)',
    '',
  ].join('\n'));

  console.log(`UI QA finished: ${summary.passed}/${summary.total} passed, ${summary.failed} failed.`);
  if (diagnostics.missingSuites.length) console.warn(`Missing suite files: ${diagnostics.missingSuites.join(', ')}`);
  if (diagnostics.errors.length) console.error(`Diagnostics: ${diagnostics.errors.length} error(s) recorded in docs/qa/qa_report.json`);
  return diagnostics.errors.length || summary.failed ? 1 : 0;
}

const invokedScript = process.argv[1] ? pathToFileURL(path.resolve(process.argv[1])).href : null;
if (invokedScript && import.meta.url === invokedScript) {
  main().then((code) => {
    process.exitCode = code;
  }).catch((error) => {
    console.error(error.stack || error.message);
    process.exitCode = 1;
  });
}

export {
  parseArgs,
  sanitize,
  shouldRunFactory,
};
