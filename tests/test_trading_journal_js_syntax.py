import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS_PATH = ROOT / "render" / "static" / "trading_journal.js"
ACTIONS_JS_PATH = ROOT / "render" / "static" / "trading_journal_actions.js"
SERVICE_PATH = ROOT / "render" / "master_service.py"


def test_trading_journal_js_parses_with_node() -> None:
    node = shutil.which("node")
    assert node, "node is required for JS syntax check"
    subprocess.run([node, "--check", str(JS_PATH)], check=True)


def test_pnl_explanation_panel_removed() -> None:
    service = SERVICE_PATH.read_text(encoding="utf-8")
    actions = ACTIONS_JS_PATH.read_text(encoding="utf-8")
    for text in (
        "P&amp;L % explanation",
        "pnl-explanation-btn",
        "pnl-explanation-panel",
        "pnlExplanationBtn",
        "pnlExplanationPanel",
    ):
        assert text not in service
        assert text not in actions


def test_trading_journal_diagnostics_split_balance_anchor_from_parse_sync() -> None:
    js = JS_PATH.read_text(encoding="utf-8")
    assert "balance anchor missing" in js
    assert "const isBalanceAnchorWarning" in js
    assert "const isParseSyncError" in js
    assert "if (syncResult?.ok === false)" in js
    assert "snapshotError" in js
    assert "Bybit Demo workbook is blank; old Bybit Demo rows purged" in js
    assert "g?.market_breakdown || []" in js
    assert "avg_result_pct" in js
    assert "avg_r_multiple" in js
    assert "avg_stop_pct_winners" in js
    assert "avg_stop_pct_losers" in js
    assert "stop_loss_distance_pct" in js
    assert "target_distance_pct" in js
    assert "Stop Loss Distance" in js
    assert "Target Distance" in js
    assert "priceDistancePct" in js
    assert "Browser trade columns are intentionally grouped" in js
    assert "return fb;" in js
    assert "fb * 100" not in js
    assert "max_drawdown_pct" in js
    assert "overall_avg_seconds" in js
    assert "tj-stats-table" in js
    assert "fmtStatTradeJump" in js
    assert "jumpToTradeRow" in js
    assert "data-jump-row-id" in js
    assert "tj-stat-jump" in js
    assert "tj-row-highlight" in js
    assert "fmtLeader" in js
    assert "tj-stat-detail" in js
    assert "fx_most_wins_instrument" in js
    assert "fx_most_losses_instrument" in js
    assert "crypto_most_wins_instrument" in js
    assert "crypto_most_losses_instrument" in js
    assert "metric_sources" in js
    assert "escHtml(fmtTradeRef" not in js
    assert 'Min result %' not in js
    assert 'Max result %' not in js
    assert 'Max loss %' in js
    assert 'Max win %' in js
    assert 'Max R loss' in js
    assert 'Max R win' in js
    assert 'Drawdown points' not in js
    assert "Segments" not in js
    assert "wrap.style.display = 'block';" not in js

    assert "tj-stats-column" in js
    assert "const sections = [" in js
    assert "wrap.innerHTML = [" not in js


def test_trading_journal_target_recommendation_does_not_fallback_to_averages() -> None:
    js = JS_PATH.read_text(encoding="utf-8")
    assert "recommendationFromAverages('target'" not in js
    assert "recommendationFromAverages(\n      'target'" not in js
    assert "return instrumentRecommendation(item, kind);" in js
    assert "directRecommendation(item, 'target') || overallRecommendation('target')" not in js
    assert "const recommendationVisibleText" in js


def test_web_visible_recommendation_sanitizer_blanks_diagnostics_but_keeps_actions() -> None:
    node = shutil.which("node")
    assert node, "node is required for JS runtime smoke test"
    harness = r"""
const fs = require('fs');
const source = fs.readFileSync(process.argv[1], 'utf8');
const match = source.match(/const recommendationVisibleText = \(value\) => \{([\s\S]*?)\n  \};/);
if (!match) throw new Error('recommendationVisibleText function not found');
const visible = new Function('value', match[1]);
const inputs = [
  'Need wins & losses',
  'No eligible winning trades',
  'No eligible losing trades',
  'Need more target data',
  'Insufficient eligible wins',
  'not_enough_eligible_wins',
  'Not enough eligible wins',
  'Insufficient target sample',
  'Need both wins and losses',
  'Too few eligible losses',
  'No winning samples',
  'No losing samples',
  'zero winners',
  '0 eligible wins',
  'Reduce target',
  'Increase stop loss',
  'Keep target — Recommended: 2.00R',
  'Maintain stop',
  'Increase target — Recommended: 2.00R',
  'Decrease stop — Recommended: 1.00%',
];
process.stdout.write(JSON.stringify(inputs.map(visible)));
"""
    completed = subprocess.run(
        [node, "-e", harness, str(JS_PATH)],
        check=True,
        capture_output=True,
        text=True,
    )
    values = json.loads(completed.stdout)
    assert values[:18] == [""] * 18
    assert values[18].startswith("Increase target")
    assert "Recommended: 2.00R" in values[18]
    assert values[19].startswith("Decrease stop")
    assert "Recommended: 1.00%" in values[19]


def test_trading_journal_stats_classes_are_value_only_and_net_pl_is_sign_based() -> None:
    js = JS_PATH.read_text(encoding="utf-8")
    assert "const toneBySign = (value) =>" in js
    assert "if (!Number.isFinite(n) || n === 0) return 'tj-stat-neutral';" in js
    assert "return n > 0 ? 'tj-stat-positive' : 'tj-stat-negative';" in js
    assert "const row = (label, value, valueCls='tj-stat-neutral', labelCls='tj-stat-neutral', detail='')" in js
    assert '<td class="tj-stat-label ${labelCls}">' in js
    assert '<td class="tj-stat-value ${valueCls}">' in js
    assert '<td class="tj-stat-detail">' in js
    assert "row('Win rate', fmtPctSmall(m?.win_rate_pct))" in js
    assert "row('Win rate', fmtPctSmall(m?.win_rate_pct), 'tj-stat-winner')" not in js
    assert "row('Avg result %', fmtPctSmall(m?.avg_result_pct), toneBySign(m?.avg_result_pct))" in js


