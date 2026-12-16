// ADH/ADL, 4H + 1H HH/HL and zig-zag as chart levels. Settings are shared; data lives in each window.
(() => {
  const H = window.HA, { lt, store, $ } = H;
  const fmt = (n) => Math.abs(n) >= 100 ? n.toLocaleString(undefined, { maximumFractionDigits: 2 }) : n.toPrecision(5).replace(/\.?0+$/, '');
  const TF = { '1h': 36e5, '4h': 144e5, '1d': 864e5 };
  const cfg = { show: true, zz: true, zzBack: 3, ...store.get('lvl', {}) };
  H.lvl = { cfg, apply() { store.set('lvl', cfg); H.panes.forEach((p) => p.lvlApply && p.lvlApply()); } };

  // ── controls (shared) ──
  $('lvlRows').innerHTML = `<label>Zig-zag backstep <input type="number" min="1" max="20" data-k="zzBack" value="${cfg.zzBack}"></label>`;
  $('lvlRows').onchange = (e) => {
    const t = e.target, k = t.dataset.k; if (!k) return;
    cfg[k] = t.type === 'checkbox' ? t.checked : (Number.isFinite(+t.value) && t.value !== '' ? +t.value : cfg[k]);
    H.lvl.apply();
  };

  // ── indicator maths (pure) ──
  // f_hh_hl: HH = high when high > previous high, HL = low when low > previous low. The level is the latest bar where that is true.
  function hhhl(a) {
    let hh = null, hl = null;
    for (let i = a.length - 1; i > 0 && (hh === null || hl === null); i--) {
      if (hh === null && a[i].h > a[i - 1].h) hh = a[i].h;
      if (hl === null && a[i].l > a[i - 1].l) hl = a[i].l;
    }
    return [hh, hl];
  }
  // ta.pivothigh / pivotlow with equal left and right bars
  function pivots(raw, b) {
    const pts = [];
    for (let i = b; i < raw.length - b; i++) {
      let ph = true, pl = true;
      for (let j = i - b; j <= i + b; j++) { if (j === i) continue; if (raw[j].h >= raw[i].h) ph = false; if (raw[j].l <= raw[i].l) pl = false; }
      if (ph) pts.push({ i, t: raw[i].t, p: raw[i].h, hi: true });
      if (pl) pts.push({ i, t: raw[i].t, p: raw[i].l, hi: false });
    }
    return pts;
  }
  H.plugins.push(attach);

  function attach(p) {
    const { chart, candles, S } = p;
    let htf = { '1h': [], '4h': [], '1d': [] }, htfKey = '';
    const PL = {};
    let zzS = null, zzSig = '';

    // ── higher-timeframe candles (kept live from trades, re-synced every minute) ──
    async function loadHtf() {
      const key = htfKey;
      try {
        const out = {};
        await Promise.all(Object.keys(TF).map(async (tf) => {
          const r = await fetch(`${p.api().rest}/klines?symbol=${S.symbol}&interval=${tf}&limit=1000`);
          if (!r.ok) throw new Error('htf');
          out[tf] = (await r.json()).map((k) => ({ t: k[0], h: +k[2], l: +k[3] }));
        }));
        if (key === htfKey && !p.dead) { htf = out; update(); }
      } catch {}
    }
    const tmr = setInterval(() => htfKey && loadHtf(), 60000);
    p.cleanup.push(() => clearInterval(tmr));
    p.on('tick', (px, q, T) => {
      for (const tf in TF) {
        const a = htf[tf], l = a[a.length - 1]; if (!l) continue;
        if (T >= l.t + TF[tf]) a.push({ t: l.t + TF[tf] * Math.floor((T - l.t) / TF[tf]), h: px, l: px });
        else if (T >= l.t) { l.h = Math.max(l.h, px); l.l = Math.min(l.l, px); }
      }
    });

    // Higher-timeframe bars as they were at the replay cursor: finished bars plus the unfinished one built from revealed candles.
    function series(tf) {
      if (!S.replay) return htf[tf];
      const dur = TF[tf], c = S.raw[S.raw.length - 1];
      if (!c) return [];
      const end = c.t + H.IV_MS[S.interval], out = htf[tf].filter((x) => x.t + dur <= end), o = Math.floor(c.t / dur) * dur;
      if (!out.length || out[out.length - 1].t < o) {
        let h = -Infinity, l = Infinity;
        for (let i = S.raw.length - 1; i >= 0 && S.raw[i].t >= o; i--) { h = Math.max(h, S.raw[i].h); l = Math.min(l, S.raw[i].l); }
        if (h > -Infinity) out.push({ t: o, h, l });
      }
      return out;
    }
    function calc(pivs) {
      const C = H.theme().lvl, d1 = series('1d'), L = [], d = d1[d1.length - 1];
      if (d) L.push({ n: 'ADH', p: d.h, c: C.ADH }, { n: 'ADL', p: d.l, c: C.ADL });
      [['4h', '4'], ['1h', '1']].forEach(([tf, nm]) => {
        const [hh, hl] = hhhl(series(tf));
        if (hh != null) L.push({ n: nm + 'HH', p: hh, c: C[nm + 'HH'] });
        if (hl != null) L.push({ n: nm + 'HL', p: hl, c: C[nm + 'HL'] });
      });
      if (cfg.zz) {
        const hi = [...pivs].reverse().find((x) => x.hi), lo = [...pivs].reverse().find((x) => !x.hi);
        if (hi) L.push({ n: 'ZZ high', p: hi.p, c: C.zzH });
        if (lo) L.push({ n: 'ZZ low', p: lo.p, c: C.zzL });
      }
      return L;
    }

    // ── drawing the levels ──
    function drawLines(L) {
      const want = cfg.show ? L.filter((l) => !l.n.startsWith('ZZ')) : [];
      Object.keys(PL).forEach((n) => { if (!want.find((l) => l.n === n)) { candles.removePriceLine(PL[n]); delete PL[n]; } });
      want.forEach((l) => {
        const o = { price: l.p, color: l.c, lineWidth: 1, lineStyle: 0, axisLabelVisible: true, title: l.n };
        if (PL[l.n]) PL[l.n].applyOptions(o); else PL[l.n] = candles.createPriceLine(o);
      });
    }
    function drawZZ(pivs) {
      if (!cfg.zz) { if (zzS) { chart.removeSeries(zzS); zzS = null; zzSig = ''; } return; }
      const C = H.theme().lvl, data = []; let li = -1;
      pivs.forEach((pv) => { if (pv.i === li) return; li = pv.i; data.push({ time: lt(pv.t), value: pv.p, color: pv.hi ? C.zzH : C.zzL }); });
      const sig = data.map((d) => d.time + ':' + d.value).join(',');
      if (sig === zzSig) return; zzSig = sig;
      if (!zzS) zzS = chart.addLineSeries({ lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      zzS.setData(data);
    }

    function update() {
      if (!S.raw.length || p.dead) return;
      const pivs = pivots(S.raw, Math.max(1, Math.floor(cfg.zzBack) || 3));
      S.levels = calc(pivs);
      drawLines(S.levels); drawZZ(pivs);
    }

    p.on('data', () => {
      const k = S.market + S.symbol;
      if (S.raw.length && k !== htfKey) { htfKey = k; htf = { '1h': [], '4h': [], '1d': [] }; loadHtf(); }
      update();
    });
    p.on('theme', () => { zzSig = ''; });
    p.on('destroy', () => { htfKey = ''; });
    p.lvlApply = () => { zzSig = ''; update(); };
  }
})();
