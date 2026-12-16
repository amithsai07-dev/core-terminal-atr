// Port of the TradingView "HA Wick Break (GRG / RGR)" Pine v6 indicator.
// Pure functions: no DOM, no network. Input = raw candles, output = signals.

/** raw: [{t,o,h,l,c}] -> Heikin Ashi candles with same shape (+ closed flag copied). */
function toHeikinAshi(raw) {
  const out = [];
  let pO, pC;
  raw.forEach((k, i) => {
    const c = (k.o + k.h + k.l + k.c) / 4;
    const o = i === 0 ? (k.o + k.c) / 2 : (pO + pC) / 2;
    out.push({ t: k.t, o, h: Math.max(k.h, o, c), l: Math.min(k.l, o, c), c, closed: k.closed });
    pO = o; pC = c;
  });
  return out;
}

/**
 * Port of "GRG / RGR Wick Breakout" (Pine v5). `c` = the candles being viewed (Heikin Ashi or normal), closed candles only.
 *  - Setup: bull-bear-bull or bear-bull-bear. Levels = high and low of the MIDDLE candle. Only one setup at a time:
 *    patterns that form while waiting are ignored.
 *  - Signal: on a later candle, a CLOSE above the upper level = BUY, a CLOSE below the lower level = SELL (either pattern, either way).
 * Returns { signals:[{i,t,type,price}], setups:[{startI,endI,hi,lo,status}] }
 */
function runIndicator(c) {
  const bull = (i) => c[i].c > c[i].o, bear = (i) => c[i].c < c[i].o;
  const signals = [], setups = [];
  let waiting = false, pBar = -1, cur = null, lastEnd = -1;
  for (let i = 0; i < c.length; i++) {
    const shape = i >= 2 && ((bull(i - 2) && bear(i - 1) && bull(i)) || (bear(i - 2) && bull(i - 1) && bear(i)));
    // Sets of three: a new set may start only on the LAST candle of the previous set (same colour), never on its earlier candles.
    const pattern = shape && i - 2 >= lastEnd;
    if (pattern) lastEnd = i;
    if (pattern && !waiting) {
      cur = { startI: i - 1, endI: i, hi: c[i - 1].h, lo: c[i - 1].l, status: 'active' };
      setups.push(cur); waiting = true; pBar = i;
    } else if (waiting && i > pBar) {
      cur.endI = i;
      if (c[i].c > cur.hi) { signals.push({ i, t: c[i].t, type: 'BUY', price: c[i].c }); cur.status = 'BUY'; waiting = false; }
      else if (c[i].c < cur.lo) { signals.push({ i, t: c[i].t, type: 'SELL', price: c[i].c }); cur.status = 'SELL'; waiting = false; }
    }
  }
  return { signals, setups };
}

/**
 * "Instant" GRG / RGR: same three-candle pattern, but the signal is on the THIRD candle itself (when it closes).
 *  - green-red-green: BUY if the last green candle's high is above the middle red candle's high.
 *  - red-green-red:   SELL if the last red candle's low is below the middle green candle's low.
 */
function runInstant(c) {
  const bull = (i) => c[i].c > c[i].o, bear = (i) => c[i].c < c[i].o, out = [];
  let lastEnd = -1; // sets of three: a new set may start only on the last candle of the previous set
  for (let i = 2; i < c.length; i++) {
    const grg = bull(i - 2) && bear(i - 1) && bull(i), rgr = bear(i - 2) && bull(i - 1) && bear(i);
    if (!(grg || rgr) || i - 2 < lastEnd) continue;
    lastEnd = i;
    if (grg && c[i].h > c[i - 1].h) out.push({ i, t: c[i].t, type: 'BUY', price: c[i].c });
    else if (rgr && c[i].l < c[i - 1].l) out.push({ i, t: c[i].t, type: 'SELL', price: c[i].c });
  }
  return out;
}

/**
 * "Trend Capture" (G+ R- G+ / R+ G- R+): the bigger-trend version of GRG / RGR.
 *  - BUY : a run of green candles (at least `min`), then a SHORT pullback of red candles (at most `pull`),
 *          then green candles again (at least `resume` in a row). The signal is on the candle that completes the resume run.
 *  - SELL: the same thing mirrored: a run of red, a short bounce of green, then red again.
 *  - If the pullback is longer than `pull`, the trend is treated as broken and the opposite colour starts a new run.
 *  - Doji candles (close = open) are skipped. After a signal, the resumed run counts as the new trend run,
 *    so a trend that keeps pulling back and resuming gives a signal each time.
 * cfg = { min, pull, resume }. Returns [{ i, t, type, price }]
 */
