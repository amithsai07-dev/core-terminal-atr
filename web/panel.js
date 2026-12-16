// Indicator switches and their numbers. Apply to every chart window.
// The switches and numbers apply to every chart window.
(() => {
  const H = window.HA, S = H.G, L = H.lvl;
  const $ = (id) => document.getElementById(id);
  const save = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} };
  const recomputeAll = () => H.panes.forEach((p) => { p.S.lastKey = null; p.recompute(true); });
  const sig = (k) => (v) => { S.sig[k] = v; save('sig', S.sig); recomputeAll(); };
  const lvl = (k) => (v) => { L.cfg[k] = v; L.apply(); };
  const cfgInputs = (name, fields) => fields.map(([k, label, o]) => { o = o || {};
    return `<label class="tcfg">${label}<input type="number" min="${o.min ?? 1}" max="${o.max ?? 30}" step="${o.step || 1}" data-cfg="${name}" data-p="${k}" value="${S[name][k]}"></label>`; }).join('');
  const IND = [
    { k: 'breakout', name: 'Wick Breakout (GRG / RGR)', on: () => S.sig.breakout, set: sig('breakout') },
    { k: 'instant', name: 'Instant 3rd-candle (GRG / RGR)', on: () => S.sig.instant, set: sig('instant') },
    { k: 'trend', name: 'Trend Capture (G+ R- G+ / R+ G- R+)', on: () => S.sig.trend, set: sig('trend'),
      extra: () => cfgInputs('trendCfg', [['min', 'Min trend'], ['pull', 'Max pullback'], ['resume', 'Min resume']]) },
    { k: 'reversal', name: 'Reversal Capture (after a big trend)', on: () => S.sig.reversal, set: sig('reversal'),
      extra: () => cfgInputs('revCfg', [['big', 'Big trend'], ['run', 'Min base'], ['pull', 'Max pullback'], ['resume', 'Min resume']]) },
    { k: 'wick', name: 'Wick Reversal (change of direction)', on: () => S.sig.wick, set: sig('wick'),
      extra: () => cfgInputs('wickCfg', [['ratio', 'Wick x body', { min: 0.5, max: 10, step: 0.5 }], ['trend', 'Min trend'], ['confirm', 'Confirm candles']]) },
    { k: 'sltp', name: 'SL / TP (market exit engine)', on: () => S.sig.sltp, set: sig('sltp'),
      extra: () => cfgInputs('sltpCfg', [['minTrend', 'Trend candles', { min: 0, max: 20 }]]) + '<div id="sltpInfo" class="plan"></div>' },
    { k: 'levels', name: 'Levels: ADH, ADL, 4H and 1H HH/HL', on: () => L.cfg.show, set: lvl('show') },
    { k: 'zz', name: 'Zig-zag', on: () => L.cfg.zz, set: lvl('zz') },
  ];
  $('indList').innerHTML = IND.map((i) =>
    `<div class="indrow"><label class="sw"><span>${i.name}</span><input type="checkbox" data-k="${i.k}" ${i.on() ? 'checked' : ''}></label>` +
    `${i.extra ? `<div class="tcfgs">${i.extra()}</div>` : ''}</div>`).join('');
  $('indList').onchange = (e) => {
    const p = e.target.dataset.p;
    if (p) { // numeric settings of Trend / Reversal Capture
      const name = e.target.dataset.cfg, cfg = S[name];
      const mn = e.target.min === '' ? 1 : +e.target.min, mx = e.target.max === '' ? 30 : +e.target.max, st = +e.target.step || 1;
      const raw = Math.round(+e.target.value / st) * st, v = e.target.value === '' || !Number.isFinite(raw) ? cfg[p] : Math.max(mn, Math.min(mx, raw)); e.target.value = v;   // 0 is a valid value when min is 0
      cfg[p] = v; save(name, cfg); recomputeAll(); return;
    }
    const k = e.target.dataset.k; if (k) IND.find((x) => x.k === k).set(e.target.checked); };
})();