def test_trading_journal_instrument_view_uses_aggregate_safe_dataset_and_load_hides_overlay_on_failure() -> None:
    js = JS_PATH.read_text(encoding="utf-8")
    render_rows_scope = js[js.index("function renderRows"):js.index("function renderBalances")]
    inst_scope = js[js.index("function renderInstrumentView"):js.index("function renderCalendarView")]
    assert "tr.setAttribute('data-row-id'" in render_rows_scope
    assert "String(r.id)" in render_rows_scope
    assert "data-row-id" not in inst_scope
    assert "r.id" not in inst_scope
    assert "tr.dataset.symbol = String(item.symbol || '')" in inst_scope
    assert "tr.dataset.assetClass = String(item.asset_class || '')" in inst_scope
    assert "loading?.style?.display === 'flex'" not in js
    assert "if (ownsVisibleOverlay) hideLoading();" in js


def test_trading_journal_stat_trade_filter_wiring_present() -> None:
    js = JS_PATH.read_text(encoding="utf-8")
    assert "statTradeFilter" in js
    assert "getFilteredRows" in js
    assert "renderStatTradeFilterButton" in js
    assert "clearStatTradeFilter" in js
    assert "data-jump-row-label" in js
    assert "tj-stat-trade-filter-btn" in js
    assert "jumpToTradeRow(jumpEl.dataset.jumpRowId || '', jumpEl.dataset.jumpRowLabel || '')" in js
    assert "stale_oanda_demo_balance_not_backfilled" in js
    assert "OANDA demo export exists but was not applied. Balance is stale." in js
    assert "Install xlrd in the journal runtime, then rerun OANDA history backfill." in js
    assert "Repair OANDA DEMO" in js
    assert "/api/trading-journal/oanda-demo/repair-balance" in js
    assert "OANDA DEMO balance is stale. Run OANDA demo history export/backfill." in js
    assert "oandaRepairAttempted" in js
    assert "loadData(" not in js
    assert "schedulePostRepairRefresh" in js
    assert "catch (_err) {}" not in js
    assert "TJ_CACHE_SCHEMA_VERSION = 2" in js
    assert "cache_schema_version: TJ_CACHE_SCHEMA_VERSION" in js
    assert "js_version: TJ_JS_VERSION" in js
    assert "payload.cache_schema_version" in js
    assert "payload.js_version" in js

def test_monthly_aud_reval_rendering_hooks_present() -> None:
    js = JS_PATH.read_text(encoding="utf-8")
    assert "function isMonthlyAudRevalRow(row)" in js
    assert "if (isMonthlyAud)" in js
    assert "Monthly Bybit Live AUD P/L note; excluded from trading metrics." in js
    assert "const isTrade = rowType === 'trade' || !rowType;" in js

    assert "r?.raw_refs?.period_month" in js
    assert "r?.result_currency" in js
    assert "r?.result_cash" in js
    assert "r?.row_type" in js
    assert "r?.id" in js
    assert "{ key: 'chart', header: 'Chart', value: (r) => { if (isMonthlyAudRevalRow(r)) return '';" in js
    assert "{ key: 'actions', header: 'Actions', value: (r) => { if (isMonthlyAudRevalRow(r)) return '';" in js


def test_trading_journal_actions_import_error_shows_payload_errors_and_keeps_bybit_ambiguity_message() -> None:
    js = ACTIONS_JS_PATH.read_text(encoding="utf-8")
    assert "const formatImportError = (payload, fallback) =>" in js
    assert "payload?.detail || payload?.message || fallback" in js
    assert "Array.isArray(payload?.errors)" in js
    assert "Errors: ${payload.errors" in js
    assert "Array.isArray(payload?.missing_row_ids)" in js
    assert "Missing Row IDs: ${payload.missing_row_ids" in js
    assert "throw new Error(formatImportError(payload, 'Import failed.'))" in js
    assert "const BYBIT_AMBIGUITY_MSG = 'Select Demo or Live in Bybit CSV account, then import this file again.';" in js
    assert "Import is still running longer than expected. Waiting for backend result..." in js
    assert "IMPORT_WATCHDOG_MS" in js
    assert "if (!res.ok || payload.ok !== true)" in js
    assert "} catch (err) {" in js
    assert "clearPendingRetry();" in js


def test_trading_journal_actions_notifies_equity_curve_after_authoritative_updates() -> None:
    js = ACTIONS_JS_PATH.read_text(encoding="utf-8")
    assert "trading-journal:data-changed" in js
    for reason in (
        "import",
        "resync",
        "crypto-monthly-pnl",
        "bybit-demo-balance-adjustment",
    ):
        assert f"notifyEquityDataChanged('{reason}')" in js


def test_trading_journal_actions_excel_lock_retry_controls_and_guards_present() -> None:
    js = ACTIONS_JS_PATH.read_text(encoding="utf-8")
    assert "['EXCEL_WORKBOOK_OPEN', 'WORKBOOK_IN_USE'].includes(payload?.code)" in js
    assert "payload?.retryable === true" not in js
    assert "resumeBtn.textContent = 'Retry'" in js
    assert "Resume after closing Excel" not in js
    assert "Retry canceled." in js
    assert "let retryInFlight = false;" in js
    assert "if (!pendingRetry.run || retryInFlight) return;" in js
    assert "resumeBtn.disabled = true;" in js
    assert "setPendingRetry('import', () => runImport(file, explicitMode));" in js
    assert "await runImport(file, capturedMode);" in js
    assert "setPendingRetry('bybit_demo_adjustment', () => runBybitAdjust(amount, reason));" in js
    assert "setPendingRetry('crypto', runCryptoMonthly);" in js
    assert "if (importBtn) importBtn.disabled" in js
    assert "if (cryptoMonthlyBtn) cryptoMonthlyBtn.disabled" in js
    assert "if (bybitDemoBalanceAdjustmentBtn) bybitDemoBalanceAdjustmentBtn.disabled" in js
    assert "if (status) status.after(resumeBtn, cancelBtn);" in js
    assert "if (!pendingRetry.run && fileInput) fileInput.value = '';" in js


