"""Self-contained mathematical Heikin-Ashi & signal indicators for book_engine.

All signals are computed mathematically from OHLC bars using the Heikin-Ashi formula:
  ha_close = (o + h + l + c) / 4
  ha_open  = (prev_ha_open + prev_ha_close) / 2   (bar 0: (o + c) / 2)
  ha_high  = max(h, ha_open, ha_close)
  ha_low   = min(l, ha_open, ha_close)
  dir      = +1 if ha_close > ha_open else (-1 if ha_close < ha_open else 0)
"""


def to_ha(raw):
    """Convert raw OHLC bars [{t,o,h,l,c}] into Heikin-Ashi bars with mathematical fields."""
    out = []
    po = pc = 0.0
    for i, k in enumerate(raw):
        c = (k['o'] + k['h'] + k['l'] + k['c']) / 4.0
        o = (k['o'] + k['c']) / 2.0 if i == 0 else (po + pc) / 2.0
        h = max(k['h'], o, c)
        l = min(k['l'], o, c)
        d = 1 if c > o else (-1 if c < o else 0)
        body = abs(c - o)
        upper_wick = h - max(o, c)
        lower_wick = min(o, c) - l
        out.append({
            't': k['t'], 'o': o, 'h': h, 'l': l, 'c': c,
            'dir': d, 'body': body, 'upper_wick': upper_wick, 'lower_wick': lower_wick,
        })
        po, pc = o, c
    return out


def _n(v, default):
    return max(1, int(v or 0) or default)


def run_wick(ha, ratio=0.5, trend=1, confirm=1):
    ratio = float(ratio) if float(ratio or 0) > 0 else 0.5
    trend, conf = _n(trend, 1), _n(confirm, 1)
    run = [0] * len(ha)
    out = []
    for i, b in enumerate(ha):
        run[i] = 0 if b['dir'] == 0 else (run[i - 1] + 1 if i > 0 and b['dir'] == ha[i - 1]['dir'] else 1)
    for i in range(conf, len(ha)):
        j = i - conf
        p = ha[j]
        if p['dir'] == 0 or run[j] < trend:
            continue
        wick = p['lower_wick'] if p['dir'] < 0 else p['upper_wick']
        if not (wick > ratio * p['body']):
            continue
        if all(ha[k]['dir'] == -p['dir'] and (ha[k]['l'] > p['l'] if p['dir'] < 0 else ha[k]['h'] < p['h']) for k in range(j + 1, i + 1)):
            out.append((i, 'BUY' if p['dir'] < 0 else 'SELL'))
    return out


def run_instant(ha):
    out = []
    last_end = -1
    for i in range(2, len(ha)):
        grg = ha[i - 2]['dir'] > 0 and ha[i - 1]['dir'] < 0 and ha[i]['dir'] > 0
        rgr = ha[i - 2]['dir'] < 0 and ha[i - 1]['dir'] > 0 and ha[i]['dir'] < 0
        if not (grg or rgr) or i - 2 < last_end:
            continue
        last_end = i
        if grg and ha[i]['h'] > ha[i - 1]['h']:
            out.append((i, 'BUY'))
        elif rgr and ha[i]['l'] < ha[i - 1]['l']:
            out.append((i, 'SELL'))
    return out


def run_breakout(ha):
    out = []
    waiting, pbar, hi, lo, last_end = False, -1, 0.0, 0.0, -1
    for i in range(len(ha)):
        shape = i >= 2 and (
            (ha[i - 2]['dir'] > 0 and ha[i - 1]['dir'] < 0 and ha[i]['dir'] > 0)
            or (ha[i - 2]['dir'] < 0 and ha[i - 1]['dir'] > 0 and ha[i]['dir'] < 0)
        )
        pattern = shape and i - 2 >= last_end
        if pattern:
            last_end = i
        if pattern and not waiting:
            hi, lo, waiting, pbar = ha[i - 1]['h'], ha[i - 1]['l'], True, i
        elif waiting and i > pbar:
            if ha[i]['c'] > hi:
                out.append((i, 'BUY')); waiting = False
            elif ha[i]['c'] < lo:
                out.append((i, 'SELL')); waiting = False
    return out


def run_trend(ha, min_trend=3, pull=3, resume=2):
    mn, pull, resume = _n(min_trend, 3), _n(pull, 3), _n(resume, 2)
    out, d, run, in_pb, pb, res, streak, prev = [], 0, 0, False, 0, 0, 0, 0
    for i, b in enumerate(ha):
        cl = b['dir']
        if not cl:
            continue
        streak = streak + 1 if cl == prev else 1
        prev = cl
        if not in_pb:
            if cl == d:
                run += 1
            elif d != 0 and run >= mn:
                in_pb, pb, res = True, 1, 0
            else:
                d, run = cl, 1
        elif cl == d:
            res += 1
            if res >= resume:
                out.append((i, 'BUY' if d > 0 else 'SELL'))
                in_pb, run, pb, res = False, res, 0, 0
        else:
            res = 0
            pb += 1
            if pb > pull:
                in_pb, d, run, pb = False, cl, streak, 0
    return out


def run_reversal(ha, big=5, run_min=2, pull=2, resume=2):
    big, base_min, pull, resume = _n(big, 5), _n(run_min, 2), _n(pull, 2), _n(resume, 2)
    out, st, d, run, armed, base, pb, res, streak, prev = [], 'trend', 0, 0, False, 0, 0, 0, 0, 0
    for i, b in enumerate(ha):
        cl = b['dir']
        if not cl:
            continue
        streak = streak + 1 if cl == prev else 1
        prev = cl
        if st == 'trend':
            if cl == d:
                run += 1
                if run >= big:
                    armed = True
            elif armed:
                st, base = 'base', 1
            else:
                d, run = cl, 1
        elif st == 'base':
            if cl == -d:
                base += 1
            elif base >= base_min:
                st, pb, res = 'pb', 1, 0
            else:
                st, run = 'trend', streak
        elif cl == -d:
            res += 1
            if res >= resume:
                out.append((i, 'SELL' if d > 0 else 'BUY'))
                st, armed, d, run, pb, res = 'trend', False, cl, res, 0, 0
        else:
            res = 0
            pb += 1
            if pb > pull:
                st, run, pb = 'trend', streak, 0
                armed = run >= big
    return out


def evaluate_last(ha, cfg):
    """Evaluate all enabled mathematical HA indicators on the last closed candle. Returns (side, source) or (None, None)."""
    if len(ha) < 3:
        return None, None
    last = len(ha) - 1
    sg = cfg.sig or {'wick': True}
    checks = []
    if sg.get('breakout'): checks += [('breakout', i, s) for i, s in run_breakout(ha)]
    if sg.get('instant'):  checks += [('instant', i, s) for i, s in run_instant(ha)]
    if sg.get('trend'):    checks += [('trend', i, s) for i, s in run_trend(ha, cfg.trend_min, cfg.trend_pull, cfg.trend_resume)]
    if sg.get('reversal'): checks += [('reversal', i, s) for i, s in run_reversal(ha, cfg.rev_big, cfg.rev_run, cfg.rev_pull, cfg.rev_resume)]
    if sg.get('wick'):     checks += [('wick', i, s) for i, s in run_wick(ha, cfg.wick_ratio, cfg.wick_trend, cfg.wick_confirm)]
    for src, i, side in checks:
        if i == last:
            return side, src
    return None, None
