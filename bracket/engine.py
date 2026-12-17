"""ATR bracket engine.

Every candle, `lead_sec` BEFORE it closes, take the forming candle's high / low:
    range = high - low           upper = high + range           lower = low - range
and place one order at each projection (breakout: BUY stop at upper, SELL stop at lower).
When the candle closes:
    signal BUY   -> cancel the SELL order (close its fill if it already filled), keep the BUY order
    signal SELL  -> cancel the BUY order  (close its fill if it already filled), keep the SELL order
    no signal    -> cancel both           (close any fill)
Kept orders stay live `keep_candles` more candles, then expire.

EXIT: an executed order becomes a position. The position is closed at the CLOSE of the first reversal candle
(`exit_on`: 'opposite_signal' = the signal fires the other way, 'opposite_color' = first candle of the other colour).

MAX PROFIT LOG: for every position the engine tracks the best price seen from the fill until the exit and logs, per trade,
the most it could have made (MFE), the most it went against it (MAE), what it actually made and what was left on the table.

The engine is exchange-agnostic and async. `exchange` offers (sync or async):
    place(side, kind, price, qty, tag) -> {'id', ...}       cancel(order_id, reason) -> bool (False = already filled / gone)
    market(side, qty, tag) -> fill price or None            on_tick(ts, px) [simulator only]
and calls engine.on_fill(order) with order['fill_px'], order['fill_ts'] when an order fills.
Times are in seconds. Feed it with on_tick (simulator) or on_kline + on_time (live exchange candles).
"""
import inspect, math
from dataclasses import dataclass, asdict

try: from .signals import signal_on_last, colour
except ImportError: from signals import signal_on_last, colour


@dataclass
class Config:
    candle_sec: float = 60.0
    lead_sec: float = 10.0          # place orders this long before the candle closes
    qty: float = 1.0                # simulator only; the live adapter sizes orders in USDT
    tick: float = 0.01
    mode: str = 'breakout'          # 'breakout' | 'fade'
    atr_mode: str = 'range'         # 'range' = high - low of the forming candle | 'wilder'
    atr_period: int = 14
    indicator: str = 'wick'         # Wick Reversal (change of direction)
    wick_ratio: float = 0.5
    wick_trend: int = 1
    wick_confirm: int = 1
    candle_type: str = 'ha'         # candles the signal reads: 'ha' | 'real'
    keep_candles: int = 1
    flatten_rejected: bool = True   # close the position of an order that filled but was not kept
    exit_on: str = 'opposite_signal'  # 'opposite_signal' | 'opposite_color' | 'none'
    min_range: float = 0.0
    sig: dict | None = None
    trend_cfg: dict | None = None
    rev_cfg: dict | None = None


async def _c(v):
    return await v if inspect.isawaitable(v) else v


