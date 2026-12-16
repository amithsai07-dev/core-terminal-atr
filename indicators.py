"""Core Terminal indicators (backend). Candles: dicts {t,o,h,l,c}. Every run_* returns [(index, 'BUY'|'SELL')]."""
def to_ha(raw):
    out, po, pc = [], 0, 0
    for i, k in enumerate(raw):
        c = (k['o'] + k['h'] + k['l'] + k['c']) / 4
        o = (k['o'] + k['c']) / 2 if i == 0 else (po + pc) / 2
        out.append({'t': k['t'], 'o': o, 'h': max(k['h'], o, c), 'l': min(k['l'], o, c), 'c': c})
        po, pc = o, c
    return out

def col(k): return 1 if k['c'] > k['o'] else -1 if k['c'] < k['o'] else 0
def n(v, d): return max(1, int(v or 0) or d)

def run_breakout(c):
    bull = lambda i: c[i]['c'] > c[i]['o']; bear = lambda i: c[i]['c'] < c[i]['o']
    out, waiting, pbar, hi, lo, last_end = [], False, -1, 0, 0, -1
    for i in range(len(c)):
        shape = i >= 2 and ((bull(i-2) and bear(i-1) and bull(i)) or (bear(i-2) and bull(i-1) and bear(i)))
        pattern = shape and i - 2 >= last_end
        if pattern: last_end = i
        if pattern and not waiting:
            hi, lo, waiting, pbar = c[i-1]['h'], c[i-1]['l'], True, i
        elif waiting and i > pbar:
            if c[i]['c'] > hi: out.append((i, 'BUY')); waiting = False
            elif c[i]['c'] < lo: out.append((i, 'SELL')); waiting = False
    return out

def run_instant(c):
    bull = lambda i: c[i]['c'] > c[i]['o']; bear = lambda i: c[i]['c'] < c[i]['o']
    out, last_end = [], -1
    for i in range(2, len(c)):
        grg = bull(i-2) and bear(i-1) and bull(i); rgr = bear(i-2) and bull(i-1) and bear(i)
        if not (grg or rgr) or i - 2 < last_end: continue
        last_end = i
        if grg and c[i]['h'] > c[i-1]['h']: out.append((i, 'BUY'))
        elif rgr and c[i]['l'] < c[i-1]['l']: out.append((i, 'SELL'))
    return out

def run_trend(c, cfg):
    mn, pull, resume = n(cfg['min'], 3), n(cfg['pull'], 3), n(cfg['resume'], 2)
    out, d, run, in_pb, pb, res, streak, prev = [], 0, 0, False, 0, 0, 0, 0
    for i, k in enumerate(c):
        cl = col(k)
        if not cl: continue
        streak = streak + 1 if cl == prev else 1; prev = cl
        if not in_pb:
            if cl == d: run += 1
            elif d != 0 and run >= mn: in_pb, pb, res = True, 1, 0
            else: d, run = cl, 1
        elif cl == d:
            res += 1
            if res >= resume:
                out.append((i, 'BUY' if d > 0 else 'SELL')); in_pb, run, pb, res = False, res, 0, 0
        else:
            res = 0; pb += 1
            if pb > pull: in_pb, d, run, pb = False, cl, streak, 0
    return out

def run_reversal(c, cfg):
    big, base_min, pull, resume = n(cfg['big'], 5), n(cfg['run'], 2), n(cfg['pull'], 2), n(cfg['resume'], 2)
    out, st, d, run, armed, base, pb, res, streak, prev = [], 'trend', 0, 0, False, 0, 0, 0, 0, 0
    for i, k in enumerate(c):
        cl = col(k)
        if not cl: continue
        streak = streak + 1 if cl == prev else 1; prev = cl
        if st == 'trend':
            if cl == d:
                run += 1
                if run >= big: armed = True
            elif armed: st, base = 'base', 1
            else: d, run = cl, 1
        elif st == 'base':
            if cl == -d: base += 1
            elif base >= base_min: st, pb, res = 'pb', 1, 0
            else: st, run = 'trend', streak
        elif cl == -d:
            res += 1
            if res >= resume:
                out.append((i, 'SELL' if d > 0 else 'BUY')); st, armed, d, run, pb, res = 'trend', False, cl, res, 0, 0
        else:
            res = 0; pb += 1
            if pb > pull: st, run, pb = 'trend', streak, 0; armed = run >= big
    return out

def run_wick(c, cfg):
    ratio = float(cfg['ratio']) if float(cfg['ratio'] or 0) > 0 else 1.0
    trend, conf = n(cfg['trend'], 1), n(cfg['confirm'], 1)
    cl = [col(k) for k in c]; run = [0] * len(c); out = []
    for i in range(len(c)): run[i] = 0 if cl[i] == 0 else (run[i-1] + 1 if i > 0 and cl[i] == cl[i-1] else 1)
    for i in range(conf, len(c)):
        j = i - conf; p = c[j]
        if cl[j] == 0 or run[j] < trend: continue
        body = abs(p['c'] - p['o'])
        wick = min(p['o'], p['c']) - p['l'] if cl[j] < 0 else p['h'] - max(p['o'], p['c'])
        if not wick > ratio * body: continue
        if all(cl[k] == -cl[j] and (c[k]['l'] > p['l'] if cl[j] < 0 else c[k]['h'] < p['h']) for k in range(j + 1, i + 1)):
            out.append((i, 'BUY' if cl[j] < 0 else 'SELL'))
    return out


def sltp_resolve(c, raw, i, side, min_trend=1, limit=None):
    """SL / TP indicator (port of runSlTp in indicator.js, keep both identical).
    c = candles being viewed (Heikin Ashi or normal, closed only), raw = the real candles with the same indexes, i = signal candle index.
      SL : exactly the signal candle's LOW (BUY) / HIGH (SELL), no buffer. Hit when a later REAL candle trades through it (low <= SL / high >= SL).
      TP : the TREND is >= min_trend candles of the signal's colour after the signal candle; the FIRST candle of the opposite colour after it
           ends the trend and TP is that candle's CLOSE. An opposite candle before the trend exists just restarts the count (0 = first opposite candle).
      A candle that does both counts as SL (conservative). limit = last candle index to look at (the next signal candle), None = all.
    Returns {'sl', 'kind': 'TP' | 'SL' | None, 'end': candle index or None, 'px': TP close / SL level or None, 'trend': trend candles seen}."""
    long_ = side == 'BUY'; sl = c[i]['l'] if long_ else c[i]['h']; want = 1 if long_ else -1; trend = 0
    stop = len(c) - 1 if limit is None else min(limit, len(c) - 1)
    for j in range(i + 1, stop + 1):
        if (raw[j]['l'] <= sl) if long_ else (raw[j]['h'] >= sl): return {'sl': sl, 'kind': 'SL', 'end': j, 'px': sl, 'trend': trend}
        k = col(c[j])
        if k == want: trend += 1
        elif k == -want:
            if trend >= min_trend: return {'sl': sl, 'kind': 'TP', 'end': j, 'px': c[j]['c'], 'trend': trend}
            trend = 0
    return {'sl': sl, 'kind': None, 'end': None, 'px': None, 'trend': trend}