def test_trading_journal_actions_drag_drop_import_timer_and_final_status() -> None:
    node = shutil.which("node")
    assert node, "node is required for JS runtime smoke test"
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {};
function element(id) {
  return {
    id,
    style: {},
    classList: { add: (c) => { listeners[id + ':class'] = c; }, remove: () => {} },
    textContent: '',
    value: '',
    disabled: false,
    files: [],
    focus: () => { listeners.focused = id; },
    click: () => { listeners.clicked = id; },
    after: () => {},
    addEventListener: (type, fn) => { listeners[id + ':' + type] = fn; },
  };
}
const elements = {
  'open-journal-btn': element('open-journal-btn'),
  'import-journal-btn': element('import-journal-btn'),
  'journal-file-input': element('journal-file-input'),
  'journal-import-drop-zone': element('journal-import-drop-zone'),
  'crypto-monthly-pnl-btn': element('crypto-monthly-pnl-btn'),
  'bybit-demo-balance-adjustment-btn': element('bybit-demo-balance-adjustment-btn'),
  'journal-account-mode': element('journal-account-mode'),
  'journal-actions-status': element('journal-actions-status'),
};
elements['journal-account-mode'].value = 'demo';
let intervalStarted = 0;
let intervalCleared = 0;
let timeoutCleared = 0;
let fetchCalls = 0;
let importFetchCalls = 0;
const file = {
  name: 'oanda_demo.csv',
  slice: () => ({ text: async () => 'TICKET,TRANSACTION DATE,TRANSACTION TYPE,DETAILS,BALANCE\n' }),
};
class FormData { append(k, v) { this[k] = v; } }
const context = {
  console,
  document: {
    getElementById: (id) => elements[id] || element(id),
    createElement: (tag) => element(tag),
  },
  FormData,
  Date: { now: (() => { let n = 0; return () => { n += 1000; return n; }; })() },
  setInterval: (fn) => { intervalStarted += 1; fn(); return 42; },
  clearInterval: () => { intervalCleared += 1; },
  setTimeout: (fn) => { fn(); return 24; },
  clearTimeout: () => { timeoutCleared += 1; },
  fetch: async (url) => {
    fetchCalls += 1;
    if (String(url).includes('/api/trading-journal/import-file')) importFetchCalls += 1;
    if (String(url).includes('/api/trading-journal/import/status')) return { ok: true, json: async () => ({ ok: true, running: true, stage: 'workbook_sync', elapsed_seconds: 2 }) };
    return { ok: true, json: async () => ({ ok: true, message: 'Import complete.', rows_parsed: 1, rows_upserted: 1, warnings: [], missing_row_ids: [], master_journal_path: 'Trading Journal.xlsx' }) };
  },
};
context.window = context;
context.globalThis = context;
vm.createContext(context);
vm.runInContext(source, context, { filename: 'trading_journal_actions.js' });
(async () => {
  const drop = listeners['journal-import-drop-zone:drop'];
  if (typeof drop !== 'function') throw new Error('drop handler missing');
  await drop({ preventDefault: () => { listeners.prevented = true; }, dataTransfer: { files: [file] } });
  const status = elements['journal-actions-status'].textContent;
  if (!listeners.prevented) throw new Error('drop default not prevented');
  if (importFetchCalls !== 1) throw new Error('drop did not import exactly once');
  if (intervalStarted < 1) throw new Error('elapsed timer did not start');
  if (intervalCleared < 1 || timeoutCleared < 1) throw new Error('timer/watchdog were not cleared');
  if (!status.includes('Import complete.')) throw new Error('final success not shown: ' + status);
  if (status.includes('longer than expected')) throw new Error('watchdog message was not replaced: ' + status);
  if (!status.includes('Rows parsed: 1')) throw new Error('summary missing: ' + status);
})().catch((err) => { console.error(err); process.exit(1); });
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True)


def test_trading_journal_actions_drag_drop_and_elapsed_timer_hooks_present() -> None:
    js = ACTIONS_JS_PATH.read_text(encoding="utf-8")
    assert "journal-import-drop-zone" in js
    assert "dragover" in js
    assert "dragleave" in js
    assert "drop" in js
    assert "await runImport(file, capturedMode);" in js
    assert "Importing... elapsed" in js
    assert "formatElapsed" in js
    assert "window.clearInterval(elapsedTimer)" in js


def test_trading_journal_actions_lock_failure_keeps_retry_and_clears_import_state() -> None:
    node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {}, elements = {}, controls = {};
