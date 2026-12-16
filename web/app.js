// Core: shared settings, themes, and the Pane class (one chart window with its own data, stream and signals).
// tools.js, levels.js and replay.js attach their per-window features through HA.plugins.
(() => {
  const $ = (id) => document.getElementById(id);
  const INTERVALS = ['1m', '3m', '5m', '15m', '30m', '1h', '4h', '1d'];
  const IV_MS = { '1m': 60e3, '3m': 180e3, '5m': 300e3, '15m': 900e3, '30m': 1800e3, '1h': 3600e3, '4h': 14400e3, '1d': 86400e3 };
  const TZ = new Date().getTimezoneOffset() * 60;          // show candles in local time
  const lt = (ms) => Math.floor(ms / 1000) - TZ;
  const store = {
    get: (k, d) => { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
    del: (k) => { try { localStorage.removeItem(k); } catch {} },
  };
  const fmt = (n) => n >= 100 ? n.toLocaleString(undefined, { maximumFractionDigits: 2 }) : n.toPrecision(6).replace(/\.?0+$/, '');
  const fmtLeft = (ms) => { const s = Math.max(0, Math.ceil(ms / 1000)), h = Math.floor(s / 3600);
    return (h ? h + ':' : '') + String(Math.floor((s % 3600) / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0'); };

  // Settings shared by every window
  const G = {
    sound: store.get('sound', true), lines: store.get('lines', true), sync: store.get('sync', true),
    theme: store.get('theme', 'dark') === 'light' ? 'light' : 'dark',
    sig: { breakout: true, instant: true, trend: true, reversal: true, wick: true, sltp: true, ...store.get('sig', {}) },   // sltp = the SL / TP indicator (not a signal source)
    sltpCfg: { minTrend: 1, ...store.get('sltpCfg', {}) },
    trendCfg: { min: 3, pull: 3, resume: 2, ...store.get('trendCfg', {}) },
    wickCfg: { ratio: 1, trend: 1, confirm: 1, ...store.get('wickCfg', {}) },
    revCfg: { big: 5, run: 2, pull: 2, resume: 2, ...store.get('revCfg', {}) },
  };

  // Colours for the canvas parts (charts, overlay); the page itself uses CSS variables.
  const THEMES = {
    dark: { bg: '#050505', text: '#a0a0a0', grid: '#151515', border: '#303030', cross: '#6e6e6e', sync: 'rgba(255,160,40,.6)', fg: '#e8e8e8',
      up: '#1ecb73', down: '#ff3d3d', upA: 'rgba(30,203,115,.45)', downA: 'rgba(255,61,61,.45)', setupUp: '#00e676', setupDn: '#f23645', rsiLine: '#555',
      ind: { ema1: '#f5a623', ema2: '#5b9cf6', sma: '#c678dd', bb: '#8a8a8a', vwap: '#e5c07b', rsi: '#b392f0' },
      lvl: { ADH: '#f23645', ADL: '#089981', '4HH': '#ff9800', '4HL': '#14b8a6', '1HH': '#ffeb3b', '1HL': '#4d7cff', zzH: '#01a707', zzL: '#ff0000' } },
    light: { bg: '#ffffff', text: '#444444', grid: '#ececea', border: '#c6c6bf', cross: '#888888', sync: 'rgba(160,80,0,.7)', fg: '#111111',
      up: '#0f9d58', down: '#d93025', upA: 'rgba(15,157,88,.4)', downA: 'rgba(217,48,37,.4)', setupUp: '#00a152', setupDn: '#d50000', rsiLine: '#b0b0aa',
      ind: { ema1: '#d98200', ema2: '#1a62d6', sma: '#9c27b0', bb: '#777777', vwap: '#8f6c00', rsi: '#6a40c0' },
      lvl: { ADH: '#d50000', ADL: '#00796b', '4HH': '#e65100', '4HL': '#00897b', '1HH': '#8f6c00', '1HL': '#1a47d6', zzH: '#00872f', zzL: '#d50000' } },
  };
  const theme = () => THEMES[G.theme];

  const H = window.HA = { G, store, $, fmt, fmtLeft, lt, TZ, IV_MS, INTERVALS, theme, panes: [], active: null, plugins: [], themeVer: 0, grid: $('grid') };

  // Beep: higher pitch for buy, lower for sell
  let actx;
  function beep(type) {
    try {
      actx = actx || new (window.AudioContext || window.webkitAudioContext)();
      const o = actx.createOscillator(), g = actx.createGain();
      o.frequency.value = type === 'BUY' ? 880 : 330; g.gain.value = 0.08;
      o.connect(g); g.connect(actx.destination); o.start(); o.stop(actx.currentTime + 0.35);
    } catch {}
  }

  // ── Sidebar: always shows the active window ──
  // Signal board: one card per chart window, so every window's BUY / SELL shows at the same time.
  // The number and size of the cards follow the layout (1, 2, 3, 4 or 6 windows).
  const LETTERS = 'ABCDEF';
  const cardOf = (p) => $('sigBoard').querySelector(`[data-pid="${p.id}"]`);
  H.syncBoard = () => {
    const board = $('sigBoard'); if (!board) return;
    const ps = H.panes;
    board.dataset.n = ps.length;
    [...board.children].forEach((c) => { if (!ps.some((p) => p.id === c.dataset.pid)) c.remove(); }); // closed windows
    ps.forEach((p, i) => {
      let c = cardOf(p);
      if (!c) {
        c = document.createElement('div');
        c.className = 'sigcard'; c.dataset.pid = p.id; c.dataset.state = 'idle'; c.tabIndex = 0; c.setAttribute('role', 'button');
        c.innerHTML = '<div class="sigwin"></div><div class="sigword">WAIT</div><div class="sigmeta"></div>';
        const go = () => { if (H.maxPane && H.maxPane !== p) H.toggleMax(p); else H.setActive(p); };   // while maximized, jump to that window
        c.onclick = go;
        c.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); } };
        c.title = 'Click to focus this window';
      }
      if (board.children[i] !== c) board.insertBefore(c, board.children[i] || null);
    });
  };
  H.updateTitle = () => {
    const sigs = H.panes.filter((q) => q.S.sigText).map((q) => `${q.S.sigText} ${q.S.symbol.replace(/USDT$/, '')}`);
    const a = H.active, k = a && a.S.raw[a.S.raw.length - 1];
    document.title = (sigs.length ? sigs.join(' · ') + ' · ' : '') + (k ? fmt(k.c) + ' · ' + a.S.symbol + ' · ' : '') + 'Core Terminal';
  };
  H.renderSignalBlock = (p) => {
    if (!p || p.dead || !$('sigBoard')) return;
    let c = cardOf(p);
    if (!c) { H.syncBoard(); c = cardOf(p); if (!c) return; }
    const S = p.S, st = S.sigState || 'idle', sig = S.curSig, ivm = IV_MS[S.interval], one = H.panes.length === 1;
    const k = S.raw[S.raw.length - 1];
    c.dataset.state = st;
    c.classList.toggle('active', p === H.active);
    c.querySelector('.sigwin').textContent = `${LETTERS[H.panes.indexOf(p)] || ''} · ${S.symbol} ${S.interval.toUpperCase()}`;
    c.querySelector('.sigword').textContent = st === 'idle' ? (one ? 'WAITING' : 'WAIT') : st.toUpperCase();
    let meta;
    if (st !== 'idle') {
      const left = S.replay ? '' : ' · ' + fmtLeft(S.sigLeft) + (one ? ' left' : '');
      meta = one ? `${fmt(sig.price)} at ${new Date(sig.t + ivm).toLocaleTimeString()}${left}` : `${fmt(sig.price)}${left}`;
      c.title = `${st.toUpperCase()} at ${fmt(sig.price)}, ${new Date(sig.t + ivm).toLocaleTimeString()}. Click to focus this window.`;
    } else {
      meta = one ? (G.sig.breakout || G.sig.instant || G.sig.trend || G.sig.reversal || G.sig.wick ? 'Waiting for the next signal' : 'All signal indicators are off')
        : (k ? fmt(k.c) : '–');
      c.title = 'Click to focus this window';
    }
    c.querySelector('.sigmeta').textContent = meta;
    H.updateTitle();
  };
  H.renderLog = (p) => {
    if (!p || p !== H.active) return;
    const ul = $('log'), signals = p.S.signals || [];
    if (!signals.length) { ul.innerHTML = '<li class="empty">No signals in the loaded history</li>'; return; }
    ul.innerHTML = signals.slice(-30).reverse().map((s) =>
      `<li><span class="${s.type === 'BUY' ? 'b' : 's'}">${s.type}${s.src === 'trend' ? ' ·T' : s.src === 'reversal' ? ' ·R' : s.src === 'wick' ? ' ·W' : ''}</span><span>${fmt(s.price)}</span><span>${new Date(s.t).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</span></li>`).join('');
  };
  H.renderPrice = (p) => {
    if (!p || p !== H.active) return;
    const k = p.S.raw[p.S.raw.length - 1];
    $('last').textContent = k ? fmt(k.c) : '–';
    $('last').style.color = k ? (k.c >= k.o ? 'var(--buy)' : 'var(--sell)') : '';
    $('symLabel').textContent = `${p.S.symbol} · ${p.S.market === 'futures' ? 'futures' : 'spot'}`;
    H.updateTitle();
  };
  H.renderSide = (p) => { H.renderSignalBlock(p); H.renderLog(p); H.renderPrice(p); };

  H.setActive = (p) => {
    if (!p || H.active === p) return;
    H.active = p;
    H.panes.forEach((q) => q.el.classList.toggle('active', q === p));
    store.set('active', H.panes.indexOf(p));
    if (H.refreshControls) H.refreshControls();
    H.panes.forEach((q) => H.renderSignalBlock(q));
    H.renderSide(p);
    p.emit('side');
  };
  H.savePanes = () => store.set('panes', H.panes.map(({ S }) => ({ market: S.market, symbol: S.symbol, interval: S.interval, type: S.type, scale: S.scale })));
  H.syncCross = (src, ms) => H.panes.forEach((p) => { if (p !== src) p.syncT = ms; });

  H.setTheme = (name) => {
    G.theme = name === 'light' ? 'light' : 'dark'; store.set('theme', G.theme);
    document.documentElement.dataset.theme = G.theme; H.themeVer++;
    const t = $('themeToggle'); if (t) t.checked = G.theme === 'light';
    H.panes.forEach((p) => p.applyTheme());
  };

  let seq = 0;
  class Pane {
    constructor(cfg, parent) {
      this.id = 'p' + (++seq);
      this.S = {
        market: 'futures', symbol: String(cfg.symbol || 'BTCUSDT').toUpperCase(),
        interval: INTERVALS.includes(cfg.interval) ? cfg.interval : '5m', type: cfg.type === 'real' ? 'real' : 'ha', scale: +cfg.scale || 0,
        raw: [], live: [], replay: false, replayId: 0, ws: null, lastKey: null, ready: false, retry: 0, gen: 0, lineSeries: [],
        status: { cls: 'loading', text: 'connecting' }, signals: [], sigState: 'idle', sigLeft: 0,
      };
      this.ev = {}; this.cleanup = []; this.dead = false; this.syncT = null; this.priceLine = null; this.markers = [];
      this.raf = 0; this.olderFlag = false; this.forceFlag = false; this.lastRun = 0; this.lastSync = 0;
      this.build(parent);
      H.plugins.forEach((fn) => fn(this));
    }
    on(e, fn) { (this.ev[e] = this.ev[e] || []).push(fn); }
    emit(e, ...a) { (this.ev[e] || []).forEach((fn) => { try { fn(...a); } catch (err) { console.error(e, err); } }); }

    build(parent) {
      const th = theme(), el = document.createElement('div');
      el.className = 'pane';
      el.innerHTML = '<div class="phead" title="Double-click to maximize / restore"><span class="pdot dot" title="Stream status"></span><b class="psym"></b><span class="pmeta"></span>' +
        '<span class="pprice">–</span><span class="pchg"></span><span class="psig" data-state="idle">WAIT</span><button class="pmax" title="Maximize / restore this window" aria-label="Maximize window">&#9974;</button></div>' +
        '<div class="plot"><div class="chart"></div></div>';
      parent.appendChild(el);
      this.el = el; this.plot = el.querySelector('.plot'); this.q = (s) => el.querySelector(s);
      el.addEventListener('mousedown', () => H.setActive(this), true);       // any click focuses this window
      el.querySelector('.pmax').onclick = (e) => { e.stopPropagation(); H.toggleMax(this); };
      el.querySelector('.phead').ondblclick = () => H.toggleMax(this);
      const rv = document.createElement('button'); rv.className = 'rv'; rv.textContent = 'R'; rv.title = 'Reset chart view (Alt+R)'; rv.setAttribute('aria-label', 'Reset chart view');
      rv.onclick = () => this.resetView(); this.plot.appendChild(rv);

      this.chart = LightweightCharts.createChart(el.querySelector('.chart'), {
        autoSize: true,
        layout: { background: { color: th.bg }, textColor: th.text, attributionLogo: false, fontFamily: getComputedStyle(document.body).fontFamily },
        grid: { vertLines: { color: th.grid }, horzLines: { color: th.grid } },
        rightPriceScale: { borderColor: th.border, mode: this.S.scale },
        timeScale: { borderColor: th.border, timeVisible: true, secondsVisible: false, rightOffset: 6 },
        crosshair: { mode: 0, vertLine: { color: th.cross }, horzLine: { color: th.cross } },
      });
      this.candles = this.chart.addCandlestickSeries({
        upColor: th.up, downColor: th.down, borderUpColor: th.up, borderDownColor: th.down, wickUpColor: th.up, wickDownColor: th.down,
        priceLineVisible: false, lastValueVisible: false,
      });
      this.chart.subscribeCrosshairMove((pr) => { if (G.sync) H.syncCross(this, pr && pr.time ? (pr.time + TZ) * 1000 : null); });
      this.updateHead();
    }

    updateHead() {
      const S = this.S;
      this.q('.psym').textContent = S.symbol;
      this.q('.pmeta').textContent = `${S.interval.toUpperCase()} · ${S.market === 'futures' ? 'FUT' : 'SPOT'} · ${S.type === 'ha' ? 'HA' : 'CANDLES'}`;
    }

    applyTheme() {
      const th = theme(), S = this.S;
      this.chart.applyOptions({
        layout: { background: { color: th.bg }, textColor: th.text },
        grid: { vertLines: { color: th.grid }, horzLines: { color: th.grid } },
        rightPriceScale: { borderColor: th.border }, timeScale: { borderColor: th.border },
        crosshair: { vertLine: { color: th.cross }, horzLine: { color: th.cross } },
      });
      this.candles.applyOptions({ upColor: th.up, downColor: th.down, borderUpColor: th.up, borderDownColor: th.down, wickUpColor: th.up, wickDownColor: th.down });
      this.emit('theme');
      if (S.raw.length) { this.recompute(true); this.livePrice(); }
    }

    // ── controls (called from the top bar for the active window) ──
    setSymbol(sym) {
      sym = String(sym || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
      if (!sym) return this.updateHead();
      this.S.symbol = sym; H.savePanes(); this.resetAndLoad();
    }
    setIv(i) { if (!INTERVALS.includes(i)) return; this.S.interval = i; H.savePanes(); this.resetAndLoad(); }
    setMarket(m) { this.S.market = 'futures'; H.savePanes(); this.resetAndLoad(); }
    setType(t) {
      const S = this.S; if (t === S.type) return;
      S.type = t; H.savePanes(); this.updateHead();
      if (S.raw.length) { this.candles.setData(this.barsFor()); S.shown = S.raw.length; this.recompute(true); this.livePrice(); }
    }
    setScale(m) { this.S.scale = +m || 0; this.chart.priceScale('right').applyOptions({ mode: this.S.scale }); H.savePanes(); this.emit('redraw'); }
    resetView() {
      this.chart.priceScale('right').applyOptions({ autoScale: true });
      this.chart.timeScale().resetTimeScale();
      this.chart.timeScale().scrollToRealTime();
    }
    resetAndLoad() {
      const S = this.S;
      S.needReset = true; S.triedFutures = false; this.exitReplay && this.exitReplay(true);
      S.lastKey = null; S.curSig = null; S.sigState = 'idle'; S.signals = [];
      this.updateHead(); this.renderSignal(); H.renderLog(this);
      S.lineSeries.forEach((s) => this.chart.removeSeries(s)); S.lineSeries = [];
      this.load();
    }
    screenshot() {
      const c = this.chart.takeScreenshot();
      if (this.overlay) c.getContext('2d').drawImage(this.overlay, 0, 0, c.width, c.height);
      c.toBlob((blob) => { const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = `${this.S.symbol}-${this.S.interval}.png`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 5000); });
    }

    setStatus(cls, text) {
      this.S.status = { cls, text };
      this.q('.pdot').className = 'pdot dot ' + (cls === 'live' ? 'live' : cls === 'off' ? 'off' : '');
      this.q('.pdot').title = text;
      if (H.updateStatus) H.updateStatus();
    }

    // ── Endpoints ──
    hosts() {
      return this.S.market === 'futures'
        ? [{ rest: 'https://fapi.binance.com/fapi/v1', ws: 'wss://fstream.binance.com/ws' }]
        : [{ rest: 'https://api.binance.com/api/v3', ws: 'wss://stream.binance.com:9443/ws' },
           { rest: 'https://data-api.binance.vision/api/v3', ws: 'wss://data-stream.binance.vision/ws' }];
    }
    api() { return this.S.host || this.hosts()[0]; }
    wsUrls() {
      return this.S.market === 'futures'
        ? ['wss://fstream.binance.com/public/ws', 'wss://fstream.binance.com/ws']
        : ['wss://stream.binance.com:443/ws', 'wss://stream.binance.com:9443/ws', 'wss://data-stream.binance.vision/ws'];
    }
    parseK(k) { return { t: k[0], o: +k[1], h: +k[2], l: +k[3], c: +k[4], closed: k[6] < Date.now(), v: +k[5] }; }

    // ── Load history + stream ──
    async load() {
      const S = this.S, gen = ++S.gen;
      S.host = null;
      clearInterval(S.poll);
      if (S.ws) { S.ws.onclose = null; try { S.ws.close(); } catch {} }
      this.setStatus('loading', 'loading');
      S.ready = false;
      try {
        let data = null, lastErr;
        for (const h of this.hosts()) {
          try {
            const ctl = new AbortController(), to = setTimeout(() => ctl.abort(), 8000);
            const r = await fetch(`${h.rest}/klines?symbol=${S.symbol}&interval=${S.interval}&limit=1000`, { signal: ctl.signal });
            clearTimeout(to);
            if (!r.ok) throw new Error((await r.json().catch(() => ({}))).msg || `HTTP ${r.status}`);
            data = await r.json(); S.host = h; break;
          } catch (e) { lastErr = e.name === 'AbortError' ? new Error('timed out: your network may be blocking Binance') : e; }
        }
        if (!data) throw lastErr;
        if (gen !== S.gen || this.dead) return;
        const fresh = data.map((k) => this.parseK(k));
        if (S.replay) { S.live = fresh; S.ready = true; this.connect(gen); return; } // replay keeps its own view
        S.raw = S.live = fresh;
        const px = S.raw[S.raw.length - 1].c, prec = px >= 100 ? 2 : px >= 1 ? 4 : px >= 0.1 ? 5 : px >= 0.01 ? 6 : 8;
        this.candles.applyOptions({ priceFormat: { type: 'price', precision: prec, minMove: Math.pow(10, -prec) } });
        this.candles.setData(this.barsFor()); S.shown = S.raw.length; S.lastMsg = Date.now();
        this.chart.timeScale().scrollToRealTime();
        this.recompute(true);
        this.livePrice();
        if (S.needReset) { S.needReset = false; this.resetView(); } // new instrument: fit its price range
        S.ready = true;
        S.triedFutures = false;
        H.renderPrice(this);
        this.connect(gen);
      } catch (e) {
        if (gen !== S.gen || this.dead) return;
        if (/invalid symbol/i.test(e.message)) {
          if (S.market === 'spot' && !S.triedFutures) {
            S.triedFutures = true; S.market = 'futures'; H.savePanes(); this.updateHead(); if (H.refreshControls) H.refreshControls();
            this.setStatus('loading', 'not on Spot, trying Futures');
            return this.load();
          }
          return this.setStatus('off', `unknown symbol ${S.symbol}`); // no point retrying a symbol that does not exist
        }
        this.setStatus('off', 'error: ' + e.message + ' (retrying)');
        setTimeout(() => { if (gen === S.gen && !this.dead) this.load(); }, 10000);
      }
    }

    // Merge one candle into S.live. Returns true if it replaced an older (already rolled) candle.
    putCandle(c) {
      const live = this.S.live, last = live[live.length - 1];
      if (last && last.t === c.t) live[live.length - 1] = c;
      else if (!last || c.t > last.t) live.push(c);
      else { const i = live.findIndex((x) => x.t === c.t); if (i >= 0) { live[i] = c; return true; } }
      return false;
    }

    // Paint at most once per animation frame; run the heavier signal/indicator pass at most every 400ms (or on bar close).
    paint(older, force) {
      this.olderFlag = this.olderFlag || older; this.forceFlag = this.forceFlag || force;
      if (this.raf) return;
      this.raf = requestAnimationFrame(() => {
        this.raf = 0; const S = this.S;
        if (this.dead) return;
        if (S.replay) { this.olderFlag = false; this.forceFlag = false; return; }
        try {
          if (this.olderFlag || S.raw.length - S.shown > 1 || S.raw.length < S.shown) this.candles.setData(this.barsFor());
          else this.candles.update(this.lastBar());
        } catch { this.candles.setData(this.barsFor()); }
        S.shown = S.raw.length; this.olderFlag = false;
        this.livePrice();
        const now = performance.now();
        if (this.forceFlag || now - this.lastRun > 400) { this.lastRun = now; this.forceFlag = false; this.recompute(false); }
      });
    }
    onKline(c) {
      this.S.lastMsg = Date.now();
      const older = this.putCandle(c);
      if (c.closed && document.hidden && !this.S.replay && !this.dead) { this.lastRun = performance.now(); this.recompute(false); }
      this.paint(older, c.closed);
    }

    // Every individual trade moves the forming candle (close, high, low, volume), like TradingView.
    onTrade(px, q, T) {
      const S = this.S;
      S.lastMsg = Date.now();
      this.emit('tick', px, q, T);
      const last = S.live[S.live.length - 1]; if (!last || !(px > 0)) return;
      const ivm = IV_MS[S.interval];
      if (T >= last.t + ivm) {
        last.closed = true;
        S.live.push({ t: last.t + ivm * Math.floor((T - last.t) / ivm), o: px, h: px, l: px, c: px, v: q, closed: false });
        if (document.hidden && !S.replay && !this.dead) { this.lastRun = performance.now(); this.recompute(false); }
        return this.paint(false, true);
      }
      if (T < last.t) return;
      last.c = px; last.h = Math.max(last.h, px); last.l = Math.min(last.l, px); last.v = (last.v || 0) + q;
      this.paint(false, false);
    }

    // Safety nets so you never need to refresh: re-sync the latest candles from REST when the stream goes quiet,
    // when a new candle should exist but hasn't appeared, and whenever you come back to the tab.
    async syncTail() {
      const S = this.S;
      try {
        const r = await fetch(`${this.api().rest}/klines?symbol=${S.symbol}&interval=${S.interval}&limit=3`);
        if (r.ok && !this.dead) (await r.json()).forEach((k) => this.onKline(this.parseK(k)));
      } catch {}
    }
    watchdog() {
      const S = this.S, last = S.live[S.live.length - 1]; if (!last || !S.ready || this.dead) return;
      const now = Date.now();
      const quiet = now - (S.lastMsg || 0) > 15000, rolled = now > last.t + IV_MS[S.interval] + 2000;
      if ((quiet || rolled) && now - this.lastSync > 4000) { this.lastSync = now; this.syncTail(); }
      if (S.lastMsg && now - S.lastMsg > 60000 && S.ws && S.ws.readyState === 1) S.ws.close(); // dead stream: reconnect
    }

    // Try each WebSocket address (6s each). If none connect, fall back to polling REST every second.
    connect(gen, idx = 0) {
      const S = this.S, urls = this.wsUrls();
      if (idx >= urls.length) return this.startPolling(gen);
      S.tradeLive = false;
      this.setStatus('loading', 'connecting stream');
      const ws = new WebSocket(`${urls[idx]}/${S.symbol.toLowerCase()}@kline_${S.interval}`);
      S.ws = ws;
      let opened = false;
      const to = setTimeout(() => { if (!opened) { ws.onclose = null; ws.close(); if (gen === S.gen && !this.dead) this.connect(gen, idx + 1); } }, 6000);
      ws.onopen = () => {
        opened = true; clearTimeout(to); S.retry = 0; this.setStatus('live', 'live');
        try { ws.send(JSON.stringify({ method: 'SUBSCRIBE', params: [`${S.symbol.toLowerCase()}@aggTrade`], id: 1 })); } catch {}
      };
      ws.onmessage = (m) => {
        if (gen !== S.gen || this.dead) return;
        const d = JSON.parse(m.data);
        if (d.e === 'aggTrade') { S.tradeLive = true; this.onTrade(+d.p, +d.q, d.T); return; }
        const k = d.k; if (!k) return;
        if (S.tradeLive && !k.x) return; // trades drive the forming candle; klines finalise closed ones
        this.onKline({ t: k.t, o: +k.o, h: +k.h, l: +k.l, c: +k.c, closed: k.x, v: +k.v });
      };
      ws.onclose = () => {
        clearTimeout(to);
        if (gen !== S.gen || this.dead) return;
        if (!opened) return this.connect(gen, idx + 1);
        this.setStatus('off', 'reconnecting');
        setTimeout(() => { if (gen === S.gen && !this.dead) this.load(); }, Math.min(15000, 1000 * ++S.retry));
      };
    }
    startPolling(gen) {
      const S = this.S;
      this.setStatus('live', 'live (polling)');
      S.poll = setInterval(async () => {
        if (gen !== S.gen || this.dead) return clearInterval(S.poll);
        try {
          const r = await fetch(`${this.api().rest}/klines?symbol=${S.symbol}&interval=${S.interval}&limit=2`);
          if (r.ok && gen === S.gen) (await r.json()).forEach((k) => this.onKline(this.parseK(k)));
        } catch {}
      }, 1000);
    }

    // ── candles for the chart ──
    // HA open depends on the whole chain, so recompute fully (1,500 bars is cheap) and take the last bar.
    baseCandles() { return this.S.type === 'ha' ? toHeikinAshi(this.S.raw) : this.S.raw; }
    barsFor() { return this.baseCandles().map(toBar); }
    lastBar() { const b = this.baseCandles(); return toBar(b[b.length - 1]); }

    // Live price line: real last trade price, coloured by the real candle's direction, with candle countdown.
    livePrice() {
      const S = this.S, k = S.raw[S.raw.length - 1];
      if (!k) return;
      const th = theme(), col = k.c >= k.o ? th.up : th.down;
      const s = Math.floor(Math.max(0, k.t + IV_MS[S.interval] - Date.now()) / 1000);
      const h = Math.floor(s / 3600), mm = String(Math.floor((s % 3600) / 60)).padStart(2, '0'), ss = String(s % 60).padStart(2, '0');
      const opts = { price: k.c, color: col, title: S.replay ? 'replay' : h ? `${h}:${mm}:${ss}` : `${mm}:${ss}` };
      if (!this.priceLine) this.priceLine = this.candles.createPriceLine({ ...opts, lineWidth: 1, lineStyle: 2, axisLabelVisible: true });
      else this.priceLine.applyOptions(opts);
      const pp = this.q('.pprice'); pp.textContent = fmt(k.c); pp.style.color = col;
      // change over about 24h (or over the whole loaded history if it is shorter)
      const back = Math.round(864e5 / IV_MS[S.interval]), ref = S.raw[Math.max(0, S.raw.length - 1 - back)];
      const chg = ref && ref.c ? (k.c / ref.c - 1) * 100 : null, pc = this.q('.pchg');
      pc.textContent = chg == null ? '' : (chg >= 0 ? '+' : '') + chg.toFixed(2) + '%';
      pc.style.color = chg == null ? '' : chg >= 0 ? th.up : th.down;
      pc.title = ref ? 'Change since ' + new Date(ref.t).toLocaleString() : '';
      H.renderPrice(this);
    }

    // ── Indicator + UI state ──
    recompute(initial) {
      const S = this.S, th = theme(); if (this.dead || !S.raw.length) return;
      this.emit('data', initial);
      const base = this.baseCandles(); // like TradingView: the script reads the candles you are viewing
      const src = base.filter((h) => h.closed); // barstate.isconfirmed: closed candles only
      const A = G.sig.breakout ? runIndicator(src) : { signals: [], setups: [] };
      const setups = A.setups;
      const signals = A.signals.map((s) => ({ ...s, src: 'breakout' }))
        .concat(G.sig.instant ? runInstant(src).map((s) => ({ ...s, src: 'instant' })) : [])
        .concat(G.sig.trend ? runTrend(src, G.trendCfg).map((s) => ({ ...s, src: 'trend' })) : [])
        .concat(G.sig.reversal ? runReversal(src, G.revCfg).map((s) => ({ ...s, src: 'reversal' })) : [])
        .concat(G.sig.wick ? runWick(src, G.wickCfg).map((s) => ({ ...s, src: 'wick' })) : []).sort((a, b) => a.i - b.i);

      this.markers = signals.map((s) => ({
        time: lt(s.t), position: s.type === 'BUY' ? 'belowBar' : 'aboveBar',
        shape: s.src === 'instant' ? 'circle' : s.src === 'trend' || s.src === 'reversal' ? 'square' : s.type === 'BUY' ? 'arrowUp' : 'arrowDown',
        color: s.type === 'BUY' ? '#16c784' : '#ea3943', text: s.src === 'trend' ? 'TREND ' + s.type : s.src === 'reversal' ? 'REV ' + s.type : s.src === 'wick' ? 'WICK ' + s.type : s.type,
      }));
      this.candles.setMarkers(this.markers);
      this.drawSetups(src, setups, th);
      S.signals = signals;
      H.renderLog(this);
      this.emit('signals', signals, initial);

      const last = signals[signals.length - 1] || null;
      S.curSig = last;
      if (last) {
        const key = last.src + last.type + last.t;
        if (key !== S.lastKey) {
          const fresh = !initial && S.lastKey !== null;
          S.lastKey = key;
          if (fresh && !S.replay) { if (H.hooter && H.hooter.on) H.hooter.fire(last.type, S.interval, S.symbol); else if (G.sound) beep(last.type); }
        }
      }
      else if (S.lastKey === null) S.lastKey = 'none';   // no signal in the loaded history: the first one that appears later must still count as new (and sound)
      this.renderSignal();
    }

    // Like the Pine script: only the latest setup is shown, as two dashed lines that run on to the right.
    drawSetups(src, setups, th) {
      const S = this.S;
      S.lineSeries.forEach((s) => this.chart.removeSeries(s));
      S.lineSeries = [];
      const st = setups[setups.length - 1];
      if (!G.lines || !st) return;
      const t1 = lt(src[st.startI].t), t2 = lt(S.raw[S.raw.length - 1].t);
      if (t1 >= t2) return;
      [[st.hi, th.setupUp], [st.lo, th.setupDn]].forEach(([v, col]) => {
        const ls = this.chart.addLineSeries({ color: col, lineWidth: 2, lineStyle: 2, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false });
        ls.setData([{ time: t1, value: v }, { time: t2, value: v }]);
        S.lineSeries.push(ls);
      });
    }

    // The signal shows BUY or SELL only while fresh: for one candle length after it appears, then WAITING until the next one.
    renderSignal() {
      const S = this.S, sig = S.curSig, ivm = IV_MS[S.interval];
      let state = 'idle', left = 0;
      if (sig && S.raw.length) {
        const nowT = S.replay ? S.raw[S.raw.length - 1].t + ivm : Date.now();
        left = sig.t + 2 * ivm - nowT;
        if (left > 0) state = sig.type.toLowerCase();
      }
      S.sigState = state; S.sigLeft = left;
      S.sigText = state === 'idle' ? '' : state.toUpperCase();
      const b = this.q('.psig'); b.dataset.state = state;
      b.textContent = state === 'idle' ? 'WAIT' : state.toUpperCase() + (S.replay ? '' : ' ' + fmtLeft(left));
      H.renderSignalBlock(this);
    }

    destroy() {
      const S = this.S;
      this.dead = true; S.gen++;
      clearInterval(S.poll);
      if (S.ws) { S.ws.onclose = null; try { S.ws.close(); } catch {} }
      if (this.raf) cancelAnimationFrame(this.raf);
      this.emit('destroy');
      this.cleanup.forEach((f) => { try { f(); } catch {} });
      try { this.chart.remove(); } catch {}
      this.el.remove();
    }
  }
  const toBar = (h) => ({ time: lt(h.t), open: h.o, high: h.h, low: h.l, close: h.c });
  H.Pane = Pane;

  // Shared timers for every window
  setInterval(() => H.panes.forEach((p) => { p.livePrice(); p.renderSignal(); }), 1000);
  setInterval(() => H.panes.forEach((p) => p.watchdog()), 2000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) H.panes.forEach((p) => { if (p.S.ready) { p.paint(true, true); p.syncTail(); } }); });
})();
