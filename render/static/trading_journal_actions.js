(() => {
  const openBtn = document.getElementById('open-journal-btn');
  const importBtn = document.getElementById('import-journal-btn');
  const resyncBtn = document.getElementById('journal-resync-btn');
  const fileInput = document.getElementById('journal-file-input');
  const dropZone = document.getElementById('journal-import-drop-zone');
  const cryptoMonthlyBtn = document.getElementById('crypto-monthly-pnl-btn');
  const bybitDemoBalanceAdjustmentBtn = document.getElementById('bybit-demo-balance-adjustment-btn');
  const accountModeSelect = document.getElementById('journal-account-mode');
  const status = document.getElementById('journal-actions-status');
  const BYBIT_AMBIGUITY_MSG = 'Select Demo or Live in Bybit CSV account, then import this file again.';
  const IMPORT_WATCHDOG_MS = 15000;
  const EQUITY_DATA_CHANNEL_NAME = 'trading-journal-equity-data';
  let equityDataChannel = null;
  try {
    if (typeof window.BroadcastChannel === 'function') {
      equityDataChannel = new window.BroadcastChannel(EQUITY_DATA_CHANNEL_NAME);
    }
  } catch {}
  const formatElapsed = (ms) => {
    const total = Math.max(0, Math.floor(ms / 1000));
    const minutes = String(Math.floor(total / 60)).padStart(2, '0');
    const seconds = String(total % 60).padStart(2, '0');
    return `${minutes}:${seconds}`;
  };
  const pendingRetry = { kind: '', run: null };
  let retryInFlight = false;
  let importInFlight = false;
  let resyncInFlight = false;
  const makeFallbackButton = () => ({ id: '', textContent: '', style: { display: 'none' }, disabled: false, addEventListener: () => {} });
  const resumeBtn = typeof document?.createElement === 'function' ? document.createElement('button') : makeFallbackButton();
  const cancelBtn = typeof document?.createElement === 'function' ? document.createElement('button') : makeFallbackButton();
  resumeBtn.id = 'journal-retry-resume-btn'; resumeBtn.textContent = 'Retry'; resumeBtn.style.display = 'none';
  cancelBtn.id = 'journal-retry-cancel-btn'; cancelBtn.textContent = 'Cancel'; cancelBtn.style.display = 'none';
  const hasRetryControls = Boolean(status && typeof status.after === 'function');
  if (status && typeof status.after !== 'function') status.after = () => {};
  if (status) status.after(resumeBtn, cancelBtn);

  const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  const setStatus = (msg, err = false) => {
    if (!status) return;
    status.textContent = msg || '';
    status.style.color = err ? '#fca5a5' : '#94a3b8';
  };
  const setStatusHtml = (html, err = false) => {
    if (!status) return;
    status.innerHTML = html || '';
    status.style.color = err ? '#fca5a5' : '#94a3b8';
  };
  const notifyEquityDataChanged = (reason) => {
    const detail = { reason: String(reason || 'journal-update') };
    if (
      typeof window.dispatchEvent !== 'function'
      || typeof window.CustomEvent !== 'function'
    ) {
      // The cross-tab notification below remains available without CustomEvent.
    } else {
      window.dispatchEvent(new window.CustomEvent(
        'trading-journal:data-changed',
        { detail },
      ));
    }
    try { equityDataChannel?.postMessage(detail); } catch {}
  };
  const isExplicitAccountMode = (value) => value === 'demo' || value === 'live';
  const isExcelLockPayload = (payload) => {
    if (payload?.retryable === false) return false;
    if (['WORKBOOK_ACCESS_DENIED', 'WORKBOOK_ACCESS_PROBE_FAILED', 'MASTER_JOURNAL_SYNC_IN_PROGRESS', 'TRADING_JOURNAL_RESYNC_IN_PROGRESS'].includes(payload?.code)) return false;
    if (['EXCEL_WORKBOOK_OPEN', 'WORKBOOK_IN_USE'].includes(payload?.code)) return true;
    const errs = Array.isArray(payload?.errors) ? payload.errors.map((e) => String(e)) : [];
    return errs.includes('workbook_locked') || errs.includes('excel_open');
  };
  const workbookBusyMessage = (payload) => {
    const message = String(payload?.message || '').trim();
    // Legacy codes/markers/messages identify a retry category, never an owner.
    return message && !/\bexcel\b/i.test(message) ? message : 'Trading Journal.xlsx is in use by another process. Retry when it is available.';
  };
  const clearPendingRetry = () => { pendingRetry.kind = ''; pendingRetry.run = null; retryInFlight = false; resumeBtn.disabled = false; resumeBtn.style.display = 'none'; cancelBtn.style.display = 'none'; if (openBtn) openBtn.disabled = false; if (importBtn) importBtn.disabled = false; if (resyncBtn) resyncBtn.disabled = false; if (cryptoMonthlyBtn) cryptoMonthlyBtn.disabled = false; if (bybitDemoBalanceAdjustmentBtn) bybitDemoBalanceAdjustmentBtn.disabled = false; if (fileInput) fileInput.value = ''; };
  const setPendingRetry = (kind, fn) => { pendingRetry.kind = kind; pendingRetry.run = fn; resumeBtn.style.display = ''; cancelBtn.style.display = ''; if (openBtn) openBtn.disabled = true; if (importBtn) importBtn.disabled = true; if (resyncBtn) resyncBtn.disabled = true; };
  resumeBtn.addEventListener('click', async () => {
    if (!pendingRetry.run || retryInFlight) return;
    retryInFlight = true;
    resumeBtn.disabled = true;
    try { await pendingRetry.run(); } finally { retryInFlight = false; resumeBtn.disabled = false; }
  });
  cancelBtn.addEventListener('click', () => { clearPendingRetry(); setStatus('Retry canceled.'); });
  const formatImportError = (payload, fallback) => {
    const base = String(payload?.detail || payload?.message || fallback || 'Import failed.').trim();
    const parts = [base];
    if (Array.isArray(payload?.errors) && payload.errors.length) {
      parts.push(`Errors: ${payload.errors.map((v) => String(v)).join(', ')}`);
    }
    if (Array.isArray(payload?.missing_row_ids) && payload.missing_row_ids.length) {
      parts.push(`Missing Row IDs: ${payload.missing_row_ids.map((v) => String(v)).join(', ')}`);
    }
    if (payload?.import_timings && typeof payload.import_timings === 'object') {
      const timingText = Object.entries(payload.import_timings).map(([k, v]) => `${k}=${v}s`).join(', ');
      if (timingText) parts.push(`Timings: ${timingText}`);
    }
    return parts.join('\n');
  };
  const isBybitCsvFileName = (name) => String(name || '').trim().toLowerCase().endsWith('.csv');
  const isLikelyBybitHistoryCsv = async (file) => {
    if (!file || !isBybitCsvFileName(file.name)) return false;
    const head = await file.slice(0, 16384).text();
    const normalized = String(head || '').toLowerCase();
    const markers = [
      'contracts', 'order no.', 'direction', 'order type', 'filled qty', 'filled price', 'order price',
      'filled type', 'trading fee rate', 'fees paid', 'transaction time', 'final balance',
    ];
    const hasTxId = normalized.includes('trasaction id') || normalized.includes('transaction id');
    return markers.every((m) => normalized.includes(m)) && hasTxId;
  };

  openBtn?.addEventListener('click', async () => {
    openBtn.disabled = true;
    setStatus('Opening Trading Journal...');
    try {
      const res = await fetch('/api/trading-journal/open-master-journal', { method: 'POST', headers: { Accept: 'application/json' } });
      const payload = await res.json().catch(() => ({}));
      if (!res.ok || payload.ok !== true) throw new Error(payload.detail || payload.message || 'Failed to open workbook.');
      setStatus(`Opened: ${payload.master_journal_path || 'Trading Journal.xlsx'}`);
    } catch (err) { setStatus(err?.message || String(err), true); }
    finally { openBtn.disabled = false; }
  });

  importBtn?.addEventListener('click', () => fileInput?.click());
  const runImport = async (file, fixedAccountMode = null, replacementConfirmation = null) => {
    if (!file || importInFlight) return;
    importInFlight = true;
    if (openBtn) openBtn.disabled = true; if (importBtn) importBtn.disabled = true; if (resyncBtn) resyncBtn.disabled = true;
    if (dropZone) dropZone.classList.remove('drag-over');
    const importStartedAt = Date.now();
    let attemptActive = true;
    let watchdog = null;
    let elapsedTimer = null;
    let statusPoll = null;
    const stopImportProgress = () => {
      attemptActive = false;
      if (elapsedTimer && typeof window.clearInterval === 'function') { window.clearInterval(elapsedTimer); elapsedTimer = null; }
      if (statusPoll && typeof window.clearInterval === 'function') { window.clearInterval(statusPoll); statusPoll = null; }
      if (watchdog) { window.clearTimeout(watchdog); watchdog = null; }
    };
    const updateImportTimer = () => {
      if (attemptActive) setStatus(`Importing... elapsed ${formatElapsed(Date.now() - importStartedAt)}`);
    };
    const pollImportStatus = async () => {
      try {
        const res = await fetch('/api/trading-journal/import/status', { headers: { Accept: 'application/json' }, cache: 'no-store' });
        const payload = await res.json().catch(() => ({}));
        if (!attemptActive) return;
        if (payload?.running && payload?.stage) {
          setStatus(`Importing... ${payload.stage} elapsed ${formatElapsed((payload.elapsed_seconds || 0) * 1000)}`);
        }
      } catch (_err) {}
    };
    const showDemoResult = (message, payload, error = false) => {
      setStatusHtml(`<div>${escapeHtml(message)}</div><details><summary>Technical details</summary><pre>${escapeHtml(JSON.stringify(payload, null, 2))}</pre></details>`, error);
    };
    updateImportTimer();
    try {
      statusPoll = typeof window.setInterval === 'function' ? window.setInterval(pollImportStatus, 2000) : null;
      elapsedTimer = typeof window.setInterval === 'function' ? window.setInterval(updateImportTimer, 1000) : null;
      watchdog = window.setTimeout(() => {
        if (attemptActive) setStatus(`Import is still running longer than expected. Waiting for backend result... elapsed ${formatElapsed(Date.now() - importStartedAt)}`, true);
      }, IMPORT_WATCHDOG_MS);
      const explicitMode = String((fixedAccountMode ?? accountModeSelect?.value) || '').trim().toLowerCase();
      const bybitLikely = await isLikelyBybitHistoryCsv(file);
      if (bybitLikely && !isExplicitAccountMode(explicitMode)) {
        stopImportProgress();
        setStatus(BYBIT_AMBIGUITY_MSG, true);
        accountModeSelect?.focus?.();
        fileInput.value = '';
        return;
      }
      const form = new FormData(); form.append('file', file);
      if (bybitLikely && isExplicitAccountMode(explicitMode)) form.append('account_mode', explicitMode);
      if (replacementConfirmation) form.set('replacement_confirmation', replacementConfirmation);
      const postFile = () => fetch('/api/trading-journal/import-file', { method: 'POST', body: form });
      let res = await postFile();
      let payload = await res.json().catch(() => ({}));
      if (payload.code === 'CONFIRM_DEMO_REPLACEMENT' && payload.confirmation) {
        if (!window.confirm(payload.message)) {
          clearPendingRetry();
          setStatus('Demo rollover cancelled.');
          return;
        }
        replacementConfirmation = payload.confirmation;
        form.set('replacement_confirmation', replacementConfirmation);
        res = await postFile();
        payload = await res.json().catch(() => ({}));
      }
      if (payload?.requires_account_mode || (Array.isArray(payload?.errors) && payload.errors.includes('ambiguous_bybit_account'))) {
        stopImportProgress();
        setStatus(BYBIT_AMBIGUITY_MSG, true);
        accountModeSelect?.focus?.();
        return;
      }
      if (payload.code === 'TRADING_JOURNAL_IMPORT_IN_PROGRESS' || isActiveSyncPayload(payload)) {
        stopImportProgress();
        setStatus(payload.code === 'TRADING_JOURNAL_IMPORT_IN_PROGRESS'
          ? 'Another statement import is running. Retry when it finishes.'
          : formatImportSyncBusyMessage(payload), true);
        setPendingRetry('import', () => runImport(file, explicitMode, replacementConfirmation));
        return;
      }
      if (isExcelLockPayload(payload)) {
        stopImportProgress();
        setStatus(`Import failed: ${workbookBusyMessage(payload)}`, true);
        setPendingRetry('import', () => runImport(file, explicitMode, replacementConfirmation));
        return;
      }
      if (!res.ok || payload.ok !== true) {
        stopImportProgress();
        if (bybitLikely && explicitMode === 'demo') {
          const message = payload.rollback_restored
            ? 'Bybit Demo import rolled back. Retry after resolving the workbook error.'
            : 'Bybit Demo import failed. Review the details before retrying.';
          showDemoResult(message, payload, true);
          return;
        }
        throw new Error(formatImportError(payload, 'Import failed.'));
      }
      stopImportProgress();
      const warnings = payload.warnings || [];
      const informationalMessages = Array.isArray(payload.informational_messages) ? payload.informational_messages : [];
      const inferred = payload.pnl_inferred_count ?? 0;
      const unresolved = payload.pnl_unresolved_count ?? 0;
      if (bybitLikely && explicitMode === 'demo') {
        const checked = Number(payload.verified_row_ids_count || 0);
        const message = payload.duplicate_noop_fast_path_used
          ? (payload.message || 'Bybit Demo trades already verified.')
          : `Bybit Demo import complete. ${checked} trades verified.`;
        showDemoResult([message, ...warnings, ...informationalMessages].join(' '), payload);
      } else setStatus(`${payload.message || 'Import complete.'}${informationalMessages.length ? `\n${informationalMessages.join('\n')}` : ''}\nRows parsed: ${payload.rows_parsed ?? 0}\nRows upserted: ${payload.rows_upserted ?? 0}\nP/L inferred: ${inferred}\nP/L unresolved: ${unresolved}\nWorkbook: ${payload.master_journal_path || ''}\nMissing Row IDs: ${(payload.missing_row_ids || []).join(', ') || 'none'}${warnings.length ? `\nWarnings:\n- ${warnings.join('\n- ')}` : ''}`);
      notifyEquityDataChanged('import');
      clearPendingRetry();
    } catch (err) {
      stopImportProgress();
      setStatus(err?.message || String(err), true);
      clearPendingRetry();
    } finally {
      stopImportProgress();
      importInFlight = false;
      if (openBtn) openBtn.disabled = Boolean(pendingRetry.run);
      if (importBtn) importBtn.disabled = Boolean(pendingRetry.run);
      if (resyncBtn) resyncBtn.disabled = Boolean(pendingRetry.run);
      if (cryptoMonthlyBtn) cryptoMonthlyBtn.disabled = Boolean(pendingRetry.run);
      if (bybitDemoBalanceAdjustmentBtn) bybitDemoBalanceAdjustmentBtn.disabled = Boolean(pendingRetry.run);
      if (!pendingRetry.run && fileInput) fileInput.value = '';
    }
  };
  const formatTimings = (value) => {
    if (!value || typeof value !== 'object') return '';
    const text = Object.entries(value).map(([k, v]) => `${k}=${v}s`).join(', ');
    return text ? `\nTimings: ${text}` : '';
  };

  const isActiveSyncPayload = (payload) => payload && (payload.code === 'MASTER_JOURNAL_SYNC_IN_PROGRESS' || payload.code === 'TRADING_JOURNAL_RESYNC_IN_PROGRESS');

  const formatImportSyncBusyMessage = (payload) => {
    const caller = String(payload?.active_caller || '').trim();
    const owner = caller ? caller.split(/[_\s-]+/).filter(Boolean).map((part) => `${part[0].toUpperCase()}${part.slice(1)}`).join(' ') : '';
    const elapsedRaw = payload?.active_elapsed_seconds;
    const elapsedValue = Number(elapsedRaw);
    const elapsed = elapsedRaw !== null && elapsedRaw !== undefined && Number.isFinite(elapsedValue) && elapsedValue >= 0
      ? ` (${elapsedValue.toFixed(elapsedValue >= 10 ? 0 : 1)}s)`
      : '';
    return owner
      ? `Import paused: Trading Journal sync is busy (${owner})${elapsed}. Retry when it clears.`
      : 'Import paused: Trading Journal sync is busy. Retry when it clears.';
  };

  const formatActiveSyncMessage = (payload) => {
    const caller = String(payload?.active_caller || payload?.sync_caller || 'unknown');
    const elapsedRaw = Number(payload?.active_elapsed_seconds);
    const elapsed = Number.isFinite(elapsedRaw) ? elapsedRaw.toFixed(elapsedRaw >= 10 ? 0 : 1) : '0';
    return `Trading Journal sync already running: caller=${caller}, elapsed=${elapsed}s`;
  };

  const runResync = async () => {
    if (resyncInFlight) return;
    resyncInFlight = true;
    if (resyncBtn) resyncBtn.disabled = true;
    if (importBtn) importBtn.disabled = true;
    setStatus('Resyncing Trading Journal... elapsed 00:00');
    const started = Date.now();
    const elapsedTimer = typeof window.setInterval === 'function' ? window.setInterval(() => {
      setStatus(`Resyncing Trading Journal... elapsed ${formatElapsed(Date.now() - started)}`);
    }, 1000) : null;
    try {
      const res = await fetch('/api/trading-journal/resync', { method: 'POST', headers: { Accept: 'application/json' } });
      const payload = await res.json().catch(() => ({}));
      if (isExcelLockPayload(payload)) {
        setStatus(workbookBusyMessage(payload), true);
        setPendingRetry('resync', runResync);
        return;
      }
      if (isActiveSyncPayload(payload)) throw new Error(formatActiveSyncMessage(payload));
      if (!res.ok || payload.ok !== true) throw new Error(payload.message || payload.error || payload.detail || 'Trading Journal resync failed.');
      const diagnostics = payload.master_journal_diagnostics || payload.diagnostics || {};
      const stageTimings = diagnostics.workbook_sync_substage_timings || payload.resync_timings || {};
      const missingOpenTimes = payload.calendar_missing_open_time_row_ids
        || payload.fast_verification?.diagnostics?.calendar_missing_open_time_row_ids || [];
      const calendarWarning = missingOpenTimes.length
        ? `\nP&L Calendar skipped these Row IDs because Open Time is missing or invalid: ${missingOpenTimes.join(', ')}`
        : '';
      setStatus(`Resync complete.\nWorkbook: ${payload.master_journal_path || ''}${formatTimings(stageTimings)}${calendarWarning}`);
      notifyEquityDataChanged('resync');
      clearPendingRetry();
    } catch (err) {
      setStatus(err?.message || String(err), true);
      clearPendingRetry();
    } finally {
      if (elapsedTimer && typeof window.clearInterval === 'function') window.clearInterval(elapsedTimer);
      resyncInFlight = false;
      if (resyncBtn) resyncBtn.disabled = Boolean(pendingRetry.run);
      if (importBtn) importBtn.disabled = Boolean(pendingRetry.run);
    }
  };
  resyncBtn?.addEventListener('click', runResync);

  const isAcceptedImportFile = (file) => /\.(xlsx|xlsm|xls|csv|html|htm)$/i.test(String(file?.name || ''));
  dropZone?.addEventListener('click', () => fileInput?.click());
  dropZone?.addEventListener('dragover', (event) => {
    event.preventDefault();
    dropZone.classList.add('drag-over');
  });
  dropZone?.addEventListener('dragleave', () => dropZone.classList.remove('drag-over'));
  dropZone?.addEventListener('drop', async (event) => {
    event.preventDefault();
    dropZone.classList.remove('drag-over');
    if (pendingRetry.run || importInFlight) {
      setStatus(pendingRetry.run ? 'Cancel the pending retry before choosing another file.' : 'Wait for the current import to finish before choosing another file.', true);
      return;
    }
    const file = event.dataTransfer?.files && event.dataTransfer.files[0];
    if (!file) return;
    if (!isAcceptedImportFile(file)) { setStatus('Unsupported file type. Drop .xlsx, .xlsm, .xls, .csv, .html, or .htm.', true); return; }
    const capturedMode = String(accountModeSelect?.value || '').trim().toLowerCase();
    await runImport(file, capturedMode);
  });
  fileInput?.addEventListener('change', async () => {
    if (pendingRetry.run || importInFlight) {
      setStatus(pendingRetry.run ? 'Cancel the pending retry before choosing another file.' : 'Wait for the current import to finish before choosing another file.', true);
      fileInput.value = '';
      return;
    }
    const file = fileInput.files && fileInput.files[0];
    const capturedMode = String(accountModeSelect?.value || '').trim().toLowerCase();
    await runImport(file, capturedMode);
  });
  accountModeSelect?.addEventListener('change', () => {
    const explicitMode = String(accountModeSelect?.value || '').trim().toLowerCase();
    const text = String(status?.textContent || '');
    if (text.includes('Select Demo or Live in Bybit CSV account')) {
      setStatus(isExplicitAccountMode(explicitMode) ? 'Account mode selected. Re-import the file to continue.' : '');
    }
  });

  const formatList = (value) => Array.isArray(value) && value.length ? value.map((v) => String(v)).join(', ') : '—';
  const renderCryptoMonthlyDiagnostics = (payload, err = false) => {
    const rawJson = JSON.stringify(payload || {}, null, 2);
    const rows = [
      ['Message', payload?.message || ''],
      ['Target months', formatList(payload?.target_months)],
      ['Inserted months', formatList(payload?.inserted_months)],
      ['Synced existing months', formatList(payload?.synced_existing_months)],
      ['Skipped existing months', formatList(payload?.skipped_existing_months)],
      ['Rows inserted', payload?.rows_inserted ?? 0],
      ['Verified Row IDs', formatList(payload?.verified_row_ids)],
      ['Missing workbook months', formatList(payload?.missing_workbook_months)],
      ['State months', formatList(payload?.state_months)],
      ['Workbook months', formatList(payload?.workbook_months)],
      ['Current month', payload?.current_month || ''],
      ['Last completed month', payload?.last_completed_month || ''],
      ['Now Brisbane', payload?.now_brisbane || ''],
      ['Code version', payload?.code_version || payload?.app_commit || ''],
      ['Workbook', payload?.master_journal_path || ''],
      ['Ignored invalid workbook anchors', Array.isArray(payload?.ignored_invalid_workbook_anchors) ? String(payload.ignored_invalid_workbook_anchors.length) : '0'],
    ];
    const body = rows.map(([label, value]) => `<div><strong>${escapeHtml(label)}:</strong> ${escapeHtml(value)}</div>`).join('');
    setStatusHtml(`<div>${escapeHtml(payload?.message || 'Crypto monthly P&L update failed.')}</div><details class="crypto-monthly-pnl-diagnostics"><summary>Crypto Monthly P&amp;L diagnostics / raw JSON</summary>${body}<pre>${escapeHtml(rawJson)}</pre></details>`, err);
  };
  const runCryptoMonthly = async () => {
    if (cryptoMonthlyBtn) cryptoMonthlyBtn.disabled = true;
    setStatus('Checking crypto monthly P&L...');
    try {
      const res = await fetch('/api/trading-journal/crypto-monthly-pnl', { method: 'POST', headers: { Accept: 'application/json' } });
      const payload = await res.json().catch(() => ({}));
      if (isExcelLockPayload(payload)) {
        renderCryptoMonthlyDiagnostics(payload, true);
        setPendingRetry('crypto', runCryptoMonthly);
        return;
      }
      renderCryptoMonthlyDiagnostics(payload, !res.ok || payload.ok !== true);
      if (!res.ok || payload.ok !== true) return;
      notifyEquityDataChanged('crypto-monthly-pnl');
      clearPendingRetry();
    } catch (err) { setStatus(err?.message || String(err), true); }
    finally { if (cryptoMonthlyBtn) cryptoMonthlyBtn.disabled = Boolean(pendingRetry.run); }
  };
  cryptoMonthlyBtn?.addEventListener('click', runCryptoMonthly);

  const runBybitAdjust = async (amount, reason) => {
    if (bybitDemoBalanceAdjustmentBtn) bybitDemoBalanceAdjustmentBtn.disabled = true;
    setStatus('Applying Bybit Demo balance adjustment...');
    try {
      const res = await fetch('/api/trading-journal/bybit-demo/balance-adjustment', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ amount, reason }),
      });
      const payload = await res.json().catch(() => ({}));
      if (isExcelLockPayload(payload)) {
        if (!hasRetryControls) {
          setStatus(workbookBusyMessage(payload), true);
          return;
        }
        setStatus(workbookBusyMessage(payload), true);
        setPendingRetry('bybit_demo_adjustment', () => runBybitAdjust(amount, reason));
        return;
      }
      if (!res.ok || payload.ok !== true) {
        const errors = Array.isArray(payload?.errors) && payload.errors.length ? `\nErrors: ${payload.errors.join(', ')}` : '';
        throw new Error(String(payload?.detail || payload?.message || 'Bybit Demo balance adjustment failed.') + errors);
      }
      setStatus(`Success. Previous balance: ${payload.previous_balance} ${payload.currency || 'USDT'}\nAdjustment: ${payload.adjustment_amount} ${payload.currency || 'USDT'}\nNew balance: ${payload.new_balance} ${payload.currency || 'USDT'}\nRow ID: ${payload.row_id || ''}\nWorkbook: ${payload.master_journal_path || ''}`);
      notifyEquityDataChanged('bybit-demo-balance-adjustment');
      clearPendingRetry();
    } catch (err) {
      setStatus(err?.message || String(err), true);
    } finally {
      if (bybitDemoBalanceAdjustmentBtn) bybitDemoBalanceAdjustmentBtn.disabled = Boolean(pendingRetry.run);
    }
  };
  bybitDemoBalanceAdjustmentBtn?.addEventListener('click', async () => {
    const raw = window.prompt('Enter Bybit Demo journal balance adjustment in USDT. Use negative to reduce balance. This is journal-only and does not change Bybit.');
    if (raw === null) return;
    const text = String(raw || '').trim();
    if (!text) { setStatus('Amount is required.', true); return; }
    const amount = Number(text);
    if (!Number.isFinite(amount) || amount === 0) { setStatus('Enter a finite non-zero number.', true); return; }
    const reasonRaw = window.prompt('Optional reason/note for this journal-only adjustment:', '');
    const reason = reasonRaw === null ? '' : String(reasonRaw || '').trim();
    await runBybitAdjust(amount, reason);
  });

  if (typeof window.addEventListener === 'function') {
    window.addEventListener('beforeunload', () => {
      try { equityDataChannel?.close(); } catch {}
    });
  }

})();;
