"""Live adapter: runs the bracket Engine on Binance USDT-M futures TESTNET orders, fed by the terminal's own kline streams.

Entry orders are conditional STOP_MARKET orders (the same /fapi/v1/algoOrder endpoint the terminal's manual SL / TP uses).
Exits are reduce-only MARKET orders. Nothing here talks to a non-testnet host: all requests go through the terminal's `signed`.
"""
import asyncio, csv, json, time
from pathlib import Path
from .engine import Engine, Config
from .signals import INDICATORS

# settings shared by every instrument; each instrument has its own symbol, interval and size (USDT per order)
DEFAULTS = {'leadSec': 15.0, 'mode': 'breakout', 'atrMode': 'range', 'atrPeriod': 14, 'indicator': 'terminal', 'candleType': 'ha',
            'wickRatio': 0.5, 'wickTrend': 1, 'wickConfirm': 1, 'keepCandles': 1, 'exitOn': 'opposite_signal', 'flattenRejected': True, 'syncTerminal': True}
DEFAULT_INSTS = [{'symbol': 'XAUUSDT', 'interval': '5m', 'sizeUsdt': 200.0}]
import re
SYM_OK = re.compile(r'^[A-Z0-9]{2,20}$'); IV_OK = re.compile(r'^\d+[smhdw]$')
OPEN = ('NEW', 'PARTIALLY_FILLED', 'WORKING', 'PENDING')
UNITS = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400, 'w': 604800}
def interval_sec(iv): return int(iv[:-1]) * UNITS.get(iv[-1], 60)


class BinanceExchange:
    """Engine-facing exchange. place / cancel / market are async; fills are found by poll()."""
    def __init__(self, d, sym, usdt):
        self.d, self.sym, self.usdt = d, sym, usdt
        self.recs, self.n, self.on_fill = {}, 0, None

    async def place(self, side, kind, price, qty, tag=''):
        d = self.d; f = await d['info'](self.sym)
        q = d['qty_for'](f, price, self.usdt); px = f"{price:.{f['pdec']}f}"
        if kind == 'stop':
            o = await d['signed']('POST', '/fapi/v1/algoOrder', algoType='CONDITIONAL', symbol=self.sym, side=side, type='STOP_MARKET',
                                  triggerPrice=px, quantity=q, workingType='CONTRACT_PRICE')
            ex_id, algo = o['algoId'], True
        else:
            o = await d['signed']('POST', '/fapi/v1/order', symbol=self.sym, side=side, type='LIMIT', timeInForce='GTC', price=px, quantity=q, newOrderRespType='RESULT')
            ex_id, algo = o['orderId'], False
        self.n += 1
        r = {'id': self.n, 'ex_id': ex_id, 'algo': algo, 'side': side, 'kind': kind, 'price': float(px), 'qty': float(q), 'tag': tag, 'ts': d['now'](), 'status': 'NEW', 'done': False}
        self.recs[r['id']] = r
        return {k: r[k] for k in ('id', 'side', 'kind', 'price', 'qty')}

    async def _status(self, r):
        d = self.d
        if r['algo']: return await d['signed']('GET', '/fapi/v1/algoOrder', algoId=r['ex_id'])
        return await d['signed']('GET', '/fapi/v1/order', symbol=self.sym, orderId=r['ex_id'])

    async def cancel(self, oid, reason=''):
        r = self.recs.get(oid)
        if r is None or r['done']: return False
        d = self.d
        try:
            if r['algo']: await d['signed']('DELETE', '/fapi/v1/algoOrder', algoId=r['ex_id'])
            else: await d['signed']('DELETE', '/fapi/v1/order', symbol=self.sym, orderId=r['ex_id'])
            r['done'] = True; r['status'] = 'CANCELED'; return True
        except Exception as e:
            st = await self._status(r)                                  # may have filled / triggered meanwhile; a network error raises here and the engine retries
            if await self._absorb(r, st): return False
            if self._state(r, st) in ('CANCELED', 'EXPIRED', 'REJECTED'): r['done'] = True; r['status'] = self._state(r, st); return True
            raise RuntimeError(f'cancel failed and order is still open: {e}')

    @staticmethod
    def _state(r, st): return str((st.get('algoStatus') if r['algo'] else st.get('status')) or '').upper()

    async def _absorb(self, r, st):
        """If the status says the order executed, record the fill and tell the engine. True = it executed."""
        s = self._state(r, st)
        if r['algo']: hit = s in ('TRIGGERED', 'FINISHED')
        else: hit = s in ('FILLED',) or (s == 'PARTIALLY_FILLED' and float(st.get('executedQty') or 0) > 0 and False)
        if not hit or r['done']: return hit
        r['done'] = True; r['status'] = 'FILLED'
        px, qty, est = await self._fill_info(r, st)
        o = {'id': r['id'], 'side': r['side'], 'kind': r['kind'], 'qty': qty, 'fill_px': px, 'fill_ts': self.d['now'](), 'estimated': est}
        if est: self.d['ev']('error', f"BRACKET fill price of {r['side']} #{r['id']} could not be read, using the trigger price {px}")
        if self.on_fill: self.on_fill(o)
        return True

    async def _fill_info(self, r, st):
        d = self.d; px = qty = None
        try:
            oid = st.get('actualOrderId') or st.get('orderId') if r['algo'] else r['ex_id']
            if oid and str(oid) not in ('0', ''):
                o = await d['signed']('GET', '/fapi/v1/order', symbol=self.sym, orderId=oid)
                px, qty = float(o.get('avgPrice') or 0) or None, float(o.get('executedQty') or 0) or None
        except Exception: pass
        if px is None:                                                    # fall back to the account's trades since the order was placed
            try:
                tr = await d['signed']('GET', '/fapi/v1/userTrades', symbol=self.sym, startTime=int(r['ts'] * 1000) - 2000, limit=100)
                tr = [t for t in tr if t['side'] == r['side']]
                if tr:
                    q = sum(float(t['qty']) for t in tr); px = sum(float(t['price']) * float(t['qty']) for t in tr) / q; qty = min(q, r['qty'])
            except Exception: pass
        est = px is None
        return (px if px is not None else r['price']), (qty or r['qty']), est

    async def market(self, side, qty, tag=''):
        d = self.d; f = await d['info'](self.sym)
        o = await d['signed']('POST', '/fapi/v1/order', symbol=self.sym, side=side, type='MARKET', quantity=f"{qty:.{f['dec']}f}", reduceOnly='true', newOrderRespType='RESULT')
        px = float(o.get('avgPrice') or 0)
        if not px:
            try: px = float((await d['signed']('GET', '/fapi/v1/order', symbol=self.sym, orderId=o['orderId'])).get('avgPrice') or 0)
            except Exception: px = 0.0
        return px or None

    async def poll(self):
        for r in [r for r in self.recs.values() if not r['done']]:
            try:
                st = await self._status(r)
                if not await self._absorb(r, st) and self._state(r, st) in ('CANCELED', 'EXPIRED', 'REJECTED'): r['done'] = True; r['status'] = self._state(r, st)
            except Exception: pass
        for k in [k for k, r in self.recs.items() if r['done'] and time.time() - r['ts'] > 3600]: del self.recs[k]

    def open_orders(self): return [{k: r[k] for k in ('id', 'side', 'kind', 'price', 'qty', 'status')} for r in self.recs.values() if not r['done']]


