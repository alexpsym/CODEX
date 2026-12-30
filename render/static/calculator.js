(function () {
  const TIMEFRAMES = [['','None'], ['1m','1MIN'], ['5m','5MIN'], ['15m','15MIN'], ['30m','30MIN'], ['1h','1H'], ['4h','4H'], ['1d','DAILY'], ['1w','WEEKLY'], ['1mo','MONTHLY']];
  const state = {
    localExpiryAvailable: false,
    account: 'live',
    asset: 'crypto',
    broker: 'bybit',
    fx_broker: 'oanda',
    pepperstone_account_type: 'razor',
    resolvedVenue: 'Bybit',
    side: 'buy',
    order_type: 'market',
    risk_mode: 'percent',
    fx_risk_mode: 'percent',
    timeframe: '',
    webhook_mode: 'no',
    test_mode: 'no',
    setup: '',
    pattern: '',
    ema: '',
    vwap: '',
    aths_atls: '',
    round_number: '',
    quote: null,
    resolvedSymbol: '',
    pendingWebhookId: '',
    pendingWebhookDeleteUrl: '',
    chartTickOverrides: Object.create(null),
    activeChartTickSymbol: '',
    quoteStatus: 'idle',
    hasCalculatedOnce: false,
    quoteRequestSeq: 0,
    quoteController: null,
    webhookCapability: null,
    quotePrewarmStatus: null,
    quotePrewarmPromise: null,
    quotePrewarmContext: null,
    pepperstoneSetPayload: null,
    trendlinePlansAvailable: false,
    trendlinePlans: [],
    trendlineEditId: '',
    trendlineRiskEdit: null,
    trendlineMutationPending: false,
    trendlineListLoading: false,
    trendlineListRequestSeq: 0,
    trendlineMonitorPending: false,
    trendlineMonitorStatus: {running:false},
  };

  const $ = (id) => document.getElementById(id);
  const traderHandoffAvailable = document.currentScript?.dataset.traderHandoff === '1';
  const pepperstonePresetsFolder = document.currentScript?.dataset.pepperstonePresets || '';
  const razorEstimateEnabled=()=>isPepperstoneFx() && state.pepperstone_account_type==='razor';
  const escapeHtml = (value) => String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
  const errorEl = $('calc-error');
  const errorDebugEl = $('calc-error-debug');
  const okEl = $('calc-success');
  const resultEl = $('calc-results');
  const requestSummaryEl = $('calc-request-summary');
  const canonicalEl = $('calc-canonical-symbol');
  const journalEl = $('calc-journal-summary');
  const specsEl = $('calc-instrument-specs');
  const riskToggleWrap = $('risk-toggle-wrap');
  const brokerToggleWrap = $('broker-toggle-wrap');
  const pepperstoneRiskPreflightEl = $('calc-pepperstone-risk-preflight');
  const webhookPanel = $('calc-webhook-panel');
  const webhookUrlEl = $('calc-webhook-url');
  const webhookJsonEl = $('calc-webhook-json');
  const webhookCopyBtn = $('calc-webhook-copy');
  const webhookCopyUrlBtn = $('calc-webhook-copy-url');
  const submitBtn = $('calc-submit');
  const pngBtn = $('calc-download-png');
  const pngStatus = $('calc-png-status');
  let pngJob = null;
  const pepperstoneSetBtn = $('calc-pepperstone-set');
  const quoteStatusEl = $('calc-quote-status');
  const webhookStatusEl = $('calc-webhook-status');
  const SUBMIT_LABEL = 'Submit Order';
  const SUBMITTING_LABEL = 'Submitting...';
  let expirySubmissionLocked = false;
  let submitInFlight = false;
  let submitStateResetTimer = null;

  let symbolTimer = null;
  let walletPrewarmInterval = null;
  let resolveController = null;
  let resolveInFlight = null;
  let journalController = null;
  let specsController = null;
  const SPECS_HIDDEN_FIELDS = new Set([
    'contractType',
    'fundingHistory.fundingRate',
    'fundingHistory.fundingRateTimestamp',
    'indexPrice',
    'leverageFilter',
    'lotSizeFilter',
    'markPrice',
    'priceFilter',
    'query',
    'baseCoin',
    'quoteCoin',
    'source',
    'status',
    'scannerVolume24h',
    'openInterest',
    'volume24h',
    '_units',
    '_btc_reference',
    '_spec_warnings',
  ]);
  const SPECS_FIELD_LABELS = {
    resolved_symbol: 'resolved_symbol',
    category: 'category',
    lastPrice: 'lastPrice (price)',
    fundingRate: 'fundingRate (%)',
    nextFundingTime: 'nextFundingTime (Brisbane time)',
    launchTime: 'launchTime (Brisbane time)',
    openInterestValue: 'openInterestValue (USD)',
    volume24hUsd: 'volume24h (USD)',
    turnover24h: 'volume24h (USD)',
    avg7dTurnoverUsd: 'avg7dVolume (USD)',
    'range.1m': 'range 1m (%)',
    'range.5m': 'range 5m (%)',
    'range.15m': 'range 15m (%)',
    'range.30m': 'range 30m (%)',
    'range.1h': 'range 1h (%)',
    'range.4h': 'range 4h (%)',
    'range.1d': 'range daily (%)',
    'range.1w': 'range weekly (%)',
    'range.1mo': 'range monthly (%)',
  };

  function clearMessages() {
    errorEl.textContent = '';
    okEl.textContent = '';
    errorDebugEl.innerHTML = '';
  }

  function setJournalState(kind, text) {
    if (!journalEl) return;
    journalEl.dataset.state = kind;
    journalEl.innerHTML = `<div class="muted">${text}</div>`;
  }

  function setSpecsState(kind, text) {
    if (!specsEl) return;
    specsEl.dataset.state = kind;
    const msg = String(text || '').trim();
    specsEl.innerHTML = msg ? `<div class="muted">${msg}</div>` : '';
  }

  function setQuoteStatus(text) {
    if (quoteStatusEl) quoteStatusEl.textContent = text || '';
  }
  function setPrewarmStatus(status) {
    state.quotePrewarmStatus = status || null;
    state.quotePrewarmContext = status
      ? { account: String(status.account || state.account || '').toLowerCase(), asset: String(status.asset || state.asset || '').toLowerCase(), symbol: String(status.symbol || '').toUpperCase() }
      : null;
    if (!status) return;
    const missing = new Set((status.missing_required || []).map((x) => String(x || '').toLowerCase()));
    const walletErr = String(status.wallet_error || '').trim();
    const tickerErr = String(status.ticker_error || '').trim();
    if (status.ready_for_quote) {
      setQuoteStatus('Quote data ready');
    } else if (missing.has('wallet') && missing.has('ticker')) {
      const detail = [walletErr, tickerErr].filter(Boolean).join('; ');
      setQuoteStatus(detail ? `Quote prewarm unavailable for wallet/ticker; Calculate will retry live. (${detail})` : 'Quote prewarm unavailable for wallet/ticker; Calculate will retry live.');
    } else if (missing.has('ticker')) {
      setQuoteStatus(tickerErr ? `Ticker prewarm unavailable; Calculate will retry live. (${tickerErr})` : 'Ticker prewarm unavailable; Calculate will retry live.');
    } else if (missing.has('wallet')) {
      setQuoteStatus(walletErr ? `Wallet prewarm unavailable; Calculate will retry live. (${walletErr})` : 'Wallet prewarm unavailable; Calculate will retry live.');
    } else {
      setQuoteStatus('Quote data prewarm incomplete; Calculate will retry live.');
    }
  }

  function expiredKeyActionableMessage(accountHint) {
    const acct = String(accountHint || state.account || '').toLowerCase();
    if (acct === 'demo') return 'Bybit Demo API key expired. Replace BYBIT_API_KEY2/BYBIT_API_SECRET2, then restart Local Trading Tools.';
    return 'Bybit Live API key expired. Replace BYBIT_API_KEY1/BYBIT_API_SECRET1, then restart Local Trading Tools.';
  }

  function extractExpiredBybitKeyMessage(detail) {
    const dbg = (detail && detail.debug) || {};
    const code = String((detail && detail.code) || (dbg && dbg.code) || '').toUpperCase();
    const blob = JSON.stringify(detail || {}).toLowerCase();
    if (code === 'BYBIT_API_KEY_EXPIRED' || blob.includes('retcode=33004') || blob.includes('"retcode":33004') || blob.includes('api key has expired')) {
      return expiredKeyActionableMessage((detail && detail.account) || dbg.account || state.account);
    }
    return '';
  }

  function expirySupported() {
    return state.localExpiryAvailable && state.asset === 'crypto' && state.broker === 'bybit' && state.order_type === 'limit'
      && state.webhook_mode === 'no' && /^[A-Z0-9]+USDT$/.test(String(state.quote?.symbol || currentSymbolInput()).toUpperCase());
  }
  function expiryPayload() {
    if (!expirySupported()) return null;
    const mode = $('bybit-expiry-mode')?.value || 'none';
    if (mode === 'none') return null;
    if (mode === 'duration') return {mode, value: $('bybit-expiry-value').value, unit: $('bybit-expiry-unit').value};
    return {mode: 'at', brisbane: $('bybit-expiry-at').value};
  }
  function expiryPreviewDeadline(spec, now = Date.now()) {
    if (!spec) return null;
    if (spec.mode === 'duration') return now + Number(spec.value) * (spec.unit === 'hours' ? 3600000 : 60000);
    // Brisbane has UTC+10 throughout the year. Never interpret datetime-local in the browser timezone.
    return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(spec.brisbane) ? Date.parse(spec.brisbane + ':00+10:00') : NaN;
  }
  function brisbaneTime(ms) {
    return new Date(ms).toLocaleString('en-AU', {timeZone:'Australia/Brisbane', hour12:false}) + ' Australia/Brisbane';
  }
  function syncExpiryControls() {
    const wrap = $('bybit-expiry-wrap'); if (!wrap) return;
    const supported = expirySupported(); wrap.style.display = supported ? '' : 'none';
    if (!supported) $('bybit-expiry-mode').value = 'none';
    const spec = expiryPayload();
    $('bybit-expiry-duration').hidden = spec?.mode !== 'duration';
    $('bybit-expiry-at-wrap').hidden = spec?.mode !== 'at';
    const ms = expiryPreviewDeadline(spec);
    $('bybit-expiry-preview').textContent = !spec ? 'No scheduled cancellation.' : Number.isFinite(ms) && ms > Date.now()
      ? `${spec.mode === 'duration' ? 'Estimated at submission: ' : 'Deadline: '}${brisbaneTime(ms)}. Duration starts at the server submission attempt.`
      : 'Enter a valid future expiry before submitting.';
  }
  function refreshPrewarmSchedule() {
    if (walletPrewarmInterval) {
      clearInterval(walletPrewarmInterval);
      walletPrewarmInterval = null;
    }
    if (state.asset === 'crypto') {
      prewarmAccountDependencies();
      if (typeof setInterval === 'function') {
        walletPrewarmInterval = setInterval(() => { prewarmAccountDependencies(); syncExpiryControls(); }, 20000);
        if (walletPrewarmInterval && typeof walletPrewarmInterval.unref === 'function') walletPrewarmInterval.unref();
      }
    }
  }
  function webhookUnavailableMessage() {
    return 'Set RENDER_CALCULATOR_BASE_URL to the Render service URL to generate Render-owned TradingView webhook alerts from the local calculator. Webhook=No calculation remains available.';
  }

  function setSubmitState({ visible, enabled, reason = '', stateName = '' }) {
    submitBtn.style.display = visible ? '' : 'none';
    submitBtn.disabled = expirySubmissionLocked || !(enabled && state.quote && state.quoteStatus === 'ready' && state.webhook_mode !== 'yes' && state.quote.quote_valid_for_submit !== false);
    submitBtn.title = reason || '';
    if (stateName) submitBtn.dataset.state = stateName;
  }

  function isPepperstoneFx() {
    return state.asset === 'fx' && state.broker === 'pepperstone';
  }

  function chartSymbolKey(value) {
    return String(value || '').trim().toUpperCase().replace(/[^A-Z0-9]/g, '');
  }

  const chosenStopUnits = new Map();

  function syncChartTickOverrideForSymbol() {
    const field = $('calc-chart-tick-size');
    const enabled = $('calc-chart-tick-size-override-enabled');
    const nextKey = chartSymbolKey($('calc-symbol')?.value);
    const previousKey = state.activeChartTickSymbol;
    if (field && enabled?.checked && previousKey && previousKey !== nextKey && String(field.value || '').trim()) {
      state.chartTickOverrides[previousKey] = String(field.value).trim();
    }
    state.activeChartTickSymbol = nextKey;
    if (field && previousKey !== nextKey) {
      field.value = state.chartTickOverrides[nextKey] || '';
      if (enabled) enabled.checked = !!state.chartTickOverrides[nextKey];
      const selector = $('calc-stop-unit');
      if (selector && isPepperstoneFx() && nextKey.length >= 6) {
        const selected = chosenStopUnits.get(nextKey) || (enabled?.checked ? 'chart' : 'pips');
        if (selector.value !== selected) {
          // A new symbol must never inherit a number in a different unit.
          $('calc-sl-ticks').value = '';
          selector.value = selected;
        }
      }
      field.disabled = !enabled?.checked;
      field.style.display = enabled?.checked ? '' : 'none';
    }
  }

  function renderChartTickProfile(payload) {
    const automatic = $('calc-chart-tick-auto');
    const source = $('calc-chart-tick-source');
    if (automatic && payload?.chart_tick_size_default) automatic.value = String(payload.chart_tick_size_default);
    else if (automatic && payload?.chart_tick_size) automatic.value = String(payload.chart_tick_size);
    if (source) source.textContent = String(payload?.chart_tick_size_source || 'Automatic symbol profile unavailable');
    if (automatic) automatic.dataset.profileId = String(payload?.chart_tick_profile_id || '');
  }

  const pepperstoneStrategy = () => isPepperstoneFx() ? $('calc-pepperstone-strategy')?.value || 'none' : 'none';
  const usesChartEntry = () => pepperstoneStrategy() !== 'none';

  function presetStrategyInputs() {
    const strategy = pepperstoneStrategy();
    const inputs = { pepperstone_strategy: strategy };
    if (strategy === 'trendline') inputs.pepperstone_trendline_name = $('calc-pepperstone-trendline-name').value;
    if (strategy === 'ema_bounce') {
      inputs.pepperstone_ema_period = $('calc-pepperstone-ema-period').value;
      inputs.ema_offset = $('calc-ema-offset').value;
      inputs.ema_offset_unit = $('calc-ema-offset-unit').value;
    }
    return inputs;
  }

  let emaUnits;
  function renderEmaEquivalent() {
    const output = $('calc-ema-equivalent');
    if (!output) return;
    const raw = $('calc-ema-offset').value;
    const points = $('calc-ema-offset-unit').value === 'points';
    const ready = emaUnits?.key === stopContext() && emaUnits.point > 0 && emaUnits.pip > 0;
    const ratio = ready ? emaUnits.pip / emaUnits.point : 0;
    const value = points ? Number(raw) / ratio : Number(raw) * ratio;
    output.textContent = ready && raw !== '' && Number.isFinite(value) && value >= 0
      ? '= ' + Number(value.toPrecision(12)) + (points ? ' pips' : ' MT5 points') : '';
  }

  function syncPepperstoneStrategyUi() {
    const heading = $('calc-side-heading');
    if (heading) heading.textContent = pepperstoneStrategy() === 'ema_bounce' ? 'Estimate side' : 'Side';
    const visibility = {
      'pepperstone-strategy-wrap': isPepperstoneFx(),
      'pepperstone-trendline-wrap': pepperstoneStrategy() === 'trendline',
      'pepperstone-ema-wrap': pepperstoneStrategy() === 'ema_bounce',
      'calc-order-type-wrap': !usesChartEntry(),
      'limit-wrap': !usesChartEntry() && state.order_type === 'limit',
    };
    for (const [id, visible] of Object.entries(visibility)) {
      const row = $(id);
      if (row) row.style.display = visible ? '' : 'none';
    }
  }

  function syncTargetUi() {
    const notice = $('calc-bybit-exit-notice');
    if (notice) notice.hidden = state.asset !== 'crypto';
    syncStopUnit();
    syncPepperstoneStrategyUi();
    const mode = $('calc-target-mode')?.value || 'rr';
    const rrWrap = $('rr-wrap');
    const tpTicksWrap = $('tp-ticks-wrap');
    const chartTickWrap = $('chart-tick-size-wrap');
    if (rrWrap) rrWrap.style.display = mode === 'rr' ? '' : 'none';
    if (tpTicksWrap) tpTicksWrap.style.display = mode === 'ticks' ? '' : 'none';
    if (chartTickWrap) chartTickWrap.style.display = isPepperstoneFx() ? '' : 'none';
  }

  function setPepperstoneSetButton({ visible, enabled = true, reason = '' } = {}) {
    if (!pepperstoneSetBtn) return;
    pepperstoneSetBtn.style.display = visible ? '' : 'none';
    pepperstoneSetBtn.disabled = !enabled;
    pepperstoneSetBtn.title = reason || '';
  }

  function clearPepperstoneSetDownload() {
    state.pepperstoneSetPayload = null;
    setPepperstoneSetButton({ visible: false, enabled: false });
    if (pepperstoneRiskPreflightEl) {
      pepperstoneRiskPreflightEl.style.display = 'none';
      pepperstoneRiskPreflightEl.textContent = '';
    }
  }

  function clearSubmitStateResetTimer() {
    if (!submitStateResetTimer) return;
    clearTimeout(submitStateResetTimer);
    submitStateResetTimer = null;
  }

  function markSubmitClicked() {
    clearSubmitStateResetTimer();
    submitBtn.dataset.submitVisualState = 'submitting';
    submitBtn.textContent = SUBMITTING_LABEL;
  }

  function clearSubmitClicked() {
    clearSubmitStateResetTimer();
    delete submitBtn.dataset.submitVisualState;
    submitBtn.textContent = SUBMIT_LABEL;
  }

  let commissionPreviewSeq = 0;
  let commissionPreviewTimer;
  let commissionPreviewController;
  let commissionPreviewActive = false;

  function renderCommissionChartR(hint) {
    const line = $('calc-commission-chart-r');
    if (!line) return;
    line.hidden = !hint;
    line.textContent = hint
      ? 'Estimated chart target ' + hint.chart_r + 'R \u00b7 Includes +' + hint.commission_r + 'R for commission'
      : '';
  }

  function resetCommissionPreview() {
    commissionPreviewSeq += 1;
    clearTimeout(commissionPreviewTimer);
    commissionPreviewController?.abort();
    renderCommissionChartR(null);
  }

  function calculationInputs() {
    const stop = stopMeasurement();
    const inputs = {
      asset: state.asset,
      account: state.account,
      side: state.side,
      order_type: usesChartEntry() ? 'market' : state.order_type,
      risk_mode: state.risk_mode,
      symbol: currentSymbolInput(),
      broker: state.asset === 'crypto' ? 'bybit' : state.broker,
      entry_price: usesChartEntry() ? '' : $('calc-limit').value,
      stop_loss_ticks: stop.ticks,
      target_mode: $('calc-target-mode')?.value || 'rr',
      risk_value: $('calc-risk').value,
    };
    if (inputs.target_mode === 'ticks') inputs.take_profit_ticks = $('calc-tp-ticks')?.value || '';
    else inputs.risk_reward = $('calc-rr').value;
    if (isPepperstoneFx()) {
      Object.assign(inputs, presetStrategyInputs());
      inputs.pepperstone_account_type = state.pepperstone_account_type;
      inputs.estimate_razor_from_standard = razorEstimateEnabled();
      if ($('calc-chart-tick-size-override-enabled')?.checked) {
        const override = ($('calc-chart-tick-size')?.value || '').trim();
        if (override) inputs.chart_tick_size = override;
      }
      if (stop.quantum) {
        // A coarser feed can hide a valid broker step. Preserve the target's
        // price by expressing both counts on a common, finer decimal grid.
        inputs.chart_tick_size = stop.quantum;
        if (inputs.target_mode === 'ticks') {
          if (!/^\d+$/.test(inputs.take_profit_ticks)) throw new Error('Enter positive whole chart ticks for the target.');
          inputs.take_profit_ticks = String(BigInt(inputs.take_profit_ticks)*stop.factor);
        }
      }
    }
    return inputs;
  }

  function commissionPreviewInputs() {
    let payload;
    try { payload = calculationInputs(); } catch { return null; }
    if (payload.target_mode !== 'rr' || !payload.symbol ||
        !(Number(payload.risk_reward) > 0 && Number(payload.stop_loss_ticks) > 0 && Number(payload.risk_value) > 0) ||
        (payload.order_type === 'limit' && !(Number(payload.entry_price) > 0))) return null;
    if (payload.broker !== 'bybit' && !(isPepperstoneFx() && state.pepperstone_account_type === 'razor')) return null;
    return payload;
  }

  function scheduleCommissionPreview(delay) {
    resetCommissionPreview();
    if (!$('calc-commission-chart-r') || !commissionPreviewInputs()) return;
    const seq = commissionPreviewSeq;
    commissionPreviewTimer = setTimeout(async () => {
      if (seq !== commissionPreviewSeq || state.quote || state.quoteStatus === 'calculating') return;
      const payload = commissionPreviewInputs();
      if (!payload) return;
      const controller = new AbortController();
      commissionPreviewController = controller;
      const timeout = setTimeout(() => controller.abort(), 15000);
      try {
        const result = await post('/api/calculator/commission-preview', payload, { signal: controller.signal });
        if (seq === commissionPreviewSeq && !state.quote &&
            JSON.stringify(payload) === JSON.stringify(commissionPreviewInputs())) {
          renderCommissionChartR(result.commission_chart_r);
        }
      } catch (_err) {
        // Missing inputs, unavailable pricing and cancellation leave the hint empty.
      } finally {
        clearTimeout(timeout);
        if (commissionPreviewController === controller) commissionPreviewController = null;
      }
    }, delay);
  }

  function clearQuotePng() {
    const previous = pngJob;
    pngJob = null;
    previous?.abort();
    if (pngBtn) {
      pngBtn.style.display = 'none';
      pngBtn.disabled = false;
    }
    if (pngStatus) pngStatus.textContent = '';
  }

  async function downloadQuotePng() {
    const quote = state.quote;
    const symbol = state.resolvedSymbol;
    if (pngJob || !quote || !symbol || state.asset !== 'crypto' || state.quoteStatus !== 'ready') return;

    const controller = new AbortController();
    const isCurrent = () => pngJob === controller && state.quote === quote
      && state.quoteStatus === 'ready' && state.asset === 'crypto' && state.resolvedSymbol === symbol;
    pngJob = controller;
    pngBtn.disabled = true;
    pngStatus.textContent = 'Creating PNG...';
    try {
      const specs = await request(`/api/instrument-specs?query=${encodeURIComponent(symbol)}&prefer=bybit`, {
        cache: 'no-store',
        signal: controller.signal,
      });
      if (!isCurrent()) return;
      if (String(specs?.resolved_symbol || '').trim().toUpperCase() !== symbol) {
        throw new Error('Instrument specs do not match the quote.');
      }
      const snapshot = window.instrumentSpecsPng.createSnapshot(specs);
      if (!snapshot) throw new Error('Instrument specs are unavailable.');
      if (await window.instrumentSpecsPng.download(snapshot, isCurrent) && isCurrent()) {
        pngStatus.textContent = 'PNG downloaded.';
      }
    } catch (_error) {
      if (isCurrent()) pngStatus.textContent = 'PNG download failed. Please try again.';
    } finally {
      if (pngJob === controller) {
        pngJob = null;
        pngBtn.disabled = false;
      }
    }
  }

  function invalidateQuote({ clearResults = true, status = 'stale', reason = '' } = {}) {
    syncExpiryControls();
    if (state.quoteStatus === 'calculating' && status !== 'calculating' && status !== 'error') {
      state.quoteRequestSeq += 1;
      if (state.quoteController) state.quoteController.abort();
      const quoteButton = $('calc-quote');
      if (quoteButton) {
        quoteButton.disabled = false;
        quoteButton.textContent = quoteButton.dataset.defaultLabel || 'Calculate';
      }
    }
    clearSubmitClicked();
    clearPepperstoneSetDownload();
    clearQuotePng();
    state.quote = null;
    state.quoteStatus = status;
    if (status === 'calculating' || status === 'error' || !commissionPreviewActive) resetCommissionPreview();
    else scheduleCommissionPreview(350);
    const visible = status === 'idle' ? false : state.hasCalculatedOnce;
    setSubmitState({ visible, enabled: false, reason, stateName: status });
    if (status === 'calculating') setQuoteStatus('Calculating position…');
    else if (status === 'stale') setQuoteStatus('Quote changed. Recalculate before submitting.');
    else if (status === 'error') setQuoteStatus('Quote failed. Recalculate before submitting.');
    else if (status === 'idle') setQuoteStatus('');
    if (clearResults) resultEl.innerHTML = status === 'calculating' ? '<div class="quote-empty">Calculating position...</div>' : '';
    state.quotePrewarmStatus = null;
    state.quotePrewarmContext = null;
  }

  function renderSpecs(specs) {
    if (!specsEl) return;
    const isNumericLike = (v) => {
      if (v === null || v === undefined) return false;
      if (typeof v === 'number') return Number.isFinite(v);
      if (typeof v !== 'string') return false;
      const s = v.trim();
      return s !== '' && /^-?\d+(\.\d+)?$/.test(s);
    };
    const compactNumber = (n, decimals = 2) => {
      const num = Number(n);
      if (!Number.isFinite(num)) return String(n ?? '—');
      const abs = Math.abs(num);
      if (abs >= 1e12) return `${(num / 1e12).toFixed(decimals).replace(/\.00$/, '')}T`;
      if (abs >= 1e9) return `${(num / 1e9).toFixed(decimals).replace(/\.00$/, '')}B`;
      if (abs >= 1e6) return `${(num / 1e6).toFixed(decimals).replace(/\.00$/, '')}M`;
      if (abs >= 1e3) return `${(num / 1e3).toFixed(decimals).replace(/\.00$/, '')}K`;
      return num.toFixed(decimals).replace(/\.00$/, '');
    };
    const formatPercentFromFraction = (v, decimals = 4) => {
      const n = Number(v);
      if (!Number.isFinite(n)) return String(v ?? '—');
      return `${(n * 100).toFixed(decimals).replace(/0+$/, '').replace(/\.$/, '')}%`;
    };
    const formatTimestampBrisbane = (value) => {
      if (!isNumericLike(value)) return null;
      const n = Number(value);
      if (!Number.isFinite(n)) return null;
      const ms = n < 1e12 ? n * 1000 : n;
      const d = new Date(ms);
      if (Number.isNaN(d.getTime())) return null;
      return new Intl.DateTimeFormat('en-AU', {
        timeZone: 'Australia/Brisbane',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false,
      }).format(d) + ' (Brisbane)';
    };
    const formatSpecsValue = (key, value) => {
      if (key === 'launchTime' || key === 'nextFundingTime' || /(time|timestamp)$/i.test(key)) {
        const ts = formatTimestampBrisbane(value);
        if (ts) return ts;
      }
      if (key === 'fundingRate' || key.endsWith('.fundingRate')) return formatPercentFromFraction(value);
      if (key === 'fundingRate' || key.endsWith('.fundingRate') || key.startsWith('range.')) return formatPercentFromFraction(value, 2);
      if (/^(volume24hUsd|turnover24h|openInterestValue|avg7dTurnoverUsd)$/i.test(key)) return `$${compactNumber(value)}`;
      if (typeof value === 'object' && value !== null) return JSON.stringify(value);
      return String(value ?? '—');
    };
    const ORDER=['resolved_symbol','category','lastPrice','fundingRate','nextFundingTime','launchTime','openInterestValue','volume24hUsd','turnover24h','avg7dTurnoverUsd','range.1m','range.5m','range.15m','range.30m','range.1h','range.4h','range.1d','range.1w','range.1mo'];
    const btcRef = (specs && typeof specs._btc_reference==='object')?specs._btc_reference:null;
    const keys = Object.keys(specs||{}).filter((k)=>!SPECS_HIDDEN_FIELDS.has(k));
    const entries=[...ORDER.filter((k)=>keys.includes(k)).map((k)=>[k,specs[k]]), ...keys.filter((k)=>!ORDER.includes(k)).sort().map((k)=>[k,specs[k]])];
    if (!entries.length) {
      setSpecsState('empty', '');
      return;
    }
    const rows=[];
    for (const [k,v] of entries){ const label=SPECS_FIELD_LABELS[k]||k; rows.push(`<tr><td>${escapeHtml(label)}</td><td>${escapeHtml(formatSpecsValue(k,v))}</td></tr>`); if (btcRef && btcRef[k]!==undefined){ rows.push(`<tr class="btc-reference-row"><td>BTC ${escapeHtml(label)}</td><td>${escapeHtml(formatSpecsValue(k,btcRef[k]))}</td></tr>`);} }
    const warnings=Array.isArray(specs?._spec_warnings)?specs._spec_warnings:[];
    const warnHtml=warnings.length?`<div class="muted">Some instrument specs could not be loaded: ${escapeHtml(warnings.map((w)=>`${w.field||'spec'} ${w.symbol||''}`).join(', '))}</div>`:'';
    specsEl.dataset.state = 'ready';
    specsEl.innerHTML = `<div class="card"><table class="specs-table">${rows.join('')}</table>${warnHtml}</div>`;
  }

  const fmtPct = (value) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return '-';
    return `${n.toFixed(2)}%`;
  };
  const fmtNum = (value, dp = 2) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return '-';
    return n.toLocaleString(undefined, { maximumFractionDigits: dp });
  };
  const tickDecimals = (tickSize) => {
    const raw = String(tickSize ?? '').trim();
    if (!raw) return 2;
    if (/e-/i.test(raw)) {
      const parts = raw.toLowerCase().split('e-');
      const exp = Number(parts[1]);
      return Number.isFinite(exp) ? Math.max(0, Math.min(10, exp)) : 2;
    }
    const dot = raw.indexOf('.');
    if (dot < 0) return 0;
    return Math.max(0, Math.min(10, raw.length - dot - 1));
  };
  const fmtPriceLike = (value, tickSize) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return '-';
    return n.toFixed(tickDecimals(tickSize));
  };
  const fmtR = (value) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return '-';
    return n.toFixed(2);
  };
  function safeTimeout(fn, ms) {
    let sync = true;
    const id = setTimeout(() => { if (!sync) fn(); }, ms);
    sync = false;
    return id;
  }

  const fmtDuration = (secs) => {
    const n = Number(secs);
    if (!Number.isFinite(n) || n < 0) return '-';
    const s = Math.floor(n % 60);
    const m = Math.floor((n / 60) % 60);
    const h = Math.floor((n / 3600) % 24);
    const d = Math.floor(n / 86400);
    if (d > 0) return `${d}d ${h}h ${m}m ${s}s`;
    if (h > 0) return `${h}h ${m}m ${s}s`;
    if (m > 0) return `${m}m ${s}s`;
    return `${s}s`;
  };

  const fmtBrisbaneTime = (value) => {
    if (!value) return '-';
    const dt = new Date(value);
    if (Number.isNaN(dt.getTime())) return String(value);
    return dt.toLocaleString('en-AU', {
      timeZone: 'Australia/Brisbane',
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    });
  };

  function renderJournalStats(payload) {
    if (!journalEl) return;
    const s = payload.stats || {};
    const tradeRows = Array.isArray(payload.trades) ? payload.trades : [];
    const rows = [
      ['Canonical symbol', payload.canonical_symbol],
      ['Total trades', s.total_trades], ['Wins', s.wins], ['Losses', s.losses], ['Break-even', s.break_even],
      ['Long trades', s.long_trades], ['Short trades', s.short_trades],
      ['Long wins / losses', `${s.long_wins ?? '-'} / ${s.long_losses ?? '-'}`],
      ['Short wins / losses', `${s.short_wins ?? '-'} / ${s.short_losses ?? '-'}`],
      ['Win rate', s.win_rate],
      ['Avg stop distance', fmtPct(s.avg_stop_distance)],
      ['Avg target distance', fmtPct(s.avg_target_distance)],
      ['Avg trade duration', fmtDuration(s.avg_trade_duration)],
      ['Last trade', fmtBrisbaneTime(s.last_trade_timestamp)],
      ['Detailed rows available', tradeRows.length],
    ];
    const summaryCards = rows.map(([k, v]) => `<div class="card"><div class="muted">${k}</div><div>${v ?? '-'}</div></div>`).join('');
    journalEl.dataset.state = 'ready';
    journalEl.innerHTML = summaryCards;
  }

  async function loadJournalSummary(symbol) {
    if (!journalEl) return;
    const resolved = String(symbol || '').trim();
    if (journalController) journalController.abort();
    if (!resolved) {
      setJournalState('empty', '');
      return;
    }
    const controller = new AbortController();
    journalController = controller;
    const expectedAsset = state.asset;
    const expectedSymbol = resolved.toUpperCase();
    setJournalState('loading', 'Loading journal summary...');
    try {
      const payload = await request(`/api/calculator/journal-summary?asset=${encodeURIComponent(expectedAsset)}&symbol=${encodeURIComponent(resolved)}`, {
        cache: 'no-store',
        signal: controller.signal,
      });
      if (state.asset !== expectedAsset || String(state.resolvedSymbol || '').toUpperCase() !== expectedSymbol) return;
      if (payload.status === 'no_data') {
        setJournalState('empty', 'No journal rows found for this instrument.');
        return;
      }
      renderJournalStats(payload);
    } catch (err) {
      if (err?.name === 'AbortError') return;
      setJournalState('error', `Journal summary unavailable for ${resolved}: ${err?.message || err}`);
    } finally {
      if (journalController === controller) journalController = null;
    }
  }

  async function loadInstrumentSpecs(symbol) {
    if (!specsEl) return;
    const resolved = String(symbol || '').trim();
    if (specsController) specsController.abort();
    if (!resolved) {
      setSpecsState('empty', '');
      return;
    }
    const controller = new AbortController();
    specsController = controller;
    const expectedAsset = state.asset;
    const expectedSymbol = resolved.toUpperCase();
    const prefer = expectedAsset === 'fx' ? (state.broker || 'oanda') : 'bybit';
    setSpecsState('loading', 'Loading instrument specs...');
    try {
      const specs = await request(`/api/instrument-specs?query=${encodeURIComponent(resolved)}&prefer=${encodeURIComponent(prefer)}`, {
        cache: 'no-store',
        signal: controller.signal,
      });
      if (state.asset !== expectedAsset || String(state.resolvedSymbol || '').toUpperCase() !== expectedSymbol) return;
      renderSpecs(specs);
    } catch (err) {
      if (err?.name === 'AbortError') return;
      setSpecsState('error', `Instrument specs unavailable for ${resolved}: ${err?.message || err}`);
    } finally {
      if (specsController === controller) specsController = null;
    }
  }

  function renderQuote(q) {
    resetCommissionPreview();
    renderCommissionChartR(q.commission_chart_r);
    const currency = q.display_currency || q.account_currency || 'AUD';
    const fee = Number(q.estimated_fees_or_spread);
    const loss = Number(q.estimated_total_loss);
    const reward = Number(q.estimated_reward);
    const tickSize = q.price_display_tick_size || q.tick_size;
    const pepperstone = String(q.broker || '').toLowerCase() === 'pepperstone';
    const rows = [
      ['Resolved broker', q.broker], ['Resolved venue', q.resolved_venue || q.venue], ['Resolved symbol', q.symbol],
      ...(q.broker === 'bybit' ? [['Linear TP execution', 'Market on trigger. Fill can be worse than target, including on a limit entry.']] : []),
      ...(q.broker === 'oanda' ? [['TP execution', 'Native take-profit at the submitted price or better if filled.']] : []),
      ['Entry price', fmtPriceLike(q.entry_price, tickSize)], ['Stop price', fmtPriceLike(q.stop_price, tickSize)], ['Target price', fmtPriceLike(q.target_price, tickSize)],
      ['TP distance', fmtPriceLike(q.target_distance, tickSize)],
      [pepperstone ? ((q.pepperstone_lot_estimate?.state==='ready'||q.pricing_source?.label?.startsWith('Pepperstone Trader MT5'))?'Estimated position size (MT5 AUD model units)':'Estimated position size (OANDA pricing/conversion units)') : 'Qty / units', q.quantity],
      ['Estimated fees / spread', `${Number.isFinite(fee) ? fee.toFixed(2) : '-'} ${currency}`],
      ['Estimated total loss', `${Number.isFinite(loss) ? loss.toFixed(2) : '-'} ${currency}`],
      ['Estimated reward', `${Number.isFinite(reward) ? reward.toFixed(2) : '-'} ${currency}`],
      ['Account currency', q.account_currency || currency],
      ['Submitted risk mode', q.submitted_risk_mode ?? '-'],
      ['Submitted risk value', q.submitted_risk_value ?? '-'],
      [isPepperstoneFx() ? 'Normalized stop (chart ticks)' : 'Submitted stop ticks', q.submitted_stop_loss_ticks ?? '-'],
      ['Risk input (AUD)', q.risk_input_aud ?? '-'],
      ['Risk amount (home)', q.risk_amount_home ?? '-'],
      ['Margin rate', q.margin_rate ?? '-'],
      ['Position value factor', q.position_value_factor ?? '-'],
      ['Estimated position value (home)', q.estimated_position_value_home ?? '-'],
      ['Estimated initial margin (home)', q.estimated_initial_margin_home ?? '-'],
      ['Margin available (home)', q.margin_available_home ?? '-'],
      ['Entry price used', q.entry_price_used ?? '-'],
      ['Spread (quote)', q.spread_quote ?? '-'],
      ['Loss per unit (home)', q.loss_per_unit_home ?? '-'],
      ['Units raw', q.units_raw ?? '-'],
      ['Units final', q.units_final ?? '-'],
      ['Requested net R', fmtR(q.requested_rr_net)], ['Effective net R', fmtR(q.effective_rr_net)],
      ['Fee buffer (R)', fmtR(q.fee_buffer_r)],
    ];
    if (pepperstone) {
      rows.push(['Account type', q.pepperstone_account_type || 'razor']);
      if(q.pricing_source){rows.push(['Price source',q.pricing_source.label]);rows.push(['Symbol quote time (UTC)',q.pricing_source.quote_timestamp || 'Unavailable']);}
      if(q.pepperstone_razor_estimate){
        const estimate=q.pepperstone_razor_estimate;
        rows.push(['Price preview',estimate.available?estimate.label:'OANDA reference calculation; Razor estimate unavailable']);
        rows.push(['Razor estimate',estimate.available?`${estimate.bid} / ${estimate.ask}; spread ${estimate.spread}`:estimate.reason]);
      }
      if(q.pepperstone_lot_estimate){
        const lot=q.pepperstone_lot_estimate;
        rows.push(['Estimated MT5 lots',lot.state==='ready'?lot.lots:(lot.state==='no_fit'?'No fitting lot':'Advisory; MT5 lots pending')]);
        rows.push(['MT5 lot sizing',lot.reason]);
        if(lot.state==='ready'){
          rows.push(['Modeled stop loss (AUD)',Number(lot.nominal_loss_aud).toFixed(2)]);
          rows.push(['Modeled buffered loss (AUD)',Number(lot.buffered_loss_aud).toFixed(2)]);
          rows.push(['Automatic cushion (MT5 points)',String(lot.buffer_points)]);
          rows.push(['Nominal loss floor / target / cap (AUD)',`${lot.risk_min_aud} / ${lot.risk_target_aud} / ${lot.risk_max_aud}`]);
          rows.push(['Broker lot min / step / max',`${lot.volume_min} / ${lot.volume_step} / ${lot.volume_max}`]);
        }
        if(lot.source)rows.push(['Lot estimate source',`${lot.source}; ${lot.mt5_symbol}; ${lot.account_mode}; quote age ${lot.quote_age_seconds==null?'unknown':Number(lot.quote_age_seconds).toFixed(1)+'s'}`]);
      }
      const preflight = q.pepperstone_risk_buffer_preflight;
      if (preflight?.planned_buffer_points != null && !preflight.modeled_lot_buffer)
        rows.push(['Automatic cushion upper bound (MT5 points)', String(preflight.planned_buffer_points)]);
      if (preflight?.request_deviation_points != null)
        rows.push(['Request deviation (MT5 points)', String(preflight.request_deviation_points)]);
      rows.push(['Estimated round-trip commission (AUD)', q.estimated_commission_aud]);
      rows.push(['Estimated reference spread (AUD)', q.estimated_spread_aud]);
      rows.push(['Spread estimate limitation', q.spread_estimate_note]);
      const conversion = q.pepperstone_distance_conversion || {};
      const exportStatus = q.pepperstone_mt5_export_status || {};
      const chartStep = conversion.chart_tick_size || q.chart_tick_size || '-';
      const mt5Points = (value) => value === null || value === undefined ? 'broker point count pending in Trader' : `${value} MT5 points (preview)`;
      rows.push(['TradingView chart tick size', `${chartStep} (${conversion.chart_tick_size_source || q.chart_tick_size_source || 'source unavailable'})`]);
      rows.push(['Chart tick profile', q.chart_tick_profile_id || 'user override / profile unavailable']);
      rows.push(['Measured stop distance', `${conversion.stop_loss_ticks ?? q.submitted_stop_loss_ticks ?? '-'} ticks × ${chartStep} = ${conversion.stop_loss_price_distance || q.stop_loss_price_distance || '-'} price; ${mt5Points(conversion.stop_loss_mt5_points)}`]);
      rows.push(['Target distance mode', conversion.target_mode === 'ticks'
        ? `${conversion.take_profit_ticks ?? '-'} ticks × ${chartStep} = ${conversion.take_profit_price_distance || '-'} price; ${mt5Points(conversion.take_profit_mt5_points)}`
        : 'Net R (Trader calculates the live cost-aware target)']);
      rows.push(['MT5 symbol point', `${conversion.mt5_point_size ? `${conversion.mt5_symbol || '-'} / ${conversion.mt5_point_size} (${conversion.mt5_point_source || 'source unavailable'})` : 'Unavailable'}`]);
      rows.push(['MT5 download readiness', (exportStatus.file_ready === true || exportStatus.ready === true) ? (exportStatus.broker_check_state === 'pending' ? 'File ready; final broker checks pending in Trader' : 'File ready; final broker checks run in Trader') : `Unavailable: ${exportStatus.reason || 'quote is not ready for export'}`]);
      rows.push(['Position-size estimate limit', q.position_size_estimate_note || 'OANDA price/conversion estimate; Trader validates executable MT5 lots, margin, commission, and volume.']);
    }
    if (q.take_profit_adjusted && q.take_profit_adjustment) {
      const adj = q.take_profit_adjustment;
      rows.push(['TP auto-adjusted', 'Yes']);
      rows.push(['TP original', fmtPriceLike(adj.original_take_profit, tickSize)]);
      rows.push(['TP adjusted', fmtPriceLike(adj.adjusted_take_profit, tickSize)]);
      rows.push(['TP reason', adj.reason || '-']);
      rows.push(['TP last price anchor', fmtPriceLike(adj.last_price, tickSize)]);
    }
    if (Array.isArray(q.warnings) && q.warnings.length) {
      rows.push(['Warnings', q.warnings.map((w) => String(w || '').replace(/\s+/g, ' ').trim()).join(' | ')]);
    }
    rows.push(['Quote latency (ms)', q.quote_latency_ms ?? '-']);
    if (q.upstream_timings_ms && typeof q.upstream_timings_ms === 'object') {
      Object.entries(q.upstream_timings_ms).forEach(([k, v]) => rows.push([`Timing: ${k}`, (v && typeof v === "object") ? JSON.stringify(v, null, 2) : v]));
    }
    resultEl.innerHTML = `<table><tbody>${rows.map(([k, v]) => `<tr><th>${escapeHtml(k)}</th><td>${escapeHtml(v ?? '-')}</td></tr>`).join('')}</tbody></table>`;
  }

  const buildFetchError = (url, method, status, statusText, bodyText, bodyJson) => {
    const detail = bodyJson?.detail;
    if (typeof detail === 'string' && detail.trim()) return new Error(detail.trim());
    if (detail && typeof detail === 'object') {
      const err = new Error(detail.message || detail.error || detail.code || `${method} ${url} failed: ${status}`);
      err.detail = { ...detail, code: detail.code, message: detail.message || detail.error, debug: detail.debug };
      err.debug = detail.debug;
      return err;
    }
    if (bodyJson && typeof bodyJson === 'object' && (bodyJson.message || bodyJson.code || bodyJson.debug)) {
      const err = new Error(bodyJson.message || bodyJson.code || `${method} ${url} failed: ${status}`);
      err.detail = { code: bodyJson.code, message: bodyJson.message, debug: bodyJson.debug, do_not_resubmit: bodyJson.do_not_resubmit, order_expiry: bodyJson.order_expiry };
      err.debug = bodyJson.debug;
      return err;
    }
    const body = (bodyText || '').trim();
    return new Error(`${method || 'GET'} ${url} failed: ${status} ${body || statusText}`);
  };

  function renderErrorDebug(detail) {
    const debug = detail?.debug;
    if (!debug || typeof debug !== 'object') {
      errorDebugEl.innerHTML = '';
      return;
    }
    const escapeHtml = (value) => String(value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
    const formatDebugValue = (v) => {
      if (v && typeof v === "object") {
        try { return `<pre>${escapeHtml(JSON.stringify(v, null, 2))}</pre>`; } catch (_err) { return '<pre>[unserializable debug value]</pre>'; }
      }
      return escapeHtml(v ?? '-');
    };
    const rows = Object.entries(debug)
      .map(([k, v]) => `<div class="card"><div class="muted">${escapeHtml(k)}</div><div>${formatDebugValue(v)}</div></div>`)
      .join('');
    errorDebugEl.innerHTML = rows;
  }

  function renderRequestSummary(payload, resolved = null) {
    const asset = String(payload?.asset || state.asset || '').toLowerCase();
    const resolvedBroker = String(resolved?.broker || payload?.broker || (asset === 'crypto' ? 'bybit' : state.broker) || '').toLowerCase();
    const resolvedVenue = String(
      resolved?.resolved_venue || resolved?.venue ||
      (resolvedBroker === 'bybit' ? 'Bybit' : (resolvedBroker === 'pepperstone' ? 'Pepperstone' : (resolvedBroker === 'oanda' ? 'OANDA' : '')))
    );
    const lines = [
      `Submitted payload:`,
      `asset=${payload.asset}`,
      `broker=${resolvedBroker}`,
      `venue=${resolvedVenue}`,
      `account=${payload.account}`,
      ...(resolvedBroker === 'pepperstone' ? [`pepperstone_account_type=${resolved?.pepperstone_account_type || payload.pepperstone_account_type || 'razor'}`] : []),
      `symbol=${payload.symbol}`,
      `webhook=${payload.webhook ?? state.webhook_mode}`,
      `test=${payload.test}`,
      `timeframe=${state.timeframe || payload.timeframe || ''}`,
      `setup=${state.setup || payload.setup || ''}`,
      `pattern=${state.pattern || payload.pattern || ''}`,
      `ema=${state.ema || payload.ema || ''}`,
      `vwap=${state.vwap || payload.vwap || ''}`,
      `aths_atls=${state.aths_atls || payload.aths_atls || ''}`,
      `round_number=${state.round_number || payload.round_number || ''}`,
      `risk_mode=${payload.risk_mode}`,
      `risk_value=${payload.risk_value}`,
      `stop_loss_ticks=${payload.stop_loss_ticks}`,
      `order_type=${payload.order_type}`,
      `side=${payload.side || payload.action || state.side}`,
      `pending_webhook_id=${payload.pending_webhook_id || ''}`,
      `previous_pending_webhook_id=${payload.previous_pending_webhook_id || ''}`,
    ];
    [
      'entry_price',
      'stop_loss_price',
      'take_profit_price',
      'quantity',
      'planned_entry_price',
      'planned_stop_price',
      'planned_target_price',
      'level_anchor_mode',
      'calculation_context_id',
      'quote_created_at_ms',
    ].forEach((k) => {
      if (payload[k] !== undefined && payload[k] !== null && payload[k] !== '') lines.push(`${k}=${payload[k]}`);
    });
    requestSummaryEl.innerHTML = '<strong>Submitted payload</strong><dl class="payload-grid">'+lines.slice(1).map(line=>{
      const at=line.indexOf('=');
      return `<div class="payload-pair"><dt>${escapeHtml(line.slice(0,at))}</dt><dd>${escapeHtml(line.slice(at+1))}</dd></div>`;
    }).join('')+'</dl>';
  }

  function buildPepperstoneSetPayload(quote) {
    const payload = {
      asset: 'fx',
      broker: 'pepperstone',
      pepperstone_account_type: quote?.pepperstone_account_type || state.pepperstone_account_type,
      account: state.account,
      symbol: quote?.symbol || state.resolvedSymbol || $('calc-symbol').value,
      side: state.side,
      ...presetStrategyInputs(),
      order_type: usesChartEntry() ? 'market' : state.order_type,
      stop_loss_ticks: quote?.submitted_stop_loss_ticks ?? stopMeasurement().ticks,
      target_mode: $('calc-target-mode')?.value || 'rr',
      chart_tick_size_override: quote?.chart_tick_profile_id === 'user-override' ? quote.chart_tick_size : '',
      quoted_chart_tick_size: quote?.chart_tick_size || '',
      quoted_chart_tick_profile_id: quote?.chart_tick_profile_id || '',
      calculation_context_id: quote?.calculation_context_id || '',
      risk_mode: state.risk_mode,
      risk_value: $('calc-risk').value,
      estimated_total_loss_aud: quote?.estimated_total_loss_aud || quote?.estimated_total_loss || '',
      estimated_total_loss: quote?.estimated_total_loss || '',
    };
    if (payload.target_mode === 'ticks') payload.take_profit_ticks = quote?.submitted_take_profit_ticks ?? $('calc-tp-ticks')?.value ?? '';
    else payload.risk_reward = $('calc-rr').value;
    if (payload.order_type === 'limit') payload.entry_price = quote?.entry_price || $('calc-limit').value;
    return payload;
  }

  function filenameFromDisposition(disposition, fallback) {
    const text = String(disposition || '');
    const match = text.match(/filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i);
    const raw = match ? (match[1] || match[2] || '') : '';
    try {
      return raw ? decodeURIComponent(raw) : fallback;
    } catch (_err) {
      return raw || fallback;
    }
  }

  function saveTextDownload(text, filename) {
    if (typeof Blob === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function' || typeof document.createElement !== 'function') return false;
    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.style.display = 'none';
    if (document.body && typeof document.body.appendChild === 'function') document.body.appendChild(anchor);
    if (typeof anchor.click === 'function') anchor.click();
    if (anchor.parentNode && typeof anchor.parentNode.removeChild === 'function') anchor.parentNode.removeChild(anchor);
    URL.revokeObjectURL(url);
    return true;
  }

  async function request(url, opts = {}) {
    const res = await fetch(url, opts);
    const contentType = (res.headers.get('content-type') || '').toLowerCase();
    let bodyText = '';
    let bodyJson = null;
    try {
      bodyText = await res.text();
      const looksJson = contentType.includes('application/json') || /^[\[{]/.test((bodyText || '').trim());
      if (looksJson && bodyText) bodyJson = JSON.parse(bodyText);
    } catch (_err) {
      bodyJson = null;
    }
    if (!res.ok) {
      throw buildFetchError(url, opts.method || 'GET', res.status, res.statusText, bodyText, bodyJson);
    }
    if (bodyJson !== null) return bodyJson;
    return bodyText ? { message: bodyText } : {};
  }

  async function post(url, body, opts = {}) {
    return request(url, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body), ...opts });
  }

  function trendlinePanel() { return $('trendline-plans-panel'); }
  function trendlineStatus(text) { const el = $('trendline-plan-status'); if (el) el.textContent = text || ''; }
  function renderTrendlineMonitor(status) {
    const running=!!status?.running; const text=$('trendline-monitor-status'); const start=$('trendline-monitor-start'); const stop=$('trendline-monitor-stop');
    state.trendlineMonitorStatus=status||{running:false}; if(text) text.textContent=running ? `Monitoring running. Last cycle: ${status?.last_cycle?.at_ms || 'waiting'}.` : `Monitoring stopped.${status?.last_error ? ` ${status.last_error}` : ''}`;
    if(text) {
      const count=status?.reconciliation_required;
      if(!Number.isInteger(count) || count<0) text.textContent+=` ${status?.reconciliation_message || 'Reconciliation status unknown. Automatic retry remains disabled.'}`;
      else if(count>0) text.textContent+=` ${count} ${count===1?'plan requires':'plans require'} manual broker reconciliation. ${status?.reconciliation_message || 'Automatic retry is disabled.'}`;
    }
    if(start) start.disabled=running||state.trendlineMonitorPending; if(stop) stop.disabled=!running||state.trendlineMonitorPending;
  }
  async function trendlineMonitor(action) {
    if(!state.trendlinePlansAvailable||state.trendlineMonitorPending) return;
    state.trendlineMonitorPending=true; renderTrendlineMonitor(state.trendlineMonitorStatus);
    try { const response=await post(`/api/trendline-plans/monitor/${action}`,{}); state.trendlineMonitorPending=false; renderTrendlineMonitor(response); notifyOpenOrdersStateChanged({action:"trendline"}); await refreshTrendlinePlans(); }
    catch(err) {
      try { state.trendlineMonitorStatus=await request('/api/trendline-plans/monitor/status',{cache:'no-store'}); await refreshTrendlinePlans(); } catch(_statusError) { /* Retain last confirmed state. */ }
      trendlineStatus('Monitoring request failed. Refresh status before trying again.');
    } finally { state.trendlineMonitorPending=false; renderTrendlineMonitor(state.trendlineMonitorStatus); }
  }
  function localDateTime(ms) {
    const d = new Date(Number(ms)); const p = (v) => String(v).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, '0')}`;
  }
  function anchorEpoch(id, previewId) {
    const input = $(id); const preview = $(previewId); const ms = input && input.value ? (input.dataset.anchorLocal === input.value ? Number(input.dataset.anchorEpoch) : new Date(input.value).getTime()) : NaN;
    if (preview) preview.textContent = Number.isFinite(ms) ? `Stored UTC: ${new Date(ms).toISOString()}` : 'Enter a local date/time to preview UTC.';
    return ms;
  }
  let anchorImageSeq = 0;
  let anchorImageController = null;
  function retireAnchorImage() { ++anchorImageSeq; anchorImageController?.abort(); anchorImageController=null; }
  let anchorImportContext = '';
  const anchorFormIds = ['trendline-anchor-1-time','trendline-anchor-1-price','trendline-anchor-2-time','trendline-anchor-2-price'];
  const anchorContext = () => JSON.stringify([state.asset,state.broker,state.account,state.resolvedSymbol,state.timeframe,state.trendlineEditId]);
  function clearAnchorImport(message='') {
    retireAnchorImage();
    anchorImportContext='';
    if($('trendline-import-text')) $('trendline-import-text').value='';
    if($('trendline-import-preview')) $('trendline-import-preview').textContent=message;
  }
  function syncAnchorImportContext() {
    if(anchorImportContext && anchorImportContext!==anchorContext()) clearAnchorImport();
  }
  function setAnchorTime(id,ms) {
    const el=$(id); el.value=localDateTime(ms);
    el.dataset.anchorEpoch=String(ms); el.dataset.anchorLocal=el.value;
  }
  function validateAnchorPacket(packet) {
    if(!packet || packet.schema!=='ltt-anchors/v1' || typeof packet.symbol!=='string' || typeof packet.timeframe!=='string') throw new Error('Use one ltt-anchors/v1 export with source symbol and timeframe.');
    const source=packet.symbol.match(/^([A-Z0-9_]+):([A-Z0-9_/.]+)$/);
    const venue=state.asset==='crypto'?'BYBIT':String(state.broker).toUpperCase();
    let symbol=source?.[2]||'';
    if(state.asset==='crypto') symbol=symbol.replace(/\.P$/,'');
    if(!source || source[1]!==venue || !state.resolvedSymbol || chartSymbolKey(symbol)!==chartSymbolKey(state.resolvedSymbol)) throw new Error('Export venue/instrument must match the resolved calculator instrument. Calculator selections were not changed.');
    const frames={'1':'1m','5':'5m','15':'15m','30':'30m','60':'1h','240':'4h','D':'1d','1D':'1d','W':'1w','1W':'1w','M':'1mo','1M':'1mo'};
    if(!state.timeframe || frames[packet.timeframe]!==state.timeframe) throw new Error('Export timeframe must match the calculator timeframe.');
    if(Object.prototype.hasOwnProperty.call(packet,'right_extension') && typeof packet.right_extension!=='boolean') throw new Error('Export right_extension must be a boolean when present.');
    if(!Array.isArray(packet.anchors) || packet.anchors.length!==2) throw new Error('Export requires exactly two anchors.');
    for(const a of packet.anchors) {
      if(!a || !Number.isSafeInteger(a.timestamp_ms) || a.timestamp_ms<=0 || !Number.isFinite(new Date(a.timestamp_ms).getTime())) throw new Error('Anchor timestamps must be valid positive integer milliseconds.');
      if(typeof a.price!=='string' || a.price.length>80 || !/^(?:0|[1-9]\d*)(?:\.\d+)?$/.test(a.price) || !Number.isFinite(Number(a.price)) || Number(a.price)<=0) throw new Error('Anchor prices must be positive decimal strings.');
    }
    if(packet.anchors[1].timestamp_ms<=packet.anchors[0].timestamp_ms) throw new Error('Anchor 2 must be later than anchor 1.');
    return packet;
  }
  function anchorImportFailure(error) {
    const message=String(error?.message||error);
    const reason=/timeframe/i.test(message)?'wrong timeframe':/venue|instrument|symbol/i.test(message)?'wrong symbol':/milliseconds|timestamp/i.test(message)?'invalid anchor time':/Anchor 2/i.test(message)?'anchor 2 must be later':/prices/i.test(message)?'invalid price':/extension/i.test(message)?'invalid extension':/8192/i.test(message)?'export too long':/unambiguous|exactly two|one export/i.test(message)?'use one export':/draft request/i.test(message)?'draft busy':/JSON|schema|ltt-anchors/i.test(message)?'invalid JSON':'unreadable export';
    $('trendline-import-preview').textContent=`Fail \u2014 ${reason}. Retry.`;
  }
  function previewAnchorImport() {
    clearAnchorImportPreview();
    const text=String($('trendline-import-text')?.value||'').trim();
    if(!text) return;
    try {
      if(state.trendlineMutationPending) throw new Error('Current draft request pending.');
      if(text.length>8192) throw new Error('Maximum 8192 characters.');
      let json=text;
      if(!text.startsWith('{')) {
        const marker='LTT_ANCHORS_V1'; const at=text.indexOf(marker);
        if(at<0 || at!==text.lastIndexOf(marker)) throw new Error('Paste one unambiguous LTT_ANCHORS_V1 message or raw JSON.');
        const tail=text.slice(at+marker.length).trimStart();
        let depth=0, quoted=false, escaped=false, end=-1;
        if(tail[0]!=='{') throw new Error('Export JSON must follow LTT_ANCHORS_V1.');
        for(let i=0;i<tail.length;i++) {
          const ch=tail[i];
          if(quoted) { if(escaped) escaped=false; else if(ch==='\\') escaped=true; else if(ch==='"') quoted=false; }
          else if(ch==='"') quoted=true;
          else if(ch==='{') depth++;
          else if(ch==='}' && --depth===0) { end=i+1; break; }
        }
        if(end<0 || /ltt-anchors\/v1/.test(text.slice(0,at)+tail.slice(end))) throw new Error('Paste one unambiguous LTT_ANCHORS_V1 message or raw JSON.');
        json=tail.slice(0,end);
      }
      const packet=validateAnchorPacket(JSON.parse(json));
      // Validate the complete packet before changing either anchor or extension.
      packet.anchors.forEach((a,i)=>{setAnchorTime(`trendline-anchor-${i+1}-time`,a.timestamp_ms);$(`trendline-anchor-${i+1}-price`).value=a.price;anchorEpoch(`trendline-anchor-${i+1}-time`,`trendline-anchor-${i+1}-utc`);});
      if(Object.prototype.hasOwnProperty.call(packet,'right_extension')) $('trendline-right-extension').checked=packet.right_extension;
      anchorImportContext=anchorContext();
      $('trendline-import-preview').textContent='Success';
    } catch(err) { anchorImportFailure(err); }
  }
  function clearAnchorImportPreview() {
    retireAnchorImage();
    anchorImportContext='';
    if($('trendline-import-preview')) $('trendline-import-preview').textContent='';
  }
  async function importAnchorImage(file) {
    clearAnchorImportPreview();
    if(state.trendlineMutationPending) { anchorImportFailure(new Error('wait for the current draft request to finish.')); return; }
    if(!file || (file.type!=='image/png' && !(file.type==='' && /\.png$/i.test(file.name||'')))) {
      anchorImportFailure(new Error('paste or drop one PNG screenshot.')); return;
    }
    if((typeof location!=='undefined' && !['localhost','127.0.0.1','[::1]'].includes(location.hostname)) || file.size>6*1024*1024 || !state.trendlinePlansAvailable) {
      anchorImportFailure(new Error('use a PNG up to 6 MB in the local calculator.')); return;
    }
    const sequence=++anchorImageSeq, context=anchorContext(), form=anchorFormIds.map(id=>$(id).value), extension=$('trendline-right-extension').checked;
    const controller=new AbortController(); anchorImageController=controller; anchorImportContext=context;
    const current=()=>sequence===anchorImageSeq && context===anchorContext() && !state.trendlineMutationPending && extension===$('trendline-right-extension').checked && form.every((value,i)=>value===$(anchorFormIds[i]).value);
    $('trendline-import-preview').textContent='Reading screenshot...';
    try {
      const bytes=await file.arrayBuffer(); if(!current()) return;
      const result=await request('/api/calculator/anchor-image',{method:'POST',headers:{'content-type':'image/png'},body:bytes,signal:controller.signal});
      if(!current()) return;
      const packet=validateAnchorPacket(result.packet);
      $('trendline-import-text').value=JSON.stringify(packet);
      previewAnchorImport();
    } catch(err) {
      if(current() && err?.name!=='AbortError') { clearAnchorImportPreview(); anchorImportFailure(err); }
    } finally { if(sequence===anchorImageSeq) anchorImageController=null; }
  }
  function pasteAnchorImport(event) {
    // Read only the user's clipboard event; never request clipboard permission.
    if(!event.clipboardData) return;
    const images=Array.from(event.clipboardData.items||[]).filter(item=>item.kind==='file');
    if(images.length) {
      event.preventDefault();
      if(images.length!==1) { clearAnchorImportPreview(); anchorImportFailure(new Error('paste one screenshot at a time.')); return; }
      return importAnchorImage(images[0].getAsFile());
    }
    event.preventDefault(); clearAnchorImportPreview();
    if(state.trendlineMutationPending) { anchorImportFailure(new Error('wait for the current draft request to finish, then paste again.')); return; }
    $('trendline-import-text').value=event.clipboardData.getData('text/plain'); previewAnchorImport();
  }
  function dropAnchorImport(event) {
    event.preventDefault();
    const files=Array.from(event.dataTransfer?.files||[]);
    if(files.length!==1) { clearAnchorImportPreview(); anchorImportFailure(new Error('drop one PNG screenshot at a time.')); return; }
    return importAnchorImage(files[0]);
  }
  function syncTrendlineTriggerControls() {
    const mode = $('trendline-trigger-mode'); const direction = $('trendline-cross-direction');
    if (!mode || !direction) return;
    if (mode.value === 'touch') { direction.value = 'either'; direction.disabled = true; }
    else direction.disabled = false;
  }
  function trendlineExpiryAtMs() {
    const select = $('trendline-expiry'); const preset = select ? select.value : 'lifetime';
    if (preset === 'lifetime' || preset === 'keep') return preset === 'keep' ? (state.trendlineEditId ? undefined : state.trendlineDetachedExpiry?.value) : null;
    const now = new Date();
    if (preset === '1h') return now.getTime() + 60 * 60 * 1000;
    if (preset === '4h') return now.getTime() + 4 * 60 * 60 * 1000;
    if (preset === '1d') return now.getTime() + 24 * 60 * 60 * 1000;
    if (preset === '1w') return now.getTime() + 7 * 24 * 60 * 60 * 1000;
    if (preset === '1mo') {
      const d = new Date(now.getTime()); const day = d.getDate(); d.setDate(1); d.setMonth(d.getMonth() + 1);
      const last = new Date(d.getFullYear(), d.getMonth() + 1, 0).getDate(); d.setDate(Math.min(day, last)); return d.getTime();
    }
    throw new Error('Choose a valid trendline expiry preset.');
  }
  function trendlinePayload() {
    if(state.trendlineEditId && state.trendlineRestoreMissing?.length) throw new Error('Saved draft information is missing: '+state.trendlineRestoreMissing.join(', ')+'. Review the saved record before updating.');
    const a1 = anchorEpoch('trendline-anchor-1-time', 'trendline-anchor-1-utc');
    const a2 = anchorEpoch('trendline-anchor-2-time', 'trendline-anchor-2-utc');
    const p1 = $('trendline-anchor-1-price')?.value; const p2 = $('trendline-anchor-2-price')?.value;
    if (!state.resolvedSymbol) throw new Error('Resolve a canonical calculator instrument before saving a trendline plan.');
    if (!Number.isFinite(a1) || !Number.isFinite(a2) || !p1 || !p2) throw new Error('Both manual anchor times and positive prices are required.');
    if (!state.timeframe || !$('calc-risk').value || !$('calc-sl-ticks').value || !$('calc-rr').value) throw new Error('Complete the calculator risk, stop, R and timeframe fields first.');
    syncTrendlineTriggerControls();
    const expiry = trendlineExpiryAtMs();
    const payload = {
      calculation_context_id: state.quote?.calculation_context_id,
      asset: state.asset, broker: state.asset === 'crypto' ? 'bybit' : state.broker, account: state.account,
      instrument: state.resolvedSymbol, side: state.side, order_type: state.order_type, test_trade: state.test_mode === 'yes',
      limit_entry_price: state.order_type === 'limit' ? $('calc-limit').value : null,
      anchors: [{ timestamp_ms: Math.trunc(a1), price: p1 }, { timestamp_ms: Math.trunc(a2), price: p2 }],
      right_extension: !!$('trendline-right-extension').checked,
      trigger_mode: $('trendline-trigger-mode').value, cross_direction: $('trendline-cross-direction').value,
      trigger_price_basis: $('trendline-price-basis').value, tolerance_ticks: Number($('trendline-tolerance-ticks').value),
      risk_mode: state.risk_mode, risk_value: $('calc-risk').value, stop_loss_ticks: $('calc-sl-ticks').value,
      target_basis: (state.asset==='crypto' ? ($('trendline-target-basis')?.value || 'price_r') : 'net_r'), rr_target: $('calc-rr').value, timeframe: state.timeframe,
      setup: state.setup, pattern: state.pattern, ema: state.ema, vwap: state.vwap, aths_atls: state.aths_atls, round_number: state.round_number,
    };
    if (expiry !== undefined) payload.expiry_at_ms = expiry;
    return payload;
  }
  function resetTrendlineForm() {
    if($('trendline-target-basis'))$('trendline-target-basis').value='price_r';
    clearAnchorImport();
    state.trendlineEditId = ''; state.trendlineRestoreMissing=[]; state.trendlineDetachedExpiry=null;
    ['trendline-anchor-1-time','trendline-anchor-2-time','trendline-anchor-1-price','trendline-anchor-2-price'].forEach((id) => { const el=$(id); if(el) { el.value=''; delete el.dataset.anchorEpoch; delete el.dataset.anchorLocal; } });
    const extension=$('trendline-right-extension'); if(extension) extension.checked=true;
    const mode=$('trendline-trigger-mode'); if(mode) mode.value='touch'; const direction=$('trendline-cross-direction'); if(direction) direction.value='either';
    const basis=$('trendline-price-basis'); if(basis) basis.value='executable'; const tolerance=$('trendline-tolerance-ticks'); if(tolerance) tolerance.value='0';
    const expiry=$('trendline-expiry'); if(expiry) { expiry.innerHTML='<option value="lifetime">Lifetime</option><option value="1h">1 hour</option><option value="4h">4 hours</option><option value="1d">1 day</option><option value="1w">1 week</option><option value="1mo">1 month</option>'; expiry.value='lifetime'; }
    anchorEpoch('trendline-anchor-1-time','trendline-anchor-1-utc'); anchorEpoch('trendline-anchor-2-time','trendline-anchor-2-utc'); syncTrendlineTriggerControls();
    const save=$('trendline-save'); if(save) save.textContent='Save draft';
  }
  const trendlineDetailsOpen = new Map();
  const trendlineDetailsCollapse = new Set();
  function savedPlanDetails(plan) {
    const text=value=>value===null || value===undefined || value===''?'Not recorded':String(value);
    const date=value=>{
      if(value===null || value===undefined || value==='') return 'Not recorded';
      const d=new Date(Number(value));
      return Number.isFinite(d.getTime())?`UTC ${d.toISOString()} | Browser local ${localDateTime(value)} (${Intl.DateTimeFormat().resolvedOptions().timeZone})`:'Invalid saved time';
    };
    const riskUnit=plan.risk_mode==='fixed_aud'?' AUD':plan.risk_mode==='percent'?' %':'';
    const entries=[['Broker/account',`${text(plan.broker)} / ${text(plan.account)}`],['Instrument/side/timeframe',`${text(plan.instrument)} / ${text(plan.action)} / ${text(plan.timeframe)}`],
      ['Arm execution',plan.broker==='bybit'?`Actual Bybit ${text(plan.account)} broker order; Test Yes is classification`:plan.test_trade?'OANDA Test simulation':'Actual OANDA broker order'],['Test mode',typeof plan.test_trade==='boolean'?(plan.test_trade?'Yes':'No'):'Not recorded'],['Order',`${text(plan.order_intent)} | Limit price: ${text(plan.limit_entry_price)}`],
      ['Risk',`${text(plan.risk_mode)} | ${text(plan.risk_value)}${riskUnit}`],['Target basis',plan.target_basis==='price_r'?'Price R':'Net R (legacy/default)'],['Stop ticks / target R',`${text(plan.stop_loss_ticks)} / ${text(plan.rr_target)} R`],
      ['Trigger',`${text(plan.trigger_mode)} / ${text(plan.cross_direction)} / ${text(plan.trigger_price_basis)} | Tolerance: ${text(plan.tolerance_ticks)} ticks`],
      ['Extension',typeof plan.right_extension==='boolean'?(plan.right_extension?'On':'Off'):'Not recorded'],
      ['Expiry',plan.expiry_at_ms===null?'Lifetime':date(plan.expiry_at_ms)]];
    for(let i=0;i<2;i++) entries.push([`Anchor ${i+1}`,`${date(plan.anchors?.[i]?.timestamp_ms)} | Price: ${text(plan.anchors?.[i]?.price)}`]);
    for(const key of ['setup','pattern','ema','vwap','aths_atls','round_number']) entries.push([key,text(plan.order_metadata?.[key])]);
    return `<details data-tl-settings="${escapeHtml(plan.plan_id)}"${trendlineDetailsOpen.get(plan.plan_id)?' open':''}><summary>Saved settings (server record)</summary><div class="muted">`+entries.map(([label,value])=>`${escapeHtml(label)}: ${escapeHtml(value)}`).join('<br>')+'</div>'+trendlineEvaluationDetails(plan)+'<div class="muted">'+escapeHtml(String(plan.plan_id))+'</div></details>';
  }
  function trendlineEvaluationDetails(plan) {
    const item=plan.latest_evaluation;
    if(!item) return '';
    return `<div class="muted" role="status" style="overflow-wrap:anywhere;white-space:normal;min-width:0">Latest evaluation (revision ${escapeHtml(String(item.revision))}): ${escapeHtml(String(item.stage))} / ${escapeHtml(String(item.reason))}${item.pending_stage ? ` (checking ${escapeHtml(String(item.pending_stage))})` : ''}<br>${escapeHtml(JSON.stringify(item.inputs||{}))}${item.evaluation ? `<br>${escapeHtml(JSON.stringify(item.evaluation))}` : ''}</div>`;
  }
  function trendlineCardContent(plan) {
    let actions=plan.status==='draft' ? `<button type="button" data-tl-action="edit" data-tl-id="${escapeHtml(plan.plan_id)}">Edit</button><button type="button" data-tl-action="arm" data-tl-id="${escapeHtml(plan.plan_id)}">Arm</button><button type="button" data-tl-action="cancel" data-tl-id="${escapeHtml(plan.plan_id)}">Cancel</button>` : plan.status==='armed' ? `<button type="button" data-tl-action="cancel" data-tl-id="${escapeHtml(plan.plan_id)}">Cancel</button>` : '';
    if(plan.status==='armed' && plan.monitoring_eligible!==true) actions=`<button type="button" data-tl-action="arm" data-tl-id="${escapeHtml(plan.plan_id)}">Arm</button>`+actions;
    if(plan.status==='armed' && plan.monitoring_eligible===true) actions+=`<button type="button" data-tl-action="risk-edit" data-tl-id="${escapeHtml(plan.plan_id)}">Edit stop and target</button>`;
    if(plan.can_delete===true || plan.can_dismiss_calculator===true) actions+=`<button type="button" data-tl-action="delete" data-tl-id="${escapeHtml(plan.plan_id)}" title="Remove this card">Delete</button>`;
    return `<strong>${escapeHtml(plan.status==='armed' ? (plan.monitoring_eligible===true ? 'Armed and monitoring' : 'Paused') : plan.calculator_finish_kind==='closed'?'Closed':plan.calculator_finish_kind==='simulated'?'Simulated':plan.calculator_finish_kind==='confirm_finished'?'Submitted: close unverified':plan.status)} | ${escapeHtml(plan.broker)}/${escapeHtml(plan.account)} | ${escapeHtml(plan.instrument)}</strong>${savedPlanDetails(plan)}<div class="group">${actions}</div>`;
  }
  function updateRiskEditor() {
    const edit=state.trendlineRiskEdit;if(!edit)return;
    const plan=state.trendlinePlans.find(p=>p.plan_id===edit.planId);
    const active=plan?.status==='armed'&&plan.monitoring_eligible===true;
    const current=plan?.revision===edit.revision&&plan?.monitor_generation===edit.generation;
    edit.save.disabled=edit.pending||!active||!current;
    if(edit.basis)edit.basis.disabled=edit.pending;edit.cancel.disabled=edit.pending;edit.stop.disabled=edit.pending;edit.rr.disabled=edit.pending;
    edit.status.textContent=edit.pending?'Saving changes...':!active?'Plan is no longer monitoring; edit did not take effect. Attempted values retained.':!current?'Plan changed; edit did not take effect. Attempted values retained; Cancel edit and reopen current settings.':edit.message||'';
  }
  function renderTrendlinePlans() {
    const list=$('trendline-plan-list');if(!list)return;
    list.querySelectorAll('[data-tl-settings]').forEach(details=>{if(!trendlineDetailsCollapse.has(details.dataset.tlSettings)) trendlineDetailsOpen.set(details.dataset.tlSettings,details.open);});
    const edit=state.trendlineRiskEdit;
    if(!edit){
      list.innerHTML=state.trendlinePlans.length?state.trendlinePlans.map(plan=>`<div class="card" data-tl-plan="${escapeHtml(plan.plan_id)}"><div data-tl-content>${trendlineCardContent(plan)}</div></div>`).join(''):'<div class="muted">No local trendline plans saved.</div>';
    }else{
      // Keep the editor's outer card and mounted inputs through publications.
      const cards=Array.from(list.querySelectorAll('[data-tl-plan]'));
      for(const plan of state.trendlinePlans){
        let card=cards.find(node=>node.dataset.tlPlan===plan.plan_id);
        if(!card){card=document.createElement('div');card.className='card';card.dataset.tlPlan=plan.plan_id;card.innerHTML='<div data-tl-content></div>';list.appendChild(card);}
        card.querySelector('[data-tl-content]').innerHTML=trendlineCardContent(plan);
      }
      for(const card of cards){if(card.dataset.tlPlan!==edit.planId&&!state.trendlinePlans.some(plan=>plan.plan_id===card.dataset.tlPlan))card.remove();}
      updateRiskEditor();
    }
    list.querySelectorAll('[data-tl-settings]').forEach(details=>details.addEventListener('toggle',()=>{if(details.isConnected) trendlineDetailsOpen.set(details.dataset.tlSettings,details.open);}));
    trendlineDetailsCollapse.clear();
    list.querySelectorAll('[data-tl-action]').forEach(btn=>btn.addEventListener('click',()=>trendlineAction(btn.dataset.tlAction,btn.dataset.tlId)));
  }
  function openTrendlineRiskEditor(plan) {
    if(plan.status!=='armed'||plan.monitoring_eligible!==true)return;
    if(state.trendlineRiskEdit?.pending)return;
    state.trendlineRiskEdit?.node.remove();state.trendlineRiskEdit=null;renderTrendlinePlans();
    const card=Array.from($('trendline-plan-list').querySelectorAll('[data-tl-plan]')).find(node=>node.dataset.tlPlan===plan.plan_id);
    if(!card)return;
    const node=document.createElement('div');node.className='group';
    const input=(label,value,step)=>{const el=document.createElement('label');el.textContent=label+' ';const field=document.createElement('input');field.type='number';field.step=step;field.min=step==='1'?'1':'0';field.value=String(value);field.setAttribute('aria-label',label);el.appendChild(field);node.appendChild(el);return field;};
    const edit={planId:plan.plan_id,revision:plan.revision,generation:plan.monitor_generation,baseStop:plan.stop_loss_ticks,baseR:plan.rr_target,node,pending:false,message:''};
    edit.stop=input('Stop-loss ticks',plan.stop_loss_ticks,'1');edit.rr=input('Target R',plan.rr_target,'any');
    if(plan.broker==='bybit'){edit.basis=document.createElement('select');edit.basis.setAttribute('aria-label','Target basis');edit.basis.innerHTML='<option value="net_r">Net R (legacy)</option><option value="price_r">Price R (price distance)</option>';edit.basis.value=plan.target_basis||'net_r';node.appendChild(edit.basis);}
    edit.save=document.createElement('button');edit.save.type='button';edit.save.textContent='Save changes';edit.save.addEventListener('click',saveTrendlineRiskEdit);node.appendChild(edit.save);
    edit.cancel=document.createElement('button');edit.cancel.type='button';edit.cancel.textContent='Cancel edit';edit.cancel.addEventListener('click',()=>{if(edit.pending)return;edit.node.remove();state.trendlineRiskEdit=null;renderTrendlinePlans();});node.appendChild(edit.cancel);
    edit.status=document.createElement('span');edit.status.className='muted';edit.status.setAttribute('role','status');node.appendChild(edit.status);
    state.trendlineRiskEdit=edit;card.appendChild(node);updateRiskEditor();edit.stop.focus?.();
  }
  function riskDecimalKey(value) {
    const match=String(value).trim().match(/^\+?(?:(\d+)(?:\.(\d*))?|\.(\d+))(?:[eE]([+-]?\d+))?$/);
    if(!match)return null;
    const fraction=match[2]??match[3]??'';let digits=((match[1]||'')+fraction).replace(/^0+/,'');
    if(!digits)return '0';const trailing=digits.length-digits.replace(/0+$/,'').length;digits=digits.slice(0,digits.length-trailing);
    return digits+'e'+(BigInt(match[4]||0)-BigInt(fraction.length)+BigInt(trailing)).toString();
  }
  async function saveTrendlineRiskEdit() {
    const edit=state.trendlineRiskEdit;if(!edit||edit.pending||state.trendlineMutationPending||edit.save.disabled)return;
    const plan=state.trendlinePlans.find(p=>p.plan_id===edit.planId);if(!plan)return;
    const desiredStop=edit.stop.value,desiredR=edit.rr.value,changes={};
    if(desiredStop!==String(edit.baseStop))changes.stop_loss_ticks=desiredStop;
    if(desiredR!==String(edit.baseR))changes.rr_target=desiredR;
    if(edit.basis&&edit.basis.value!==(plan.target_basis||'net_r'))changes.target_basis=edit.basis.value;
    if(!Object.keys(changes).length){edit.message='No changes to save.';updateRiskEditor();return;}
    const live=plan.account==='live'&&(plan.broker==='bybit'||!plan.test_trade);
    if(live&&(typeof confirm!=='function'||!confirm(`Authorize revised ${plan.broker} Live ${plan.instrument} ${plan.action} plan: stop ${desiredStop} ticks, target ${desiredR} ${edit.basis?.value||plan.target_basis||'net_r'}, for actual broker execution?`)))return;
    edit.pending=true;state.trendlineMutationPending=true;++state.trendlineListRequestSeq;updateRiskEditor();
    let confirmed=null,errorText='';
    const applied=p=>p?.plan_id===edit.planId&&(p.target_basis||'net_r')===(edit.basis?.value||plan.target_basis||'net_r')&&p.risk_update?.from_revision===edit.revision&&p.risk_update?.saved_revision===edit.revision+1&&String(p.stop_loss_ticks).replace(/^0+/,'')===String(desiredStop).trim().replace(/^0+/,'')&&riskDecimalKey(p.rr_target)!==null&&riskDecimalKey(p.rr_target)===riskDecimalKey(desiredR);
    try{
      const data=await request(`/api/trendline-plans/${encodeURIComponent(edit.planId)}/risk`,{method:'PATCH',headers:{'content-type':'application/json'},body:JSON.stringify({...changes,revision:edit.revision,monitor_generation:edit.generation,...(live?{confirm_live_execution:true}:{})})});
      if(data.ok!==true||!applied(data.plan))throw new Error('Save acknowledgement did not confirm these revised values.');confirmed=data.plan;
    }catch(error){
      errorText=String(error.message||error);
      try{const data=await request('/api/trendline-plans',{cache:'no-store'});state.trendlinePlans=data.plans||[];const authoritative=state.trendlinePlans.find(p=>p.plan_id===edit.planId);if(applied(authoritative))confirmed=authoritative;}catch(_){errorText+=' Save status could not be confirmed; refresh before retry.';}
    }finally{
      ++state.trendlineListRequestSeq;edit.pending=false;state.trendlineMutationPending=false;
      if(confirmed){state.trendlinePlans=state.trendlinePlans.map(p=>p.plan_id===edit.planId?confirmed:p);edit.node.remove();state.trendlineRiskEdit=null;trendlineStatus('Stop and target saved on the same plan. Current state: '+confirmed.status+'.');notifyOpenOrdersStateChanged({action:'trendline'});}
      else edit.message=errorText+' Edit did not take effect or is not confirmed; attempted values retained.';
      renderTrendlinePlans();
    }
  }
  async function refreshTrendlinePlans() {
    if (!state.trendlinePlansAvailable || state.trendlineRiskEdit?.pending) return;
    const seq=++state.trendlineListRequestSeq;
    state.trendlineListLoading=true; try { const response=await request('/api/trendline-plans',{cache:'no-store'}); if(seq!==state.trendlineListRequestSeq) return; state.trendlinePlans=(response.plans||[]).filter(plan=>!plan.calculator_dismissal); if(typeof response.monitoring_active==='boolean') renderTrendlineMonitor({...state.trendlineMonitorStatus,running:response.monitoring_active}); renderTrendlinePlans(); } catch(err) { if(seq===state.trendlineListRequestSeq) trendlineStatus(String(err.message||err)); } finally { if(seq===state.trendlineListRequestSeq) state.trendlineListLoading=false; }
  }
  async function saveTrendlinePlan() {
    if (!state.trendlinePlansAvailable || state.trendlineMutationPending || state.trendlineMonitorPending) return;
    ++state.trendlineListRequestSeq; state.trendlineMutationPending=true; const save=$('trendline-save'); if(save) save.disabled=true;
    try { const payload=trendlinePayload(); const response=state.trendlineEditId ? await request(`/api/trendline-plans/${encodeURIComponent(state.trendlineEditId)}`,{method:'PATCH',headers:{'content-type':'application/json'},body:JSON.stringify(payload)}) : await post('/api/trendline-plans',payload); if(response.plan) {trendlineDetailsOpen.set(response.plan.plan_id,false);trendlineDetailsCollapse.add(response.plan.plan_id);} trendlineStatus(state.trendlineEditId ? 'Draft updated.' : 'Draft saved.'); resetTrendlineForm(); state.trendlinePlans=response.plan ? [response.plan,...state.trendlinePlans.filter((p)=>p.plan_id!==response.plan.plan_id)] : state.trendlinePlans; state.trendlineMutationPending=false; await refreshTrendlinePlans(); } catch(err) { trendlineStatus(String(err.message||err)); } finally { state.trendlineMutationPending=false; if(save) save.disabled=false; }
  }
  function editTrendlinePlan(plan) {
    if (!plan || plan.status!=='draft') return;
    // Hydrate the returned record directly: never simulate user clicks or fetch
    // a quote while selecting a saved draft. Retire asynchronous old context.
    if(symbolTimer) { clearTimeout(symbolTimer); symbolTimer=null; }
    for(const controller of [resolveController,journalController,specsController,state.quoteController]) controller?.abort();
    resolveController=null; resolveInFlight=null; journalController=null; specsController=null;
    ++state.quoteRequestSeq; ++state.trendlineListRequestSeq;
    clearAnchorImport();
    state.trendlineEditId=plan.plan_id; state.trendlineDetachedExpiry=null;
    state.trendlineRestoreMissing=['broker','account','instrument','action','order_intent','test_trade','anchors','right_extension','trigger_mode','cross_direction','trigger_price_basis','tolerance_ticks','expiry_at_ms','risk_mode','risk_value','stop_loss_ticks','rr_target','timeframe','order_metadata'].filter(key=>!Object.prototype.hasOwnProperty.call(plan,key) || (key!=='expiry_at_ms' && key!=='order_metadata' && plan[key]===null));
    state.asset=plan.broker==='bybit'?'crypto':plan.broker==='oanda'?'fx':'';
    state.broker=plan.broker??''; state.account=plan.account??'';
    if(state.asset==='fx') state.fx_broker=state.broker;
    state.side=plan.action??''; state.order_type=plan.order_intent??'';
    state.test_mode=typeof plan.test_trade==='boolean'?(plan.test_trade?'yes':'no'):'';
    state.risk_mode=plan.risk_mode??''; state.fx_risk_mode=state.risk_mode;
    state.timeframe=plan.timeframe??''; state.resolvedSymbol=plan.instrument??'';
    state.resolvedVenue=state.broker==='bybit'?'Bybit':state.broker==='oanda'?'OANDA':'';
    $('calc-symbol').value=state.resolvedSymbol; canonicalEl.textContent='Saved instrument: '+(state.resolvedSymbol||'Not recorded');
    if($('trendline-target-basis'))$('trendline-target-basis').value=plan.target_basis||'net_r';
    $('calc-risk').value=plan.risk_value??''; $('calc-sl-ticks').value=plan.stop_loss_ticks??''; $('calc-rr').value=plan.rr_target??'';
    $('calc-limit').value=plan.limit_entry_price??'';
    if($('calc-target-mode')) $('calc-target-mode').value='rr';
    syncTargetUi();
    // Render risk controls without updateRiskUiForAsset's crypto default coercion.
    riskToggleWrap.style.display=''; brokerToggleWrap.style.display=state.asset==='fx'?'':'none';
    $('calc-risk-label').textContent=state.risk_mode==='fixed_aud'?'Risk value (AUD)':state.risk_mode==='percent'?'Risk value (%)':'Risk mode not recorded';
    $('limit-wrap').style.display=state.order_type==='limit'?'':'none';
    syncAllToggleStates(); setTimeframeButtons();
    const metadata=plan.order_metadata||{};
    const controls={setup:['setup-toggle',setSetupButtons],pattern:['pattern-toggle',setPatternButtons],ema:['ema-toggle',setEmaButtons],vwap:['vwap-toggle',setVwapButtons],aths_atls:['aths-atls-toggle',setAthsAtlsButtons],round_number:['round-number-toggle',setRoundNumberButtons]};
    for(const [key,[id,render]] of Object.entries(controls)) {
      state[key]=metadata[key]??null; render();
      const root=$(id); if(!root) continue;
      const buttons=[...root.querySelectorAll('button')];
      if(state[key]!==null && !buttons.some(button=>button.dataset.v===state[key])) {
        root.innerHTML=buttons.map(button=>`<button type="button" data-v="${escapeHtml(button.dataset.v)}">${escapeHtml(button.textContent||button.dataset.v||'None')}</button>`).join('')+`<button type="button" data-v="${escapeHtml(state[key])}">${escapeHtml(state[key])} (saved)</button>`;
        root.querySelectorAll('button').forEach(button=>button.addEventListener('click',()=>{state[key]=button.dataset.v;syncToggleState(id,key);invalidateQuote();}));
      }
      syncToggleState(id,key);
    }
    const a=plan.anchors||[];
    for(let i=0;i<2;i++) {
      const id=`trendline-anchor-${i+1}-time`,anchor=a[i];
      if(anchor && Number.isSafeInteger(anchor.timestamp_ms)) setAnchorTime(id,anchor.timestamp_ms);
      else { $(id).value='';delete $(id).dataset.anchorEpoch;delete $(id).dataset.anchorLocal; }
      $(`trendline-anchor-${i+1}-price`).value=anchor?.price??'';
    }
    $('trendline-right-extension').checked=plan.right_extension===true;
    $('trendline-trigger-mode').value=plan.trigger_mode??''; $('trendline-cross-direction').value=plan.cross_direction??'';
    $('trendline-price-basis').value=plan.trigger_price_basis??''; $('trendline-tolerance-ticks').value=plan.tolerance_ticks??'';
    const expiry=$('trendline-expiry');
    expiry.innerHTML='<option value="keep">Keep saved expiry: '+escapeHtml(plan.expiry_at_ms===null?'Lifetime':plan.expiry_at_ms===undefined?'Not recorded':new Date(Number(plan.expiry_at_ms)).toISOString())+'</option><option value="lifetime">Lifetime</option><option value="1h">1 hour</option><option value="4h">4 hours</option><option value="1d">1 day</option><option value="1w">1 week</option><option value="1mo">1 month</option>';
    expiry.value='keep'; // API merges the existing absolute expiry; never restart its duration.
    invalidateQuote({status:'idle',reason:'Saved draft selected. Calculate separately if needed.'});
    if(journalEl) journalEl.innerHTML=''; if(specsEl) specsEl.innerHTML='';
    $('trendline-save').textContent='Update draft';
    anchorEpoch('trendline-anchor-1-time','trendline-anchor-1-utc'); anchorEpoch('trendline-anchor-2-time','trendline-anchor-2-utc');
    syncTrendlineTriggerControls(); trendlineStatus(`Editing draft ${String(plan.plan_id).slice(0,8)}. All saved settings restored; Update draft explicitly.`);
  }
  async function trendlineAction(action, planId) {
    if (state.trendlineMutationPending || state.trendlineMonitorPending) return; const plan=state.trendlinePlans.find((p)=>p.plan_id===planId);
    if (!plan) { trendlineStatus('Plan changed; refresh the list.'); return; }
    if(action==='edit') return editTrendlinePlan(plan);
    if(action==='risk-edit') return openTrendlineRiskEditor(plan);
    if(action==='delete') {
      if(!plan || (plan.can_delete!==true && plan.can_dismiss_calculator!==true)) { trendlineStatus('This plan is protected from deletion. Refresh the list.');return; }
      const finished=plan.can_dismiss_calculator===true;
      const needsConfirmation=finished && plan.calculator_finish_kind==='confirm_finished';
      if(needsConfirmation && (typeof confirm!=='function' || !confirm('I verified this trade is finished and has no remaining broker order. Remove only this calculator card?'))) return;
      ++state.trendlineListRequestSeq; state.trendlineMutationPending=true;
      try {
        const response=finished ? await post(`/api/trendline-plans/${encodeURIComponent(planId)}/dismiss-calculator`,{revision:plan.revision,...(needsConfirmation?{confirm_finished:true}:{})}) : await request(`/api/trendline-plans/${encodeURIComponent(planId)}`,{method:'DELETE'});
        if(response.ok!==true || (finished ? response.dismissed_plan_id!==planId || response.plan?.plan_id!==planId || response.plan?.calculator_dismissal?.plan_id!==planId || response.plan?.calculator_dismissal?.plan_revision!==plan.revision : response.deleted_plan_id!==planId)) throw new Error('Deletion was not confirmed; plan retained.');
        ++state.trendlineListRequestSeq;
        state.trendlinePlans=state.trendlinePlans.filter(item=>item.plan_id!==planId);
        if(state.trendlineEditId===planId) {
          state.trendlineDetachedExpiry={value:plan.expiry_at_ms};
          state.trendlineEditId='';state.trendlineRestoreMissing=[];
          clearAnchorImport();
          $('trendline-save').textContent='Save draft';
          trendlineStatus('Plan permanently deleted. Entered settings retained; the next explicit Save draft creates a new draft.');
        } else trendlineStatus(finished?'Finished card removed; execution history retained.':'Unused plan permanently deleted.');
        renderTrendlinePlans(); if(!finished) notifyOpenOrdersStateChanged({action:"trendline"}); state.trendlineMutationPending=false; await refreshTrendlinePlans();
      } catch(err) { trendlineStatus('Delete failed: '+String(err.message||err)); }
      finally { state.trendlineMutationPending=false; }
      return;
    }
    const liveArm=action==='arm' && plan?.account==='live' && (plan?.broker==='bybit' || !plan?.test_trade);
    if(liveArm && (typeof confirm!=='function' || !confirm(`Authorize this ${plan.broker} Live ${plan.instrument} ${plan.action} plan (${plan.target_basis||'net_r'} target basis) to submit an actual broker order${plan.broker==='bybit'?', including Test Yes':''}?`))) return;
    ++state.trendlineListRequestSeq; state.trendlineMutationPending=true;
    try { const response=await post(`/api/trendline-plans/${encodeURIComponent(planId)}/${action}`,action==='arm'?{revision:plan.revision,monitor_generation:plan.monitor_generation,...(liveArm?{confirm_live_execution:true}:{})}:{}); state.trendlinePlans=state.trendlinePlans.map((p)=>p.plan_id===planId?response.plan:p); renderTrendlinePlans(); notifyOpenOrdersStateChanged({action:"trendline"}); state.trendlineMutationPending=false; await refreshTrendlinePlans(); } catch(err) { trendlineStatus(String(err.message||err)); await refreshTrendlinePlans(); } finally { state.trendlineMutationPending=false; }
  }
  function initializeTrendlinePlans() {
    const panel=trendlinePanel(); if(!panel) return;
    const basis=document.createElement('label');basis.textContent='Bybit Trendline target basis ';const select=document.createElement('select');select.id='trendline-target-basis';select.innerHTML='<option value="price_r">Price R (price distance)</option><option value="net_r">Net R (all-in costs)</option>';basis.appendChild(select);panel.appendChild(basis);
    select.value='price_r';
    panel.style.display='none'; resetTrendlineForm();
    anchorFormIds.forEach(id=>$(id)?.addEventListener('input',()=>{
      delete $(id).dataset.anchorEpoch;delete $(id).dataset.anchorLocal;
      clearAnchorImport();
      if(id.endsWith('-time')) anchorEpoch(id,id.replace('-time','-utc'));
    }));
    $('trendline-import-text')?.addEventListener('input',previewAnchorImport);
    $('trendline-import-text')?.addEventListener('paste',pasteAnchorImport);
    $('trendline-import-text')?.addEventListener('drop',dropAnchorImport);
    $('trendline-import-text')?.addEventListener('dragover',event=>{event.preventDefault();});
    $('trendline-trigger-mode')?.addEventListener('change',syncTrendlineTriggerControls); $('trendline-save')?.addEventListener('click',saveTrendlinePlan); $('trendline-reset')?.addEventListener('click',resetTrendlineForm); $('trendline-refresh')?.addEventListener('click',refreshTrendlinePlans); $('trendline-monitor-stop')?.addEventListener('click',()=>trendlineMonitor('stop'));
  }
  function configureTrendlinePlans(bootstrap) {
    const panel=trendlinePanel(); if(!panel) return;
    state.trendlinePlansAvailable=bootstrap?.app_profile==='local' && bootstrap?.trendline_plans_available===true;
    panel.style.display=state.trendlinePlansAvailable?'':'none';
    if(state.trendlinePlansAvailable) { renderTrendlineMonitor(bootstrap?.trendline_monitoring||{running:false}); refreshTrendlinePlans(); }
  }

  function notifyOpenOrdersStateChanged(details = {}) {
    const message = {
      type: 'state-changed',
      action: details.action || 'submit',
      submittedAt: Date.now(),
      broker: String(details.broker || ''),
      account: String(details.account || ''),
      symbol: String(details.symbol || ''),
      calculationContextId: String(details.calculationContextId || ''),
      orderId: String(details.orderId || ''),
      orderLinkId: String(details.orderLinkId || ''),
    };
    try {
      if (typeof BroadcastChannel === 'function') {
        const channel = new BroadcastChannel('trading-tools-open-orders');
        channel.postMessage(message);
        channel.close();
      }
    } catch (_err) {}
    try {
      if (typeof localStorage !== 'undefined' && typeof localStorage.setItem === 'function') {
        localStorage.setItem('trading-tools-open-orders-event', JSON.stringify(message));
      }
    } catch (_err) {}
  }

  function updateRiskUiForAsset() {
    const isFx = state.asset === 'fx';
    riskToggleWrap.style.display = isFx ? '' : 'none';
    if (isFx) {
      state.risk_mode = state.fx_risk_mode || state.risk_mode || 'percent';
    } else {
      if (state.risk_mode === 'fixed_aud' || state.risk_mode === 'percent') {
        state.fx_risk_mode = state.risk_mode;
      }
      state.risk_mode = 'percent';
    }
    $('calc-risk-label').textContent = isFx ? 'Risk value (AUD or %)' : 'Risk value (%)';
    if (!isFx) {
      $('risk-toggle').querySelectorAll('button').forEach((b) => b.classList.toggle('active', b.dataset.v === 'percent'));
    }
    syncTargetUi();
  }

  function updateBrokerUiForAsset() {
    const isFx = state.asset === 'fx';
    if (brokerToggleWrap) brokerToggleWrap.style.display = isFx ? '' : 'none';
    if (isFx) {
      if (state.broker === 'oanda' || state.broker === 'pepperstone') state.fx_broker = state.broker;
      else state.broker = state.fx_broker || 'oanda';
    } else {
      if (state.broker === 'oanda' || state.broker === 'pepperstone') state.fx_broker = state.broker;
      state.broker = 'bybit';
      state.resolvedVenue = 'Bybit';
    }
    if (isPepperstoneFx() && state.webhook_mode === 'yes') {
      state.webhook_mode = 'no';
      toggleWebhookPanel(false);
      cleanupPendingWebhook();
    }
    if ($('pepperstone-account-type-wrap')) $('pepperstone-account-type-wrap').style.display = isPepperstoneFx() ? '' : 'none';
    syncToggleState('pepperstone-account-type-toggle', 'pepperstone_account_type');
    syncToggleState('broker-toggle', 'broker');
    syncToggleState('webhook-toggle', 'webhook_mode');
    syncTargetUi();
  }

  function currentSymbolInput() {
    return String($('calc-symbol').value || '').trim();
  }

  function adoptEffectiveRoute(payload, expectedInput) {
    if (!payload || (expectedInput !== undefined && currentSymbolInput() !== expectedInput)) return false;
    const effectiveAsset = String(payload.asset || '').trim().toLowerCase();
    const effectiveBroker = String(payload.broker || '').trim().toLowerCase();
    const canonicalSymbol = String(payload.symbol || '').trim().toUpperCase();
    if (!['crypto', 'fx'].includes(effectiveAsset) || !canonicalSymbol) return false;
    state.asset = effectiveAsset;
    if (effectiveAsset === 'fx') {
      if (!['oanda', 'pepperstone'].includes(effectiveBroker)) return false;
      state.broker = effectiveBroker;
      state.fx_broker = effectiveBroker;
    } else {
      state.broker = 'bybit';
    }
    state.resolvedSymbol = canonicalSymbol; syncAnchorImportContext();
    if (payload.chart_tick_size_default || payload.chart_tick_size) renderChartTickProfile(payload);
    updateRiskUiForAsset();
    updateBrokerUiForAsset();
    syncAllToggleStates();
    refreshPrewarmSchedule();
    canonicalEl.textContent = `Canonical symbol: ${canonicalSymbol}`;
    return true;
  }

  function toggleWebhookPanel(show) {
    webhookPanel.style.display = show ? '' : 'none';
    if (!show) {
      webhookUrlEl.textContent = '';
      webhookJsonEl.textContent = '';
      webhookPanel.dataset.pendingId = '';
      webhookPanel.dataset.endpoint = '';
      state.pendingWebhookDeleteUrl = '';
    }
  }

  async function cleanupPendingWebhook() {
    if (!state.pendingWebhookId) return;
    const staleId = state.pendingWebhookId;
    try {
      const deleteUrl = state.pendingWebhookDeleteUrl || `/api/pending-webhooks/${encodeURIComponent(staleId)}`;
      await request(deleteUrl, { method: 'DELETE' });
    } catch (err) {
      if (webhookStatusEl) webhookStatusEl.textContent = `Pending webhook cleanup failed: ${err?.message || err}`;
    }
    state.pendingWebhookId = '';
    state.pendingWebhookDeleteUrl = '';
    if (state.quote && state.quote.pending_webhook_id === staleId) {
      delete state.quote.pending_webhook_id;
      delete state.quote.webhook_payload_json;
      delete state.quote.webhook_endpoint;
    }
  }

  function syncToggleState(id, key) {
    const root = $(id);
    if (!root) return;
    root.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b.dataset.v === state[key]));
  }

  function syncAllToggleStates() {
    syncToggleState('account-toggle', 'account');
    syncToggleState('asset-toggle', 'asset');
    syncToggleState('broker-toggle', 'broker');
    syncToggleState('side-toggle', 'side');
    syncToggleState('order-toggle', 'order_type');
    syncToggleState('risk-toggle', 'risk_mode');
    syncToggleState('webhook-toggle', 'webhook_mode');
    syncToggleState('test-toggle', 'test_mode');
  }

  function setToggle(id, key, onChange) {
    const root = $(id);
    if (!root) return;
    root.querySelectorAll('button').forEach((btn) => {
      btn.addEventListener('click', () => {
        const ariaDisabled = typeof btn.getAttribute === 'function' ? btn.getAttribute('aria-disabled') : btn.ariaDisabled;
        if (btn.disabled || ariaDisabled === 'true') return;
        state[key] = btn.dataset.v; syncAnchorImportContext();
        if (key === 'risk_mode' && state.asset === 'fx') {
          state.fx_risk_mode = state.risk_mode;
        }
        syncToggleState(id, key);
        invalidateQuote({ status: state.hasCalculatedOnce ? 'stale' : 'idle', reason: 'Quote changed. Recalculate before submitting.' });
        if (key === 'order_type') syncPepperstoneStrategyUi();
        if (key === 'webhook_mode' && state.webhook_mode !== 'yes') {
          toggleWebhookPanel(false);
          cleanupPendingWebhook();
        }
        if (typeof onChange === 'function') onChange();
        syncAllToggleStates();
        syncExpiryControls();
        if(['pepperstone_account_type','side','order_type','risk_mode'].includes(key))refreshStopContext();else renderStopGuidance();
      });
    });
  }

  async function loadBootstrapCapability() {
    try {
      const bootstrap = await request('/api/calculator/bootstrap', { cache: 'no-store' });
      state.localExpiryAvailable = bootstrap?.app_profile === 'local';
      syncExpiryControls();
      configureTrendlinePlans(bootstrap);
      state.webhookCapability = bootstrap?.webhook || null;
      const yesBtn = $('webhook-toggle').querySelectorAll('button')[1];
      if (state.webhookCapability && state.webhookCapability.available === false) {
        state.webhook_mode = 'no';
        yesBtn.disabled = true;
        if (typeof yesBtn.setAttribute === 'function') yesBtn.setAttribute('aria-disabled', 'true');
        else yesBtn.ariaDisabled = 'true';
        yesBtn.title = state.webhookCapability?.unavailable_message || webhookUnavailableMessage();
        let warn = state.webhookCapability?.unavailable_message || webhookUnavailableMessage();
        const msg = String(state.webhookCapability?.unavailable_message || '');
        if ((msg.includes('PUBLIC_WEBHOOK_BASE_URL') || (bootstrap?.app_profile === 'local' && !msg.includes('RENDER_CALCULATOR_BASE_URL')))) {
          warn = 'Stale local server code detected. Restart local master from the replaced CODEX-master folder.';
        }
        if (webhookStatusEl) webhookStatusEl.textContent = warn;
      } else {
        yesBtn.disabled = false;
        if (typeof yesBtn.removeAttribute === 'function') yesBtn.removeAttribute('aria-disabled');
        else yesBtn.ariaDisabled = '';
        yesBtn.title = '';
        if (webhookStatusEl) webhookStatusEl.textContent = '';
      }
    } catch (_err) {
      configureTrendlinePlans(null);
      state.webhookCapability = null;
      if (webhookStatusEl) webhookStatusEl.textContent = 'Webhook availability could not be verified; server will validate on calculate.';
    }
  }

  function setTimeframeButtons() {
    const root = $('timeframe-toggle');
    root.innerHTML = TIMEFRAMES.map(([tf,label]) => `<button type="button" data-v="${tf}" class="${tf === state.timeframe ? 'active' : ''}">${label}</button>`).join('');
    root.querySelectorAll('button').forEach((btn) => {
      btn.addEventListener('click', () => {
        root.querySelectorAll('button').forEach((b) => b.classList.remove('active'));
        btn.classList.add('active');
        state.timeframe = btn.dataset.v; syncAnchorImportContext();
      });
    });
  }
  function setSetupButtons() {
    const root = $('setup-toggle'); if (!root) return;
    const opts = [['','None'],['Pullback','pullback'],['Breakout','breakout'],['News Scalp','news scalp']];
    root.innerHTML = opts.map(([v,l])=>`<button type="button" data-v="${v}" class="${v===state.setup?'active':''}">${l}</button>`).join('');
    root.querySelectorAll('button').forEach((btn)=>btn.addEventListener('click',()=>{state.setup=btn.dataset.v||''; setSetupButtons(); invalidateQuote();}));
  }
  function setPatternButtons() {
    const root = $('pattern-toggle'); if (!root) return;
    const opts = [['','None'],['range','range'],['channel','channel']];
    root.innerHTML = opts.map(([v,l])=>`<button type="button" data-v="${v}" class="${v===state.pattern?'active':''}">${l}</button>`).join('');
    root.querySelectorAll('button').forEach((btn)=>btn.addEventListener('click',()=>{state.pattern=btn.dataset.v||''; setPatternButtons(); invalidateQuote();}));
  }
  function setEmaButtons() {
    const root = $('ema-toggle'); if (!root) return;
    const opts = [['','None'],['9','9'],['20','20']];
    root.innerHTML = opts.map(([v,l])=>`<button type="button" data-v="${v}" class="${v===state.ema?'active':''}">${l}</button>`).join('');
    root.querySelectorAll('button').forEach((btn)=>btn.addEventListener('click',()=>{state.ema=btn.dataset.v||''; setEmaButtons(); invalidateQuote();}));
  }
  function setVwapButtons() {
    const root = $('vwap-toggle'); if (!root) return;
    const opts = [['','None'],['Yes','Yes'],['No','No']];
    root.innerHTML = opts.map(([v,l])=>`<button type="button" data-v="${v}" class="${v===state.vwap?'active':''}">${l}</button>`).join('');
    root.querySelectorAll('button').forEach((btn)=>btn.addEventListener('click',()=>{state.vwap=btn.dataset.v||''; setVwapButtons(); invalidateQuote();}));
  }
  function setAthsAtlsButtons() {
    const root = $('aths-atls-toggle'); if (!root) return;
    const opts = [['','None'],['All-Time High','All-Time High'],['All-Time Low','All-Time Low']];
    root.innerHTML = opts.map(([v,l])=>`<button type="button" data-v="${v}" class="${v===state.aths_atls?'active':''}">${l}</button>`).join('');
    root.querySelectorAll('button').forEach((btn)=>btn.addEventListener('click',()=>{state.aths_atls=btn.dataset.v||''; setAthsAtlsButtons(); invalidateQuote();}));
  }
  function setRoundNumberButtons() {
    const root = $('round-number-toggle'); if (!root) return;
    const opts = [['','None'],['Yes','Yes'],['No','No']];
    root.innerHTML = opts.map(([v,l])=>`<button type="button" data-v="${v}" class="${v===state.round_number?'active':''}">${l}</button>`).join('');
    root.querySelectorAll('button').forEach((btn)=>btn.addEventListener('click',()=>{state.round_number=btn.dataset.v||''; setRoundNumberButtons(); invalidateQuote();}));
  }

  let stopGuidance=null, stopGuidanceKey='', stopGuidanceReceived=0, stopRefreshTimer=null, guidanceController=null;
  const stopContext=()=>JSON.stringify([state.asset,state.broker,state.account,currentSymbolInput(),state.pepperstone_account_type,razorEstimateEnabled(),state.side,usesChartEntry(),state.order_type,$('calc-limit')?.value,state.risk_mode,$('calc-risk')?.value,$('calc-chart-tick-size-override-enabled')?.checked,$('calc-chart-tick-size')?.value]);
  // The existing quote, risk, target and preset contract counts whole chart ticks.
  // Scale decimal strings together so grid checks never round a requested stop.
  function stopScale(raw, units) {
    const fields = [raw, units.chart, units.point, units.pip, units.trade].map(value => String(value ?? '').trim());
    if (fields.some(s => !/^\d{1,16}(?:\.\d{1,16})?$/.test(s))) {
      throw new Error('Enter a positive decimal distance and wait for verified MT5 units.');
    }
    const digits = Math.max(...fields.map(s => (s.split('.')[1] || '').length));
    const scale = 10n ** BigInt(digits);
    const [value, chart, points, pips, trade] = fields.map(s => {
      const [integer, fraction=''] = s.split('.');
      return BigInt(integer + fraction.padEnd(digits, '0'));
    });
    if (![value, chart, points, pips, trade].every(v => v > 0n)) throw new Error('Positive distance and symbol increments required.');
    function ratio(a,b) {
      let result = String(a/b), remainder = a%b;
      if (remainder) result += '.';
      for (let i=0; remainder && i<32; i++) {
        remainder *= 10n;
        result += String(remainder/b);
        remainder %= b;
      }
      return remainder ? String(a)+'/'+String(b) : result;
    }
    const sizes = {chart, points, pips, trade};
    const describe = price => [ratio(price,pips)+' pips', ratio(price,points)+' MT5 points',
      ratio(price,trade)+' trade ticks', ratio(price,scale)+' price'].join(' · ');
    return {value, scale, sizes, describe, ratio};
  }

  function syncStopUnit() {
    const unit = $('calc-stop-unit');
    if (!unit) return;
    const fx = isPepperstoneFx();
    unit.style.display = fx ? '' : 'none';
    $('calc-stop-label').textContent = fx ? 'Stop-loss distance' : 'Stop-loss ticks';
    const field = $('calc-sl-ticks');
    field.step = fx && unit.value === 'pips' ? 'any' : '1';
    field.min = field.step === 'any' ? '0' : '1';
    if (!fx) $('calc-stop-equivalent').textContent = '';
  }

  function stopMeasurement() {
    const raw = $('calc-sl-ticks').value;
    const unit = $('calc-stop-unit')?.value || 'chart';
    if (!isPepperstoneFx() || !$('calc-stop-unit')) return {ticks:raw};
    const legacy = unit === 'chart';
    const override = $('calc-chart-tick-size-override-enabled')?.checked;
    const chart = override ? $('calc-chart-tick-size').value.trim() : emaUnits?.chart;
    if (override && !chart) throw new Error('Enter the chart increment or disable the override.');
    if (emaUnits?.key !== stopContext() || !emaUnits.trade || !emaUnits.pip) {
      if (legacy) return {ticks:raw};
      throw new Error(emaUnits?.key === stopContext() && emaUnits.issue ||
        'Resolve the FX symbol and check the matching Trader export for pip, point and trade tick sizes.');
    }
    const {value,scale,sizes,describe,ratio} = stopScale(raw,{...emaUnits,chart});
    if (!sizes[unit] || (unit !== 'pips' && value%scale)) throw new Error('Enter a whole count of points or ticks.');
    const product = value*sizes[unit];
    if (product%scale || product/scale%sizes.points || product/scale%sizes.trade)
      throw new Error('Stop is off the MT5 point or trade tick grid. No rounding applied.');
    const price = product/scale;
    if (price%sizes.chart) {
      let step=sizes.chart, remainder=sizes.points;
      while (remainder) [step,remainder]=[remainder,step%remainder];
      return {ticks:String(price/step), equivalent:describe(price), quantum:ratio(step,scale),
        factor:sizes.chart/step, bound:n=>describe(n*sizes.chart)};
    }
    return {ticks:String(price/sizes.chart), equivalent:describe(price), bound:n=>describe(n*sizes.chart)};
  }

  function renderStopGuidance() {
    syncStopUnit();
    const el=$('calc-stop-guidance');if(!el)return;
    el.style.display=isPepperstoneFx()?'':'none';if(!isPepperstoneFx())return;
    const invalid=reason=>'Invalid \u2014 '+reason;
    const pending='Pending \u2014 waiting for a current MT5 quote';
    const output=$('calc-stop-equivalent');
    if(output)output.textContent='';
    let measurement;
    try { measurement=stopMeasurement(); }
    catch(error){el.textContent=invalid(error.message);return;}
    if(output)output.textContent=measurement.equivalent || '';
    const raw=String(measurement.ticks).trim();
    if(!/^\d+$/.test(raw) || BigInt(raw)===0n){el.textContent=invalid('enter a positive whole number of ticks');return;}
    const g=stopGuidance;
    if(!g || stopGuidanceKey!==stopContext()){el.textContent=pending;return;}
    const elapsed=(Date.now()-stopGuidanceReceived)/1000;
    const current=Number.isFinite(g.valid_for_seconds) && g.valid_for_seconds>0 && elapsed>=0 && elapsed<g.valid_for_seconds;
    const partial=g.state==='pending' || !current;
    const whole=value=>value!==null && value!==undefined && /^\d+$/.test(String(value))?BigInt(String(value)):null;
    // An expired quote supplies no live bounds; only explicit static bounds survive.
    const minimum=whole(partial?g.static_minimum_ticks:g.minimum_ticks);
    const maximum=whole(partial?g.static_maximum_ticks:g.maximum_ticks);
    const step=whole(g.step_ticks),n=BigInt(raw);
    const staticEntryBlocked=g.state==='blocked' && /entry price.*grid/i.test(String(g.reason||''));
    if(staticEntryBlocked){el.textContent=invalid('entry price is off-grid');return;}
    if(g.state==='blocked' && current){
      el.textContent=invalid(g.limit_entry_state==='invalid'?'limit entry is too close or on the wrong side':/no stop fits/i.test(String(g.reason||''))?'no stop fits the current bounds':'entry is blocked');return;
    }
    const bound=n=>measurement.bound ? measurement.bound(n) : n+' ticks';
    const cap=measurement.bound && (partial?g.static_maximum_source:g.maximum_source);
    if(measurement.quantum){
      el.textContent='Using exact increment '+measurement.quantum+' for this quote. Calculate for current bounds.';
      return;
    }
    if(output && measurement.bound && current && minimum!==null && maximum!==null)
      output.textContent += ' | Minimum '+bound(minimum)+' | Maximum '+bound(maximum)+(cap?' — '+cap:'');
    if(minimum!==null && n<minimum){el.textContent=invalid('minimum '+bound(minimum));return;}
    if(maximum!==null && n>maximum){el.textContent=invalid('maximum '+bound(maximum)+(cap?' — '+cap:''));return;}
    if(step!==null && step>0n && n%step!==0n){el.textContent=invalid('use steps of '+bound(step));return;}
    const delayed = g.condition === 'stale_quote' && g.reason ? g.reason : pending;
    el.textContent=g.state==='ready' && current && minimum!==null && step!==null && step>0n?'Valid':delayed;
  }
  function receiveStopGuidance(g,key) {if(key!==stopContext())return;stopGuidance=g||null;stopGuidanceKey=key;stopGuidanceReceived=Date.now();renderStopGuidance();scheduleStopGuidanceRefresh();}
  function scheduleStopGuidanceRefresh(){
    if(stopRefreshTimer!==null)clearTimeout(stopRefreshTimer);stopRefreshTimer=null;
    if(!isPepperstoneFx() || !currentSymbolInput() || !state.resolvedSymbol)return;
    const wait=stopGuidance?.state==='pending'?10000:Math.max(5000,Math.min(30000,((stopGuidance?.valid_for_seconds||15)-5)*1000));
    stopRefreshTimer=setTimeout(()=>{stopRefreshTimer=null;if(document.hidden || !isPepperstoneFx() || resolveController || guidanceController){scheduleStopGuidanceRefresh();return;}resolveSymbolAndLoad({guidanceOnly:true});},wait);
  }
  function refreshStopContext(){renderStopGuidance();if(isPepperstoneFx())resolveSymbolAndLoad();}

  async function resolveSymbolAndLoad({guidanceOnly=false}={}) {
    const symbol = currentSymbolInput();
    const guidanceKey=stopContext();
    if (isPepperstoneFx() && /^[A-Za-z]{1,5}$/.test(symbol)) {
      resolveController?.abort();
      guidanceController?.abort();
      invalidateQuote();
      state.resolvedSymbol='';
      canonicalEl.textContent='Enter the complete FX pair, e.g. EURUSD.';
      renderChartTickProfile({chart_tick_size_default:'Incomplete symbol',chart_tick_size_source:canonicalEl.textContent});
      renderStopGuidance();
      return;
    }
    renderStopGuidance();
    if(!guidanceOnly){invalidateQuote();canonicalEl.textContent='';if(guidanceController)guidanceController.abort();}
    if (!symbol) {
      if(!guidanceOnly){loadJournalSummary('');loadInstrumentSpecs('');}
      return;
    }
    if(guidanceOnly && (!isPepperstoneFx() || document.hidden))return;
    if(guidanceOnly){if(guidanceController)guidanceController.abort();}else if(resolveController)resolveController.abort();
    const controller = new AbortController();
    if(guidanceOnly)guidanceController=controller;else resolveController=controller;
    const timeout=setTimeout(()=>controller.abort(),guidanceOnly?5000:15000);
    try {
      const requestedBroker = state.asset === 'fx' ? state.broker : 'bybit';
      const guidanceParams=new URLSearchParams({side:state.side,order_type:usesChartEntry()?'chart_entry':state.order_type,entry_price:$('calc-limit')?.value||'',risk_mode:state.risk_mode,risk_value:$('calc-risk')?.value||'',pepperstone_account_type:state.pepperstone_account_type||'razor',estimate_razor_from_standard:String(razorEstimateEnabled()),chart_tick_size:$('calc-chart-tick-size-override-enabled')?.checked?$('calc-chart-tick-size')?.value||'':''});
      const lookup = request(`/api/calculator/instrument?asset=${encodeURIComponent(state.asset)}&broker=${encodeURIComponent(requestedBroker)}&account=${encodeURIComponent(state.account)}&symbol=${encodeURIComponent(symbol)}&${guidanceParams}`, { signal: controller.signal });
      if(!guidanceOnly)resolveInFlight=lookup;
      const instrument = await lookup;
      if ((guidanceOnly?guidanceController:resolveController) !== controller || guidanceKey!==stopContext())return;
      if(guidanceOnly){if(instrument.broker!=='pepperstone'||chartSymbolKey(instrument.symbol)!==chartSymbolKey(state.resolvedSymbol))return;}
      else if(!adoptEffectiveRoute(instrument,symbol))return;
      emaUnits = {key:stopContext(), point:instrument.mt5_point_size, pip:instrument.ema_offset_pip_size,
        chart:instrument.chart_tick_size_default, trade:instrument.mt5_trade_increment,
        issue:instrument.pepperstone_mt5_point_status?.reason || instrument.pepperstone_stop_guidance?.reason};
      renderEmaEquivalent();
      receiveStopGuidance(instrument.pepperstone_stop_guidance,stopContext());
      if(!guidanceOnly){loadJournalSummary(state.resolvedSymbol);loadInstrumentSpecs(state.resolvedSymbol);prewarmQuoteDependencies(state.resolvedSymbol);}
    } catch (e) {
      if(isPepperstoneFx() && guidanceKey===stopContext() && (guidanceOnly?guidanceController:resolveController)===controller){
        const issue='Instrument lookup failed. Check the symbol and Trader export, then re-enter the symbol.';
        emaUnits={key:guidanceKey,issue};
        renderChartTickProfile({chart_tick_size_default:'Unavailable',chart_tick_size_source:issue});
        receiveStopGuidance(null,guidanceKey);
      }
      if(guidanceOnly)return;
      if (e.name === 'AbortError') {
        return;
      }
      if (resolveController !== controller || currentSymbolInput() !== symbol) return;
      state.resolvedSymbol = '';
      canonicalEl.textContent = '';
      loadJournalSummary('');
      loadInstrumentSpecs('');
    } finally {
      if(timeout!==null)clearTimeout(timeout);
      if(guidanceOnly){if(guidanceController===controller)guidanceController=null;scheduleStopGuidanceRefresh();}
      else if (resolveController === controller) {resolveController=null;resolveInFlight=null;}
    }
  }


  async function prewarmQuoteDependencies(symbol) {
    const expectedContext = {
      account: String(state.account || '').toLowerCase(),
      asset: String(state.asset || '').toLowerCase(),
      symbol: String(symbol || '').toUpperCase(),
    };
    try {
      if (!symbol || state.asset !== 'crypto') return;
      state.quotePrewarmPromise = post('/api/calculator/prewarm', { asset: state.asset, account: state.account, symbol: expectedContext.symbol });
      const status = await state.quotePrewarmPromise;
      const currentContext = {
        account: String(state.account || '').toLowerCase(),
        asset: String(state.asset || '').toLowerCase(),
        symbol: String(state.resolvedSymbol || '').toUpperCase(),
      };
      if (currentContext.account !== expectedContext.account || currentContext.asset !== expectedContext.asset || currentContext.symbol !== expectedContext.symbol) return;
      setPrewarmStatus(status);
    } catch (_e) {}
    finally { state.quotePrewarmPromise = null; }
  }
  async function prewarmAccountDependencies() {
    const expectedContext = {
      account: String(state.account || '').toLowerCase(),
      asset: String(state.asset || '').toLowerCase(),
      symbol: '',
    };
    try {
      if (state.asset !== 'crypto') return;
      state.quotePrewarmPromise = post('/api/calculator/prewarm-account', { asset: state.asset, account: state.account });
      const status = await state.quotePrewarmPromise;
      const currentContext = {
        account: String(state.account || '').toLowerCase(),
        asset: String(state.asset || '').toLowerCase(),
        symbol: '',
      };
      if (currentContext.account !== expectedContext.account || currentContext.asset !== expectedContext.asset) return;
      setPrewarmStatus(status);
    } catch (_e) {}
    finally { state.quotePrewarmPromise = null; }
  }

  function debounceSymbolResolve() {
    if (symbolTimer) clearTimeout(symbolTimer);
    symbolTimer = setTimeout(resolveSymbolAndLoad, 250);
  }

  webhookCopyBtn.addEventListener('click', async () => {
    const text = webhookJsonEl.textContent || '';
    if (!text.trim()) {
      errorEl.textContent = 'No webhook JSON to copy.';
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      okEl.textContent = 'Webhook JSON copied.';
    } catch (err) {
      errorEl.textContent = `Copy failed: ${err?.message || err}`;
    }
  });
  webhookCopyUrlBtn.addEventListener('click', async () => {
    const text = webhookUrlEl.textContent || '';
    if (!text.trim()) {
      errorEl.textContent = 'No webhook URL to copy.';
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      okEl.textContent = 'Webhook URL copied.';
    } catch (err) {
      errorEl.textContent = `Copy failed: ${err?.message || err}`;
    }
  });

  $('calc-symbol').addEventListener('input', () => {
    syncChartTickOverrideForSymbol();
    if ($('calc-chart-tick-auto')) $('calc-chart-tick-auto').value = 'Resolving…';
    if ($('calc-chart-tick-source')) $('calc-chart-tick-source').textContent = 'Resolving automatic symbol profile';
    invalidateQuote({ clearResults: false, status: state.hasCalculatedOnce ? 'stale' : 'idle', reason: 'Quote changed. Recalculate before submitting.' });
    state.resolvedSymbol = ''; syncAnchorImportContext();
    canonicalEl.textContent = '';
    debounceSymbolResolve();
  });

  $('calc-stop-unit')?.addEventListener('change', () => {
    chosenStopUnits.set(chartSymbolKey($('calc-symbol').value), $('calc-stop-unit').value);
    invalidateQuote({clearResults:true});
    renderStopGuidance();
  });
  ['calc-limit', 'calc-sl-ticks', 'calc-rr', 'calc-tp-ticks', 'calc-chart-tick-size', 'calc-risk'].forEach((id) => {
    const el = $(id);
    if (!el) return;
    ['input', 'change'].forEach((evt) => el.addEventListener(evt, () => {
      if (id === 'calc-chart-tick-size') {
        const key = chartSymbolKey($('calc-symbol')?.value);
        if (key && $('calc-chart-tick-size-override-enabled')?.checked) state.chartTickOverrides[key] = String(el.value || '').trim();
      }
      invalidateQuote({ clearResults: false });
      if(id==='calc-sl-ticks')renderStopGuidance();else if(['calc-limit','calc-risk','calc-chart-tick-size'].includes(id))refreshStopContext();
    }));
  });
  $('calc-chart-tick-size-override-enabled')?.addEventListener('change', () => {
    const enabled = $('calc-chart-tick-size-override-enabled').checked;
    const field = $('calc-chart-tick-size');
    if (field) {
      field.disabled = !enabled;
      field.style.display = enabled ? '' : 'none';
      if (!enabled) field.value = '';
    }
    const key = chartSymbolKey($('calc-symbol')?.value);
    if (key) state.chartTickOverrides[key] = enabled ? String(field?.value || '').trim() : '';
    invalidateQuote({ clearResults: false });
    refreshStopContext();
  });
  for (const [id, event] of [
    ['calc-pepperstone-strategy', 'change'],
    ['calc-pepperstone-trendline-name', 'input'],
    ['calc-pepperstone-ema-period', 'input'],
    ['calc-ema-offset', 'input'], ['calc-ema-offset-unit', 'change'],
  ]) {
    $(id)?.addEventListener(event, () => {
      invalidateQuote();
      renderEmaEquivalent();
      if (id === 'calc-pepperstone-strategy') {
        syncPepperstoneStrategyUi();
        refreshStopContext();
      }
    });
  }
  $('calc-rr')?.addEventListener('blur', () => {
    commissionPreviewActive = true;
    if (!state.quote && state.quoteStatus !== 'calculating') scheduleCommissionPreview(0);
  });
  $('calc-target-mode')?.addEventListener('change', () => {
    syncTargetUi();
    invalidateQuote({ clearResults: false });
  });

  $('calc-quote').addEventListener('click', async () => {
    expirySubmissionLocked = false;
    syncExpiryControls();
    clearMessages();
    toggleWebhookPanel(false);
    if (isPepperstoneFx()) {
      // Calculate resolves this form itself. A prior input debounce must not
      // invalidate its authoritative quote after it has already been sent.
      if (symbolTimer !== null) { clearTimeout(symbolTimer); symbolTimer = null; }
      if (resolveController) resolveController.abort();
      resolveController = null; resolveInFlight = null;
    }
    if (state.quoteController) state.quoteController.abort();
    if (journalController) journalController.abort();
    state.quoteController = new AbortController();
    const quoteSoftTimeoutMs = 5000;
    const quoteTimeoutMs = 15000;
    state.quoteRequestSeq += 1;
    const seq = state.quoteRequestSeq;
    const softTimeoutId = safeTimeout(() => Promise.resolve().then(() => {
      if (seq === state.quoteRequestSeq) setQuoteStatus('Still calculating… waiting for upstream quote dependencies.');
    }), quoteSoftTimeoutMs);
    const timeoutId = safeTimeout(() => Promise.resolve().then(() => state.quoteController && state.quoteController.abort()), quoteTimeoutMs);
    state.hasCalculatedOnce = true;
    const quoteBtn = $('calc-quote');
    const defaultLabel = quoteBtn.dataset.defaultLabel || quoteBtn.textContent || 'Calculate';
    quoteBtn.dataset.defaultLabel = defaultLabel;
    quoteBtn.disabled = true;
    quoteBtn.textContent = 'Calculating…';
    if($('calc-results-disclosure')) $('calc-results-disclosure').open=false;
    invalidateQuote({ status: 'calculating', reason: 'Calculating position…' });
    try {
      if (state.webhook_mode === 'yes' && state.webhookCapability && state.webhookCapability.available === false) {
        const detail = {
          message: state.webhookCapability.unavailable_message || webhookUnavailableMessage(),
          debug: {
            webhook: 'yes',
            webhook_origin_host: state.webhookCapability.webhook_origin_host,
            webhook_endpoint_url: state.webhookCapability.webhook_endpoint_url,
            public_webhook_base_url: state.webhookCapability.public_webhook_base_url,
            app_profile: state.webhookCapability.app_profile,
            app_instance_id: state.webhookCapability.app_instance_id,
            resolution: state.webhookCapability.resolution,
          },
        };
        invalidateQuote({ status: 'error', reason: 'Quote failed. Recalculate before submitting.' });
        errorEl.textContent = detail.message;
        renderErrorDebug(detail);
        toggleWebhookPanel(false);
        return;
      }
      if (isPepperstoneFx() && state.webhook_mode === 'yes') {
        state.webhook_mode = 'no';
        syncToggleState('webhook-toggle', 'webhook_mode');
        toggleWebhookPanel(false);
        cleanupPendingWebhook();
      }
      if (state.asset === 'crypto' && !state.resolvedSymbol && resolveInFlight) {
        try { await Promise.race([resolveInFlight, new Promise((r) => setTimeout(r, 800))]); } catch (_e) {}
      }
      if (state.asset === 'crypto' && state.quotePrewarmPromise) setQuoteStatus('Preparing quote data…');
      const submittedSymbol = currentSymbolInput();
      const payload = {
        ...state,
        ...calculationInputs(),
        submitted_symbol: submittedSymbol,
        symbol: state.resolvedSymbol || submittedSymbol,
        webhook: state.webhook_mode,
        test: state.test_mode,
        setup: state.setup,
        pattern: state.pattern,
        ema: state.ema,
        vwap: state.vwap,
        aths_atls: state.aths_atls,
        round_number: state.round_number,
        pending_webhook_id: state.webhook_mode === 'yes' ? (state.pendingWebhookId || undefined) : undefined,
        previous_pending_webhook_id: state.webhook_mode === 'yes' ? undefined : (state.pendingWebhookId || undefined),
      };
      if (isPepperstoneFx() && traderHandoffAvailable) payload.request_trader_handoff = true;
      if (!isPepperstoneFx()) delete payload.pepperstone_account_type;
      delete payload.chartTickOverrides;
      delete payload.activeChartTickSymbol;
      delete payload.quotePrewarmStatus;
      delete payload.quotePrewarmPromise;
      renderRequestSummary(payload);
      const quote = await post('/api/calculator/quote', payload, { signal: state.quoteController.signal });
      if (seq !== state.quoteRequestSeq || currentSymbolInput() !== submittedSymbol) return;
      if (resolveController) {
        resolveController.abort();
        resolveController = null;
        resolveInFlight = null;
      }
      if (!adoptEffectiveRoute(quote, submittedSymbol)) {
        throw new Error('Quote response did not contain a valid effective calculator identity.');
      }
      payload.asset = state.asset;
      payload.broker = state.broker;
      payload.symbol = state.resolvedSymbol;
      state.quote = quote;
      if(isPepperstoneFx())receiveStopGuidance(quote.pepperstone_stop_guidance,stopContext());
      state.resolvedVenue = quote?.resolved_venue || quote?.venue || (state.asset === 'crypto' ? 'Bybit' : state.broker);
      loadJournalSummary(state.resolvedSymbol);
      loadInstrumentSpecs(state.resolvedSymbol);
      renderRequestSummary(payload, quote);
      renderQuote(quote);
      state.quoteStatus = 'ready';
      if (pngBtn && state.asset === 'crypto') pngBtn.style.display = '';
      setQuoteStatus('Quote ready.');
      if (isPepperstoneFx()) {
        const exportStatus = quote.pepperstone_mt5_export_status;
        const preflightPassed = exportStatus?.file_ready === true || exportStatus?.ready === true;
        state.pepperstoneSetPayload = preflightPassed ? buildPepperstoneSetPayload(quote) : null;
        if (state.pepperstoneSetPayload && quote.trader_handoff) handoffTraderPlan(state.pepperstoneSetPayload);
        const exportReason = String(exportStatus?.reason || 'quote is not ready for export');
        setPepperstoneSetButton({
          visible: true,
          enabled: preflightPassed,
          reason: preflightPassed
            ? 'Portable .set prepared; final broker point, grid, and risk checks run in Trader.'
            : exportReason,
        });
        setSubmitState({ visible: false, enabled: false, reason: 'Pepperstone uses MT5 .set export.', stateName: 'ready' });
        const pair = state.resolvedSymbol.replace('_', '/');
        const profile = (quote.pepperstone_account_type || state.pepperstone_account_type) === 'standard' ? 'Standard' : 'Razor';
        setQuoteStatus(`${pair} \u00b7 ${profile} \u00b7 ${preflightPassed ? 'Preset ready' : exportReason}`);
      } else {
        clearPepperstoneSetDownload();
        setSubmitState({ visible: state.webhook_mode !== 'yes', enabled: true, reason: '', stateName: 'ready' });
      }
      if (state.webhook_mode === 'yes' && quote.webhook_payload_json) {
        state.pendingWebhookId = quote.pending_webhook_id || state.pendingWebhookId;
        state.pendingWebhookDeleteUrl = quote.pending_webhook_delete_url || '';
        webhookUrlEl.textContent = quote.webhook_endpoint_url || quote.webhook_endpoint || '';
        webhookJsonEl.textContent = quote.webhook_payload_json;
        webhookPanel.dataset.pendingId = quote.pending_webhook_id || '';
        webhookPanel.dataset.endpoint = quote.webhook_endpoint_url || quote.webhook_endpoint || '';
        toggleWebhookPanel(true);
      } else {
        state.pendingWebhookId = '';
        state.pendingWebhookDeleteUrl = '';
      }
      if (state.webhook_mode === 'yes') {
        setSubmitState({ visible: false, enabled: false, reason: 'Webhook mode enabled.', stateName: 'ready' });
      }
    } catch (e) {
      if (e.name === 'AbortError') {
        invalidateQuote({ status: 'error', reason: 'Quote failed. Recalculate before submitting.' });
        toggleWebhookPanel(false);
        state.pendingWebhookId = '';
        state.pendingWebhookDeleteUrl = '';
        setQuoteStatus('Quote failed. Recalculate before submitting.');
        errorEl.textContent = 'Quote timed out after 15s. Upstream dependencies did not complete within the hard cap.';
        return;
      }
      invalidateQuote({ status: 'error', reason: 'Quote failed. Recalculate before submitting.' });
      toggleWebhookPanel(false);
      state.pendingWebhookId = '';
      state.pendingWebhookDeleteUrl = '';
      const detailObj = e.detail || null;
      const actionable = extractExpiredBybitKeyMessage(detailObj);
      const backendMessage = detailObj?.message || detailObj?.code || '';
      setQuoteStatus(backendMessage ? `Quote failed: ${backendMessage}` : 'Quote failed. Recalculate before submitting.');
      errorEl.textContent = actionable || String(e.message || e);
      renderErrorDebug(detailObj);
    } finally {
      clearTimeout(softTimeoutId);
      clearTimeout(timeoutId);
      if (seq === state.quoteRequestSeq) {
        syncExpiryControls();
        quoteBtn.disabled = false;
        quoteBtn.textContent = defaultLabel;
      }
    }
  });

  async function handoffTraderPlan(preset) {
    const endpoint = '/api/calculator/pepperstone-set/local';
    const current = () => state.pepperstoneSetPayload === preset;
    let blockedReason = '';
    try {
      const prepared = await post(endpoint, preset);
      for (let attempt = 0; current() && attempt < 12; attempt++) {
        const status = await post(endpoint, {
          calculation_context_id: preset.calculation_context_id, publication_id: prepared.publication_id,
          handoff: attempt ? 'status' : 'publish',
        });
        if (!current()) return;
        blockedReason = status.reason || '';
        if (blockedReason && !status.recovering) throw new Error(blockedReason);
        if (status.acknowledged) {
          setQuoteStatus(status.target + ' - Ready in Trader Controls' +
            (status.reconciliation_note ? ' · ' + status.reconciliation_note : ''));
          return;
        }
        setQuoteStatus(status.target + (status.recovering ? ' - Checking the previous market-closed rejection' : ' - Waiting for Trader'));
        await new Promise(resolve => setTimeout(resolve, 500));
      }
      if (current()) throw new Error(blockedReason || 'Trader did not acknowledge the plan.');
    } catch (err) {
      if (current()) setQuoteStatus('Quote calculated. Trader execution unavailable. ' + err.message);
    }
  }

  if (pepperstoneSetBtn) pepperstoneSetBtn.addEventListener('click', async () => {
    clearMessages();
    const requestedPreset = state.pepperstoneSetPayload;
    try {
      if (!requestedPreset) throw new Error('Calculate a Pepperstone FX order first.');
      pepperstoneSetBtn.disabled = true;
      if (pepperstonePresetsFolder) {
        const endpoint = '/api/calculator/pepperstone-set/local';
        const prepared = await post(endpoint, requestedPreset);
        // A superseded quote cannot authorize publication of prepared bytes.
        if (requestedPreset !== state.pepperstoneSetPayload) return;
        const saved = await post(endpoint, {
          calculation_context_id: requestedPreset.calculation_context_id,
          publication_id: prepared.publication_id,
        });
        if (requestedPreset === state.pepperstoneSetPayload) {
          okEl.textContent = 'Saved ' + saved.filename + ' in ' + saved.folder;
        }
        return;
      }
      const res = await fetch('/api/calculator/pepperstone-set', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(requestedPreset),
      });
      const bodyText = await res.text();
      if (requestedPreset !== state.pepperstoneSetPayload) return;
      let bodyJson = null;
      try { bodyJson = bodyText && /^[\[{]/.test(bodyText.trim()) ? JSON.parse(bodyText) : null; } catch (_err) { bodyJson = null; }
      if (!res.ok) throw buildFetchError('/api/calculator/pepperstone-set', 'POST', res.status, res.statusText, bodyText, bodyJson);
      const filename = filenameFromDisposition(res.headers.get('content-disposition'), 'Pepperstone_Trader.set');
      const downloaded = saveTextDownload(bodyText, filename);
      const journalHint = 'Load only in the updated Trader EA. Loading the preset does not submit an order. Trader Controls checks current broker conditions when you explicitly request execution.';
      okEl.textContent = `${downloaded ? `Pepperstone .set downloaded: ${filename}` : `Pepperstone .set ready: ${filename}`} ${journalHint}`;
    } catch (err) {
      if (requestedPreset !== state.pepperstoneSetPayload) return;
      const reason = String(err?.message || err);
      errorEl.textContent = pepperstonePresetsFolder && !reason.includes(pepperstonePresetsFolder)
        ? pepperstonePresetsFolder + ': ' + reason : reason;
      renderErrorDebug(err.detail || (err.debug ? { debug: err.debug } : null));
    } finally {
      if (requestedPreset === state.pepperstoneSetPayload) pepperstoneSetBtn.disabled = !requestedPreset;
    }
  });

  pngBtn?.addEventListener('click', downloadQuotePng);

  $('calc-submit').addEventListener('click', async () => {
    if (submitInFlight) return;
    clearMessages();
    let startedSubmit = false;
    try {
      if (submitBtn.disabled) throw new Error('Calculate a fresh quote before submitting.');
      if (state.webhook_mode === 'yes') throw new Error('Webhook mode is enabled. Use the generated TradingView JSON instead of Submit Order.');
      if (state.quoteStatus !== 'ready' || !state.quote) throw new Error('Calculate first.');
      submitInFlight = true;
      startedSubmit = true;
      markSubmitClicked();
      submitBtn.disabled = true;
      if (!state.resolvedSymbol && resolveInFlight) {
        try { await Promise.race([resolveInFlight, new Promise((r) => setTimeout(r, 800))]); } catch (_e) {}
      }
      const payload = {
        asset: state.asset,
        broker: state.asset === 'crypto' ? 'bybit' : state.broker,
        account: state.account,
        symbol: state.quote.symbol,
        action: state.side,
        order_type: state.order_type,
        entry_price: state.quote.entry_price,
        stop_loss_price: state.quote.stop_price,
        take_profit_price: state.quote.target_price,
        quantity: state.quote.quantity,
        timeframe: state.timeframe,
        test: state.test_mode,
        setup: state.setup,
        pattern: state.pattern,
        ema: state.ema,
        vwap: state.vwap,
        aths_atls: state.aths_atls,
        round_number: state.round_number,
        planned_entry_price: state.quote.entry_price,
        planned_stop_price: state.quote.stop_price,
        planned_target_price: state.quote.target_price,
        level_anchor_mode: state.order_type === 'limit' ? 'planned_entry' : 'actual_fill',
        pending_webhook_id: state.quote.pending_webhook_id || '',
        calculation_context_id: state.quote.calculation_context_id || '',
        quote_created_at_ms: state.quote.quote_created_at_ms,
        risk_mode: state.risk_mode,
        risk_value: $('calc-risk').value,
        stop_loss_ticks: isPepperstoneFx() ? state.quote.submitted_stop_loss_ticks : $('calc-sl-ticks').value,
        target_mode: state.quote?.target_mode || 'rr',
      };
      if (payload.target_mode === 'ticks') payload.take_profit_ticks = isPepperstoneFx() ? state.quote.submitted_take_profit_ticks : $('calc-tp-ticks')?.value || '';
      else payload.risk_reward = $('calc-rr').value;
      const orderExpiry = expiryPayload();
      if (orderExpiry) {
        const deadline = expiryPreviewDeadline(orderExpiry);
        if (!Number.isFinite(deadline) || deadline <= Date.now()) throw new Error('Enter a valid future local expiry.');
        payload.order_expiry = orderExpiry;
      }
      renderRequestSummary(payload);
      const submitResp = await post('/api/calculator/submit', payload);
      if (!submitResp || submitResp.ok !== true) {
        throw buildFetchError('/api/calculator/submit', 'POST', 400, 'Bad Request', '', submitResp || {});
      }
      renderRequestSummary(payload, submitResp);
      const brokerResult = submitResp?.result || {};
      if (brokerResult.order_expiry) {
        expirySubmissionLocked = true;
        // Keep accepted-order feedback outside the collapsed quote and do not
        // depend on the removed historical worker-status element.

      }
      const brokerOrder = brokerResult?.order || {};
      notifyOpenOrdersStateChanged({
        broker: submitResp?.broker || payload.broker,
        account: payload.account,
        symbol: payload.symbol,
        calculationContextId: payload.calculation_context_id,
        orderId: brokerOrder?.orderId || brokerResult?.order_id || brokerResult?.orderId,
        orderLinkId: brokerOrder?.orderLinkId || brokerResult?.order_link_id || brokerResult?.orderLinkId,
      });
      const adj = submitResp?.submit_level_adjustments || {};
      if (adj && adj.submit_take_profit_auto_adjusted) okEl.textContent = `Order submitted. TP adjusted from ${adj.original_take_profit_price} to ${adj.adjusted_take_profit_price} because LastPrice moved since quote.`;
      else okEl.textContent = 'Order submitted successfully.';
      if(brokerResult.order_expiry) okEl.textContent += ` ${brokerResult.order_expiry.status_label}; ${brisbaneTime(brokerResult.order_expiry.deadline_ms)}. Do not resubmit this order.`;
      const submitWarnings = [];
      if (submitResp?.journal_context_saved === false) submitWarnings.push('Order may have been submitted, but journal enrichment context was not safely saved. Sync Journal may not be able to fill SL/target/timeframe/test/risk fields.');
      if (submitResp?.context_save_error) submitWarnings.push(String(submitResp.context_save_error));
      if (Array.isArray(submitResp?.warnings)) submitWarnings.push(...submitResp.warnings.map((w)=>String(w||'')).filter(Boolean));
      if (submitWarnings.length) {
        okEl.textContent += ' Journal context warning requires attention.';
        errorEl.textContent = submitWarnings.join(' ');
      }
      submitBtn.dataset.submitVisualState = 'success';
      submitBtn.textContent = SUBMIT_LABEL;
      clearSubmitStateResetTimer();
      submitStateResetTimer = setTimeout(() => {
        if (state.quoteStatus === 'ready' && state.quote && !submitInFlight && !isPepperstoneFx()) {
          clearSubmitClicked();
          setSubmitState({ visible: true, enabled: true, reason: '', stateName: 'ready' });
        }
      }, 1200);
    } catch (e) {
      if (e.detail?.do_not_resubmit) { expirySubmissionLocked = true; }
      okEl.textContent = '';
      errorEl.textContent = String(e.message || e);
      renderErrorDebug(e.detail || (e.debug ? { debug: e.debug } : null));
      clearSubmitClicked();
      if (state.quoteStatus === 'ready' && state.quote && state.webhook_mode !== 'yes' && !isPepperstoneFx() && state.quote.quote_valid_for_submit !== false) {
        setSubmitState({ visible: true, enabled: true, reason: '', stateName: 'ready' });
      }
    } finally {
      if (startedSubmit) submitInFlight = false;
    }
  });

  for (const id of ['bybit-expiry-mode','bybit-expiry-value','bybit-expiry-unit','bybit-expiry-at']) {
    $(id)?.addEventListener('change', syncExpiryControls);
    $(id)?.addEventListener('input', syncExpiryControls);
  }
  syncExpiryControls();

  if (typeof window !== 'undefined' && window.__CALCULATOR_TESTING__) {
    window.__expiryTestHooks = {state, expiryPayload, expiryPreviewDeadline, syncExpiryControls};
  }
  setToggle('pepperstone-account-type-toggle', 'pepperstone_account_type');
  setToggle('account-toggle', 'account', () => { refreshPrewarmSchedule(); resolveSymbolAndLoad(); });
  setToggle('asset-toggle', 'asset', () => { updateRiskUiForAsset(); updateBrokerUiForAsset(); refreshPrewarmSchedule(); resolveSymbolAndLoad(); });
  setToggle('broker-toggle', 'broker', () => { updateBrokerUiForAsset(); resolveSymbolAndLoad(); });
  setToggle('side-toggle', 'side');
  setToggle('order-toggle', 'order_type');
  setToggle('risk-toggle', 'risk_mode');
  setToggle('webhook-toggle', 'webhook_mode');
  setToggle('test-toggle', 'test_mode');
  setTimeframeButtons();
  setSetupButtons();
  setPatternButtons();
  setEmaButtons();
  setVwapButtons();
  setAthsAtlsButtons();
  setRoundNumberButtons();
  if(!$('calc-stop-guidance') && typeof document.createElement==='function' && $('calc-sl-ticks')?.insertAdjacentElement){
    const guide=document.createElement('div');guide.id='calc-stop-guidance';guide.className='muted';guide.setAttribute('role','status');$('calc-sl-ticks').insertAdjacentElement('afterend',guide);
  }
  renderStopGuidance();
  initializeTrendlinePlans();
  state.activeChartTickSymbol = chartSymbolKey(currentSymbolInput());
  syncChartTickOverrideForSymbol();
  syncTargetUi();
  updateRiskUiForAsset();
  updateBrokerUiForAsset();
  syncAllToggleStates();
  const webhookYesBtn = $('webhook-toggle').querySelectorAll('button')[1];
  if (webhookYesBtn) {
    webhookYesBtn.disabled = true;
    if (typeof webhookYesBtn.setAttribute === 'function') webhookYesBtn.setAttribute('aria-disabled', 'true');
    else webhookYesBtn.ariaDisabled = 'true';
    webhookYesBtn.title = 'Checking webhook availability…';
  }
  loadBootstrapCapability().finally(syncAllToggleStates);
  refreshPrewarmSchedule();
  setSubmitState({ visible: false, enabled: false, reason: '', stateName: 'idle' });
  clearPepperstoneSetDownload();
  toggleWebhookPanel(false);
})();