function runTrend(c, cfg) {
  const min = Math.max(1, (cfg && cfg.min) | 0 || 3), pull = Math.max(1, (cfg && cfg.pull) | 0 || 3), resume = Math.max(1, (cfg && cfg.resume) | 0 || 2);
  const out = [];
  let dir = 0, run = 0, inPb = false, pb = 0, res = 0, streak = 0, prevCol = 0;
  for (let i = 0; i < c.length; i++) {
    const col = c[i].c > c[i].o ? 1 : c[i].c < c[i].o ? -1 : 0;
    if (!col) continue;
    streak = col === prevCol ? streak + 1 : 1; prevCol = col;
    if (!inPb) {
      if (col === dir) run++;
      else if (dir !== 0 && run >= min) { inPb = true; pb = 1; res = 0; }
      else { dir = col; run = 1; }
    } else if (col === dir) {
      if (++res >= resume) {
        out.push({ i, t: c[i].t, type: dir > 0 ? 'BUY' : 'SELL', price: c[i].c });
        inPb = false; run = res; pb = 0; res = 0;
      }
    } else {
      res = 0;
      if (++pb > pull) { inPb = false; dir = col; run = streak; pb = 0; } // pullback too long: the trend has turned
    }
  }
  return out;
}

/**
 * "Reversal Capture": the same idea as Trend Capture, but it starts AFTER a big trend and takes its pattern from the counter-colour candles.
 *  - Arm: a big run of one colour (at least `big` candles in a row, e.g. 5 greens).
 *  - Base run: the first counter-colour candles after it (at least `run`, e.g. 2 reds). The big run's own candles are NOT used as the pattern.
 *  - Pullback: a few candles of the big trend's colour again (at most `pull`).
 *  - Signal: the counter-colour comes back for `resume` candles in a row. After a big green run: R-R, g, R-R = SELL.
 *    After a big red run: G-G, r, G-G = BUY.
 *  - If the pullback is longer than `pull`, the big trend simply continues and nothing is signalled.
 *  - After a signal it disarms and waits for the next big run. Doji candles are skipped.
 * cfg = { big, run, pull, resume }. Returns [{ i, t, type, price }]
 */
function runReversal(c, cfg) {
  const n = (v, d) => Math.max(1, (v | 0) || d);
  const big = n(cfg && cfg.big, 5), baseMin = n(cfg && cfg.run, 2), pull = n(cfg && cfg.pull, 2), resume = n(cfg && cfg.resume, 2);
  const out = [];
  let st = 'trend', dir = 0, run = 0, armed = false, base = 0, pb = 0, res = 0, streak = 0, prevCol = 0;
  for (let i = 0; i < c.length; i++) {
    const col = c[i].c > c[i].o ? 1 : c[i].c < c[i].o ? -1 : 0;
    if (!col) continue;
    streak = col === prevCol ? streak + 1 : 1; prevCol = col;
    if (st === 'trend') {
      if (col === dir) { run++; if (run >= big) armed = true; }
      else if (armed) { st = 'base'; base = 1; }          // first counter-colour candle after the big run
      else { dir = col; run = 1; }
    } else if (st === 'base') {
      if (col === -dir) base++;
      else if (base >= baseMin) { st = 'pb'; pb = 1; res = 0; }  // base run done, big colour is back: pullback
      else { st = 'trend'; run = streak; }                        // blip was too short: the big trend just continues
    } else if (col === -dir) {                                    // pullback phase, counter-colour returns
      if (++res >= resume) {
        out.push({ i, t: c[i].t, type: dir > 0 ? 'SELL' : 'BUY', price: c[i].c });
        st = 'trend'; armed = false; dir = col; run = res; pb = 0; res = 0;
      }
    } else {
      res = 0;
      if (++pb > pull) { st = 'trend'; run = streak; armed = run >= big; pb = 0; } // pullback too long: big trend continues
    }
  }
  return out;
}

