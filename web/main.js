// Workspace: chart windows (layouts), the top-bar controls for the active window, theme switch, status bar.
(() => {
  const H = window.HA, { G, store, $ } = H;
  const NAMES = 'ABCDEF';
  const DEFAULT_SYMS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT', 'DOGEUSDT'];
  const ORDER = ['1', '2v', '2h', '3', '4', '6'];   // explicit order (integer-like keys would otherwise sort first)
  const LAYOUTS = {
    '1':  { n: 1, areas: ['a'],             cols: '1fr',         rows: '1fr',     name: '1 window',
      svg: '<rect x="1" y="1" width="20" height="14"/>' },
    '2v': { n: 2, areas: ['a b'],           cols: '1fr 1fr',     rows: '1fr',     name: '2 windows, side by side',
      svg: '<rect x="1" y="1" width="9.5" height="14"/><rect x="11.5" y="1" width="9.5" height="14"/>' },
    '2h': { n: 2, areas: ['a', 'b'],        cols: '1fr',         rows: '1fr 1fr', name: '2 windows, stacked',
      svg: '<rect x="1" y="1" width="20" height="6.5"/><rect x="1" y="8.5" width="20" height="6.5"/>' },
    '3':  { n: 3, areas: ['a b', 'a c'],    cols: '3fr 2fr',     rows: '1fr 1fr', name: '3 windows, one large',
      svg: '<rect x="1" y="1" width="11" height="14"/><rect x="13" y="1" width="8" height="6.5"/><rect x="13" y="8.5" width="8" height="6.5"/>' },
    '4':  { n: 4, areas: ['a b', 'c d'],    cols: '1fr 1fr',     rows: '1fr 1fr', name: '4 windows (2 x 2)',
      svg: '<rect x="1" y="1" width="9.5" height="6.5"/><rect x="11.5" y="1" width="9.5" height="6.5"/><rect x="1" y="8.5" width="9.5" height="6.5"/><rect x="11.5" y="8.5" width="9.5" height="6.5"/>' },
    '6':  { n: 6, areas: ['a b c', 'd e f'], cols: '1fr 1fr 1fr', rows: '1fr 1fr', name: '6 windows (3 x 2)',
      svg: [1, 8, 15].map((x) => [1, 8.5].map((y) => `<rect x="${x}" y="${y}" width="6" height="6.5"/>`).join('')).join('') },
  };

  // ── windows ──
  H.addPane = () => {
    const i = H.panes.length, saved = store.get('panes', [])[i];
    let cfg = saved;
    if (!cfg && i === 0) cfg = { market: 'futures', symbol: store.get('symbol', 'BTCUSDT'), interval: store.get('interval', '5m'), type: store.get('ctype', 'ha'), scale: 0 }; // v19 settings
    if (!cfg) {
      const used = new Set(H.panes.map((p) => p.S.symbol)), b = (H.active || H.panes[0]).S;
      cfg = { market: 'futures', symbol: DEFAULT_SYMS.find((s) => !used.has(s)) || 'BTCUSDT', interval: b.interval, type: b.type, scale: 0 };
    }
    const p = new H.Pane(cfg, H.grid);
    H.panes.push(p);
    p.load();
    return p;
  };
  H.toggleMax = (p) => {
    const on = H.maxPane !== p;
    H.maxPane = on ? p : null;
    H.grid.classList.toggle('has-max', on);
    H.panes.forEach((q) => { const m = on && q === p; q.el.classList.toggle('max', m); q.q('.pmax').setAttribute('aria-pressed', m); });
    if (on) H.setActive(p);
    H.refreshControls();
  };
  function applyLayout(key) {
    if (!LAYOUTS[key]) key = '1';
    const lay = LAYOUTS[key];
    H.layout = key; store.set('layout', key);
    H.grid.style.gridTemplateAreas = lay.areas.map((r) => `"${r}"`).join(' ');
    H.grid.style.gridTemplateColumns = lay.cols; H.grid.style.gridTemplateRows = lay.rows;
    if (H.maxPane && H.panes.indexOf(H.maxPane) >= lay.n) H.toggleMax(H.maxPane);
    while (H.panes.length > lay.n) H.panes.pop().destroy();
    while (H.panes.length < lay.n) H.addPane();
    H.panes.forEach((p, i) => { p.el.style.gridArea = NAMES[i].toLowerCase(); });
    if (!H.panes.includes(H.active)) { H.active = null; H.setActive(H.panes[Math.min(store.get('active', 0), H.panes.length - 1)] || H.panes[0]); }
    H.savePanes();
    H.syncBoard();                                   // signal cards follow the number of windows
    H.panes.forEach((p) => H.renderSignalBlock(p));
    H.refreshControls();
  }

  // ── top bar (always controls the active window) ──
  $('intervals').innerHTML = H.INTERVALS.map((i) => `<button data-i="${i}">${i}</button>`).join('');
  $('layouts').innerHTML = ORDER.map((k) => [k, LAYOUTS[k]]).map(([k, l]) =>
    `<button data-l="${k}" title="${l.name}" aria-label="${l.name}"><svg viewBox="0 0 22 16" aria-hidden="true">${l.svg}</svg></button>`).join('');

  H.refreshControls = () => {
    const p = H.active; if (!p) return;
    const S = p.S;
    document.querySelectorAll('#intervals button').forEach((b) => b.classList.toggle('on', b.dataset.i === S.interval));
    document.querySelectorAll('#ctype button').forEach((b) => b.classList.toggle('on', b.dataset.t === S.type));
    document.querySelectorAll('#layouts button').forEach((b) => { const on = b.dataset.l === H.layout; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on); });
    if (document.activeElement !== $('symbol')) $('symbol').value = S.symbol;
    $('market').value = S.market; $('scaleMode').value = String(S.scale);
    $('replayBtn').classList.toggle('on', !!(p.replayActive && p.replayActive()));
    $('syncBtn').classList.toggle('on', G.sync); $('syncBtn').setAttribute('aria-pressed', G.sync);
    $('maxBtn').classList.toggle('on', !!H.maxPane); $('maxBtn').textContent = H.maxPane ? 'Restore' : 'Maximize';
    $('maxBtn').disabled = H.panes.length < 2 && !H.maxPane;
    $('layoutName').textContent = `LAYOUT: ${LAYOUTS[H.layout].name}`;
  };
  H.updateStatus = () => {
    const ps = H.panes; if (!ps.length) return;
    const live = ps.filter((p) => p.S.status.cls === 'live').length, bad = ps.find((p) => p.S.status.cls === 'off');
    const dot = bad ? 'off' : live === ps.length ? 'live' : '';
    $('dot').className = 'dot ' + dot;
    $('statusText').textContent = ps.length === 1 ? ps[0].S.status.text : bad ? `${bad.S.symbol}: ${bad.S.status.text}` : `${live}/${ps.length} live`;
    $('feed').textContent = `FEED: ${live}/${ps.length} STREAMS LIVE`;
  };

  $('intervals').onclick = (e) => { const i = e.target.dataset.i; if (!i || !H.active) return; H.active.setIv(i); H.refreshControls(); };
  $('ctype').onclick = (e) => { const t = e.target.dataset.t; if (!t || !H.active) return; H.active.setType(t); H.refreshControls(); };
  $('market').onchange = (e) => { H.active.setMarket(e.target.value); H.refreshControls(); };
  const goSymbol = () => { H.active.setSymbol($('symbol').value); $('symbol').value = H.active.S.symbol; H.refreshControls(); };
  $('symbol').onchange = goSymbol;
  $('symbol').onkeydown = (e) => { if (e.key === 'Enter') { goSymbol(); $('symbol').blur(); } };
  $('go').onclick = goSymbol;
  $('layouts').onclick = (e) => { const b = e.target.closest('button'); if (b) applyLayout(b.dataset.l); };
  $('syncBtn').onclick = () => { G.sync = !G.sync; store.set('sync', G.sync); if (!G.sync) H.panes.forEach((p) => { p.syncT = null; }); H.refreshControls(); };
  $('maxBtn').onclick = () => { if (H.maxPane) H.toggleMax(H.maxPane); else if (H.panes.length > 1) H.toggleMax(H.active); };
  $('replayBtn').onclick = () => { H.active.toggleReplay && H.active.toggleReplay(); H.refreshControls(); };
  $('live').onclick = () => H.active.chart.timeScale().scrollToRealTime();
  $('scaleMode').onchange = (e) => { H.active.setScale(e.target.value); };
  $('shot').onclick = () => H.active.screenshot();
  $('full').onclick = () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen());
  $('themeToggle').checked = G.theme === 'light';
  $('themeToggle').onchange = (e) => H.setTheme(e.target.checked ? 'light' : 'dark');

  [['optSound', 'sound'], ['optLines', 'lines']].forEach(([id, k]) => {
    $(id).checked = G[k];
    $(id).onchange = (e) => { G[k] = e.target.checked; store.set(k, G[k]); if (k === 'lines') H.panes.forEach((p) => { p.S.lastKey = null; p.recompute(true); }); };
  });

  window.addEventListener('keydown', (e) => {
    if (/INPUT|TEXTAREA|SELECT/.test(e.target.tagName) || !e.altKey) return;
    if (e.code === 'KeyR') { e.preventDefault(); H.active.resetView(); }
    else if (e.code === 'KeyM') { e.preventDefault(); if (H.panes.length > 1 || H.maxPane) H.toggleMax(H.maxPane || H.active); }
    else if (/^Digit[1-6]$/.test(e.code)) { const p = H.panes[+e.code.slice(5) - 1]; if (p) { e.preventDefault(); if (H.maxPane && H.maxPane !== p) H.toggleMax(H.maxPane); H.setActive(p); } }
  });

  // clock in the status bar
  const pad = (n) => String(n).padStart(2, '0');
  const tick = () => { const d = new Date(); $('clock').textContent = `UTC ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}  |  LOCAL ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
  tick(); setInterval(tick, 1000);

  applyLayout(store.get('layout', '1'));
})();
