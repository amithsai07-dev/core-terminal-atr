// Drawing tools + chart indicators. The toolbar and indicator settings are shared; drawings and series live in each window.
(() => {
  const H = window.HA, { IV_MS, lt, store, $ } = H;
  const fmt = (n) => Math.abs(n) >= 100 ? n.toLocaleString(undefined, { maximumFractionDigits: 2 }) : n.toPrecision(5).replace(/\.?0+$/, '');
  const T = H.T = { tool: 'cursor', magnet: false, color: '#ff8c00' };   // tool state is shared by all windows

  // ───────────── Indicator settings (shared by all windows) ─────────────
  const DEF = { vol: { on: false }, ema1: { on: false, p: 20 }, ema2: { on: false, p: 50 }, sma: { on: false, p: 200 },
    bb: { on: false, p: 20, m: 2 }, vwap: { on: false }, rsi: { on: false, p: 14 } };
  const cfg = H.indCfg = {}, sv = store.get('ind', {});
  Object.keys(DEF).forEach((k) => (cfg[k] = { ...DEF[k], ...(sv[k] || {}) }));
  const nul = (n) => new Array(n).fill(null);
  const ema = (a, p) => { const o = nul(a.length); if (a.length < p) return o; const k = 2 / (p + 1); let e = a.slice(0, p).reduce((x, y) => x + y) / p; o[p - 1] = e; for (let i = p; i < a.length; i++) { e = a[i] * k + e * (1 - k); o[i] = e; } return o; };
  const sma = (a, p) => { const o = nul(a.length); let s = 0; for (let i = 0; i < a.length; i++) { s += a[i]; if (i >= p) s -= a[i - p]; if (i >= p - 1) o[i] = s / p; } return o; };
  const bbands = (a, p, m) => { const mid = sma(a, p), up = nul(a.length), lo = nul(a.length);
    for (let i = p - 1; i < a.length; i++) { let v = 0; for (let j = i - p + 1; j <= i; j++) v += (a[j] - mid[i]) ** 2; const sd = Math.sqrt(v / p); up[i] = mid[i] + m * sd; lo[i] = mid[i] - m * sd; }
    return [up, mid, lo]; };
  const rsi = (a, p) => { const o = nul(a.length); if (a.length <= p) return o; let g = 0, l = 0;
    for (let i = 1; i <= p; i++) { const d = a[i] - a[i - 1]; d >= 0 ? (g += d) : (l -= d); } g /= p; l /= p;
    o[p] = l === 0 ? 100 : 100 - 100 / (1 + g / l);
    for (let i = p + 1; i < a.length; i++) { const d = a[i] - a[i - 1]; g = (g * (p - 1) + Math.max(d, 0)) / p; l = (l * (p - 1) + Math.max(-d, 0)) / p; o[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l); }
    return o; };
  const vwap = (ha, raw) => { const o = nul(ha.length); let day = -1, pv = 0, vv = 0;
    ha.forEach((h, i) => { const d = Math.floor(h.t / 864e5); if (d !== day) { day = d; pv = 0; vv = 0; } const v = raw[i].v || 0; pv += ((h.h + h.l + h.c) / 3) * v; vv += v; if (vv > 0) o[i] = pv / vv; });
    return o; };

  const ROWS = [['vol', 'Volume'], ['ema1', 'EMA', 'p'], ['ema2', 'EMA', 'p'], ['sma', 'SMA', 'p'], ['bb', 'Bollinger', 'p', 'm'], ['vwap', 'VWAP (daily)'], ['rsi', 'RSI', 'p']];
  $('indRows').innerHTML = ROWS.map(([k, name, ...f]) =>
    `<label><input type="checkbox" data-k="${k}" ${cfg[k].on ? 'checked' : ''}> ${name}${f.map((x) => ` <input type="number" min="1" step="${x === 'm' ? 0.5 : 1}" data-k="${k}" data-f="${x}" value="${cfg[k][x]}">`).join('')}</label>`).join('');
  $('indRows').onchange = (e) => {
    const t = e.target, k = t.dataset.k; if (!k) return;
    if (t.dataset.f) cfg[k][t.dataset.f] = Math.max(0.5, +t.value || DEF[k][t.dataset.f]); else cfg[k].on = t.checked;
    store.set('ind', cfg);
    H.panes.forEach((p) => p.syncInd && p.syncInd());
  };

  // ───────────── Shared drawing toolbar ─────────────
  const TOOLS = [['cursor', '↖', 'Cursor (select / move)'], ['trend', '╱', 'Trend line'], ['ray', '↗', 'Ray'], ['hline', '─', 'Horizontal line'],
    ['hray', '⇥', 'Horizontal ray'], ['vline', '│', 'Vertical line'], ['rect', '▭', 'Rectangle'], ['fib', 'ƒ', 'Fib retracement'],
    ['measure', '⇔', 'Measure'], ['text', 'T', 'Text'], ['long', '▲', 'Long position: click entry, then drag the corners to set target and stop'],
    ['short', '▼', 'Short position: click entry, then drag the corners to set target and stop']];
  $('tools').innerHTML = TOOLS.map(([id, g, t]) => `<button data-tool="${id}" title="${t}">${g}</button>`).join('') +
    `<hr><input type="color" id="dcolor" value="${T.color}" title="Drawing colour"><button class="sm" id="bSnap" title="Snap to candle OHLC">Snap</button>` +
    `<button class="sm" id="bUndo" title="Undo (Cmd/Ctrl+Z)">Undo</button><button class="sm" id="bDel" title="Delete selected (Del)">Del</button><button class="sm" id="bClear" title="Remove all drawings on the active window">Clear</button>`;
  const markTools = () => document.querySelectorAll('#tools [data-tool]').forEach((b) => b.classList.toggle('on', b.dataset.tool === T.tool));
  markTools();
  H.setTool = (t) => {
    T.tool = t; markTools();
    H.panes.forEach((p) => { p.D.cancelDraft(); p.plot.style.cursor = t === 'cursor' ? '' : 'crosshair'; });
  };
  $('tools').onclick = (e) => {
    const b = e.target.closest('button'); if (!b) return;
    const D = H.active && H.active.D;
    if (b.dataset.tool) H.setTool(b.dataset.tool);
    else if (b.id === 'bSnap') { T.magnet = !T.magnet; b.classList.toggle('on', T.magnet); }
    else if (b.id === 'bUndo') D && D.undoLast();
    else if (b.id === 'bDel') D && D.delSel();
    else if (b.id === 'bClear') D && D.clearAll();
  };
  $('dcolor').oninput = (e) => { T.color = e.target.value; const D = H.active && H.active.D; if (D && D.sel) { D.sel.color = T.color; D.save(); D.bump(); } };

  // one animation loop redraws every window's overlay when something changed
  (function loop() { requestAnimationFrame(loop); H.panes.forEach((p) => p.D && p.D.frame()); })();

  H.plugins.push(attach);

  function attach(p) {
    const { chart, candles, S, plot } = p;
    const iv = () => IV_MS[S.interval];
    let ver = 0, lastN = -1;

    // ───────────── Chart indicators ─────────────
    const IS = {};
    const line = (color, x = {}) => chart.addLineSeries({ color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, ...x });
    const MAKE = {
      vol: () => { const s = chart.addHistogramSeries({ priceScaleId: 'vol', priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false });
        chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.88, bottom: 0 } }); return [s]; },
      ema1: (c) => [line(c.ema1)], ema2: (c) => [line(c.ema2)], sma: (c) => [line(c.sma)],
      bb: (c) => [line(c.bb), line(c.bb, { lineStyle: 2 }), line(c.bb)],
      vwap: (c) => [line(c.vwap, { lineWidth: 2 })],
      rsi: (c) => { const s = line(c.rsi, { priceScaleId: 'rsi', autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }) });
        chart.priceScale('rsi').applyOptions({ scaleMargins: { top: 0.7, bottom: 0.14 } });
        [30, 70].forEach((v) => s.createPriceLine({ price: v, color: H.theme().rsiLine, lineWidth: 1, lineStyle: 2, axisLabelVisible: false })); return [s]; },
    };
    function refresh(full) {
      const raw = S.raw; if (!raw.length) return;
      const th = H.theme(), ha = S.type === 'ha' ? toHeikinAshi(raw) : raw, n = ha.length, TT = ha.map((h) => lt(h.t)), cl = ha.map((h) => h.c);
      const tick = !full && n === lastN; lastN = n;
      const put = (s, arr, col) => {
        const pt = (v, i) => (v == null ? { time: TT[i] } : col ? { time: TT[i], value: v, color: col[i] } : { time: TT[i], value: v });
        if (tick) { const i = n - 1; if (arr[i] != null) s.update(pt(arr[i], i)); } else s.setData(arr.map(pt));
      };
      for (const k in IS) {
        const c = cfg[k], s = IS[k];
        if (k === 'vol') put(s[0], raw.map((r) => r.v || 0), raw.map((r) => (r.c >= r.o ? th.upA : th.downA)));
        else if (k === 'ema1' || k === 'ema2') put(s[0], ema(cl, c.p));
        else if (k === 'sma') put(s[0], sma(cl, c.p));
        else if (k === 'bb') bbands(cl, c.p, c.m).forEach((a, i) => put(s[i], a));
        else if (k === 'vwap') put(s[0], vwap(ha, raw));
        else if (k === 'rsi') put(s[0], rsi(cl, c.p));
      }
    }
    function syncInd(rebuild) {
      for (const k in cfg) {
        if (IS[k] && (rebuild || !cfg[k].on)) { IS[k].forEach((s) => chart.removeSeries(s)); delete IS[k]; }
        if (cfg[k].on && !IS[k]) IS[k] = MAKE[k](H.theme().ind);
      }
      candles.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: IS.rsi ? 0.32 : IS.vol ? 0.16 : 0.08 } });
      refresh(true); ver++;
    }
    p.syncInd = syncInd;
    p.indSeries = IS;

    // ───────────── Drawings ─────────────
    const cv = document.createElement('canvas'); cv.className = 'overlay'; plot.appendChild(cv); p.overlay = cv;
    const ctx = cv.getContext('2d');
    let W = 0, Hh = 0, PW = 0, PH = 0, dpr = 1;
    const D = p.D = { items: [], draft: null, sel: null, drag: null, key: '', undo: [], downAt: null };
    const ONE = ['hline', 'hray', 'vline', 'text', 'long', 'short'];
    const isPos = (it) => it.type === 'long' || it.type === 'short';
    const persist = () => D.items.filter((i) => !i.tmp && !i.auto).map(({ id, type, pts, color, text }) => ({ id, type, pts, color, text }));
    const snap = () => { D.undo.push(JSON.stringify(persist())); if (D.undo.length > 60) D.undo.shift(); };
    D.bump = () => { ver++; };
    D.save = () => {
      store.set(D.key, persist());
      // other windows showing the same symbol pick the change up straight away
      H.panes.forEach((q) => { if (q !== p && q.D && q.D.key === D.key) q.D.reload(); });
    };
    D.reload = () => {
      if (D.draft || D.drag) return;
      D.items = store.get(D.key, []).concat(D.items.filter((i) => i.auto)); D.sel = null; ver++;
    };
    function loadDrawings() { D.key = 'draw:' + S.symbol; D.items = store.get(D.key, []); D.sel = D.draft = null; D.undo = []; snap(); ver++; }
    D.cancelDraft = () => { if (D.draft) { D.items = D.items.filter((i) => i !== D.draft); D.draft = null; ver++; } };

    function size() {
      const r = plot.getBoundingClientRect(); dpr = window.devicePixelRatio || 1; W = r.width; Hh = r.height;
      cv.width = Math.max(1, W * dpr); cv.height = Math.max(1, Hh * dpr); cv.style.width = W + 'px'; cv.style.height = Hh + 'px'; ver++;
    }
    const ro = new ResizeObserver(size); ro.observe(plot); size();
    p.cleanup.push(() => ro.disconnect());

    // coordinates: candles are evenly spaced, so time <-> logical index is plain arithmetic
    const t0 = () => S.raw[0].t;
    const X = (t) => chart.timeScale().logicalToCoordinate((t - t0()) / iv());
    const Y = (pr) => candles.priceToCoordinate(pr);
    const P = (pt) => { const x = X(pt.t), y = Y(pt.p); return x == null || y == null ? null : { x, y }; };
    function toPt(pos, noSnap) {
      let lg = chart.timeScale().coordinateToLogical(pos.x), pr = candles.coordinateToPrice(pos.y);
      if (lg == null || pr == null || !S.raw.length) return null;
      lg = Math.round(lg);
      if (T.magnet && !noSnap) {
        const h = (S.type === 'ha' ? toHeikinAshi(S.raw) : S.raw)[lg];
        if (h) { let best = null, bd = 25; [h.o, h.h, h.l, h.c].forEach((v) => { const d = Math.abs(Y(v) - pos.y); if (d < bd) { bd = d; best = v; } }); if (best != null) pr = best; }
      }
      return { t: t0() + lg * iv(), p: pr };
    }
    const pos = (e) => { const r = plot.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
    const inPane = (c) => c.x <= PW && c.y <= PH;

    // ── long / short position tool ──
    // pts = [entry, target handle, stop handle]; the two handles share the right-edge time (box width)
    function atr14() {
      const r = S.raw, n = r.length; if (n < 2) return 0;
      let sum = 0, c = 0;
      for (let i = Math.max(1, n - 14); i < n; i++) { sum += Math.max(r[i].h - r[i].l, Math.abs(r[i].h - r[i - 1].c), Math.abs(r[i].l - r[i - 1].c)); c++; }
      return c ? sum / c : 0;
    }
    function posInit(it, pt) {
      const long = it.type === 'long', risk = Math.max(atr14(), pt.p * 0.0005), tR = pt.t + 20 * iv();
      it.pts = [pt, { t: tR, p: long ? pt.p + 2 * risk : pt.p - 2 * risk }, { t: tR, p: long ? pt.p - risk : pt.p + risk }];
    }
    function posDrag(it, idx, q) {   // target / stop handle: change that price and the box width
      const e = it.pts[0], long = it.type === 'long', min = Math.abs(e.p) * 1e-6, t = Math.max(q.t, e.t + iv());
      it.pts[1].t = it.pts[2].t = t;
      if (idx === 1) it.pts[1].p = long ? Math.max(q.p, e.p + min) : Math.min(q.p, e.p - min);
      else it.pts[2].p = long ? Math.min(q.p, e.p - min) : Math.max(q.p, e.p + min);
    }
    // walks the candles after the entry: target hit, stop hit (stop wins if both in one candle), or still open
    function posStatus(it) {
      const [e, tpP, slP] = it.pts, long = it.type === 'long', raw = S.raw, n = raw.length; if (!n) return null;
      const i0 = Math.round((e.t - t0()) / iv());
      if (i0 > n - 1) return { text: 'Not started yet' };
      for (let i = Math.max(i0 + 1, 0); i < n; i++) {
        const r = raw[i], hitTP = long ? r.h >= tpP.p : r.l <= tpP.p, hitSL = long ? r.l <= slP.p : r.h >= slP.p, bars = i - i0;
        if (hitSL) return { good: false, text: `Stop hit after ${bars} bar${bars > 1 ? 's' : ''}` };
        if (hitTP) return { good: true, text: `Target hit after ${bars} bar${bars > 1 ? 's' : ''}` };
      }
      const pnl = (long ? raw[n - 1].c - e.p : e.p - raw[n - 1].c) / e.p * 100;
      return { good: pnl > 0 ? true : pnl < 0 ? false : null, text: `Open  ${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)}%` };
    }

    function drawItem(it, sel) {
      const th = H.theme(), q = it.pts.map(P); it._s = []; it._b = null;
      if (q.some((a) => !a)) return;
      const [a, b] = q, s = it._s;
      const L = (x1, y1, x2, y2) => { ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke(); s.push([x1, y1, x2, y2]); };
      const box = (x, y, w, h) => { ctx.strokeRect(x, y, w, h); s.push([x, y, x + w, y], [x + w, y, x + w, y + h], [x, y + h, x + w, y + h], [x, y, x, y + h]); };
      ctx.strokeStyle = ctx.fillStyle = it.color; ctx.lineWidth = sel ? 2 : 1.5; ctx.setLineDash([]);
      switch (it.type) {
        case 'trend': L(a.x, a.y, b.x, b.y); break;
        case 'ray': { const dx = b.x - a.x, dy = b.y - a.y, k = (W * 2) / Math.max(Math.hypot(dx, dy), 1); L(a.x, a.y, a.x + dx * k, a.y + dy * k); break; }
        case 'hline': L(0, a.y, PW, a.y); ctx.fillText(fmt(it.pts[0].p), PW - 62, a.y - 7); break;
        case 'hray': L(a.x, a.y, PW, a.y); ctx.fillText(fmt(it.pts[0].p), PW - 62, a.y - 7); break;
        case 'vline': L(a.x, 0, a.x, PH); break;
        case 'rect': it._b = [Math.min(a.x, b.x), Math.min(a.y, b.y), Math.max(a.x, b.x), Math.max(a.y, b.y)]; ctx.globalAlpha = 0.12; ctx.fillRect(a.x, a.y, b.x - a.x, b.y - a.y); ctx.globalAlpha = 1; box(a.x, a.y, b.x - a.x, b.y - a.y); break;
        case 'fib': {
          const x1 = Math.min(a.x, b.x), x2 = Math.max(a.x, b.x), lv = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
          const cols = [th.text, '#ef5350', '#f5a623', '#26a69a', '#26a69a', '#5b9cf6', th.text];
          lv.forEach((l, i) => { const pr = it.pts[1].p + (it.pts[0].p - it.pts[1].p) * l, y = Y(pr); if (y == null) return;
            ctx.strokeStyle = ctx.fillStyle = cols[i]; L(x1, y, x2, y); ctx.fillText(`${l}  (${fmt(pr)})`, x1 + 4, y - 7); });
          ctx.strokeStyle = it.color; ctx.setLineDash([4, 4]); L(a.x, a.y, b.x, b.y); break; }
        case 'measure': {
          it._b = [Math.min(a.x, b.x), Math.min(a.y, b.y), Math.max(a.x, b.x), Math.max(a.y, b.y)];
          const d = it.pts[1].p - it.pts[0].p, bars = Math.round((it.pts[1].t - it.pts[0].t) / iv()), up = d >= 0;
          ctx.fillStyle = ctx.strokeStyle = up ? th.up : th.down; ctx.globalAlpha = 0.15; ctx.fillRect(a.x, a.y, b.x - a.x, b.y - a.y); ctx.globalAlpha = 1;
          ctx.setLineDash([4, 3]); box(a.x, a.y, b.x - a.x, b.y - a.y); ctx.setLineDash([]);
          ctx.fillText(`${up ? '+' : ''}${fmt(d)} (${((d / it.pts[0].p) * 100).toFixed(2)}%)  ${bars} bars`, Math.min(a.x, b.x) + 4, Math.min(a.y, b.y) - 8); break; }
        case 'text': ctx.font = '13px ' + ctx.fontFamilyUi; ctx.fillText(it.text || '', a.x, a.y); s.push([a.x, a.y, a.x + ctx.measureText(it.text || '').width, a.y]); ctx.font = '11px ' + ctx.fontFamilyUi; break;
        case 'long': case 'short': {
          const long = it.type === 'long', [e, tpP, slP] = it.pts, qe = q[0], qt = q[1], qs = q[2];
          const x1 = Math.min(qe.x, qt.x), x2 = Math.max(qe.x, qt.x), w = Math.max(x2 - x1, 2), yE = qe.y, yT = qt.y, yS = qs.y;
          it._b = [x1, Math.min(yE, yT, yS), x1 + w, Math.max(yE, yT, yS)];
          ctx.globalAlpha = 0.22; ctx.fillStyle = th.up; ctx.fillRect(x1, Math.min(yE, yT), w, Math.abs(yT - yE));
          ctx.fillStyle = th.down; ctx.fillRect(x1, Math.min(yE, yS), w, Math.abs(yS - yE)); ctx.globalAlpha = 1;
          ctx.strokeStyle = th.text; L(x1, yE, x1 + w, yE);
          ctx.strokeStyle = th.up; L(x1, yT, x1 + w, yT); ctx.strokeStyle = th.down; L(x1, yS, x1 + w, yS);
          const gain = (long ? tpP.p - e.p : e.p - tpP.p) / e.p * 100, loss = (long ? e.p - slP.p : slP.p - e.p) / e.p * 100;
          const rrr = loss > 0 ? gain / loss : 0, st = posStatus(it);
          ctx.fillStyle = th.up; ctx.fillText(`Target ${fmt(tpP.p)}  +${gain.toFixed(2)}%`, x1 + 4, yT < yE ? yT + 10 : yT - 10);
          ctx.fillStyle = th.down; ctx.fillText(`Stop ${fmt(slP.p)}  -${loss.toFixed(2)}%`, x1 + 4, yS < yE ? yS + 10 : yS - 10);
          const ey = yE + (yT < yE ? -9 : 9);
          ctx.fillStyle = th.fg; ctx.fillText(`${long ? 'LONG' : 'SHORT'}  ${fmt(e.p)}  R:R ${rrr.toFixed(2)}`, x1 + 4, ey);
          if (st) { ctx.fillStyle = st.good ? th.up : st.good === false ? th.down : th.text; ctx.fillText(st.text, x1 + 4, ey + (yT < yE ? -13 : 13)); }
          break; }
        case 'rr': {
          const e = it.pts[0].p, st = it.pts[1].p, long = st < e, tp = it.tp != null ? it.tp : long ? e + 2 * (e - st) : e - 2 * (st - e), yT = Y(tp); if (yT == null) break;
          const x1 = Math.min(a.x, b.x), w = Math.max(Math.abs(b.x - a.x), 60);
          it._b = [x1, Math.min(a.y, b.y, yT), x1 + w, Math.max(a.y, b.y, yT)];
          ctx.globalAlpha = 0.2; ctx.fillStyle = th.up; ctx.fillRect(x1, Math.min(a.y, yT), w, Math.abs(yT - a.y));
          ctx.fillStyle = th.down; ctx.fillRect(x1, Math.min(a.y, b.y), w, Math.abs(b.y - a.y)); ctx.globalAlpha = 1;
          ctx.strokeStyle = th.text; L(x1, a.y, x1 + w, a.y); ctx.strokeStyle = th.up; L(x1, yT, x1 + w, yT); ctx.strokeStyle = th.down; L(x1, b.y, x1 + w, b.y); L(x1, yT, x1, b.y);
          ctx.fillStyle = th.fg; ctx.fillText(`${long ? 'Long' : 'Short'}  TP ${fmt(tp)}  SL ${fmt(st)}  R:R ${(Math.abs(tp - e) / Math.abs(e - st)).toFixed(2)}`, x1 + 4, Math.min(a.y, yT) + 10);
          if (it.note) ctx.fillText(it.note, x1 + 4, Math.min(a.y, yT) + 24); break; }
      }
      if (sel) q.forEach((c) => { ctx.setLineDash([]); ctx.fillStyle = th.bg; ctx.strokeStyle = it.color; ctx.beginPath(); ctx.arc(c.x, c.y, 4, 0, 7); ctx.fill(); ctx.stroke(); });
    }
    ctx.fontFamilyUi = getComputedStyle(document.body).fontFamily;
    function render() {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, Hh);
      const ps = chart.priceScale('right'), ts = chart.timeScale();
      PW = W - (ps.width ? ps.width() : 60); PH = Hh - (ts.height ? ts.height() : 28);
      ctx.save(); ctx.beginPath(); ctx.rect(0, 0, PW, PH); ctx.clip(); ctx.font = '11px ' + ctx.fontFamilyUi; ctx.textBaseline = 'middle';
      D.items.forEach((it) => drawItem(it, it === D.sel));
      if (p.syncT != null && S.raw.length) { // crosshair of the hovered window, shown as a vertical line in the others
        const x = X(p.syncT);
        if (x != null && x >= 0 && x <= PW) {
          ctx.strokeStyle = H.theme().sync; ctx.lineWidth = 1; ctx.setLineDash([3, 3]);
          ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, 0); ctx.lineTo(Math.round(x) + 0.5, PH); ctx.stroke(); ctx.setLineDash([]);
        }
      }
      ctx.restore();
    }
    let lastSig = '';
    D.frame = () => {
      if (p.dead || !S.raw.length) return;
      const r = chart.timeScale().getVisibleLogicalRange(), lp = S.raw[S.raw.length - 1].c;
      const sig = [r && r.from, r && r.to, Y(lp), Y(lp * 1.01), W, Hh, ver, p.syncT, H.themeVer].join('|');
      if (sig !== lastSig) { lastSig = sig; render(); }
    };
    p.on('redraw', () => { ver++; });

    // ── hit testing ──
    const dist = (px, py, [x1, y1, x2, y2]) => { const dx = x2 - x1, dy = y2 - y1, l = dx * dx + dy * dy;
      const t = l ? Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / l)) : 0; return Math.hypot(px - x1 - t * dx, py - y1 - t * dy); };
    function hit(c) {
      if (D.sel) { const i = D.sel.pts.map(P).findIndex((q) => q && Math.hypot(q.x - c.x, q.y - c.y) <= 8); if (i >= 0) return { it: D.sel, idx: i }; }
      for (let k = D.items.length - 1; k >= 0; k--) { const it = D.items[k]; if ((it._s || []).some((sg) => dist(c.x, c.y, sg) <= 7)) return { it, idx: -1 };
        const bx = it._b; if (bx && c.x >= bx[0] && c.x <= bx[2] && c.y >= bx[1] && c.y <= bx[3]) return { it, idx: -1 }; }
      return null;
    }
    function finish(it) { D.draft = null; D.sel = it; if (!it.tmp) { D.save(); snap(); } H.setTool('cursor'); }

    function place(c) {
      const pt = toPt(c); if (!pt) return;
      D.items = D.items.filter((i) => !i.tmp);
      if (D.draft) { D.draft.pts[1] = pt; return finish(D.draft); }
      const it = { id: Date.now() + Math.random(), type: T.tool, pts: [pt], color: T.color, tmp: T.tool === 'measure' };
      if (T.tool === 'long' || T.tool === 'short') posInit(it, pt);
      if (T.tool === 'text') { const t = window.prompt('Text'); if (!t) return H.setTool('cursor'); it.text = t; }
      D.items.push(it);
      if (ONE.includes(T.tool)) return finish(it);
      it.pts.push({ ...pt }); D.draft = it; D.downAt = c; ver++;
    }

    plot.addEventListener('mousedown', (e) => {
      if (e.button !== 0 || !S.raw.length || e.target.closest('button, select')) return; // let buttons on the chart work
      const c = pos(e); if (!inPane(c)) return;
      if (T.tool !== 'cursor') {
        e.stopPropagation(); e.preventDefault();
        H.panes.forEach((q) => { if (q !== p) q.D.cancelDraft(); }); // a half-drawn shape in another window is dropped
        place(c); return;
      }
      const h = hit(c);
      if (h) {
        e.stopPropagation(); e.preventDefault(); D.sel = h.it; ver++;
        D.drag = { it: h.it, idx: h.idx, start: toPt(c, true), orig: JSON.parse(JSON.stringify(h.it.pts)) };
      } else if (D.sel || D.items.some((i) => i.tmp)) { D.sel = null; D.items = D.items.filter((i) => !i.tmp); ver++; }
    }, true);
    const onMove = (e) => {
      const c = pos(e);
      if (D.drag) {
        const dit = D.drag.it, pos3 = isPos(dit), move = D.drag.idx < 0 || (pos3 && D.drag.idx === 0);   // entry handle moves the whole position
        const q = toPt(c, move); if (!q) return;
        if (pos3 && !move) posDrag(dit, D.drag.idx, q);
        else if (!move) D.drag.it.pts[D.drag.idx] = q;
        else { const dt = q.t - D.drag.start.t, dp = q.p - D.drag.start.p; D.drag.it.pts = D.drag.orig.map((o) => ({ t: o.t + dt, p: o.p + dp })); }
        ver++;
      } else if (D.draft) { const q = toPt(c); if (q) { D.draft.pts[1] = q; ver++; } }
      else if (T.tool === 'cursor' && H.active === p && inPane(c)) plot.style.cursor = hit(c) ? 'pointer' : '';
    };
    const onUp = (e) => {
      if (D.drag) { D.drag = null; D.save(); snap(); }
      if (D.draft && D.downAt) { const c = pos(e), q = Math.hypot(c.x - D.downAt.x, c.y - D.downAt.y) > 8 ? toPt(c) : null; if (q) { D.draft.pts[1] = q; finish(D.draft); } }
      D.downAt = null;
    };
    const onKey = (e) => {
      if (H.active !== p || /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
      if ((e.key === 'Delete' || e.key === 'Backspace') && D.sel) { D.delSel(); e.preventDefault(); }
      else if (e.key === 'Escape') H.setTool('cursor');
      else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') { D.undoLast(); e.preventDefault(); }
    };
    window.addEventListener('mousemove', onMove); window.addEventListener('mouseup', onUp); window.addEventListener('keydown', onKey);
    p.cleanup.push(() => { window.removeEventListener('mousemove', onMove); window.removeEventListener('mouseup', onUp); window.removeEventListener('keydown', onKey); });

    D.delSel = () => { if (!D.sel) return; D.items = D.items.filter((i) => i !== D.sel); D.sel = null; D.save(); snap(); ver++; };
    D.undoLast = () => { if (D.undo.length < 2) return; D.undo.pop(); D.items = JSON.parse(D.undo[D.undo.length - 1]).concat(D.items.filter((i) => i.auto)); D.sel = null; D.save(); ver++; };
    D.clearAll = () => { if (persist().length && confirm('Remove all drawings on ' + S.symbol + '?')) { D.items = D.items.filter((i) => i.auto); D.sel = null; D.save(); snap(); ver++; } };

    // called on every data change
    p.on('data', (initial) => {
      if (S.raw.length && D.key !== 'draw:' + S.symbol) loadDrawings();
      refresh(!!initial); ver++;
    });
    p.on('theme', () => syncInd(true));   // series colours depend on the theme
    syncInd();
  }
})();