/**
 * "Wick Reversal" (change of direction from a rejection wick).
 *  - BUY : a RED candle whose lower wick is bigger than `ratio` x its body, then `confirm` GREEN candles in a row.
 *  - SELL: a GREEN candle whose upper wick is bigger than `ratio` x its body, then `confirm` RED candles in a row.
 *  - The wick must stick out past the confirming candles: for BUY the red candle's low is BELOW the low of every confirming green candle;
 *    for SELL the green candle's high is ABOVE the high of every confirming red candle.
 *  - `trend`: the wick candle must end a run of at least that many same-colour candles (1 = no trend needed).
 *  The signal is on the last confirming candle (when it closes). Doji candles have no colour and break the pattern.
 *  Lower wick = min(open, close) - low. Upper wick = high - max(open, close). Body = |close - open|.
 * cfg = { ratio, trend, confirm } (defaults 1 / 1 / 1). Returns [{ i, t, type, price }]
 */
function runWick(c, cfg) {
  const ratio = cfg && +cfg.ratio > 0 ? +cfg.ratio : 1;
  const trend = Math.max(1, (cfg && cfg.trend) | 0 || 1), conf = Math.max(1, (cfg && cfg.confirm) | 0 || 1);
  const col = c.map((k) => (k.c > k.o ? 1 : k.c < k.o ? -1 : 0)), run = new Array(c.length).fill(0), out = [];
  for (let i = 0; i < c.length; i++) run[i] = col[i] === 0 ? 0 : i > 0 && col[i] === col[i - 1] ? run[i - 1] + 1 : 1;
  for (let i = conf; i < c.length; i++) {
    const j = i - conf, p = c[j];
    if (col[j] === 0 || run[j] < trend) continue;
    const body = Math.abs(p.c - p.o), wick = col[j] < 0 ? Math.min(p.o, p.c) - p.l : p.h - Math.max(p.o, p.c);
    if (!(wick > ratio * body)) continue;
    let ok = true;
    // every confirming candle must have the opposite colour AND sit inside the wick: its low above the wick tip (BUY) / its high below it (SELL)
    for (let k = j + 1; k <= i; k++) if (col[k] !== -col[j] || !(col[j] < 0 ? c[k].l > p.l : c[k].h < p.h)) { ok = false; break; }
    if (ok) out.push({ i, t: c[i].t, type: col[j] < 0 ? 'BUY' : 'SELL', price: c[i].c });
  }
  return out;
}

/**
 * "SL / TP" (trade manager) for every signal of the indicators that are switched on.
 *  - SL : exactly the signal candle's LOW (BUY) / HIGH (SELL), no buffer. It is HIT when a later REAL candle trades through it
 *         (low <= SL for BUY, high >= SL for SELL), even on a Heikin Ashi chart: the stop is a real price.
 *  - TP : after the signal the TREND must show: at least `minTrend` candles of the signal's colour (green for BUY, red for SELL).
 *         The FIRST candle of the opposite colour after the trend ends it, and TP is that candle's CLOSE. An opposite candle that comes
 *         before the trend exists only restarts the count (minTrend 0 = the first opposite candle counts).
 *  - A candle that would do both counts as SL (conservative). `limit` = last candle index to look at (the next signal's candle).
 * c = candles being viewed (closed only), raw = the real candles with the same indexes. Mirrors indicators.sltp_resolve (Python).
 * Returns { sl, kind: 'TP' | 'SL' | null, end, px, trend }
 */
function runSlTp(c, raw, i, type, minTrend, limit) {
  const long = type === 'BUY', sl = long ? c[i].l : c[i].h, want = long ? 1 : -1, stop = limit == null ? c.length - 1 : Math.min(limit, c.length - 1);
  let trend = 0;
  for (let j = i + 1; j <= stop; j++) {
    if (long ? raw[j].l <= sl : raw[j].h >= sl) return { sl, kind: 'SL', end: j, px: sl, trend };
    const col = c[j].c > c[j].o ? 1 : c[j].c < c[j].o ? -1 : 0;
    if (col === want) trend++;
    else if (col === -want) { if (trend >= minTrend) return { sl, kind: 'TP', end: j, px: c[j].c, trend }; trend = 0; }
  }
  return { sl, kind: null, end: null, px: null, trend };
}
