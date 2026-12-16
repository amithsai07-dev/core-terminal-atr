// Candle Inspector: turn on Inspect, click any candle, and see what happened inside it from the real trades:
// exact time of the low (best buy) and the high (best sell), the best buy-then-sell round trip, every up/down leg,
// an interactive price path (hover for time + price, click to pin), a level finder and the order book.
// View-only: it only reads Binance's public market data and never places orders.
(() => {
  const H = window.HA, { $ } = H;
  const MAX_PAGES = 150;                                   // 150 x 1000 trades; beyond that the candle is flagged as truncated
  const I = { on: false, p: null, t: 0, endMs: 0, k: null, trades: [], cur: null, hov: null, pin: null, level: null, geo: null, token: 0, truncated: false, open: false, forming: false };

  const pad = (n, l = 2) => String(n).padStart(l, '0');
  const fT = (t) => { const d = new Date(t); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(t % 1000, 3)}`; };
  const fDT = (t) => new Date(t).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  const fp = (n) => Number(n).toLocaleString(undefined, { maximumFractionDigits: 8 });
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

  // ── Binance public API through the same hosts the window itself uses ──
  async function api(p, path) {
    let err;
    for (const h of p.hosts()) {
      try {
        const ctl = new AbortController(), to = setTimeout(() => ctl.abort(), 10000);
        const r = await fetch(h.rest + path, { signal: ctl.signal });
        clearTimeout(to);
        if (r.ok) return await r.json();
        err = new Error((await r.json().catch(() => ({}))).msg || `HTTP ${r.status}`);
      } catch (e) { err = e.name === 'AbortError' ? new Error('timed out: your network may be blocking Binance') : e; }
    }
    throw err;
  }

  // Every trade of the candle. aggTrades accepts a time window of at most 1 hour, so long candles are read hour by hour.
  async function fetchTrades(token, onProgress) {
    const p = I.p, sym = p.S.symbol, out = []; let lastId = -1, pages = 0;
    for (let ws = I.t; ws < I.endMs; ws += 3600000) {
      const we = Math.min(ws + 3599999, I.endMs);
      let r = await api(p, `/aggTrades?symbol=${sym}&startTime=${ws}&endTime=${we}&limit=1000`);
      for (;;) {
        if (token !== I.token) return null;
        pages++;
        for (const x of r) if (x.a > lastId && x.T <= I.endMs) { out.push({ id: x.a, t: x.T, p: +x.p, q: +x.q, m: x.m, i: out.length }); lastId = x.a; }
        onProgress(out.length);
        if (r.length < 1000 || r[r.length - 1].T >= we) break;
        if (pages >= MAX_PAGES) { I.truncated = true; return out; }
        r = await api(p, `/aggTrades?symbol=${sym}&fromId=${r[r.length - 1].a + 1}&limit=1000`);
      }
    }
    return out;
  }

  // ── panel ──
  const el = document.createElement('div');
  el.id = 'inspector'; el.hidden = true; el.setAttribute('role', 'dialog'); el.setAttribute('aria-label', 'Candle inspector');
  el.innerHTML = `
    <div class="ins-head">
      <b class="ins-title">CANDLE INSPECTOR</b><span class="ins-sub"></span><span class="grow"></span>
      <button class="ins-prev" title="Previous candle">&#9664; Prev</button>
      <button class="ins-next" title="Next candle">Next &#9654;</button>
      <button class="ins-close" title="Close (Esc)" aria-label="Close">&#10005;</button>
    </div>
    <div class="ins-body">
      <section class="ins-sec ins-summary"></section>
      <section class="ins-sec"><h3>Price path inside the candle (every trade)</h3>
        <canvas class="ins-chart"></canvas>
        <div class="ins-note">Move the cursor over the chart to read the exact time and price of the nearest trade. Click to pin a reference point (click it again to remove it); the tooltip then shows the difference from the pin. Green dot = low (best buy), red dot = high (best sell).</div>
      </section>
      <section class="ins-sec"><h3>Level finder: when did price hit a level?</h3>
        <div class="ins-row"><label>Level <input type="number" step="any" class="ins-lvl"></label><button class="ins-find">Find crossings</button></div>
        <div class="ins-out ins-lvlout"></div>
      </section>
      <section class="ins-sec"><h3>What happened, step by step</h3>
        <div class="ins-story"></div><div class="ins-out ins-swings"></div>
      </section>
      <section class="ins-sec"><h3>Trades right around the best buy and best sell</h3>
        <div class="ins-two ins-around"></div>
        <div class="ins-note">"Buy" or "Sell" is the side that hit the order book (the aggressor) in that trade.</div>
      </section>
      <section class="ins-sec"><h3>Order book (live snapshot)</h3>
        <div class="ins-row"><button class="ins-obr">Refresh order book</button><span class="ins-obmeta"></span></div>
        <div class="ins-two"><table class="ins-bids"><thead><tr><th>Bid</th><th>Qty</th></tr></thead><tbody></tbody></table>
        <table class="ins-asks"><thead><tr><th>Ask</th><th>Qty</th></tr></thead><tbody></tbody></table></div>
        <div class="ins-note">Binance only serves the order book as it is right now, not as it was at this candle's low or high. A recorded history needs Binance's archived bookTicker files or your own websocket recording.</div>
      </section>
    </div>`;
  document.body.appendChild(el);
  const q = (s) => el.querySelector(s);
  const cv = q('.ins-chart');

  function show(on) { I.open = on; el.hidden = !on; if (!on) { I.token++; I.hov = I.pin = null; } }

  // ── analysis ──
  function analyze() {
    const T = I.trades;
    let lo = T[0], hi = T[0];
    for (const x of T) { if (x.p < lo.p) lo = x; if (x.p > hi.p) hi = x; }
    let minT = T[0], best = { profit: 0, buy: T[0], sell: T[0] };           // best round trip: buy first, sell later
    for (const x of T) { if (x.p < minT.p) minT = x; if (x.p - minT.p > best.profit) best = { profit: x.p - minT.p, buy: minT, sell: x }; }
    I.cur = { lo, hi, best, l: lo.p, h: hi.p };
    const k = I.k, order = lo.t < hi.t
      ? 'The low came before the high, so buying the low and selling the high was possible.'
      : 'The high came before the low, so buying the low and then selling the high was not possible. The best trade you could actually have made is the round trip shown.';
    const warn = I.truncated ? `<div class="ins-warn">This candle has more trades than the ${MAX_PAGES * 1000} loaded, so only the first part is analysed. Use a shorter interval for exact results.</div>` : '';
    const forming = I.forming ? '<div class="ins-warn">This candle is still open; the numbers update when you reopen it.</div>' : '';
    q('.ins-summary').innerHTML = `<div class="ins-kpis">
      <div class="kpi"><small>Best buy (candle low)</small><b class="buy">${fp(lo.p)}</b><small>at ${fT(lo.t)}, taker was ${lo.m ? 'a seller' : 'a buyer'}</small></div>
      <div class="kpi"><small>Best sell (candle high)</small><b class="sell">${fp(hi.p)}</b><small>at ${fT(hi.t)}, taker was ${hi.m ? 'a seller' : 'a buyer'}</small></div>
      <div class="kpi"><small>Best real round trip (buy, then sell)</small><b>${fp(best.buy.p)} at ${fT(best.buy.t)}<br>to ${fp(best.sell.p)} at ${fT(best.sell.t)}</b><small>profit per unit ${fp(+best.profit.toFixed(8))}</small></div>
      <div class="kpi"><small>Real OHLC (${T.length.toLocaleString()} trades)</small><b>${fp(k.o)} / ${fp(k.h)} / ${fp(k.l)} / ${fp(k.c)}</b><small>open / high / low / close</small></div>
    </div><div class="ins-note">${order} Heikin Ashi charts are drawn from smoothed values, but this panel always uses the real trades.</div>${warn}${forming}`;
    I.level = null; I.hov = null; I.pin = null; q('.ins-lvl').value = ''; q('.ins-lvlout').innerHTML = '';
    renderSwings(); renderAround(); drawChart();
    if (H.candleBook) H.candleBook.load({ symbol: I.p.S.symbol, market: I.p.S.market, start: I.t, end: I.endMs, trades: T, ohlc: k, truncated: I.truncated });
  }

  function renderSwings() {
    const T = I.trades, c = I.cur, th = Math.max((c.h - c.l) * 0.15, 1e-12);
    const start = T[0], pts = [start]; let dir = 0, ext = start;
    for (const x of T) {
      if (dir === 0) { if (x.p - start.p >= th) { dir = 1; ext = x; } else if (start.p - x.p >= th) { dir = -1; ext = x; } }
      else if (dir === 1) { if (x.p > ext.p) ext = x; else if (ext.p - x.p >= th) { pts.push(ext); dir = -1; ext = x; } }
      else { if (x.p < ext.p) ext = x; else if (x.p - ext.p >= th) { pts.push(ext); dir = 1; ext = x; } }
    }
    pts.push(ext); pts.push(T[T.length - 1]);
    const seen = new Set(), u = pts.filter((p) => (seen.has(p.id) ? false : (seen.add(p.id), true)));
    const cumQ = [0], cumB = [0];
    T.forEach((x) => { cumQ.push(cumQ[cumQ.length - 1] + x.q); cumB.push(cumB[cumB.length - 1] + (x.m ? 0 : x.q)); });
    let story = `<ol class="ins-ol"><li>Opened at <b>${fp(T[0].p)}</b> at ${fT(T[0].t)}.</li>`;
    let h = '<table><thead><tr><th>#</th><th>Time</th><th>Price</th><th>Move</th><th>Trades</th><th>Volume</th><th>Buyer-driven</th></tr></thead><tbody>';
    u.forEach((p, i) => {
      const prev = u[i - 1], d = prev ? p.p - prev.p : 0, isLo = p.id === c.lo.id, isHi = p.id === c.hi.id;
      const tag = isLo ? ' <span class="buy">(low, best buy)</span>' : isHi ? ' <span class="sell">(high, best sell)</span>' : i === 0 ? ' (first trade)' : i === u.length - 1 ? ' (last trade)' : '';
      let nT = '-', vol = '-', share = '-';
      if (prev) {
        const v = cumQ[p.i + 1] - cumQ[prev.i + 1], bv = cumB[p.i + 1] - cumB[prev.i + 1], s = v ? bv / v * 100 : 50, pct = prev.p ? d / prev.p * 100 : 0;
        nT = (p.i - prev.i).toLocaleString(); vol = fp(+v.toFixed(5)); share = s.toFixed(0) + '%';
        story += `<li>${fT(prev.t)} to ${fT(p.t)}: price <b class="${d >= 0 ? 'buy' : 'sell'}">${d >= 0 ? 'rose' : 'fell'}</b> from ${fp(prev.p)} to ${fp(p.p)} (${pct >= 0 ? '+' : ''}${pct.toFixed(3)}%) in ${((p.t - prev.t) / 1000).toFixed(2)}s over ${nT} trades. ${s >= 55 ? 'Buyers were hitting the book.' : s <= 45 ? 'Sellers were hitting the book.' : 'Buying and selling were balanced.'}${isLo ? ' <b class="buy">This is the low: the best place to buy.</b>' : ''}${isHi ? ' <b class="sell">This is the high: the best place to sell.</b>' : ''}</li>`;
      }
      h += `<tr><td>${i + 1}</td><td>${fT(p.t)}</td><td>${fp(p.p)}${tag}</td><td class="${d > 0 ? 'buy' : d < 0 ? 'sell' : ''}">${prev ? (d > 0 ? '+' : '') + fp(+d.toFixed(8)) : '-'}</td><td>${nT}</td><td>${vol}</td><td>${share}</td></tr>`;
    });
    const lt = T[T.length - 1];
    q('.ins-story').innerHTML = story + `<li>${I.forming ? 'Latest trade' : 'Closed'} at <b>${fp(lt.p)}</b> at ${fT(lt.t)}.</li></ol>`;
    q('.ins-swings').innerHTML = h + '</tbody></table><div class="ins-note">Swings smaller than 15% of the candle range are ignored so you see the real up/down legs, not noise. "Buyer-driven" is the share of volume where the buyer was the aggressor.</div>';
  }

  function renderAround() {
    const box = (x, label, cls) => {
      const a = Math.max(0, x.i - 4), b = Math.min(I.trades.length - 1, x.i + 4);
      let h = `<div><div class="${cls} ins-lab">${label}</div><table><thead><tr><th>Time</th><th>Price</th><th>Qty</th><th>Side</th></tr></thead><tbody>`;
      for (let j = a; j <= b; j++) { const t = I.trades[j];
        h += `<tr${j === x.i ? ' class="hl"' : ''}><td>${fT(t.t)}</td><td>${fp(t.p)}</td><td>${fp(+t.q.toFixed(6))}</td><td class="${t.m ? 'sell' : 'buy'}">${t.m ? 'Sell' : 'Buy'}</td></tr>`; }
      return h + '</tbody></table></div>';
    };
    q('.ins-around').innerHTML = box(I.cur.lo, 'Best buy: the low', 'buy') + box(I.cur.hi, 'Best sell: the high', 'sell');
  }

  function findLevel() {
    const L = parseFloat(q('.ins-lvl').value); if (isNaN(L) || !I.trades.length) return;
    I.level = L; const ev = []; let last = null;
    for (let i = 0; i < I.trades.length; i++) {
      const a = I.trades[i - 1], b = I.trades[i]; let d = null;
      if (a) { if ((a.p < L && b.p >= L) || (a.p <= L && b.p > L)) d = 'up'; else if ((a.p > L && b.p <= L) || (a.p >= L && b.p < L)) d = 'down'; }
      else if (b.p === L) d = 'open';
      if (d && d !== last) { ev.push({ t: b.t, p: b.p, d }); last = d; }
    }
    let h = '<table><thead><tr><th>Time</th><th>Trade price</th><th>Direction</th></tr></thead><tbody>';
    ev.forEach((e) => { h += `<tr><td>${fT(e.t)}</td><td>${fp(e.p)}</td><td class="${e.d === 'down' ? 'sell' : 'buy'}">${e.d === 'open' ? 'at the open' : 'crossed ' + e.d + 'wards'}</td></tr>`; });
    if (!ev.length) h += `<tr><td colspan="3" class="ins-dim">Price never reached ${fp(L)} in this candle (range ${fp(I.cur.l)} to ${fp(I.cur.h)}).</td></tr>`;
    q('.ins-lvlout').innerHTML = h + '</tbody></table>';
    drawChart();
  }

  // ── interactive price path ──
  function drawChart() {
    const c = I.cur; if (!c || !I.trades.length) return;
    const T = I.trades, dpr = window.devicePixelRatio || 1, W = cv.clientWidth, Ht = cv.clientHeight; if (!W) return;
    cv.width = W * dpr; cv.height = Ht * dpr;
    const g = cv.getContext('2d'); g.scale(dpr, dpr); g.clearRect(0, 0, W, Ht);
    const th = H.theme(), amber = css('--amber-ink') || '#ffa028', buy = th.up, sell = th.down, fg = th.fg;
    const padL = 72, padR = 12, padT = 12, padB = 24, t0 = T[0].t, t1 = Math.max(T[T.length - 1].t, t0 + 1), pmin = c.l, span = (c.h - c.l) || 1;
    const X = (t) => padL + (t - t0) / (t1 - t0) * (W - padL - padR), Y = (p) => padT + (1 - (p - pmin) / span) * (Ht - padT - padB);
    g.font = '11px ' + getComputedStyle(document.body).fontFamily; g.lineWidth = 1;
    for (let i = 0; i <= 4; i++) { const p = pmin + span * i / 4, y = Y(p); g.strokeStyle = th.grid; g.beginPath(); g.moveTo(padL, y); g.lineTo(W - padR, y); g.stroke(); g.fillStyle = th.text; g.fillText(fp(+p.toPrecision(8)), 4, y + 4); }
    for (let i = 0; i <= 4; i++) { const t = t0 + (t1 - t0) * i / 4; g.fillStyle = th.text; g.fillText(fT(t).slice(0, 8), Math.min(X(t) - 20, W - 56), Ht - 6); }
    g.strokeStyle = amber; g.lineWidth = 1.4; g.beginPath();
    T.forEach((x, i) => { const px = X(x.t), py = Y(x.p); i ? g.lineTo(px, py) : g.moveTo(px, py); }); g.stroke();
    if (I.level !== null && I.level >= pmin && I.level <= c.h) {
      g.setLineDash([5, 4]); g.strokeStyle = th.ind.ema2; g.lineWidth = 1; g.beginPath(); g.moveTo(padL, Y(I.level)); g.lineTo(W - padR, Y(I.level)); g.stroke(); g.setLineDash([]);
      g.fillStyle = th.ind.ema2; g.fillText(fp(I.level), W - padR - 70, Y(I.level) - 4);
    }
    const mark = (x, col, label, below) => { g.fillStyle = col; g.beginPath(); g.arc(X(x.t), Y(x.p), 5, 0, 7); g.fill(); g.fillText(`${label} ${fT(x.t)}`, Math.min(X(x.t) + 8, W - 140), Math.max(padT + 10, Math.min(Y(x.p) + (below ? 16 : -8), Ht - padB - 6))); };
    mark(c.lo, buy, 'BUY', true); mark(c.hi, sell, 'SELL', false);
    I.geo = { padL, padR, W, t0, t1 };
    const dot = (x, col) => { g.fillStyle = col; g.strokeStyle = fg; g.lineWidth = 1.5; g.beginPath(); g.arc(X(x.t), Y(x.p), 4.5, 0, 7); g.fill(); g.stroke(); };
    const cross = (x, col, dash) => { g.setLineDash(dash); g.strokeStyle = col; g.lineWidth = 1; g.beginPath(); g.moveTo(X(x.t), padT); g.lineTo(X(x.t), Ht - padB); g.moveTo(padL, Y(x.p)); g.lineTo(W - padR, Y(x.p)); g.stroke(); g.setLineDash([]); };
    if (I.pin) { cross(I.pin, '#c9a0ff', [2, 3]); dot(I.pin, '#c9a0ff'); }
    if (I.hov) {
      const h = I.hov; cross(h, fg, [4, 3]); dot(h, fg);
      const pt = fp(h.p), tt = fT(h.t);
      g.fillStyle = fg; g.fillRect(0, Y(h.p) - 9, padL - 4, 18); g.fillStyle = th.bg; g.fillText(pt, 3, Y(h.p) + 4);
      const tw = g.measureText(tt).width + 10; g.fillStyle = fg; g.fillRect(Math.max(0, Math.min(X(h.t) - tw / 2, W - tw)), Ht - padB + 2, tw, 16); g.fillStyle = th.bg; g.fillText(tt, Math.max(5, Math.min(X(h.t) - tw / 2 + 5, W - tw + 5)), Ht - padB + 14);
      const lines = [`Time  ${tt}`, `Price ${pt}`, `Qty   ${fp(+h.q.toFixed(6))}  (${h.m ? 'sell' : 'buy'} aggressor)`, `Trade #${h.i + 1} of ${T.length}`];
      if (I.pin && I.pin !== h) { const d = h.p - I.pin.p, dt = (h.t - I.pin.t) / 1000;
        lines.push(`vs pin: ${d >= 0 ? '+' : ''}${fp(+d.toFixed(8))} (${(d / I.pin.p * 100).toFixed(3)}%) in ${dt >= 0 ? '+' : ''}${dt.toFixed(3)}s`); }
      g.font = '12px ' + getComputedStyle(document.body).fontFamily;
      const bw = Math.max(...lines.map((s) => g.measureText(s).width)) + 16, bh = lines.length * 16 + 10;
      let bx = X(h.t) + 14, by = Y(h.p) - bh - 10; if (bx + bw > W - 4) bx = X(h.t) - bw - 14; if (by < 2) by = Y(h.p) + 14;
      g.fillStyle = th.bg; g.strokeStyle = th.border; g.lineWidth = 1; g.fillRect(bx, by, bw, bh); g.strokeRect(bx + .5, by + .5, bw, bh);
      g.fillStyle = fg; lines.forEach((s, i) => g.fillText(s, bx + 8, by + 17 + i * 16));
    }
  }
  const nearest = (clientX) => {
    if (!I.cur || !I.geo) return null;
    const x = clientX - cv.getBoundingClientRect().left, g = I.geo, T = I.trades;
    if (x < g.padL - 6 || x > g.W - g.padR + 6) return null;
    const t = g.t0 + (x - g.padL) / (g.W - g.padL - g.padR) * (g.t1 - g.t0);
    let a = 0, b = T.length - 1;
    while (a < b) { const m = (a + b) >> 1; if (T[m].t < t) a = m + 1; else b = m; }
    if (a > 0 && Math.abs(T[a - 1].t - t) <= Math.abs(T[a].t - t)) a--;
    return T[a];
  };
  let raf = 0; const redraw = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; drawChart(); }); };
  cv.addEventListener('pointermove', (e) => { const t = nearest(e.clientX); if (t !== I.hov) { I.hov = t; redraw(); } });
  cv.addEventListener('pointerleave', () => { I.hov = null; redraw(); });
  cv.addEventListener('click', (e) => { const t = nearest(e.clientX); I.pin = (t && I.pin && I.pin.id === t.id) ? null : t; redraw(); });

  // ── order book ──
  async function refreshBook() {
    const p = I.p; if (!p) return;
    try {
      const d = await api(p, `/depth?symbol=${p.S.symbol}&limit=15`);
      const row = (a) => a.map(([pr, qy]) => `<tr><td>${fp(pr)}</td><td>${fp(qy)}</td></tr>`).join('');
      q('.ins-bids tbody').innerHTML = row(d.bids); q('.ins-asks tbody').innerHTML = row(d.asks);
      el.querySelectorAll('.ins-bids td:first-child').forEach((e) => { e.className = 'buy'; });
      el.querySelectorAll('.ins-asks td:first-child').forEach((e) => { e.className = 'sell'; });
      const sp = +d.asks[0][0] - +d.bids[0][0];
      q('.ins-obmeta').textContent = ` Best bid ${fp(d.bids[0][0])} / best ask ${fp(d.asks[0][0])}, spread ${fp(+sp.toFixed(8))}, fetched ${fT(Date.now())}`;
    } catch (e) { q('.ins-obmeta').textContent = ' Order book failed: ' + e.message; }
  }

  // ── open / load a candle ──
  async function inspect(p, tStart) {
    const S = p.S, ivms = H.IV_MS[S.interval], token = ++I.token;
    I.p = p; I.t = tStart; I.trades = []; I.cur = null; I.truncated = false; I.hov = I.pin = null; I.level = null;
    show(true);
    if (H.candleBook) H.candleBook.clear();
    q('.ins-sub').textContent = `${S.symbol} ${S.interval.toUpperCase()} · ${S.market === 'futures' ? 'FUTURES' : 'SPOT'} · ${fDT(tStart)}`;
    ['.ins-story', '.ins-swings', '.ins-around', '.ins-lvlout'].forEach((s) => { q(s).innerHTML = ''; });
    const sum = q('.ins-summary'); sum.innerHTML = '<div class="ins-dim">Loading the candle and every trade inside it...</div>';
    const ctx = cv.getContext('2d'); ctx.clearRect(0, 0, cv.width, cv.height);
    q('.ins-next').disabled = tStart + ivms > Date.now();
    refreshBook();
    try {
      const kl = await api(p, `/klines?symbol=${S.symbol}&interval=${S.interval}&startTime=${tStart}&limit=1`);
      if (token !== I.token) return;
      if (!kl.length || kl[0][0] !== tStart) throw new Error('Binance has no candle at this time');
      I.k = { o: +kl[0][1], h: +kl[0][2], l: +kl[0][3], c: +kl[0][4] };
      I.forming = kl[0][6] >= Date.now();
      I.endMs = Math.min(kl[0][6], Date.now());
      q('.ins-next').disabled = kl[0][6] >= Date.now();
      const T = await fetchTrades(token, (n) => { if (token === I.token) sum.innerHTML = `<div class="ins-dim">Loading trades... ${n.toLocaleString()}</div>`; });
      if (token !== I.token || !T) return;
      if (!T.length) throw new Error('No trades returned for this candle');
      I.trades = T; analyze();
    } catch (e) { if (token === I.token) sum.innerHTML = `<div class="ins-err">${e.message}</div>`; }
  }
  H.inspectCandle = inspect;

  // ── wiring ──
  const btn = $('inspBtn');
  const setOn = (v) => { I.on = v; btn.classList.toggle('on', v); btn.setAttribute('aria-pressed', v); document.body.classList.toggle('inspecting', v); if (!v) show(false); };
  btn.onclick = () => setOn(!I.on);
  q('.ins-close').onclick = () => show(false);
  q('.ins-prev').onclick = () => I.p && inspect(I.p, I.t - H.IV_MS[I.p.S.interval]);
  q('.ins-next').onclick = () => I.p && inspect(I.p, I.t + H.IV_MS[I.p.S.interval]);
  q('.ins-find').onclick = findLevel;
  q('.ins-lvl').addEventListener('keydown', (e) => { if (e.key === 'Enter') findLevel(); });
  q('.ins-obr').onclick = refreshBook;
  window.addEventListener('keydown', (e) => { if (e.key === 'Escape' && I.open) show(false); });
  window.addEventListener('resize', () => { if (I.open) drawChart(); });
  $('themeToggle').addEventListener('change', () => { if (I.open) setTimeout(drawChart, 0); });

  // every chart window: a click on a candle opens the inspector, while Inspect is on and the cursor tool is selected
  H.plugins.push((p) => {
    p.chart.subscribeClick((pr) => {
      if (!I.on || !pr || !pr.time || (H.T && H.T.tool !== 'cursor') || (p.R && (p.R.picking || p.R.on))) return;
      inspect(p, (pr.time + H.TZ) * 1000);
    });
  });
})();