function element(id) {
  return { id, style: {}, classList: { add: () => {}, remove: () => {} }, textContent: '', value: '', disabled: false, files: [], focus: () => {}, click: () => {}, after: (...buttons) => { for (const button of buttons) controls[button.id] = button; }, addEventListener: function(type, fn) { listeners[this.id + ':' + type] = fn; } };
}
for (const id of ['open-journal-btn','import-journal-btn','journal-resync-btn','journal-file-input','journal-import-drop-zone','crypto-monthly-pnl-btn','bybit-demo-balance-adjustment-btn','journal-account-mode','journal-actions-status']) elements[id] = element(id);
elements['journal-account-mode'].value = 'demo';
const bybitHeader = 'Contracts,Order No.,Direction,Order Type,Filled Qty,Filled Price,Order Price,Filled Type,Trading Fee Rate,Fees Paid,Transaction Time,Final Balance,Transaction ID';
const file = { name: 'bybit_demo.csv', slice: () => ({ text: async () => bybitHeader }) };
const replacement = { name: 'replacement.csv', slice: () => ({ text: async () => bybitHeader }) };
class FormData { append(key, value) { this[key] = value; } }
const intervals = new Map();
let intervalId = 0, timeoutId = 0, intervalsCleared = 0, timeoutsCleared = 0;
let postCount = 0, resolveSecondPost, resolveLateStatus, confirmations = 0;
const posts = [];
const response = (payload, ok = false) => ({ ok, json: async () => payload });
const context = {
  console,
  document: { getElementById: (id) => elements[id] || element(id), createElement: (tag) => element(tag) },
  FormData,
  Date: { now: (() => { let n = 0; return () => { n += 1000; return n; }; })() },
  setInterval: (fn, delay) => { const id = ++intervalId; intervals.set(id, { fn, delay }); return id; },
  clearInterval: (id) => { if (intervals.delete(id)) intervalsCleared += 1; },
  setTimeout: () => ++timeoutId,
  clearTimeout: () => { timeoutsCleared += 1; },
  fetch: async (url, options = {}) => {
    if (url === '/api/trading-journal/import/status') {
      return await new Promise((resolve) => { resolveLateStatus = resolve; });
    }
    if (url !== '/api/trading-journal/import-file' || options.method !== 'POST') throw new Error('unexpected request ' + url);
    postCount += 1;
    posts.push({ file: options.body.file, mode: options.body.account_mode, confirmation: options.body.replacement_confirmation });
    if (postCount === 1) return response({ ok: false, code: 'MASTER_JOURNAL_SYNC_IN_PROGRESS', active_caller: 'resync', active_elapsed_seconds: 12.34, sync_caller: 'import' });
    if (postCount === 2) return await new Promise((resolve) => { resolveSecondPost = resolve; });
    if (postCount === 3) return response({ ok: false, code: 'WORKBOOK_IN_USE', message: 'Trading Journal.xlsx is in use by another process. Retry when it is available.', errors: ['workbook_locked'] });
    if (postCount === 4) return response({ ok: true, message: 'Import complete.', rows_parsed: 4, rows_upserted: 4, master_journal_path: 'Trading Journal.xlsx' }, true);
    if (postCount === 5) return response({code:'CONFIRM_DEMO_REPLACEMENT', message:'Confirm verified Demo replacement', confirmation:'bound'});
    if (postCount === 6 && options.body.replacement_confirmation === 'bound') return response({code:'TRADING_JOURNAL_IMPORT_IN_PROGRESS'});
    if (postCount === 7 && options.body.replacement_confirmation === 'bound') return response({ok:true, message:'Rollover saved'}, true);
    if (postCount === 8) return response({ok:false, rollback_restored:true, errors:['unproven_missing_trade_identity']});
    if (postCount === 9) return response({ok:true, verified_row_ids_count:3, warnings:['Bybit Live monthly P&L still needs verification for 2026-11.']}, true);
    throw new Error('unexpected extra import POST');
  },
};
context.window = context; context.globalThis = context; vm.createContext(context); vm.runInContext(source, context, { filename: 'trading_journal_actions.js' });
const assert = (value, message) => { if (!value) throw new Error(message); };
const status = () => elements['journal-actions-status'].textContent;
const retry = () => controls['journal-retry-resume-btn'];
const cancel = () => controls['journal-retry-cancel-btn'];
const enabled = (value) => { for (const id of ['open-journal-btn','import-journal-btn','journal-resync-btn']) assert(elements[id].disabled === !value, id + ' enabled=' + value); };
(async () => {
  elements['journal-file-input'].files = [file];
  await listeners['journal-file-input:change']();
  assert(postCount === 1 && posts[0].file === file && posts[0].mode === 'demo', 'first POST must use the selected file and Demo mode');
  assert(status().includes('Resync') && status().includes('12s'), 'known active operation and valid elapsed time should be named: ' + status());
  assert(retry().style.display === '' && cancel().style.display === '', 'sync conflict must expose Retry and Cancel');
  assert(intervalsCleared === 2 && timeoutsCleared === 1, 'progress timers must stop on busy block');

  elements['journal-file-input'].files = [replacement];
  await listeners['journal-file-input:change']();
  assert(status().includes('Cancel the pending retry'), 'replacement selection requires Cancel');
  assert(postCount === 1, 'replacement selection while pending must not POST');
  elements['journal-account-mode'].value = 'live';
  const retryAttempt = listeners['journal-retry-resume-btn:click']();
  for (let i = 0; i < 10 && postCount < 2; i += 1) await Promise.resolve();
  assert(postCount === 2, 'one explicit Retry must send one POST');
  assert(posts[1].file === file && posts[1].mode === 'demo', 'retry must retain exact file and captured Demo mode');
  await listeners['journal-retry-resume-btn:click']();
  assert(postCount === 2, 'duplicate Retry click during request must be suppressed');
  assert(retry().disabled, 'Retry should be disabled while its request is in flight');

  const poll = [...intervals.values()].find((timer) => timer.delay === 2000).fn;
  const latePoll = poll();
  for (let i = 0; i < 10 && !resolveLateStatus; i += 1) await Promise.resolve();
  assert(typeof resolveLateStatus === 'function', 'status poll should be pending');
  resolveSecondPost(response({ ok: false, code: 'MASTER_JOURNAL_SYNC_IN_PROGRESS', active_caller: '', sync_caller: 'must_not_be_shown' }));
  await retryAttempt;
  assert(status().includes('Trading Journal sync is busy') && !status().includes('must_not_be_shown'), 'unknown owner should use neutral busy status');
  resolveLateStatus(response({ running: true, stage: 'late-stage', elapsed_seconds: 99 }, true));
  await latePoll;
  assert(!status().includes('late-stage'), 'late progress response must not overwrite blocked status');
  assert(retry().style.display === '' && cancel().style.display === '', 'repeated busy response must preserve Retry and Cancel');
  assert(intervalsCleared === 4 && timeoutsCleared === 2, 'progress timers must stop for each blocked attempt');
  const beforeCancel = postCount;
  await listeners['journal-retry-cancel-btn:click']();
  assert(postCount === beforeCancel, 'Cancel must not POST');
  assert(status() === 'Retry canceled.' && elements['journal-file-input'].value === '', 'Cancel must clear pending file and show status');
  enabled(true);
  assert(retry().style.display === 'none' && cancel().style.display === 'none', 'Cancel must clear retry controls');

  elements['journal-account-mode'].value = 'live';
  elements['journal-file-input'].files = [replacement];
  await listeners['journal-file-input:change']();
  assert(postCount === 3 && posts[2].file === replacement && posts[2].mode === 'live', 'replacement can be selected after Cancel');
  assert(status().includes('in use by another process') && !/excel/i.test(status()), '423 sharing conflict must remain owner-neutral: ' + status());
  const finishRetry = listeners['journal-retry-resume-btn:click']();
  for (let i = 0; i < 10 && postCount < 4; i += 1) await Promise.resolve();
  assert(postCount === 4 && posts[3].file === replacement && posts[3].mode === 'live', 'sharing retry must retain its selected file and mode');
  await finishRetry;
  assert(status().includes('Import complete.') && status().includes('Rows parsed: 4'), 'successful retry should show existing import result');
  enabled(true);
  assert(retry().style.display === 'none' && cancel().style.display === 'none', 'success must clear retry state');
  assert(intervalsCleared === 8 && timeoutsCleared === 4, 'all attempt progress timers must be cleared');
  assert(postCount === 4, 'exactly four POSTs across the explicit retry sequence');
  FormData.prototype.set = FormData.prototype.append;
  context.confirm = msg => { assert(msg === 'Confirm verified Demo replacement', 'show the server confirmation'); confirmations++; return true; };
  const statement = { name: 'statement.html' };
  elements['journal-file-input'].files = [statement];
  await listeners['journal-file-input:change']();
  assert(confirmations === 1 && postCount === 6 && posts[4].file === statement && posts[5].file === statement, 'same upload is confirmed once');
  assert(posts[4].confirmation === undefined && posts[5].confirmation === 'bound' && status().includes('Another statement import'), 'server-bound confirmation and competing importer');
  await listeners['journal-retry-resume-btn:click']();
  assert(postCount === 7 && posts[6].file === statement && confirmations === 1 && status().includes('Rollover saved'), 'one confirmed retry after contention');
  elements['journal-account-mode'].value = 'demo';
  elements['journal-file-input'].files = [file];
  await listeners['journal-file-input:change']();
  const statusHtml = () => elements['journal-actions-status'].innerHTML;
  assert(statusHtml().startsWith('<div>Bybit Demo import rolled back.') &&
         statusHtml().includes('<details>') && statusHtml().includes('unproven_missing_trade_identity'),
         'rollback summary and collapsed diagnostics expected');
  elements['journal-file-input'].files = [file];
  await listeners['journal-file-input:change']();
  assert(postCount === 9 && statusHtml().startsWith('<div>Bybit Demo import complete. 3 trades verified.') &&
         statusHtml().includes('still needs verification for 2026-11') && statusHtml().includes('<details>'),
         'successful Demo import must distinguish pending Live P&L');
})().catch((err) => { console.error(err); process.exitCode = 1; });
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True, timeout=45)

