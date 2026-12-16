// "SL / TP" indicator: for every signal of the indicators that are switched on it marks the stop-loss exactly at the signal candle's
// low (BUY) / high (SELL), and the take-profit at the CLOSE of the first opposite candle after the trend. The rule is runSlTp()
// in indicator.js (the backend runs the same rule, indicators.sltp_resolve, and the C++ exit engine executes it at market).
// The chart never places orders.
(() => {
  const H = window.HA, { G, lt, fmt, $ } = H;
  H.plugins.push((p) => {
    const S = p.S;
    let lines = [], key = '', info = '';
    const clear = () => { lines.forEach((l) => { try { p.chart.removeSeries(l); } catch {} }); lines = []; key = ''; };
    const line = (color, style, a, b, v) => {
      const ls = p.chart.addLineSeries({ color, lineWidth: 2, lineStyle: style, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false });
      ls.setData([{ time: a, value: v }, { time: b, value: v }]); lines.push(ls);
    };

    function update(signals) {
      if (p.dead) return;
      if (!G.sig.sltp || !S.raw.length) { if (lines.length) clear(); p.candles.setMarkers(p.markers); info = ''; renderInfo(); return; }
      const base = p.baseCandles().filter((c) => c.closed), raw = S.raw.filter((c) => c.closed);
      if (base.length !== raw.length) return;
      const seen = new Set(), list = [];                               // one trade per candle + direction, in time order
      for (const s of signals) { const k = s.i + s.type; if (!seen.has(k)) { seen.add(k); list.push(s); } }
      const th = H.theme(), ivm = H.IV_MS[S.interval], forming = S.raw[S.raw.length - 1], lastT = forming.t, minT = G.sltpCfg.minTrend;
      const trades = list.map((s, n) => {
        const next = list[n + 1], r = runSlTp(base, raw, s.i, s.type, minT, next ? next.i : undefined), long = s.type === 'BUY';
        let kind = r.kind, endT = r.end != null ? base[r.end].t : null, px = r.px;
        if (!kind && next) { kind = 'NEW'; endT = base[next.i].t; }      // the next signal re-anchors the trade (last signal wins, like the engine)
        else if (!kind && !forming.closed && (long ? forming.l <= r.sl : forming.h >= r.sl)) { kind = 'SL'; endT = forming.t; px = r.sl; }   // the forming candle already traded through it
        return { type: s.type, t0: base[s.i].t, sl: r.sl, kind, endT, px, trend: r.trend, long };
      }).slice(-12);

      const marks = [];
      trades.forEach((t) => {
        if (t.kind === 'TP') marks.push({ time: lt(t.endT), position: t.long ? 'aboveBar' : 'belowBar', shape: 'circle', color: th.up, text: 'TP ' + fmt(t.px) });
        else if (t.kind === 'SL') marks.push({ time: lt(t.endT), position: t.long ? 'belowBar' : 'aboveBar', shape: 'circle', color: th.down, text: 'SL ' + fmt(t.px) });
      });
      p.candles.setMarkers(p.markers.concat(marks).sort((a, b) => a.time - b.time));

      const k = JSON.stringify([trades, H.themeVer, lastT, G.lines]);
      if (k !== key) {
        clear(); key = k;
        trades.forEach((t) => {
          const t1 = lt(t.t0), t2 = lt(t.endT != null ? t.endT : lastT);
          if (t1 < t2) line(th.down, 2, t1, t2, t.sl);                    // SL: dashed red, from the signal candle to where the trade ended (or to now)
          if (t.kind === 'TP') { const a = lt(t.endT), b = lt(Math.min(t.endT + 3 * ivm, lastT)); if (a < b) line(th.up, 2, a, b, t.px); }   // TP mark at that candle's close
        });
      }
      const L = trades[trades.length - 1];
      info = !L ? 'No signal yet' : `${L.type} · SL ${fmt(L.sl)}` + (L.kind === 'TP' ? ` · TP ${fmt(L.px)}` : L.kind === 'SL' ? ' · SL hit' : L.kind === 'NEW' ? ' · replaced' : ' · open');
      renderInfo();
    }
    function renderInfo() { const el = $('sltpInfo'); if (el && H.active === p) el.textContent = G.sig.sltp ? info : 'Off'; }

    p.on('signals', update);
    p.on('side', renderInfo);
  });
})();
