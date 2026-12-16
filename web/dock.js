// Panel chrome: right-rail tabs, bottom-dock tabs, dock collapse / resize. Remembers the layout between visits.
(() => {
  const H = window.HA, store = H.store, $ = (i) => document.getElementById(i);

  function tabs(nav, pageSel, key, fallback, onShow) {
    const btns = [...nav.querySelectorAll('button[data-t]')], pages = [...document.querySelectorAll(pageSel)];
    const show = (t, user) => {
      if (!btns.some((b) => b.dataset.t === t)) t = fallback;
      btns.forEach((b) => { const on = b.dataset.t === t; b.classList.toggle('on', on); b.setAttribute('aria-selected', on); });
      pages.forEach((p) => { p.hidden = p.dataset.p !== t; });
      store.set(key, t);
      if (onShow) onShow(t, !!user);
    };
    nav.addEventListener('click', (e) => { const b = e.target.closest('button[data-t]'); if (b) show(b.dataset.t, true); });
    show(store.get(key, fallback));
    return show;
  }

  tabs($('railTabs'), '.rpage', 'railTab', 'signals');

  // ── bottom dock ──
  const dock = $('dock'), frame = $('histFrame');
  let min = !!store.get('dockMin', false), h = +store.get('dockH', 240) || 240;
  const clamp = (v) => Math.max(110, Math.min(v, Math.round(window.innerHeight * 0.65)));
  const applyDock = () => {
    dock.classList.toggle('min', min);
    dock.style.setProperty('--dockh', clamp(h) + 'px');
    $('dockMin').innerHTML = min ? '&#9652;' : '&#9662;';
    $('dockMin').setAttribute('aria-label', min ? 'Expand dock' : 'Collapse dock');
  };
  const showDock = tabs($('dockTabs'), '.dpage', 'dockTab', 'positions', (t, user) => {
    if (t === 'history' && !frame.src) frame.src = '/trades.html?embed=1';
    if (user && min) { min = false; store.set('dockMin', false); applyDock(); }
  });
  $('dockMin').onclick = () => { min = !min; store.set('dockMin', min); applyDock(); };

  const grip = $('dockGrip');
  grip.addEventListener('pointerdown', (e) => {
    if (min) return;
    e.preventDefault(); grip.setPointerCapture(e.pointerId);
    const y0 = e.clientY, h0 = clamp(h);
    document.body.classList.add('resizing');
    const mv = (m) => { h = clamp(h0 + (y0 - m.clientY)); dock.style.setProperty('--dockh', h + 'px'); };
    const up = () => { grip.removeEventListener('pointermove', mv); grip.removeEventListener('pointerup', up); document.body.classList.remove('resizing'); store.set('dockH', h); };
    grip.addEventListener('pointermove', mv); grip.addEventListener('pointerup', up);
  });
  window.addEventListener('resize', applyDock);
  applyDock();

  H.showDock = showDock;
})();