def test_trading_journal_actions_500_json_replaces_watchdog_and_reenables_open() -> None:
    node = shutil.which("node")
    assert node, "node is required for JS runtime smoke test"
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {};
function element(id) {
  return { id, style: {}, classList: { add: () => {}, remove: () => {} }, textContent: '', value: '', disabled: false, files: [], focus: () => {}, click: () => {}, after: () => {}, addEventListener: (type, fn) => { listeners[id + ':' + type] = fn; } };
}
const elements = {
  'open-journal-btn': element('open-journal-btn'),
  'import-journal-btn': element('import-journal-btn'),
  'journal-file-input': element('journal-file-input'),
  'journal-import-drop-zone': element('journal-import-drop-zone'),
  'crypto-monthly-pnl-btn': element('crypto-monthly-pnl-btn'),
  'bybit-demo-balance-adjustment-btn': element('bybit-demo-balance-adjustment-btn'),
  'journal-account-mode': element('journal-account-mode'),
  'journal-actions-status': element('journal-actions-status'),
};
elements['journal-account-mode'].value = 'demo';
const file = { name: 'oanda_demo.csv', slice: () => ({ text: async () => 'TICKET,TRANSACTION DATE,TRANSACTION TYPE,DETAILS,BALANCE\n' }) };
class FormData { append(k, v) { this[k] = v; } }
const context = {
  console,
  document: { getElementById: (id) => elements[id] || element(id), createElement: (tag) => element(tag) },
  FormData,
  Date: { now: (() => { let n = 0; return () => { n += 1000; return n; }; })() },
  setInterval: () => 11,
  clearInterval: () => {},
  setTimeout: (fn) => { fn(); return 22; },
  clearTimeout: () => {},
  fetch: async () => ({ ok: false, json: async () => ({ ok: false, message: 'Backend exploded.', errors: ['boom'], import_timings: { parse: 1.2, workbook_sync: 15.5 } }) }),
};
context.window = context;
context.globalThis = context;
vm.createContext(context);
vm.runInContext(source, context, { filename: 'trading_journal_actions.js' });
elements['journal-file-input'].files = [file];
(async () => {
  await listeners['journal-file-input:change']();
  const status = elements['journal-actions-status'].textContent;
  if (!status.includes('Backend exploded.')) throw new Error('final error missing: ' + status);
  if (!status.includes('Errors: boom')) throw new Error('payload errors missing: ' + status);
  if (!status.includes('Timings: parse=1.2s, workbook_sync=15.5s')) throw new Error('timings missing: ' + status);
  if (status.includes('longer than expected')) throw new Error('watchdog text not replaced: ' + status);
  if (elements['open-journal-btn'].disabled !== false) throw new Error('open journal should be re-enabled after non-retry failure');
})();
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True)
def test_trading_journal_actions_resync_calls_endpoint_and_disables_buttons() -> None:
    node = shutil.which("node")
    assert node, "node is required for JS runtime smoke test"
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {};
function element(id) { return { id, style: {}, classList: { add: () => {}, remove: () => {} }, textContent: '', value: '', disabled: false, files: [], focus: () => {}, click: () => {}, after: () => {}, addEventListener: (type, fn) => { listeners[id + ':' + type] = fn; } }; }
const elements = {
  'open-journal-btn': element('open-journal-btn'),
  'import-journal-btn': element('import-journal-btn'),
  'journal-resync-btn': element('journal-resync-btn'),
  'journal-file-input': element('journal-file-input'),
  'journal-import-drop-zone': element('journal-import-drop-zone'),
  'crypto-monthly-pnl-btn': element('crypto-monthly-pnl-btn'),
  'bybit-demo-balance-adjustment-btn': element('bybit-demo-balance-adjustment-btn'),
  'journal-account-mode': element('journal-account-mode'),
  'journal-actions-status': element('journal-actions-status'),
};
let urls = [];
const context = {
  console,
  document: { getElementById: (id) => elements[id] || element(id), createElement: (tag) => element(tag) },
  Date: { now: (() => { let n = 0; return () => { n += 1000; return n; }; })() },
  setInterval: () => 11,
  clearInterval: () => {},
  setTimeout: () => 22,
  clearTimeout: () => {},
  fetch: async (url) => { urls.push(url); if (elements['journal-resync-btn'].disabled !== true) throw new Error('resync not disabled during fetch'); if (elements['import-journal-btn'].disabled !== true) throw new Error('import not disabled during resync'); return { ok: true, json: async () => ({ ok: true, master_journal_path: '/tmp/Trading Journal.xlsx', master_journal_diagnostics: { workbook_sync_substage_timings: { snapshot_build: 0.1, workbook_sync: 0.2 } } }) }; },
};
context.window = context; context.globalThis = context;
vm.createContext(context);
vm.runInContext(source, context, { filename: 'trading_journal_actions.js' });
(async () => {
  await listeners['journal-resync-btn:click']();
  if (urls[0] !== '/api/trading-journal/resync') throw new Error('wrong endpoint ' + urls[0]);
  const status = elements['journal-actions-status'].textContent;
  if (!status.includes('Resync complete.')) throw new Error('success missing: ' + status);
  if (!status.includes('snapshot_build=0.1s')) throw new Error('timings missing: ' + status);
  if (elements['journal-resync-btn'].disabled !== false) throw new Error('resync should re-enable after success');
})();
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True)