class Engine:
    def __init__(self, exchange, cfg=None, log=None, history=None, live=False, on_trade=None):
        self.x, self.cfg, self.live = exchange, cfg or Config(), live
        self.log = log or (lambda e: None); self.on_trade = on_trade or (lambda t: None)
        self.closed = list(history or [])
        self.cur = None; self.idx = len(self.closed); self.placed = False
        self.pair = {}; self.kept = {}
        self.pos = {}                     # order id -> open position (with live MFE / MAE)
        self.trades = []                  # closed trades with the max-profit numbers
        self.stuck = set()                # cancels that failed and are retried
        self.accepting = True             # False = wind down: no new orders, open positions still managed
        self.force = None; self.force_sticky = False   # test override for the next close (simulator)
        self.last_cycle = None; self.last_ts = 0.0
        self.x.on_fill = self.on_fill

    # ── helpers ──
    def r(self, p): return round(round(p / self.cfg.tick) * self.cfg.tick, 8)
    def emit(self, ts, ev, **k): self.log({'ts': ts, 'ev': ev, 'candle': self.idx, **k})
    def end_of(self, k): return k['t'] + self.cfg.candle_sec

    def atr(self):
        c, h, l = self.cfg, self.cur['h'], self.cur['l']
        if c.atr_mode == 'range' or not self.closed: return h - l
        prev = self.closed[-c.atr_period:]; trs = []; pc = None
        for k in prev:
            trs.append(k['h'] - k['l'] if pc is None else max(k['h'] - k['l'], abs(k['h'] - pc), abs(k['l'] - pc))); pc = k['c']
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        a = trs[0]
        for t in trs[1:]: a = (a * (c.atr_period - 1) + t) / c.atr_period
        return a

    # ── feeds ──
    async def on_tick(self, ts, px):
        """Simulator feed: one price tick. The engine builds its own candles."""
        self.last_ts = ts; c = self.cfg
        if self.cur is None:
            t0 = math.floor(ts / c.candle_sec) * c.candle_sec
            self.cur = {'t': t0, 'o': px, 'h': px, 'l': px, 'c': px}
        while ts >= self.end_of(self.cur): await self.close_candle(self.end_of(self.cur))
        await _c(self.x.on_tick(ts, px))
        k = self.cur
        k['h'] = max(k['h'], px); k['l'] = min(k['l'], px); k['c'] = px
        self.track(px, px, ts, px)
        if self.accepting and not self.placed and ts >= self.end_of(k) - c.lead_sec: await self.place_pair(ts)

    async def on_kline(self, k, now, closed=None):
        """Live feed: an exchange kline update {t,o,h,l,c,x} (t in seconds). `closed` = the closed candles incl. this one when x."""
        c = self.cfg; self.last_ts = now
        if self.cur is not None and k['t'] > self.cur['t']: await self.close_candle(now, append=closed is None)   # final message was missed
        self.cur = {'t': k['t'], 'o': k['o'], 'h': k['h'], 'l': k['l'], 'c': k['c']}
        self.track(k['h'], k['l'], now, k['c'])
        if k['x']:
            if closed is not None: self.closed = list(closed)
            await self.close_candle(now, append=closed is None)
        elif self.accepting and not self.placed and self.end_of(k) - c.lead_sec <= now < self.end_of(k): await self.place_pair(now)

    async def on_time(self, now):
        """Live timer: places the pair on time even when the stream is quiet."""
        k = self.cur
        if self.stuck: await self.retry_stuck(now)
        if k and self.accepting and not self.placed and self.end_of(k) - self.cfg.lead_sec <= now < self.end_of(k): await self.place_pair(now)

    # ── MFE / MAE ──
    def track(self, hi, lo, ts, px):
        """Best / worst price since the fill. Later candles: their full high / low. The candle the order filled in: a STOP order
        fills the first time price crosses its level, so any candle extreme beyond the entry came AFTER the fill and counts
        exactly; the adverse side (and limit orders) use sampled prices, which can only under-state the worst case."""
        for p in self.pos.values():
            fresh = self.cur is not None and self.cur['t'] > p['entry_cand_t']
            if fresh: fh, fl, ah, al = hi, lo, hi, lo
            elif self.live and p['kind'] == 'stop': fh, fl, ah, al = hi, lo, px, px
            else: fh, fl, ah, al = px, px, px, px
            if p['side'] == 'BUY':
                if fh > p['best']: p['best'], p['best_ts'] = fh, ts
                p['worst'] = min(p['worst'], al)
            else:
                if fl < p['best']: p['best'], p['best_ts'] = fl, ts
                p['worst'] = max(p['worst'], ah)

    # ── placing ──
    async def place_pair(self, ts):
        self.placed = True; c = self.cur; cfg = self.cfg
        hi, lo = c['h'], c['l']; rng = self.atr()
        if rng <= cfg.min_range or rng <= 0:
            self.emit(ts, 'SKIPPED', reason=f'range {rng:.4f} too small', high=hi, low=lo); return
        up, dn = self.r(hi + rng), self.r(lo - rng)
        self.last_cycle = {'candle': self.idx, 'high': hi, 'low': lo, 'range': rng, 'upper': up, 'lower': dn}
        self.emit(ts, 'RANGE', high=hi, low=lo, range=round(rng, 6), upper=up, lower=dn)
        plan = ([('BUY', 'stop', up), ('SELL', 'stop', dn)] if cfg.mode == 'breakout' else [('SELL', 'limit', up), ('BUY', 'limit', dn)])
        for side, kind, price in plan:
            try: o = await _c(self.x.place(side, kind, price, cfg.qty, f'c{self.idx}'))
            except Exception as e:
                self.emit(ts, 'ORDER_FAILED', side=side, kind=kind, price=price, reason=str(e)[:200]); continue
            self.pair[side] = o['id']
            self.emit(ts, 'ORDER_PLACED', id=o['id'], side=side, kind=kind, price=price, qty=o.get('qty', cfg.qty))

    # ── candle close ──
    async def close_candle(self, ts, append=True):
        cfg, k = self.cfg, self.cur
        await self.retry_stuck(ts)
        if append: self.closed.append(dict(k)); del self.closed[:-500]
        for oid, last in list(self.kept.items()):                         # 1. expire kept orders
            if last <= self.idx:
                del self.kept[oid]
                if await self._cancel(oid, 'expired', ts): self.emit(ts, 'ORDER_CANCELED', id=oid, reason='expired (kept order not filled in time)')
        wc = {'ratio': cfg.wick_ratio, 'trend': cfg.wick_trend, 'confirm': cfg.wick_confirm}
        scfg = {'sig': cfg.sig, 'wickCfg': wc, 'trendCfg': cfg.trend_cfg, 'revCfg': cfg.rev_cfg} if cfg.indicator == 'terminal' else wc
        auto = signal_on_last(self.closed, cfg.indicator, cfg.candle_type, scfg)   # 2. signal
        if self.force is not None:
            sig = None if self.force == 'NONE' else self.force; src = 'forced'
            if not self.force_sticky: self.force = None
        else: sig, src = auto, cfg.indicator
        self.emit(ts, 'CANDLE_CLOSE', o=k['o'], h=k['h'], l=k['l'], c=k['c'], signal=sig or 'NONE', source=src)
        await self.check_exits(ts, k, sig)                                 # 3. reversal candle -> exit
        for side, oid in list(self.pair.items()):                          # 4. keep / cancel this candle's pair
            if sig is not None and side == sig:
                self.kept[oid] = self.idx + cfg.keep_candles
                self.emit(ts, 'ORDER_KEPT', id=oid, side=side, reason=f'candle signalled {sig}'); continue
            reason = 'no signal' if sig is None else f'candle signalled {sig}'
            r = await self._cancel(oid, reason, ts)
            if r: self.emit(ts, 'ORDER_CANCELED', id=oid, side=side, reason=reason)
            elif r is False and oid in self.pos and cfg.flatten_rejected: await self.close_position(ts, oid, f'order filled but candle not kept ({reason})')
        self.pair = {}; self.placed = False; self.idx += 1
        self.cur = None if self.live else {'t': k['t'] + cfg.candle_sec, 'o': k['c'], 'h': k['c'], 'l': k['c'], 'c': k['c']}

    async def _cancel(self, oid, reason, ts):
        """True = cancelled, False = already filled / gone. A request that FAILS is kept in self.stuck and retried."""
        try:
            r = await _c(self.x.cancel(oid, reason)); self.stuck.discard(oid); return r
        except Exception as e:
            if oid not in self.stuck: self.emit(ts, 'CANCEL_FAILED', id=oid, reason=f'{str(e)[:160]} (will retry)')
            self.stuck.add(oid); return None

    async def retry_stuck(self, ts):
        for oid in list(self.stuck):
            r = await self._cancel(oid, 'retry', ts)
            if r: self.emit(ts, 'ORDER_CANCELED', id=oid, reason='cancelled on retry')
            elif r is False: self.stuck.discard(oid)

    async def check_exits(self, ts, k, sig):
        cfg = self.cfg
        if cfg.exit_on == 'none': return
        col = colour(self.closed, cfg.candle_type)
        for pid, p in list(self.pos.items()):
            if pid in self.pair.values(): continue                        # opened by this candle's own pair: kept / rejected below, not an exit
            want = 1 if p['side'] == 'BUY' else -1
            if cfg.exit_on == 'opposite_signal': hit = sig is not None and sig != p['side']; why = f'reversal candle: {sig} signal'
            else: hit = col == -want; why = 'reversal candle: ' + ('red' if col < 0 else 'green') + ' candle'
            if hit: await self.close_position(ts, pid, why)

    async def close_position(self, ts, pid, reason):
        p = self.pos.get(pid)
        if not p: return
        out = 'SELL' if p['side'] == 'BUY' else 'BUY'
        try: px = await _c(self.x.market(out, p['qty'], f'exit:{pid}'))
        except Exception as e: px = None; self.emit(ts, 'ERROR', msg=f'exit of #{pid} failed: {str(e)[:160]}')
        if px is None:
            self.emit(ts, 'EXIT_FAILED', id=pid, reason=reason); return        # stays open, tried again at the next candle close
        del self.pos[pid]
        d = 1 if p['side'] == 'BUY' else -1; q = p['qty']
        pnl, mfe, mae = (px - p['entry']) * d, (p['best'] - p['entry']) * d, (p['entry'] - p['worst']) * d
        mfe = max(mfe, pnl)
        t = {'id': pid, 'side': p['side'], 'qty': q, 'entry': p['entry'], 'entry_ts': p['entry_ts'], 'exit': px, 'exit_ts': ts, 'exit_reason': reason,
             'pnl_pts': round(pnl, 4), 'pnl_usdt': round(pnl * q, 4),
             'max_price': p['best'], 'max_ts': p['best_ts'], 'max_pts': round(mfe, 4), 'max_usdt': round(mfe * q, 4),
             'max_adverse_pts': round(max(mae, 0), 4), 'max_adverse_usdt': round(max(mae, 0) * q, 4),
             'left_pts': round(mfe - pnl, 4), 'left_usdt': round((mfe - pnl) * q, 4),
             'captured_pct': round(pnl / mfe * 100, 1) if mfe > 0 else None, 'candles_held': self.idx - p['entry_candle']}
        self.trades.append(t); del self.trades[:-300]
        self.emit(ts, 'TRADE_CLOSED', **t); self.on_trade(t)

    async def cancel_all(self, ts, reason):
        """Cancel every pending order (pair and kept). Open positions are left alone."""
        for oid in list(self.pair.values()) + list(self.kept):
            if await self._cancel(oid, reason, ts): self.emit(ts, 'ORDER_CANCELED', id=oid, reason=reason)
        self.pair = {}; self.kept = {}

    def on_fill(self, o):
        ts, px = o['fill_ts'], o['fill_px']; k = self.cur
        self.pos[o['id']] = {'id': o['id'], 'side': o['side'], 'qty': o['qty'], 'entry': px, 'entry_ts': ts, 'entry_candle': self.idx,
                             'entry_cand_t': k['t'] if k else 0, 'kind': o['kind'], 'best': px, 'best_ts': ts, 'worst': px}
        self.emit(ts, 'ORDER_FILLED', id=o['id'], side=o['side'], kind=o['kind'], price=px, qty=o['qty'])

    def positions_view(self, px=None):
        out = []
        for p in self.pos.values():
            d = 1 if p['side'] == 'BUY' else -1; px_ = px if px is not None else (self.cur['c'] if self.cur else p['entry'])
            out.append({**p, 'now_pts': round((px_ - p['entry']) * d, 4), 'max_pts': round((p['best'] - p['entry']) * d, 4),
                        'max_usdt': round((p['best'] - p['entry']) * d * p['qty'], 4), 'adverse_pts': round(max((p['entry'] - p['worst']) * d, 0), 4)})
        return out

    def totals(self):
        t = self.trades
        return {'n': len(t), 'pnl_usdt': round(sum(x['pnl_usdt'] for x in t), 4), 'max_usdt': round(sum(x['max_usdt'] for x in t), 4),
                'left_usdt': round(sum(x['left_usdt'] for x in t), 4), 'wins': sum(1 for x in t if x['pnl_usdt'] > 0)}

    def snapshot(self):
        return {'cfg': asdict(self.cfg), 'cur': self.cur, 'closed': self.closed[-80:], 'idx': self.idx, 'placed': self.placed, 'accepting': self.accepting,
                'force': self.force, 'force_sticky': self.force_sticky, 'cycle': self.last_cycle, 'kept': {str(k): v for k, v in self.kept.items()},
                'positions': self.positions_view(), 'trades': self.trades[-60:], 'totals': self.totals()}
