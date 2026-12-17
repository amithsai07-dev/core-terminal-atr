"""Order-book multi-level execution engine.

1. Signal arrives (BUY or SELL on a closed Heikin-Ashi signal candle):
   - Arms Stop Loss at the signal candle's LOW (BUY) or HIGH (SELL).
   - Reads the live order book (bids / asks) + flow and places multi-level LIMIT orders
     for high probability of execution.
   - If unfilled legs remain after `reprice_sec`, cancels them and re-ladders around the
     updated order book; at `deadline_sec`, cancels remaining legs and sweeps at MARKET.
2. Exit:
   - Live SL: exits at MARKET immediately if price hits signal candle's low (BUY) / high (SELL).
   - Opposite-color Heikin-Ashi close: stays in the trade through any number of same-color
     HA candles, and exits at MARKET on the close of the first opposite-color HA candle.
"""
import inspect, math
from dataclasses import dataclass, asdict
from .indicators import to_ha, evaluate_last


@dataclass
class BookConfig:
    candle_sec: float = 60.0
    tick: float = 0.01
    step: float = 0.001
    pdec: int = 2
    dec: int = 3
    min_qty: float = 0.001
    min_notional: float = 5.0
    size_usdt: float = 200.0
    levels: int = 4
    target_p: float = 0.90
    reprice_sec: float = 5.0
    deadline_sec: float = 20.0
    sweep: bool = True
    sl_buffer: float = 0.0
    exit_candle: str = 'real'       # 'real' | 'ha'
    trail_trigger_pts: float = 4.0  # activate trailing SL once MFE >= this many pts (0 = off)
    trail_giveback_pct: float = 0.40  # allow 40% pullback from peak (locks 60% of MFE)
    tp_pts: float = 0.0             # fixed take profit in pts (0 = off)
    indicator: str = 'terminal'
    wick_ratio: float = 0.5
    wick_trend: int = 2
    wick_confirm: int = 1
    trend_min: int = 3
    trend_pull: int = 3
    trend_resume: int = 2
    rev_big: int = 5
    rev_run: int = 2
    rev_pull: int = 2
    rev_resume: int = 2
    sig: dict | None = None


async def _c(v):
    return await v if inspect.isawaitable(v) else v


def build_ladder(side, book, cfg: BookConfig, total_qty, mu):
    """Probability-weighted multi-level limit ladder from live order book."""
    bids = [(float(p), float(q)) for p, q in book['bids']]
    asks = [(float(p), float(q)) for p, q in book['asks']]
    buy = side == 'BUY'
    b0, a0, tick = bids[0][0], asks[0][0], cfg.tick
    cross = a0 if buy else b0
    inside = a0 - b0 > tick * 1.5
    first = (b0 + tick if inside else b0) if buy else (a0 - tick if inside else a0)
    prices = [round(first - j * tick if buy else first + j * tick, cfg.pdec) for j in range(cfg.levels)]
    own = bids if buy else asks

    def ahead(p):
        return sum(q for pp, q in own if (pp > p + tick / 2 if buy else pp < p - tick / 2) or abs(pp - p) < tick / 2)

    est = total_qty / max(1, len(prices))
    P = [math.exp(-(ahead(p) + est) / mu) if mu > 0 else 0.0 for p in prices]
    sw = sum(P)
    w = [x / sw for x in P] if sw > 1e-9 else [1.0 / len(P)] * len(P)
    ep = sum(a * b for a, b in zip(w, P))
    c = min(1.0, max(0.0, (cfg.target_p - ep) / (1.0 - ep))) if ep < 1.0 else 0.0
    legs = [{'price': cross, 'qty': c * total_qty, 'p': 1.0, 'cross': True}] + [
        {'price': p, 'qty': (1.0 - c) * total_qty * wk, 'p': pk, 'cross': False}
        for p, wk, pk in zip(prices, w, P)
    ]
    for l in legs:
        l['qty'] = math.floor(l['qty'] / cfg.step + 1e-9) * cfg.step
    good = [l for l in legs if l['qty'] >= cfg.min_qty and l['qty'] * l['price'] >= cfg.min_notional * 1.01]
    if not good:
        l = next((l for l in legs[1:] if l['p'] >= cfg.target_p), legs[0])
        good = [dict(l)]
    top = max(good, key=lambda l: 2.0 if l.get('cross') else l['p'])
    top['qty'] += total_qty - sum(l['qty'] for l in good)
    for l in good:
        l['qty'] = round(l['qty'], cfg.dec)
    return [l for l in good if l['qty'] >= cfg.min_qty], {'mu': round(mu, 4), 'passive_p': round(ep, 3), 'cross': round(c, 3), 'bid': b0, 'ask': a0}