def test_trading_journal_actions_resync_ignores_duplicate_click_while_running() -> None:
    node = shutil.which("node")
    assert node, "node is required for JS runtime smoke test"
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {};
function element(id) { return { id, style: {}, classList: { add: () => {}, remove: () => {} }, textContent: '', value: '', disabled: false, files: [], focus: () => {}, click: () => {}, after: () => {}, addEventListener: (type, fn) => { listeners[id + ':' + type] = fn; } }; }
const elements = {
  'open-journal-btn': element('open-journal-btn'),
  'import-journal-btn': element('import-journal-btn'),
  'journal-resync-btn': element('journal-resync-btn'),
  'journal-file-input': element('journal-file-input'),
  'journal-import-drop-zone': element('journal-import-drop-zone'),
  'crypto-monthly-pnl-btn': element('crypto-monthly-pnl-btn'),
  'bybit-demo-balance-adjustment-btn': element('bybit-demo-balance-adjustment-btn'),
  'journal-account-mode': element('journal-account-mode'),
  'journal-actions-status': element('journal-actions-status'),
};
let fetchCount = 0;
let releaseFetch;
const context = {
  console,
  document: { getElementById: (id) => elements[id] || element(id), createElement: (tag) => element(tag) },
  Date: { now: (() => { let n = 0; return () => { n += 1000; return n; }; })() },
  setInterval: () => 11,
  clearInterval: () => {},
  setTimeout: () => 22,
  clearTimeout: () => {},
  fetch: async () => { fetchCount += 1; await new Promise((resolve) => { releaseFetch = resolve; }); return { ok: true, json: async () => ({ ok: true, master_journal_path: '/tmp/Trading Journal.xlsx', resync_timings: { snapshot_build: 1 } }) }; },
};
context.window = context; context.globalThis = context;
vm.createContext(context);
vm.runInContext(source, context, { filename: 'trading_journal_actions.js' });
(async () => {
  const first = listeners['journal-resync-btn:click']();
  const second = listeners['journal-resync-btn:click']();
  await Promise.resolve();
  if (fetchCount !== 1) throw new Error('duplicate click sent ' + fetchCount + ' requests');
  releaseFetch();
  await first;
  await second;
  if (fetchCount !== 1) throw new Error('duplicate click completed with ' + fetchCount + ' requests');
  if (elements['journal-resync-btn'].disabled !== false) throw new Error('resync should re-enable after duplicate-click run');
})();
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True)


