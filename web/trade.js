// Execution wiring: header ARM switch, Execution / Exits panels, Positions / Activity docks.
// The backend follows whatever symbol / timeframe / market / candle type each chart window shows.
(() => {
  const H = window.HA, G = H.G, $ = (i) => document.getElementById(i);
  const off = new Set(H.store.get('tradeOff', []));
  let S, EXJ = {}, lastList = '', shown = '', lastAcct = null;
  const esc = (v) => String(v).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const kv = (rows) => rows.map(([k, v, c]) => `<div><span>${k}</span><b class="${c || ''}">${v}</b></div>`).join('');
  const post = (o) => fetch('/api/settings', { method: 'POST', body: JSON.stringify(o) }).then(refresh).catch(() => {});
  const pushInd = () => post({ sig: G.sig, trendCfg: G.trendCfg, revCfg: G.revCfg, wickCfg: G.wickCfg, exitCfg: { minTrend: G.sltpCfg.minTrend } });

  const wKey = (x) => `${x.symbol}|${x.interval}|${x.market}|${x.type}`;
  function drawWins() {
    const all = H.panes.map((p, i) => ({ i, symbol: p.S.symbol, interval: p.S.interval, market: p.S.market, type: p.S.type }));
    const pinned = (S && S.pinnedWatch) || [], pset = new Set(pinned.map(wKey)), open = new Set(all.map(wKey));
    const ui = JSON.stringify(all) + [...off] + JSON.stringify(pinned);
    if (ui === shown) return;
    shown = ui;
    const row = (x, isOpen) => {
      const k = wKey(x), pin = pset.has(k), lbl = `${esc(x.symbol)} · ${esc(x.interval.toUpperCase())} · ${x.market === 'futures' ? 'FUT' : 'SPOT'} · ${x.type === 'ha' ? 'HA' : 'CANDLES'}`;
      const btn = `<button type="button" data-pin="${esc(JSON.stringify({ symbol: x.symbol, interval: x.interval, market: x.market, type: x.type }))}" data-pinned="${pin ? '1' : '0'}" style="margin-left:auto;font-size:10px;padding:1px 6px">${pin ? 'Pinned' : 'Pin'}</button>`;
      return isOpen
        ? `<label class="tcfg row"><input type="checkbox" data-w="${x.i}" ${off.has(x.i) ? '' : 'checked'}><span><b>${'ABCDEF'[x.i] || x.i + 1}</b> ${lbl}</span>${btn}</label>`
        : `<div class="tcfg row"><span><b>BG</b> ${lbl}</span>${btn}</div>`;
    };
    const extra = pinned.filter((x) => !open.has(wKey(x))).map((x) => row(x, false)).join('');
    $('tWins').innerHTML = all.map((x) => row(x, true)).join('') + (extra ? '<div class="dim" style="font-size:10px;margin:6px 0 2px">Background (pinned)</div>' + extra : '');
  }
  function syncWatch() {
    const all = H.panes.map((p, i) => ({ i, symbol: p.S.symbol, interval: p.S.interval, market: p.S.market, type: p.S.type }));
    const list = all.filter((x) => !off.has(x.i));
    drawWins();
    const s = JSON.stringify(list);
    if (s !== lastList) { lastList = s; fetch('/api/watch', { method: 'POST', body: JSON.stringify({ list }) }).then(refresh).catch(() => { lastList = ''; }); }
  }

  function drawExits(d) {
    const js = Object.entries(EXJ), run = d.exit.running;
    $('eState').innerHTML = kv([
      ['Engine', run ? 'RUNNING' : 'STOPPED', run ? 'pos' : 'neg'],
      ['SL / TP indicator', S.sig.sltp ? 'ON' : 'OFF', S.sig.sltp ? 'pos' : 'neg'],
      ['Armed', String(js.length)],
    ]);
    $('eStat').textContent = !run ? 'Engine not running. Run ./build_engine.sh and restart.' : (S.sig.sltp ? '' : 'SL / TP indicator is OFF: new positions get no exits.');
    $('eJobs').innerHTML = js.length
      ? '<table><tr><th>Symbol</th><th>Side</th><th>SL</th><th>State</th><th></th></tr>' + js.map(([k, v]) =>
        `<tr><td>${esc(k)}</td><td class="${v.long ? 'pos' : 'neg'}">${v.long ? 'LONG' : 'SHORT'}</td><td>${esc(v.sl)}</td><td>${v.state === 'exiting' ? 'EXITING' : 'ARMED'}</td><td><button data-off="${esc(k)}">Remove</button></td></tr>`).join('') + '</table>'
      : '<div class="empty">Nothing armed</div>';
  }

  async function refresh() {
    try {
      const d = await (await fetch('/api/state')).json(); S = d.S; EXJ = d.exit.jobs;
      const arm = $('tArm'); arm.classList.toggle('on', !!S.armed); arm.setAttribute('aria-pressed', !!S.armed);
      arm.querySelector('span').textContent = S.armed ? 'ARMED' : 'DISARMED';
      if (document.activeElement !== $('tSize')) $('tSize').value = S.sizeUsdt;
      const X = S.exec; $('xMode').value = X.mode; $('xBox').style.display = X.mode === 'limit' ? '' : 'none'; $('xSweep').checked = X.sweep;
      for (const [id, v] of [['xTarget', Math.round(X.target * 100)], ['xHor', X.horizon], ['xDead', X.deadline], ['xLev', X.levels]]) if (document.activeElement !== $(id)) $(id).value = v;
      if (document.activeElement !== $('eFeed')) $('eFeed').value = S.exitCfg.priceFeed;
      $('tState').innerHTML = kv([
        ['Engine', S.engine === 'bracket' ? 'ATR BRACKET' : S.engine === 'book' ? 'BOOK LADDER' : 'SIGNAL ENGINE'],
        ['Status', S.engine !== 'signal' ? `SIGNAL OFF (${S.engine.toUpperCase()})` : (S.armed ? 'ARMED' : 'DISARMED'), S.engine !== 'signal' ? 'neg' : (S.armed ? 'pos' : 'neg')],
        ['Mode', X.mode === 'limit' ? 'Smart limit' : 'Market'],
        ['Size', `${S.sizeUsdt} USDT`],
      ]);
      drawWins();
      const t = d.stats; $('xStat').textContent = t.orders ? `${(100 * t.limit / t.qty).toFixed(0)}% limit · ${(100 * t.swept / t.qty).toFixed(0)}% swept · ${t.orders} order(s)` : 'No smart-limit orders yet';
      $('tInfo').innerHTML = kv([['Host', esc(new URL(d.testnet).hostname)]]) +
        (d.watch.length ? '<div class="wl">' + d.watch.map((w) => `<div>${esc(w.sym)} ${esc(w.iv)}${w.sig ? ` <small>${esc(w.sig.src)} ${esc(w.sig.type)}</small>` : ''}</div>`).join('') + '</div>' : '');
      $('kState').innerHTML = kv([['Status', d.keys ? 'SAVED' : 'MISSING', d.keys ? 'pos' : 'neg'], ['Key', d.keys ? '•••• ' + esc(d.keyHint) : '–']]); $('kClear').disabled = !d.keys;
      drawExits(d); if (lastAcct) drawAcct(lastAcct);
    } catch { $('tInfo').textContent = 'Backend not reachable. Start server.py'; }
  }

  function drawAcct(a) {
    lastAcct = a;
    if (a.error) {
      $('tAcct').innerHTML = `<div class="empty">Account: ${esc(a.error)}</div>`;
      if ($('tOrds')) $('tOrds').innerHTML = `<div class="empty">Account: ${esc(a.error)}</div>`;
      $('tBal').textContent = ''; return;
    }
    $('tBal').innerHTML = `USDT available <b>${(+a.usdt.availableBalance).toFixed(2)}</b>`;
    const b = $('bPos'); b.hidden = !a.pos.length; b.textContent = a.pos.length;
    $('tAcct').innerHTML = a.pos.length
      ? '<table><tr><th>Symbol</th><th>Side</th><th>Size</th><th>Entry</th><th>uPnL</th><th>Exits</th><th></th></tr>' + a.pos.map((p) => {
        const j = EXJ[p.symbol], amt = +p.positionAmt, u = +p.unRealizedProfit;
        return `<tr><td>${esc(p.symbol)}</td><td class="${amt > 0 ? 'pos' : 'neg'}">${amt > 0 ? 'LONG' : 'SHORT'}</td><td>${Math.abs(amt)}</td><td>${(+p.entryPrice).toFixed(2)}</td><td class="${u > 0 ? 'pos' : u < 0 ? 'neg' : ''}">${u.toFixed(2)}</td><td>${j ? 'SL ' + esc(j.sl) + ' + TP' : '<span class="dim">none</span>'}</td><td>${j ? `<button data-off="${esc(p.symbol)}">Remove</button>` : ''}</td></tr>`; }).join('') + '</table>'
      : '<div class="empty">No open positions</div>';
    const ords = a.orders || [], bo = $('bOrd');
    if (bo) { bo.hidden = !ords.length; bo.textContent = ords.length; }
    if ($('tOrds')) {
      $('tOrds').innerHTML = ords.length
        ? '<table><tr><th>Symbol</th><th>Side</th><th>Type</th><th>Price</th><th>Qty</th><th>Status</th><th>ID</th></tr>' + ords.map((o) =>
          `<tr><td>${esc(o.symbol)}</td><td class="${o.side === 'BUY' ? 'pos' : 'neg'}">${esc(o.side)}</td><td>${esc(o.type)}</td><td>${(+o.price).toFixed(2)}</td><td>${o.qty}</td><td>${esc(o.status)}</td><td class="dim">${esc(o.id)}</td></tr>`).join('') + '</table>'
        : '<div class="empty">No open orders</div>';
    }
  }
  async function acct() { try { drawAcct(await (await fetch('/api/account')).json()); } catch {} }

  document.addEventListener('click', (e) => {
    const p = e.target.closest('[data-pin]');
    if (p) {
      e.preventDefault();
      const item = JSON.parse(p.dataset.pin), body = p.dataset.pinned === '1' ? { unpin: item } : { pin: item };
      fetch('/api/watch', { method: 'POST', body: JSON.stringify(body) }).then(refresh).catch(() => {});
      return;
    }
    const t = e.target.closest('[data-off]'); if (!t) return;
    fetch('/api/exits', { method: 'POST', body: JSON.stringify({ cancel: t.dataset.off }) }).then((r) => r.ok ? refresh().then(acct) : r.text().then((x) => alert(x)));
  });
  $('eFeed').onchange = () => post({ exitCfg: { priceFeed: $('eFeed').value } });
  $('tArm').onclick = () => S && post({ armed: !S.armed });
  $('tSize').onchange = (e) => post({ sizeUsdt: +e.target.value });
  const px = () => post({ exec: { mode: $('xMode').value, target: $('xTarget').value / 100, horizon: +$('xHor').value, deadline: +$('xDead').value, levels: +$('xLev').value, sweep: $('xSweep').checked } });
  for (const id of ['xMode', 'xTarget', 'xHor', 'xDead', 'xLev', 'xSweep']) $(id).onchange = px;
  $('tWins').onchange = (e) => { const i = +e.target.dataset.w; if (e.target.checked) off.delete(i); else off.add(i); H.store.set('tradeOff', [...off]); syncWatch(); };
  $('indList').addEventListener('change', () => setTimeout(pushInd, 0));

  // ── API credentials: paste, verify against the testnet, save ──
  const kMsg = (t, c) => { $('kMsg').textContent = t; $('kMsg').className = 'plan ' + (c || ''); };
  $('kShow').onchange = (e) => { $('kKey').type = $('kSec').type = e.target.checked ? 'text' : 'password'; };
  $('kKey').addEventListener('paste', (e) => {          // pasting "key + secret" (two lines, or KEY=... / SECRET=... lines) fills both boxes
    const t = (e.clipboardData || window.clipboardData).getData('text'), m = t.match(/[A-Za-z0-9]{16,}/g);
    if (m && m.length === 2) { e.preventDefault(); $('kKey').value = m[0]; $('kSec').value = m[1]; kMsg('Both fields filled. Check them, then Verify & save.'); }
  });
  const keyCall = (body) => fetch('/api/keys', { method: 'POST', body: JSON.stringify(body) }).then(async (r) => ({ ok: r.ok, j: await r.json().catch(() => ({})) }));
  $('kSave').onclick = async () => {
    const key = $('kKey').value.trim(), secret = $('kSec').value.trim();
    if (!key || !secret) return kMsg('Paste both the key and the secret.', 'err');
    $('kSave').disabled = true; kMsg('Verifying with the testnet…');
    try {
      const { ok, j } = await keyCall({ key, secret });
      if (!ok) return kMsg(j.error || 'Could not save.', 'err');
      $('kKey').value = $('kSec').value = ''; kMsg('Verified and saved. Auto-trading is OFF: arm it when ready.', 'ok');
      await refresh(); acct();
    } catch { kMsg('Backend not reachable. Start server.py', 'err'); }
    finally { $('kSave').disabled = false; }
  };
  $('kClear').onclick = async () => {
    if (!confirm('Remove the saved API credentials?')) return;
    try { const { ok, j } = await keyCall({ clear: true }); kMsg(ok ? 'Credentials removed.' : j.error || 'Could not remove.', ok ? 'ok' : 'err'); await refresh(); acct(); } catch { kMsg('Backend not reachable.', 'err'); }
  };

  const CLS = { order: 'o', error: 'e', signal: 's', plan: 's', sl: 's', tp: 's' };
  const es = new EventSource('/events');
  es.onmessage = (m) => {
    const e = JSON.parse(m.data), row = document.createElement('div'), log = $('tLog');
    row.className = 'ev ' + (CLS[e.type] || 'm');
    const t = document.createElement('span'), k = document.createElement('b'), msg = document.createElement('span');
    t.className = 't'; t.textContent = new Date(e.ts).toLocaleTimeString();
    k.className = 'k'; k.textContent = e.type.toUpperCase();
    msg.textContent = e.msg;
    row.append(t, k, msg); log.prepend(row);
    while (log.children.length > 300) log.lastChild.remove();
    if (['order', 'error', 'sl', 'tp', 'bracket', 'book'].includes(e.type)) acct();
  };
  pushInd(); syncWatch(); setInterval(syncWatch, 1500); setInterval(refresh, 3000); acct(); setInterval(acct, 5000);
})();
