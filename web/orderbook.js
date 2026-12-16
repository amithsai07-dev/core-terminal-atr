// Candle order book: added to the Candle Inspector. For the selected candle it shows
//   1. Traded: every price the candle traded at, with the volume sold into bids and bought from asks (any candle).
//   2. Resting: the bids and asks waiting in the book, second by second (only while the server was recording).
(() => {
  const H = window.HA, body = document.querySelector('#inspector .ins-body');
  const el = document.createElement('section');
  el.className = 'ins-sec ob';
  el.innerHTML = `
    <h3>Order book of this candle</h3>
    <div class="ins-row">
      <button class="ob-tab on" data-tab="traded" aria-pressed="true">Traded at each price</button>
      <button class="ob-tab" data-tab="resting" aria-pressed="false">Resting orders</button>
      <label>Price step <select class="ob-step"></select></label>
    </div>
    <div class="ob-time" hidden>
      <div class="ins-row">
        <button data-jump="open">At open</button><button data-jump="low">At low</button><button data-jump="high">At high</button><button data-jump="close">At close</button>
      </div>
      <input type="range" class="ob-slider" min="0" value="0" aria-label="Time inside the candle">
    </div>
    <div class="ins-note ob-meta"></div>
    <div class="ob-scroll"></div>`;
  body.insertBefore(el, body.children[1]);
  const q = (s) => el.querySelector(s), slider = q('.ob-slider'), stepSel = q('.ob-step'), meta = q('.ob-meta'), out = q('.ob-scroll');

  let c = null, tab = 'traded', times = [], snap = null, seq = 0, hours = 6;
  const num = (n) => Number(n).toLocaleString(undefined, { maximumFractionDigits: 8 });
  const qty = (n) => (n ? num(+n.toFixed(5)) : '');
  const clock = (t) => new Date(t).toLocaleTimeString([], { hour12: false });
  const decimals = (x) => (String(x).split('.')[1] || '').length;

  // price steps: the smallest gap between traded prices, then 1-2-5 style multiples of it
  function fillSteps() {
    const ps = [...new Set(c.trades.map((x) => x.p))].sort((a, b) => a - b);
    let tick = Infinity;
    for (let i = 1; i < ps.length; i++) tick = Math.min(tick, ps[i] - ps[i - 1]);
    tick = isFinite(tick) ? +tick.toPrecision(3) : 10 ** -decimals(ps[0]);
    const steps = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].map((m) => +(tick * m).toPrecision(6));
    stepSel.innerHTML = steps.map((s) => `<option value="${s}">${s.toFixed(12).replace(/\.?0+$/, '')}</option>`).join('');
  }
  // bids are grouped downwards and asks upwards, so a grouped bid never shows above a grouped ask
  const bucket = (p, step, up) => +((up ? Math.ceil(p / step - 1e-6) : Math.floor(p / step + 1e-6)) * step).toFixed(decimals(+step.toFixed(10)));
  const bar = (v, max, cls) => `<td class="ob-q ${cls}" style="--w:${max ? (v / max * 100).toFixed(1) : 0}%">${qty(v)}</td>`;

  function renderTraded() {
    const step = +stepSel.value, rows = new Map();
    let buyT = 0, sellT = 0;
    for (const x of c.trades) {
      const k = bucket(x.p, step), r = rows.get(k) || { buy: 0, sell: 0 };
      if (x.m) { r.sell += x.q; sellT += x.q; } else { r.buy += x.q; buyT += x.q; }
      rows.set(k, r);
    }
    const list = [...rows].sort((a, b) => b[0] - a[0]);
    let max = 0, maxT = 0, poc = 0;
    for (const [p, r] of list) { max = Math.max(max, r.buy, r.sell); if (r.buy + r.sell > maxT) { maxT = r.buy + r.sell; poc = p; } }
    const marks = [['O', c.ohlc.o], ['H', c.ohlc.h], ['L', c.ohlc.l], ['C', c.ohlc.c]].map(([n, p]) => [n, bucket(p, step)]);
    meta.textContent = `${list.length.toLocaleString()} price levels, ${c.trades.length.toLocaleString()} trades. Sold ${qty(sellT) || 0}, bought ${qty(buyT) || 0}. The highlighted row had the most volume.`
      + (c.truncated ? ' This candle has too many trades to load them all, so this is only its first part.' : '');
    out.innerHTML = '<table><thead><tr><th>Sold into bids</th><th>Price</th><th>Bought from asks</th><th>Total</th><th>Buy minus sell</th></tr></thead><tbody>'
      + list.map(([p, r]) => {
        const d = r.buy - r.sell, tag = marks.filter((m) => m[1] === p).map((m) => m[0]).join(' ');
        return `<tr${p === poc ? ' class="hl"' : ''}>${bar(r.sell, max, 'ob-b sell')}<td class="ob-p">${num(p)} <small>${tag}</small></td>${bar(r.buy, max, 'ob-a buy')}<td>${qty(r.buy + r.sell)}</td><td class="${d >= 0 ? 'buy' : 'sell'}">${d > 0 ? '+' : ''}${num(+d.toFixed(5))}</td></tr>`;
      }).join('') + '</tbody></table>';
  }

  function renderResting() {
    if (!times.length) {
      meta.textContent = '';
      out.innerHTML = `<p class="ins-dim">No recording for this candle. Binance does not provide past order books, so only candles that happen while the server is running, with this symbol open in a chart, can be shown. Recordings are kept for ${hours} hours.</p>`;
      return;
    }
    if (!snap) return;
    const step = +stepSel.value;
    const group = (rows, up) => { const m = new Map(); for (const [p, v] of rows) { const k = bucket(p, step, up); m.set(k, (m.get(k) || 0) + v); } let sum = 0; return [...m].map(([p, v]) => ({ p, v, sum: (sum += v) })); };
    const bids = group(snap.bids, false), asks = group(snap.asks, true), max = Math.max(...bids.map((r) => r.v), ...asks.map((r) => r.v), 0);
    const late = snap.t > c.end ? ' (just after the close)' : '';
    meta.textContent = `Book at ${clock(snap.t)}${late}. Best bid ${num(snap.bids[0][0])}, best ask ${num(snap.asks[0][0])}. ${snap.bids.length} bid and ${snap.asks.length} ask levels. ${times.length} snapshots cover this candle`
      + (times[0] > c.start + 3000 ? `, starting at ${clock(times[0])} (the start was not recorded).` : '.');
    const row = (r, side) => `<tr>${side === 'bid' ? `<td>${qty(r.sum)}</td>${bar(r.v, max, 'ob-b buy')}` : '<td></td><td></td>'}<td class="ob-p ${side === 'bid' ? 'buy' : 'sell'}">${num(r.p)}</td>${side === 'ask' ? `${bar(r.v, max, 'ob-a sell')}<td>${qty(r.sum)}</td>` : '<td></td><td></td>'}</tr>`;
    out.innerHTML = '<table><thead><tr><th>Bid total</th><th>Bid qty</th><th>Price</th><th>Ask qty</th><th>Ask total</th></tr></thead><tbody>'
      + asks.slice().reverse().map((r) => row(r, 'ask')).join('') + bids.map((r) => row(r, 'bid')).join('') + '</tbody></table>';
  }

  // keep the spread in the middle of the view
  const centre = () => { const first = out.querySelector('td.ob-p.buy'); if (first) out.scrollTop += first.getBoundingClientRect().top - out.getBoundingClientRect().top - out.clientHeight / 2; };

  async function getBook(params) {
    const r = await fetch(`/api/book?symbol=${c.symbol}&market=${c.market}&${params}`);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  }
  async function showSnap(i, recentre) {
    const token = ++seq;
    try { const s = await getBook(`t=${times[i]}`); if (token !== seq || !c || !s.bids) return; snap = s; renderResting(); if (recentre) centre(); }
    catch (e) { meta.textContent = 'Could not read the recording: ' + e.message; }
  }
  const nearest = (t) => times.reduce((best, x, i) => (Math.abs(x - t) < Math.abs(times[best] - t) ? i : best), 0);
  function jump(where) {
    if (!times.length) return;
    let t = where === 'open' ? c.start : c.end;
    if (where === 'low' || where === 'high') t = c.trades.reduce((a, x) => ((where === 'low' ? x.p < a.p : x.p > a.p) ? x : a)).t;
    slider.value = nearest(t); showSnap(+slider.value, true);
  }
  async function openResting() {
    const token = ++seq;
    snap = null; times = []; out.innerHTML = ''; meta.textContent = 'Reading the recording...'; q('.ob-time').hidden = true;
    try {
      const d = await getBook(`from=${c.start}&to=${c.end + 1000}`);
      if (token !== seq || !c || tab !== 'resting') return;
      times = d.times; hours = d.hours; q('.ob-time').hidden = !times.length; slider.max = Math.max(0, times.length - 1);
      if (times.length) jump('close'); else renderResting();
    } catch (e) { meta.textContent = 'Could not read the recording: ' + e.message + '. Restart server.py so it loads the new code.'; }
  }
  function render() { if (!c) return; if (tab === 'traded') { seq++; q('.ob-time').hidden = true; renderTraded(); out.scrollTop = 0; } else openResting(); }

  el.querySelectorAll('.ob-tab').forEach((b) => { b.onclick = () => {
    tab = b.dataset.tab;
    el.querySelectorAll('.ob-tab').forEach((x) => { x.classList.toggle('on', x === b); x.setAttribute('aria-pressed', x === b); });
    render();
  }; });
  el.querySelectorAll('[data-jump]').forEach((b) => { b.onclick = () => jump(b.dataset.jump); });
  slider.oninput = () => showSnap(+slider.value, false);
  stepSel.onchange = () => { if (!c) return; if (tab === 'traded') renderTraded(); else { renderResting(); centre(); } };

  H.candleBook = {
    load(candle) { c = candle; fillSteps(); render(); },
    clear() { c = null; seq++; snap = null; times = []; out.innerHTML = ''; meta.textContent = 'Loading...'; q('.ob-time').hidden = true; },
  };
})();