def test_trading_journal_actions_resync_excel_lock_sets_retry() -> None:
    node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    harness = r"""
const fs = require('fs'), vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {}, elements = {};
function element(id) { return {id, style:{}, classList:{add(){},remove(){}}, textContent:'', value:'', disabled:false, files:[], focus(){}, click(){}, after(...buttons){for(const b of buttons) elements[b.id]=b;}, addEventListener(type,fn){listeners[this.id+':'+type]=fn;}}; }
for(const id of ['open-journal-btn','import-journal-btn','journal-resync-btn','journal-file-input','journal-import-drop-zone','crypto-monthly-pnl-btn','bybit-demo-balance-adjustment-btn','journal-account-mode','journal-actions-status']) elements[id]=element(id);
let calls=0, payload, deferred=null;
const context={console,document:{getElementById:id=>elements[id]||null,createElement:tag=>element(tag)},Date:{now:()=>1000},setInterval:()=>11,clearInterval(){},setTimeout:()=>22,clearTimeout(){},fetch:async(url)=>{
 if(url!='/api/trading-journal/resync') throw new Error('unrelated action replayed: '+url);
 calls++; if(deferred) return await deferred;
 return {ok:payload.ok===true,json:async()=>payload};
}};
context.window=context;context.globalThis=context;vm.createContext(context);vm.runInContext(source,context);
const assert=(value,message)=>{if(!value) throw new Error(message);};
const click=id=>listeners[id+':click']();
const status=()=>elements['journal-actions-status'].textContent;
const retry=()=>elements['journal-retry-resume-btn'];
const cancel=()=>elements['journal-retry-cancel-btn'];
const controls=disabled=>{for(const id of ['open-journal-btn','import-journal-btn','journal-resync-btn'])assert(elements[id].disabled===disabled,id+' disabled='+disabled);};
(async()=>{
 payload={ok:false,code:'WORKBOOK_IN_USE',owner:'unknown',errors:['workbook_locked'],message:'Trading Journal.xlsx is in use by another process. Retry when it is available.'};
 await click('journal-resync-btn');assert(calls===1,'one initial request');assert(!/excel/i.test(status()),'invented Excel owner');assert(retry().textContent==='Retry','neutral retry');controls(true);
 let resolve;deferred=new Promise(r=>resolve=r);
 const first=click('journal-retry-resume-btn');await click('journal-retry-resume-btn');assert(calls===2,'duplicate retry blocked');assert(retry().disabled,'retry in flight');
 resolve({ok:true,json:async()=>({ok:true,message:'Complete'})});await first;deferred=null;controls(false);assert(retry().style.display==='none','retry cleared after success');
 payload={ok:false,code:'EXCEL_WORKBOOK_OPEN',message:'Close Excel then retry',errors:['workbook_locked']};
 await click('journal-resync-btn');assert(!/excel/i.test(status()),'legacy message owner scrubbed');const before=calls;await click('journal-retry-cancel-btn');assert(calls===before,'cancel cannot POST');controls(false);assert(status()==='Retry canceled.','cancel status');
 for(const code of ['WORKBOOK_ACCESS_DENIED','WORKBOOK_ACCESS_PROBE_FAILED']){
  payload={ok:false,code,errors:['workbook_locked'],retryable:true,message:code==='WORKBOOK_ACCESS_DENIED'?'Workbook access denied.':'Workbook access could not be checked.'};
  await click('journal-resync-btn');assert(status().includes(payload.message),'distinct access message');assert(!/excel/i.test(status()),'no Excel attribution');assert(retry().style.display==='none','nonsharing not retry category');controls(false);
 }
 for(const code of ['MASTER_JOURNAL_SYNC_IN_PROGRESS','TRADING_JOURNAL_RESYNC_IN_PROGRESS']){
  payload={ok:false,code,active_caller:'background_reader',active_elapsed_seconds:12,errors:['workbook_locked']};
  await click('journal-resync-btn');assert(status().includes('background_reader')&&status().includes('12s'),'known own operation');assert(retry().style.display==='none','own operation not external lock');controls(false);
 }
 payload={ok:false,code:'WORKBOOK_IN_USE',retryable:false,errors:['workbook_locked'],message:'The import needs recovery before it can be retried.'};
 await click('journal-resync-btn');assert(status().includes(payload.message),'recovery failure remains visible');
 assert(retry().style.display==='none','server refusal must suppress retry even for a sharing violation');controls(false);
 await click('journal-retry-resume-btn');
 assert(calls===8,'exact explicit request count');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True, timeout=30)

def test_trading_journal_actions_resync_active_sync_message_includes_caller_and_elapsed() -> None:
    node = shutil.which("node")
    assert node, "node is required for JS runtime smoke test"
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {};
function element(id) { return { id, style: {}, classList: { add: () => {}, remove: () => {} }, textContent: '', value: '', disabled: false, files: [], focus: () => {}, click: () => {}, after: () => {}, addEventListener: (type, fn) => { listeners[id + ':' + type] = fn; } }; }
const elements = {
  'open-journal-btn': element('open-journal-btn'),
  'import-journal-btn': element('import-journal-btn'),
  'journal-resync-btn': element('journal-resync-btn'),
  'journal-file-input': element('journal-file-input'),
  'journal-import-drop-zone': element('journal-import-drop-zone'),
  'crypto-monthly-pnl-btn': element('crypto-monthly-pnl-btn'),
  'bybit-demo-balance-adjustment-btn': element('bybit-demo-balance-adjustment-btn'),
  'journal-account-mode': element('journal-account-mode'),
  'journal-actions-status': element('journal-actions-status'),
};
let fetchCount = 0;
const context = {
  console,
  document: { getElementById: (id) => elements[id] || element(id), createElement: (tag) => element(tag) },
  Date: { now: (() => { let n = 0; return () => { n += 1000; return n; }; })() },
  setInterval: () => 11,
  clearInterval: () => {},
  setTimeout: () => 22,
  clearTimeout: () => {},
  fetch: async () => { fetchCount += 1; return { ok: false, json: async () => ({ ok: false, code: 'MASTER_JOURNAL_SYNC_IN_PROGRESS', active_caller: 'manual_import', active_elapsed_seconds: 12.34, message: 'Trading Journal workbook sync is already running.' }) }; },
};
context.window = context; context.globalThis = context;
vm.createContext(context);
vm.runInContext(source, context, { filename: 'trading_journal_actions.js' });
(async () => {
  await listeners['journal-resync-btn:click']();
  const status = elements['journal-actions-status'].textContent;
  if (fetchCount !== 1) throw new Error('expected one fetch, got ' + fetchCount);
  if (!status.includes('Trading Journal sync already running: caller=manual_import, elapsed=12s')) throw new Error('active sync status missing: ' + status);
  if (status.includes('Trading Journal resync failed')) throw new Error('generic failure should not be shown: ' + status);
  if (elements['journal-resync-btn'].disabled !== false) throw new Error('resync should re-enable after active-sync response');
  if (elements['import-journal-btn'].disabled !== false) throw new Error('import should re-enable after active-sync response');
})();
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True)


def test_trading_journal_actions_accepts_mt5_html_without_bybit_mode() -> None:
    service = SERVICE_PATH.read_text(encoding="utf-8")
    actions = ACTIONS_JS_PATH.read_text(encoding="utf-8")
    assert 'accept=".xlsx,.xlsm,.xls,.csv,.html,.htm"' in service
    assert "xlsx|xlsm|xls|csv|html|htm" in actions
    node = shutil.which("node")
    assert node, "node is required for the focused journal-actions harness"
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {};
function element(id) { return { id, style: {}, classList: { add: () => {}, remove: () => {} }, textContent: '', value: '', disabled: false, files: [], focus: () => { throw new Error('Bybit mode must not be requested'); }, click: () => {}, after: () => {}, addEventListener: (type, fn) => { listeners[id + ':' + type] = fn; } }; }
const elements = {
  'open-journal-btn': element('open-journal-btn'),
  'import-journal-btn': element('import-journal-btn'),
  'journal-resync-btn': element('journal-resync-btn'),
  'journal-file-input': element('journal-file-input'),
  'journal-import-drop-zone': element('journal-import-drop-zone'),
  'crypto-monthly-pnl-btn': element('crypto-monthly-pnl-btn'),
  'bybit-demo-balance-adjustment-btn': element('bybit-demo-balance-adjustment-btn'),
  'journal-account-mode': element('journal-account-mode'),
  'journal-actions-status': element('journal-actions-status'),
};
elements['journal-account-mode'].value = 'live';
const file = { name: 'statement.html', slice: () => ({ text: async () => { throw new Error('HTML must not be inspected as Bybit CSV'); } }) };
class FormData { constructor() { this.values = {}; } append(key, value) { this.values[key] = value; } }
let importCalls = 0;
let posted = null;
const context = {
  console, FormData,
  document: { getElementById: (id) => elements[id] || element(id), createElement: (tag) => element(tag) },
  Date: { now: () => 1000 },
  setInterval: () => 1, clearInterval: () => {}, setTimeout: () => 2, clearTimeout: () => {},
  fetch: async (url, options = {}) => {
    if (url !== '/api/trading-journal/import-file') throw new Error('unexpected URL ' + url);
    importCalls += 1; posted = options.body.values;
    return { ok: true, json: async () => ({ ok: true, message: 'Import complete.', rows_parsed: 1, rows_upserted: 1, warnings: [], missing_row_ids: [], master_journal_path: 'Trading Journal.xlsx' }) };
  },
};
context.window = context; context.globalThis = context;
vm.createContext(context);
vm.runInContext(source, context, { filename: 'trading_journal_actions.js' });
(async () => {
  await listeners['journal-import-drop-zone:drop']({ preventDefault: () => {}, dataTransfer: { files: [file] } });
  if (importCalls !== 1) throw new Error('expected one import request, got ' + importCalls);
  if (posted.file !== file) throw new Error('HTML file missing from request');
  if (Object.prototype.hasOwnProperty.call(posted, 'account_mode')) throw new Error('Bybit account mode leaked into MT5 import');
  if (!elements['journal-actions-status'].textContent.includes('Import complete.')) throw new Error('successful MT5 import status missing');
})();
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True)


def test_trading_journal_actions_displays_mt5_recovery_separately_from_warnings() -> None:
    node = shutil.which("node")
    assert node, "node is required for the focused journal-actions harness"
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {};
function element(id) { return { id, style: {}, classList: { add: () => {}, remove: () => {} }, textContent: '', value: '', disabled: false, files: [], focus: () => {}, click: () => {}, after: () => {}, addEventListener: (type, fn) => { listeners[id + ':' + type] = fn; } }; }
const elements = {
  'open-journal-btn': element('open-journal-btn'), 'import-journal-btn': element('import-journal-btn'),
  'journal-resync-btn': element('journal-resync-btn'), 'journal-file-input': element('journal-file-input'),
  'journal-import-drop-zone': element('journal-import-drop-zone'), 'crypto-monthly-pnl-btn': element('crypto-monthly-pnl-btn'),
  'bybit-demo-balance-adjustment-btn': element('bybit-demo-balance-adjustment-btn'), 'journal-account-mode': element('journal-account-mode'),
  'journal-actions-status': element('journal-actions-status'),
};
const file = { name: 'synthetic.html', slice: () => ({ text: async () => '' }) };
class FormData { append() {} }
const context = {
  console, FormData, document: { getElementById: (id) => elements[id] || element(id), createElement: (tag) => element(tag) },
  Date: { now: () => 1000 }, setInterval: () => 1, clearInterval: () => {}, setTimeout: () => 2, clearTimeout: () => {},
  fetch: async () => ({ ok: true, json: async () => ({ ok: true, message: 'Import complete.', rows_parsed: 2, rows_upserted: 2,
    informational_messages: ['Imported 2 closed trades from the report\'s Deals section. Recovered 1 summary row affected by formatting.'],
    warnings: ['unresolved_position_summary:9001:EURJPY:no_position_or_opening_order_link'], missing_row_ids: [] }) }),
};
context.window = context; context.globalThis = context;
vm.createContext(context); vm.runInContext(source, context, { filename: 'trading_journal_actions.js' });
(async () => {
  await listeners['journal-import-drop-zone:drop']({ preventDefault: () => {}, dataTransfer: { files: [file] } });
  const status = elements['journal-actions-status'].textContent;
  const info = status.indexOf('Imported 2 closed trades');
  const warningHeading = status.indexOf('Warnings:');
  const warning = status.indexOf('unresolved_position_summary:9001:EURJPY:no_position_or_opening_order_link');
  if (info < 0) throw new Error('recovery information missing');
  if (warningHeading < 0 || warning < warningHeading) throw new Error('unresolved record was not retained under Warnings');
  if (info > warningHeading) throw new Error('recovery information was placed inside Warnings');
})();
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True, timeout=30)


def test_pepperstone_html_upload_has_no_currency_selector_or_prompt() -> None:
    service = SERVICE_PATH.read_text(encoding="utf-8")
    actions = ACTIONS_JS_PATH.read_text(encoding="utf-8")
    assert 'id="journal-statement-currency"' not in service
    assert 'statement_currency' not in actions
    assert 'requires_statement_currency' not in actions
    node = shutil.which("node")
    assert node, "node is required for the focused journal-actions harness"
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {};
function element(id) { return { id, style: {}, classList: { add: () => {}, remove: () => {} }, textContent: '', value: '', disabled: false, files: [], focusCount: 0, focus() { this.focusCount += 1; }, click: () => {}, after: () => {}, addEventListener: (type, fn) => { listeners[id + ':' + type] = fn; } }; }
const elements = {
  'open-journal-btn': element('open-journal-btn'), 'import-journal-btn': element('import-journal-btn'),
  'journal-resync-btn': element('journal-resync-btn'), 'journal-file-input': element('journal-file-input'),
  'journal-import-drop-zone': element('journal-import-drop-zone'), 'crypto-monthly-pnl-btn': element('crypto-monthly-pnl-btn'),
   'bybit-demo-balance-adjustment-btn': element('bybit-demo-balance-adjustment-btn'), 'journal-account-mode': element('journal-account-mode'),
   'journal-actions-status': element('journal-actions-status'),
};
const file = { name: 'statement.html', slice: () => ({ text: async () => { throw new Error('HTML must not be read as CSV'); } }) };
class FormData { constructor() { this.values = {}; } append(key, value) { this.values[key] = value; } }
let calls = 0; let posted = null;
const context = {
  console, FormData, document: { getElementById: (id) => elements[id] || element(id), createElement: (tag) => element(tag) },
  Date: { now: () => 1000 }, setInterval: () => 1, clearInterval: () => {}, setTimeout: () => 2, clearTimeout: () => {},
  fetch: async (url, options = {}) => {
    if (url !== '/api/trading-journal/import-file') throw new Error('unexpected URL ' + url);
    calls += 1; posted = options.body.values;
    return { ok: true, json: async () => ({ ok: true, message: 'Import complete.', rows_parsed: 1, rows_upserted: 1, warnings: [], missing_row_ids: [] }) };
  },
};
context.window = context; context.globalThis = context;
vm.createContext(context); vm.runInContext(source, context, { filename: 'trading_journal_actions.js' });
(async () => {
  await listeners['journal-import-drop-zone:drop']({ preventDefault: () => {}, dataTransfer: { files: [file] } });
   if (calls !== 1) throw new Error('HTML upload must make exactly one request');
   if (Object.prototype.hasOwnProperty.call(posted, 'statement_currency')) throw new Error('currency override must not be sent');
   if (!elements['journal-actions-status'].textContent.includes('Import complete.')) throw new Error('successful HTML import status missing');
})();
"""
    subprocess.run([node, "-e", harness, str(ACTIONS_JS_PATH)], check=True)
