"""Core Terminal trade ledger: fills -> round-trip trades with PnL, fees and tag."""

def reason_of(cid):
    """Exit/entry tag from the client order id: the TP and SL engines name their orders tpx... / slx..."""
    c = cid or ''
    return 'TP' if c.startswith('tpx') else 'SL' if c.startswith('slx') else 'SIGNAL'

def build_trips(fills):
    """fills: dicts with symbol, time, id, side, price, qty, pnl (realizedPnl), fee (USDT), reason.
    Returns (closed_trips, open_trips). A fill that crosses through zero is split between the closing and the new trip."""
    closed, opened = [], []
    for sym in sorted({f['symbol'] for f in fills}):
        pos, cur = 0.0, None
        for f in sorted((x for x in fills if x['symbol'] == sym), key=lambda x: (x['time'], x['id'])):
            q = f['qty'] if f['side'] == 'BUY' else -f['qty']; left = abs(q); sign = 1 if q > 0 else -1
            while left > 1e-12:
                part = lambda w, closing: {**f, 'qty': w, 'pnl': f['pnl'] if closing else 0.0, 'fee': f['fee'] * w / f['qty']}   # Binance books realizedPnl on the closing part only
                if cur is None or abs(pos) < 1e-12:
                    cur = {'symbol': sym, 'side': 'LONG' if sign > 0 else 'SHORT', 'open_time': f['time'], 'entries': [], 'exits': []}; pos = 0.0
                if (pos >= 0 and sign > 0) or (pos <= 0 and sign < 0):          # same direction: entry / add
                    cur['entries'].append(part(left, False)); pos += sign * left; left = 0
                else:                                                            # opposite: exit, possibly through zero
                    w = min(left, abs(pos)); cur['exits'].append(part(w, True)); pos += sign * w; left -= w
                    if abs(pos) < 1e-9:
                        closed.append(_finish(cur, f['time'])); cur = None; pos = 0.0
        if cur is not None and abs(pos) > 1e-9: opened.append(_finish(cur, None, pos))
    closed.sort(key=lambda t: t['close_time'], reverse=True); return closed, opened

def _finish(t, close_time, pos=None):
    wavg = lambda L: sum(x['price'] * x['qty'] for x in L) / sum(x['qty'] for x in L) if L else None
    pnl = sum(x['pnl'] for x in t['entries'] + t['exits']); fees = sum(x['fee'] for x in t['entries'] + t['exits'])
    qty = sum(x['qty'] for x in t['entries']); reasons = []
    for x in t['exits']:
        if x['reason'] not in reasons: reasons.append(x['reason'])
    return {'symbol': t['symbol'], 'side': t['side'], 'open_time': t['open_time'], 'close_time': close_time, 'qty': qty,
            'entry': wavg(t['entries']), 'exit': wavg(t['exits']), 'pnl': pnl, 'fees': fees, 'net': pnl - fees,
            'exits': len(t['exits']), 'reasons': reasons or None, 'entry_reason': t['entries'][0]['reason'] if t['entries'] else None,
            'left': abs(pos) if pos is not None else 0.0}