class Inst:
    """One instrument: its own engine, exchange adapter, queue and worker, so a slow order on one symbol never delays another."""
    def __init__(self, sym, iv, usdt):
        self.sym, self.iv, self.usdt = sym, iv, float(usdt)
        self.eng = self.x = None; self.wanted = False; self.err = ''; self.q = asyncio.Queue(); self.task = None; self.last_poll = 0.0
    key = property(lambda s: f'{s.sym}|{s.iv}')
    running = property(lambda s: s.eng is not None)
    accepting = property(lambda s: s.eng is not None and s.eng.accepting)


class Bracket:
    """Runs one bracket Engine per instrument (many at the same time). Shared settings, per-instrument symbol / interval / size."""
    def __init__(self, d):
        self.d = d; self.cfg = {**DEFAULTS}; self.term = {'sig': {}, 'trendCfg': {}, 'revCfg': {}}; self.insts = {}; self.trades = []; self.timer = None
        self.logs = []; self.seq = 0
        self.dir = Path(d['root']) / 'logs'; self.dir.mkdir(exist_ok=True)
        self.evf = open(self.dir / 'bracket_events.jsonl', 'a', buffering=1)
        self.csvp = self.dir / 'bracket_trades.csv'; self.csv_new = not self.csvp.exists()
        self.add_inst(**DEFAULT_INSTS[0])

    # ── config ──
    def saved(self): return {**self.cfg, 'instruments': [{'symbol': i.sym, 'interval': i.iv, 'sizeUsdt': i.usdt} for i in self.insts.values()]}
    def load(self, o):
        o = o or {}
        for k in DEFAULTS:
            if k in o: self.cfg[k] = o[k]
        lst = o.get('instruments') or ([{'symbol': o['symbol'], 'interval': o.get('interval', '5m'), 'sizeUsdt': o.get('sizeUsdt', 200)}] if o.get('symbol') else None)
        if lst:
            self.insts.clear()
            for i in lst:
                try: self.add_inst(i['symbol'], i['interval'], i['sizeUsdt'])
                except Exception: pass

    def update(self, b):
        c = dict(self.cfg)                                   # validate a copy: a bad value must never reach the live config
        for k, typ in (('leadSec', float), ('mode', str), ('atrMode', str), ('atrPeriod', int), ('indicator', str), ('candleType', str), ('wickRatio', float),
                       ('wickTrend', int), ('wickConfirm', int), ('keepCandles', int), ('exitOn', str), ('flattenRejected', bool), ('syncTerminal', bool)):
            if k in b: c[k] = bool(b[k]) if typ is bool else typ(b[k])
        if c['mode'] not in ('breakout', 'fade') or c['atrMode'] not in ('range', 'wilder') or c['indicator'] not in INDICATORS \
           or c['candleType'] not in ('ha', 'real') or c['exitOn'] not in ('opposite_signal', 'opposite_color', 'none'): raise ValueError('bad option')
        if not (1 <= c['leadSec'] <= 120 and c['keepCandles'] >= 1 and c['atrPeriod'] >= 1 and c['wickRatio'] > 0): raise ValueError('bad number')
        self.cfg = c
        for i in self.insts.values():
            if i.eng: i.eng.cfg.__dict__.update(self._engine_cfg_fields())       # applies to every running instrument at once
        return c

    def _engine_cfg_fields(self):
        c = self.cfg
        return dict(lead_sec=c['leadSec'], mode=c['mode'], atr_mode=c['atrMode'], atr_period=c['atrPeriod'], indicator=c['indicator'], candle_type=c['candleType'],
                    wick_ratio=c['wickRatio'], wick_trend=c['wickTrend'], wick_confirm=c['wickConfirm'], keep_candles=c['keepCandles'], exit_on=c['exitOn'], flatten_rejected=c['flattenRejected'],
                    sig=dict(self.term['sig']), trend_cfg=dict(self.term['trendCfg']), rev_cfg=dict(self.term['revCfg']))

    def sync_from_terminal(self, s, watch_items=None, force=False):
        """Mirror main terminal's indicators, indicator configs, candle type, and (for stopped instruments) symbols/timeframes."""
        if not force and not self.cfg.get('syncTerminal', True): return
        wc = s.get('wickCfg') or {}
        self.cfg['indicator'] = 'terminal'
        if s.get('candles') in ('ha', 'real'): self.cfg['candleType'] = s['candles']
        if float(wc.get('ratio') or 0) > 0: self.cfg['wickRatio'] = float(wc['ratio'])
        if int(wc.get('trend') or 0) >= 1: self.cfg['wickTrend'] = int(wc['trend'])
        if int(wc.get('confirm') or 0) >= 1: self.cfg['wickConfirm'] = int(wc['confirm'])
        self.term = {'sig': dict(s.get('sig') or {}), 'trendCfg': dict(s.get('trendCfg') or {}), 'revCfg': dict(s.get('revCfg') or {})}
        if watch_items:
            sizes = {i.sym: i.usdt for i in self.insts.values()}
            running = {i.sym: i for i in self.insts.values() if i.eng is not None}
            default_sz = float(s.get('sizeUsdt') or 200)
            new_insts = {i.key: i for i in running.values()}
            seen = set(running)
            for w in watch_items:
                sym = str(w.get('symbol') or '').strip().upper()
                iv = str(w.get('interval') or '5m').strip().lower()
                if not sym or sym in seen or not SYM_OK.match(sym) or not IV_OK.match(iv): continue
                seen.add(sym)
                inst = Inst(sym, iv, sizes.get(sym, default_sz))
                new_insts[inst.key] = inst
                if len(new_insts) >= 20: break
            if new_insts: self.insts = new_insts
        for i in self.insts.values():
            if i.eng: i.eng.cfg.__dict__.update(self._engine_cfg_fields())

    # ── instruments ──
    def add_inst(self, symbol, interval, sizeUsdt):
        sym, iv, usdt = str(symbol).strip().upper(), str(interval).strip().lower(), float(sizeUsdt)
        if not SYM_OK.match(sym) or not IV_OK.match(iv) or not 0 < usdt <= 1_000_000: raise ValueError('bad symbol, interval or size')
        if any(i.sym == sym for i in self.insts.values()): raise ValueError(f'{sym} is already in the list (one instrument per symbol)')
        if len(self.insts) >= 20: raise ValueError('at most 20 instruments')
        i = Inst(sym, iv, usdt); self.insts[i.key] = i; return i

    def remove_inst(self, key):
        i = self.insts.get(key)
        if i is None: raise ValueError('unknown instrument')
        if i.eng is not None: raise ValueError(f'Stop {i.sym} and let its positions close before removing it.')
        if i.task: i.task.cancel(); i.task = None
        del self.insts[key]

    def set_size(self, key, usdt):
        i = self.insts[key]; usdt = float(usdt)
        if not 0 < usdt <= 1_000_000: raise ValueError('bad size')
        i.usdt = usdt
        if i.x: i.x.usdt = usdt

    def feeds(self): return {(i.sym, i.iv, 'futures', 'real') for i in self.insts.values() if i.eng is not None or i.wanted}

    # ── lifecycle ──
    async def enable(self, key, closed):
        i = self.insts[key]; d = self.d
        if i.eng is not None and i.eng.accepting: return
        f = await d['info'](i.sym)
        if i.eng is None:
            i.x = BinanceExchange(d, i.sym, i.usdt)
            cfg = Config(candle_sec=interval_sec(i.iv), tick=f['tick'], **self._engine_cfg_fields())
            i.eng = Engine(i.x, cfg, lambda e, i=i: self.log({**e, 'sym': i.sym, 'iv': i.iv}), history=list(closed or []), live=True, on_trade=lambda t, i=i: self.trade(t, i))
        i.eng.accepting = True; i.wanted = False; i.err = ''
        self.log({'ts': d['now'](), 'ev': 'ENGINE_ON', 'candle': i.eng.idx, 'sym': i.sym, 'iv': i.iv,
                  'msg': f"{i.sym} {i.iv} {self.cfg['indicator']}: orders {self.cfg['leadSec']:.0f}s before each close, ${i.usdt:.0f} per order"})
        if i.task is None: i.task = asyncio.create_task(self._worker(i))
        if self.timer is None: self.timer = asyncio.create_task(self._timer())

    async def disable(self, key):
        """Stop new orders for one instrument and cancel its pending ones. Its open positions keep being managed until they close."""
        i = self.insts.get(key)
        if i is None or i.eng is None: return
        i.wanted = False; i.eng.accepting = False
        await i.q.put(('cancel', None, None))
        self.log({'ts': self.d['now'](), 'ev': 'ENGINE_OFF', 'candle': i.eng.idx, 'sym': i.sym, 'iv': i.iv,
                  'msg': f'{i.sym} stopped: pending orders cancelled' + (f', {len(i.eng.pos)} open position(s) still managed' if i.eng.pos else '')})

    async def disable_all(self):
        for k in list(self.insts): await self.disable(k)

    async def stop(self):
        for i in self.insts.values():
            if i.task: i.task.cancel(); i.task = None
        if self.timer: self.timer.cancel(); self.timer = None

    def kline(self, e, k, closed):
        """Called by the terminal's feed for every kline message of every watched feed (sync, cheap)."""
        if e['type'] != 'real' or e['mkt'] != 'futures': return
        i = self.insts.get(f"{e['sym']}|{e['iv']}")
        if i is None or i.eng is None: return
        i.q.put_nowait(('kline', {'t': k['t'] / 1000, 'o': float(k['o']), 'h': float(k['h']), 'l': float(k['l']), 'c': float(k['c']), 'x': bool(k['x'])}, list(closed) if k['x'] else None))

    async def _timer(self):
        while True:
            await asyncio.sleep(0.5)
            for i in self.insts.values():
                if i.eng is not None and i.q.qsize() < 4: i.q.put_nowait(('time', None, None))

    async def _worker(self, i):
        while True:
            kind, a, b = await i.q.get()
            if i.eng is None: continue
            try:
                now = self.d['now']()
                if kind == 'kline': await i.eng.on_kline(a, now, b)
                elif kind == 'time': await i.eng.on_time(now)
                elif kind == 'cancel': await i.eng.cancel_all(now, 'engine stopped')
                if time.time() - i.last_poll >= 1.0 and i.q.qsize() < 5:
                    i.last_poll = time.time(); await i.x.poll()
                if not i.accepting and not i.eng.pos and not i.x.open_orders() and not i.eng.stuck:
                    i.eng = i.x = None; i.task = None; return     # fully wound down
                i.err = ''
            except Exception as e:
                i.err = str(e)[:200]; self.d['ev']('error', f'BRACKET {i.sym}: {e}')

    # ── logs ──
    def log(self, e):
        self.seq += 1; e = {**e, 'seq': self.seq, 'wall': time.strftime('%H:%M:%S')}
        self.logs.append(e); del self.logs[:-600]; self.evf.write(json.dumps(e) + '\n')
        msg = self.line(e)
        if msg: self.d['ev']('bracket', msg, sym=e.get('sym'))

    def trade(self, t, i):
        t = {**t, 'sym': i.sym, 'iv': i.iv}
        self.trades.append(t); del self.trades[:-500]
        w = csv.DictWriter(open(self.csvp, 'a', newline=''), fieldnames=list(t) + ['wall'])
        if self.csv_new: w.writeheader(); self.csv_new = False
        w.writerow({**t, 'wall': time.strftime('%Y-%m-%d %H:%M:%S')})

    @staticmethod
    def line(e):
        v, y = e['ev'], e.get('sym', '')
        if v == 'RANGE': return f"BRACKET {y} range {e['range']:.2f}: upper {e['upper']} / lower {e['lower']}"
        if v == 'ORDER_PLACED': return f"BRACKET {y} {e['side']} stop #{e['id']} placed @ {e['price']} qty {e['qty']}"
        if v == 'ORDER_FILLED': return f"BRACKET {y} {e['side']} #{e['id']} EXECUTED @ {e['price']} qty {e['qty']}"
        if v == 'ORDER_CANCELED': return f"BRACKET {y} #{e['id']} cancelled: {e['reason']}"
        if v == 'ORDER_KEPT': return f"BRACKET {y} {e['side']} #{e['id']} kept: {e['reason']}"
        if v == 'CANDLE_CLOSE': return f"BRACKET {y} candle closed, signal {e['signal']}"
        if v == 'TRADE_CLOSED': return (f"BRACKET {y} {e['side']} #{e['id']} CLOSED @ {e['exit']} ({e['exit_reason']}): made {e['pnl_usdt']:+.2f} USDT, "
                                        f"max possible {e['max_usdt']:+.2f} USDT at {e['max_price']}, left {e['left_usdt']:.2f}")
        if v in ('ENGINE_ON', 'ENGINE_OFF'): return 'BRACKET ' + e['msg']
        if v in ('ORDER_FAILED', 'CANCEL_FAILED', 'EXIT_FAILED', 'SKIPPED'): return f"BRACKET {y} {v.lower().replace('_', ' ')}: {e.get('reason') or e.get('msg', '')}"
        return None

    # ── view for the page ──
    def view(self, pxf=lambda sym, iv: None):
        out_i, orders, pos = [], [], []
        for i in self.insts.values():
            px = pxf(i.sym, i.iv); e = i.eng
            row = {'key': i.key, 'sym': i.sym, 'iv': i.iv, 'usdt': i.usdt, 'running': i.running, 'accepting': i.accepting, 'err': i.err, 'price': px,
                   'placed': e.placed if e else False, 'cycle': e.last_cycle if e else None, 'to_close': None, 'positions': 0, 'orders': 0}
            if e:
                cur = e.cur
                if cur: row['to_close'] = round(cur['t'] + e.cfg.candle_sec - self.d['now'](), 1)
                kept = e.kept
                for o in i.x.open_orders(): orders.append({**o, 'sym': i.sym, 'kept': o['id'] in kept})
                for p in e.positions_view(px): pos.append({**p, 'sym': i.sym})
                row.update(positions=len(e.pos), orders=len(i.x.open_orders()))
            out_i.append(row)
        t = self.trades
        tot = {'n': len(t), 'pnl_usdt': round(sum(x['pnl_usdt'] for x in t), 4), 'max_usdt': round(sum(x['max_usdt'] for x in t), 4),
               'left_usdt': round(sum(x['left_usdt'] for x in t), 4), 'wins': sum(1 for x in t if x['pnl_usdt'] > 0)}
        per = {}
        for x in t:
            r = per.setdefault(x['sym'], {'n': 0, 'pnl_usdt': 0.0, 'max_usdt': 0.0}); r['n'] += 1; r['pnl_usdt'] += x['pnl_usdt']; r['max_usdt'] += x['max_usdt']
        for r in out_i: r['totals'] = {k: round(v, 4) for k, v in per.get(r['sym'], {'n': 0, 'pnl_usdt': 0, 'max_usdt': 0}).items()}
        return {'cfg': self.cfg, 'indicators': INDICATORS, 'instruments': out_i, 'orders': orders, 'positions': pos, 'trades': t[-150:], 'totals': tot, 'logs': self.logs[-300:],
                'any_running': any(i.accepting for i in self.insts.values())}