class BookEngine:
    """Executes multi-level order-book entries on signal and exits on SL or opposite-color HA close."""

    def __init__(self, exchange, cfg=None, log=None, history=None, live=False, on_trade=None):
        self.x = exchange
        self.cfg = cfg or BookConfig()
        self.log = log or (lambda e: None)
        self.on_trade = on_trade or (lambda t: None)
        self.live = live
        self.accepting = True
        self.closed = list(history or [])
        self.cur = None
        self.idx = len(self.closed)
        self.force = None
        self.force_sticky = False
        self.active_orders = {}     # oid -> {'id', 'side', 'price', 'qty', 'p', 'filled'}
        self.entry = None           # active entry execution state
        self.pos = None             # open position {'side', 'qty', 'avg', 'sl', 'entry_ts', 'entry_idx', 'best', 'best_ts', 'worst'}
        self.trades = []
        self.last_ts = 0.0
        self.x.on_fill = self.on_fill

    def emit(self, ts, ev, **k):
        self.log({'ts': ts, 'ev': ev, 'candle': self.idx, **k})

    def end_of(self, k):
        return k['t'] + self.cfg.candle_sec

    def qty_for(self, px):
        c = self.cfg
        q = math.floor(c.size_usdt / px / c.step + 1e-9) * c.step
        if q * px < c.min_notional * 1.01:
            q = math.ceil(c.min_notional * 1.02 / px / c.step) * c.step
        return round(max(q, c.min_qty), c.dec)

    async def _check_live(self, ts, px):
        if self.pos:
            p, c = self.pos, self.cfg
            d = 1 if p['side'] == 'BUY' else -1
            if (d == 1 and px > p['best']) or (d == -1 and px < p['best']):
                p['best'], p['best_ts'] = px, ts
            p['worst'] = min(p['worst'], px) if d == 1 else max(p['worst'], px)
            mfe = (p['best'] - p['avg']) * d
            if c.tp_pts > 0 and (px - p['avg']) * d >= c.tp_pts:
                await self.exit_position(ts, px, f"TP hit (+{c.tp_pts} pts)")
                return
            if c.trail_trigger_pts > 0 and mfe >= c.trail_trigger_pts:
                tsl = round(p['best'] - d * c.trail_giveback_pct * mfe, c.pdec)
                if (d == 1 and tsl > p['sl']) or (d == -1 and tsl < p['sl']):
                    p['sl'] = tsl
            if (d == 1 and px <= p['sl']) or (d == -1 and px >= p['sl']):
                await self.exit_position(ts, px, f"SL hit @ {p['sl']}")
                return
        if self.entry:
            await self._manage_entry(ts, px)

    async def on_tick(self, ts, px):
        self.last_ts = ts
        c = self.cfg
        if self.cur is None:
            t0 = math.floor(ts / c.candle_sec) * c.candle_sec
            self.cur = {'t': t0, 'o': px, 'h': px, 'l': px, 'c': px}
        while ts >= self.end_of(self.cur):
            await self.close_candle(self.end_of(self.cur))
        await _c(self.x.on_tick(ts, px))
        k = self.cur
        k['h'] = max(k['h'], px); k['l'] = min(k['l'], px); k['c'] = px
        await self._check_live(ts, px)

    async def on_kline(self, k, now, closed=None):
        self.last_ts = now
        if self.cur is not None and k['t'] > self.cur['t']:
            await self.close_candle(now, append=closed is None)
        self.cur = {'t': k['t'], 'o': k['o'], 'h': k['h'], 'l': k['l'], 'c': k['c']}
        if k['x']:
            if closed is not None:
                self.closed = list(closed)
            await self.close_candle(now, append=closed is None)
        await self._check_live(now, k['c'])

    async def on_time(self, now):
        if self.entry and self.cur:
            await self._manage_entry(now, self.cur['c'])

    async def cancel_all(self, ts, reason):
        await self._cancel_open_orders(ts, reason)
        self.entry = None

    def _detect_signal(self):
        if self.force is not None:
            s = None if self.force == 'NONE' else self.force
            if not self.force_sticky:
                self.force = None
            return s, 'forced'
        ha = to_ha(self.closed)
        side, src = evaluate_last(ha, self.cfg)
        return side, src or self.cfg.indicator

    async def close_candle(self, ts, append=True):
        k = self.cur
        if append:
            self.closed.append(dict(k))
            del self.closed[:-500]
        ha = to_ha(self.closed)
        hk = ha[-1]
        col = 'GREEN' if hk['c'] >= hk['o'] else 'RED'
        sig, src = self._detect_signal()
        self.emit(ts, 'CANDLE_CLOSE', o=round(k['o'], 2), h=round(k['h'], 2), l=round(k['l'], 2), c=round(k['c'], 2),
                  ha=col, signal=sig or 'NONE', source=src)

        # 1. Opposite-color exit check (real candle or HA candle, only on candles AFTER entry candle)
        if self.pos and self.idx > self.pos['entry_idx']:
            real_col = 'GREEN' if k['c'] >= k['o'] else 'RED'
            ex_col = real_col if self.cfg.exit_candle == 'real' else col
            want_exit = (self.pos['side'] == 'BUY' and ex_col == 'RED') or (self.pos['side'] == 'SELL' and ex_col == 'GREEN')
            if want_exit:
                await self.exit_position(ts, k['c'], f'opposite {self.cfg.exit_candle.upper()} candle ({ex_col})')

        # 2. If accepting & flat and signal fired, cancel any stale unfilled entry and enter immediately
        if self.accepting and sig and not self.pos:
            if self.entry:
                await self._cancel_open_orders(ts, 'new signal')
                self.entry = None
            await self.start_entry(ts, sig, hk, k)

        self.idx += 1
        self.cur = None if self.live else {'t': k['t'] + self.cfg.candle_sec, 'o': k['c'], 'h': k['c'], 'l': k['c'], 'c': k['c']}

    async def start_entry(self, ts, side, ha_candle, real_candle):
        px = real_candle['c']
        # SL just below signal candle low (BUY) or at signal candle high (SELL)
        base_sl = min(ha_candle['l'], real_candle['l']) if side == 'BUY' else max(ha_candle['h'], real_candle['h'])
        sl = round(base_sl - self.cfg.sl_buffer if side == 'BUY' else base_sl + self.cfg.sl_buffer, self.cfg.pdec)
        total = self.qty_for(px)
        self.entry = {
            'side': side, 'total': total, 'filled': 0.0, 'cost': 0.0, 'sl': sl,
            't0': ts, 'round_end': ts + self.cfg.reprice_sec, 'bid': px, 'ask': px, 'entry_idx': self.idx,
        }
        self.emit(ts, 'SIGNAL_ENTRY', side=side, qty=total, sl=sl, signal_px=round(px, self.cfg.pdec))
        await self._place_ladder(ts)

    async def _place_ladder(self, ts):
        e = self.entry
        if not e:
            return
        rem = round(e['total'] - e['filled'], self.cfg.dec)
        if rem < self.cfg.min_qty:
            self.entry = None
            return
        book = await _c(self.x.book())
        mu = await _c(self.x.flow(e['side'], self.cfg.reprice_sec))
        legs, info = build_ladder(e['side'], book, self.cfg, rem, mu)
        e['bid'], e['ask'] = info['bid'], info['ask']
        e['round_end'] = ts + self.cfg.reprice_sec
        self.emit(ts, 'LADDER_PLAN', side=e['side'], rem=rem, passive_p=info['passive_p'], cross=info['cross'],
                  levels=len(legs), bid=info['bid'], ask=info['ask'])
        for l in legs:
            o = await _c(self.x.place(e['side'], 'limit', l['price'], l['qty'], f'lvl'))
            self.active_orders[o['id']] = {'id': o['id'], 'side': e['side'], 'price': o['price'], 'qty': o['qty'], 'p': l['p']}
            self.emit(ts, 'ORDER_PLACED', id=o['id'], side=e['side'], kind='limit', price=o['price'], qty=o['qty'], prob=round(l['p'], 2))

    async def _cancel_open_orders(self, ts, reason):
        for oid, o in list(self.active_orders.items()):
            ok = await _c(self.x.cancel(oid, reason))
            self.active_orders.pop(oid, None)
            if ok:
                self.emit(ts, 'ORDER_CANCELED', id=oid, side=o['side'], price=o['price'], qty=o['qty'], reason=reason)

    async def _manage_entry(self, ts, px):
        e = self.entry
        if not e:
            return
        rem = round(e['total'] - e['filled'], self.cfg.dec)
        if rem < self.cfg.min_qty:
            self.entry = None
            return
        # Deadline reached -> cancel unfilled legs and sweep remainder at market
        if ts >= e['t0'] + self.cfg.deadline_sec:
            await self._cancel_open_orders(ts, 'deadline reached')
            rem = round(e['total'] - e['filled'], self.cfg.dec)
            if rem >= self.cfg.min_qty and self.cfg.sweep:
                fp = await _c(self.x.market(e['side'], rem, 'sweep'))
                self.emit(ts, 'ORDER_FILLED', id='SWEEP', side=e['side'], kind='market', price=fp, qty=rem)
                self._add_fill(ts, e['side'], rem, fp)
            self.entry = None
            return
        # Reprice if round timer expired or price ran away > 2 ticks
        ran_away = (e['side'] == 'BUY' and px > e['bid'] + 2 * self.cfg.tick) or (e['side'] == 'SELL' and px < e['ask'] - 2 * self.cfg.tick)
        if ts >= e['round_end'] or ran_away:
            why = 'price moved' if ran_away else 'reprice timer'
            await self._cancel_open_orders(ts, why)
            await self._place_ladder(ts)

    def on_fill(self, o):
        self.active_orders.pop(o['id'], None)
        ts, px, qty = o['fill_ts'], o['fill_px'], o['qty']
        self.emit(ts, 'ORDER_FILLED', id=o['id'], side=o['side'], kind=o['kind'], price=px, qty=qty)
        self._add_fill(ts, o['side'], qty, px)
        if self.entry and round(self.entry['total'] - self.entry['filled'], self.cfg.dec) < self.cfg.min_qty:
            self.entry = None

    def _add_fill(self, ts, side, qty, px):
        if self.entry:
            self.entry['filled'] = round(self.entry['filled'] + qty, self.cfg.dec)
            self.entry['cost'] += qty * px
        if not self.pos:
            sl = self.entry['sl'] if self.entry else px
            eidx = self.entry['entry_idx'] if self.entry else self.idx
            ecand_t = self.cur['t'] if self.cur else (self.closed[-1]['t'] if self.closed else ts)
            self.pos = {'side': side, 'qty': qty, 'avg': px, 'sl': sl, 'entry_ts': ts, 'entry_idx': eidx,
                        'entry_candle_t': ecand_t, 'best': px, 'best_ts': ts, 'worst': px}
        else:
            p = self.pos
            tot = p['qty'] + qty
            p['avg'] = (p['avg'] * p['qty'] + px * qty) / tot
            p['qty'] = round(tot, self.cfg.dec)

    async def exit_position(self, ts, px, reason):
        await self._cancel_open_orders(ts, reason)
        self.entry = None
        p = self.pos
        if not p:
            return
        out_side = 'SELL' if p['side'] == 'BUY' else 'BUY'
        exit_px = await _c(self.x.market(out_side, p['qty'], f'exit:{reason}'))
        self.pos = None
        d = 1 if p['side'] == 'BUY' else -1
        pnl_pts = (exit_px - p['avg']) * d
        mfe_pts = max((p['best'] - p['avg']) * d, pnl_pts)
        mae_pts = max((p['avg'] - p['worst']) * d, 0.0)
        exit_cand_t = self.cur['t'] if self.cur else (self.closed[-1]['t'] if self.closed else ts)
        t = {
            'side': p['side'], 'qty': p['qty'], 'entry': round(p['avg'], self.cfg.pdec), 'sl': p['sl'],
            'exit': round(exit_px, self.cfg.pdec), 'entry_ts': p['entry_ts'], 'exit_ts': ts,
            'entry_candle_t': p['entry_candle_t'], 'exit_candle_t': exit_cand_t,
            'pnl_pts': round(pnl_pts, 4), 'pnl_usdt': round(pnl_pts * p['qty'], 4),
            'max_usdt': round(mfe_pts * p['qty'], 4), 'max_adverse_usdt': round(mae_pts * p['qty'], 4),
            'candles_held': self.idx - p['entry_idx'], 'exit_reason': reason,
        }
        self.trades.append(t)
        del self.trades[:-200]
        self.emit(ts, 'TRADE_CLOSED', **t)
        self.on_trade(t)

    def snapshot(self):
        return {
            'cfg': asdict(self.cfg), 'cur': self.cur, 'closed': self.closed[-80:], 'ha': to_ha(self.closed[-80:]) if self.closed else [],
            'idx': self.idx, 'force': self.force, 'force_sticky': self.force_sticky,
            'pos': self.pos, 'entry': self.entry, 'orders': list(self.active_orders.values()), 'trades': self.trades[-50:],
        }
