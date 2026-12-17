"""Live adapter for BookEngine on Binance USDT-M Futures Testnet."""
import asyncio, csv, json, re, time
from pathlib import Path
from .engine import BookEngine, BookConfig

DEFAULTS = {
    'levels': 4, 'targetP': 0.90, 'repriceSec': 5.0, 'deadlineSec': 20.0, 'sweep': True, 'slBuffer': 0.0,
    'exitCandle': 'real', 'trailTriggerPts': 4.0, 'trailGivebackPct': 0.40, 'tpPts': 0.0,
    'indicator': 'terminal', 'wickRatio': 0.5, 'wickTrend': 2, 'wickConfirm': 1,
    'trendMin': 3, 'trendPull': 3, 'trendResume': 2,
    'revBig': 5, 'revRun': 2, 'revPull': 2, 'revResume': 2,
    'sig': {'breakout': False, 'instant': False, 'trend': False, 'reversal': False, 'wick': True},
    'syncTerminal': True,
}
DEFAULT_INSTS = [{'symbol': 'XAUUSDT', 'interval': '5m', 'sizeUsdt': 200.0}]
SYM_OK = re.compile(r'^[A-Z0-9]{2,20}$')
IV_OK = re.compile(r'^\d+[smhdw]$')
UNITS = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400, 'w': 604800}


def interval_sec(iv):
    return int(iv[:-1]) * UNITS.get(iv[-1], 60)


async def _retry(fn, tries=3, delay=0.3):
    for n in range(tries):
        try:
            return await fn()
        except Exception:
            if n == tries - 1:
                raise
            await asyncio.sleep(delay)


class BinanceBookExchange:
    """Engine-facing testnet adapter for live order book, trade flow, LIMIT ladder, and MARKET exits."""

    def __init__(self, d, sym, usdt):
        self.d, self.sym, self.usdt = d, sym, usdt
        self.recs, self.n, self.on_fill = {}, 0, None

    async def book(self):
        return await _retry(lambda: self.d['pub']('/fapi/v1/depth', symbol=self.sym, limit=20))

    async def flow(self, side, horizon):
        trades = await _retry(lambda: self.d['pub']('/fapi/v1/aggTrades', symbol=self.sym, limit=500))
        return self.d['flow_mu'](trades, side, horizon)

    async def place(self, side, kind, price, qty, tag=''):
        d = self.d
        f = await d['info'](self.sym)
        px = f"{float(price):.{f['pdec']}f}"
        q = f"{float(qty):.{f['dec']}f}"
        o = await d['signed']('POST', '/fapi/v1/order', symbol=self.sym, side=side, type='LIMIT',
                              timeInForce='GTC', price=px, quantity=q, newOrderRespType='RESULT')
        self.n += 1
        r = {'id': self.n, 'ex_id': o['orderId'], 'side': side, 'kind': kind, 'price': float(px),
             'qty': float(q), 'tag': tag, 'ts': d['now'](), 'status': str(o.get('status') or 'NEW').upper(), 'done': False}
        self.recs[r['id']] = r
        await self._absorb(r, o)
        return {k: r[k] for k in ('id', 'side', 'kind', 'price', 'qty')}

    async def cancel(self, oid, reason=''):
        r = self.recs.get(oid)
        if r is None or r['done']:
            return False
        d = self.d
        try:
            await d['signed']('DELETE', '/fapi/v1/order', symbol=self.sym, orderId=r['ex_id'])
            r['done'] = True; r['status'] = 'CANCELED'
            return True
        except Exception:
            st = await d['signed']('GET', '/fapi/v1/order', symbol=self.sym, orderId=r['ex_id'])
            if await self._absorb(r, st):
                return False
            if str(st.get('status') or '').upper() in ('CANCELED', 'EXPIRED', 'REJECTED'):
                r['done'] = True; r['status'] = str(st.get('status')).upper()
                return True
            return False

    async def _absorb(self, r, st):
        s = str(st.get('status') or '').upper()
        if s != 'FILLED' or r['done']:
            return s == 'FILLED'
        r['done'] = True; r['status'] = 'FILLED'
        px = float(st.get('avgPrice') or 0) or r['price']
        qty = float(st.get('executedQty') or 0) or r['qty']
        if self.on_fill:
            self.on_fill({'id': r['id'], 'side': r['side'], 'kind': r['kind'], 'qty': qty, 'fill_px': px, 'fill_ts': self.d['now']()})
        return True

    async def market(self, side, qty, tag=''):
        d = self.d
        f = await d['info'](self.sym)
        kw = {'reduceOnly': 'true'} if tag.startswith('exit:') else {}
        o = await d['signed']('POST', '/fapi/v1/order', symbol=self.sym, side=side, type='MARKET',
                              quantity=f"{float(qty):.{f['dec']}f}", newOrderRespType='RESULT', **kw)
        px = float(o.get('avgPrice') or 0)
        if not px:
            try:
                px = float((await d['signed']('GET', '/fapi/v1/order', symbol=self.sym, orderId=o['orderId'])).get('avgPrice') or 0)
            except Exception:
                px = 0.0
        return px or None

    async def poll(self):
        for r in [r for r in self.recs.values() if not r['done']]:
            try:
                st = await self.d['signed']('GET', '/fapi/v1/order', symbol=self.sym, orderId=r['ex_id'])
                if not await self._absorb(r, st) and str(st.get('status') or '').upper() in ('CANCELED', 'EXPIRED', 'REJECTED'):
                    r['done'] = True; r['status'] = str(st.get('status')).upper()
            except Exception:
                pass
        for k in [k for k, r in self.recs.items() if r['done'] and time.time() - r['ts'] > 3600]:
            del self.recs[k]

    def open_orders(self):
        return [{k: r[k] for k in ('id', 'side', 'kind', 'price', 'qty', 'status')} for r in self.recs.values() if not r['done']]


class Inst:
    def __init__(self, sym, iv, usdt):
        self.sym, self.iv, self.usdt = sym, iv, float(usdt)
        self.eng = self.x = None
        self.wanted = False
        self.err = ''
        self.q = asyncio.Queue()
        self.task = None
        self.last_poll = 0.0

    key = property(lambda s: f'{s.sym}|{s.iv}')
    running = property(lambda s: s.eng is not None)
    accepting = property(lambda s: s.eng is not None and s.eng.accepting)


class BookLive:
    """Runs one BookEngine per instrument on Binance Futures Testnet."""

    def __init__(self, d):
        self.d = d
        self.cfg = {**DEFAULTS, 'sig': dict(DEFAULTS['sig'])}
        self.insts = {}
        self.trades = []
        self.timer = None
        self.logs = []
        self.seq = 0
        self.dir = Path(d['root']) / 'logs'
        self.dir.mkdir(exist_ok=True)
        self.evf = open(self.dir / 'book_events.jsonl', 'a', buffering=1)
        self.csvp = self.dir / 'book_trades.csv'
        self.csv_new = not self.csvp.exists()
        self.add_inst(**DEFAULT_INSTS[0])

    def saved(self):
        return {**self.cfg, 'instruments': [{'symbol': i.sym, 'interval': i.iv, 'sizeUsdt': i.usdt} for i in self.insts.values()]}

    def load(self, o):
        o = o or {}
        for k in DEFAULTS:
            if k in o:
                self.cfg[k] = dict(o[k]) if isinstance(DEFAULTS[k], dict) else o[k]
        lst = o.get('instruments')
        if lst:
            self.insts.clear()
            for i in lst:
                try:
                    self.add_inst(i['symbol'], i['interval'], i['sizeUsdt'])
                except Exception:
                    pass

    def update(self, b):
        c = {**self.cfg, 'sig': dict(self.cfg['sig'])}
        for k, typ in (('levels', int), ('targetP', float), ('repriceSec', float), ('deadlineSec', float), ('sweep', bool),
                       ('slBuffer', float), ('exitCandle', str), ('trailTriggerPts', float), ('trailGivebackPct', float), ('tpPts', float),
                       ('wickRatio', float), ('wickTrend', int), ('wickConfirm', int),
                       ('trendMin', int), ('trendPull', int), ('trendResume', int),
                       ('revBig', int), ('revRun', int), ('revPull', int), ('revResume', int), ('syncTerminal', bool)):
            if k in b:
                c[k] = bool(b[k]) if typ is bool else typ(b[k])
        if c['exitCandle'] not in ('real', 'ha'):
            raise ValueError('bad exitCandle')
        if isinstance(b.get('sig'), dict):
            for sk, sv in b['sig'].items():
                if sk in c['sig']:
                    c['sig'][sk] = bool(sv)
        if not (1 <= c['levels'] <= 8 and 0.5 <= c['targetP'] <= 0.99 and c['repriceSec'] >= 1 and c['deadlineSec'] >= c['repriceSec']
                and 0 <= c['trailGivebackPct'] <= 0.95 and c['trailTriggerPts'] >= 0 and c['tpPts'] >= 0):
            raise ValueError('bad number')
        self.cfg = c
        for i in self.insts.values():
            if i.eng:
                i.eng.cfg.__dict__.update(self._engine_cfg_fields(i.usdt, i.eng.cfg))
        return c

    def _engine_cfg_fields(self, usdt, prev=None):
        c = self.cfg
        return dict(
            size_usdt=usdt, levels=c['levels'], target_p=c['targetP'], reprice_sec=c['repriceSec'],
            deadline_sec=c['deadlineSec'], sweep=c['sweep'], sl_buffer=c['slBuffer'],
            exit_candle=c['exitCandle'], trail_trigger_pts=c['trailTriggerPts'],
            trail_giveback_pct=c['trailGivebackPct'], tp_pts=c['tpPts'], indicator='terminal',
            wick_ratio=c['wickRatio'], wick_trend=c['wickTrend'], wick_confirm=c['wickConfirm'],
            trend_min=c['trendMin'], trend_pull=c['trendPull'], trend_resume=c['trendResume'],
            rev_big=c['revBig'], rev_run=c['revRun'], rev_pull=c['revPull'], rev_resume=c['revResume'],
            sig=dict(c['sig']),
        )

    def sync_from_terminal(self, s, watch_items=None, force=False):
        if not force and not self.cfg.get('syncTerminal', True):
            return
        wc, tc, rc = s.get('wickCfg') or {}, s.get('trendCfg') or {}, s.get('revCfg') or {}
        if float(wc.get('ratio') or 0) > 0: self.cfg['wickRatio'] = float(wc['ratio'])
        if int(wc.get('trend') or 0) >= 1: self.cfg['wickTrend'] = int(wc['trend'])
        if int(wc.get('confirm') or 0) >= 1: self.cfg['wickConfirm'] = int(wc['confirm'])
        for a, b in (('min', 'trendMin'), ('pull', 'trendPull'), ('resume', 'trendResume')):
            if int(tc.get(a) or 0) >= 1: self.cfg[b] = int(tc[a])
        for a, b in (('big', 'revBig'), ('run', 'revRun'), ('pull', 'revPull'), ('resume', 'revResume')):
            if int(rc.get(a) or 0) >= 1: self.cfg[b] = int(rc[a])
        sg = s.get('sig') or {}
        for k in self.cfg['sig']:
            if k in sg:
                self.cfg['sig'][k] = bool(sg[k])
        if watch_items:
            sizes = {i.sym: i.usdt for i in self.insts.values()}
            running = {i.sym: i for i in self.insts.values() if i.eng is not None}
            default_sz = float(s.get('sizeUsdt') or 200)
            new_insts = {i.key: i for i in running.values()}
            seen = set(running)
            for w in watch_items:
                sym = str(w.get('symbol') or '').strip().upper()
                iv = str(w.get('interval') or '5m').strip().lower()
                if not sym or sym in seen or not SYM_OK.match(sym) or not IV_OK.match(iv):
                    continue
                seen.add(sym)
                inst = Inst(sym, iv, sizes.get(sym, default_sz))
                new_insts[inst.key] = inst
                if len(new_insts) >= 20:
                    break
            if new_insts:
                self.insts = new_insts
        for i in self.insts.values():
            if i.eng:
                i.eng.cfg.__dict__.update(self._engine_cfg_fields(i.usdt))

    def add_inst(self, symbol, interval, sizeUsdt):
        sym, iv, usdt = str(symbol).strip().upper(), str(interval).strip().lower(), float(sizeUsdt)
        if not SYM_OK.match(sym) or not IV_OK.match(iv) or not 0 < usdt <= 1_000_000:
            raise ValueError('bad symbol, interval or size')
        if any(i.sym == sym for i in self.insts.values()):
            raise ValueError(f'{sym} is already in the list')
        if len(self.insts) >= 20:
            raise ValueError('at most 20 instruments')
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
        if i.eng: i.eng.cfg.size_usdt = usdt

    def feeds(self):
        return {(i.sym, i.iv, 'futures', 'real') for i in self.insts.values() if i.eng is not None or i.wanted}

    async def enable(self, key, closed):
        i = self.insts[key]; d = self.d
        if i.eng is not None and i.eng.accepting:
            return
        f = await d['info'](i.sym)
        if i.eng is None:
            i.x = BinanceBookExchange(d, i.sym, i.usdt)
            cfg = BookConfig(candle_sec=interval_sec(i.iv), tick=f['tick'], step=f['step'], pdec=f['pdec'],
                             dec=f['dec'], min_qty=f['min'], min_notional=f['notional'],
                             **self._engine_cfg_fields(i.usdt))
            i.eng = BookEngine(i.x, cfg, lambda e, i=i: self.log({**e, 'sym': i.sym, 'iv': i.iv}),
                               history=list(closed or []), live=True, on_trade=lambda t, i=i: self.trade(t, i))
        i.eng.accepting = True; i.wanted = False; i.err = ''
        self.log({'ts': d['now'](), 'ev': 'ENGINE_ON', 'candle': i.eng.idx, 'sym': i.sym, 'iv': i.iv,
                  'msg': f'{i.sym} {i.iv} book ladder: {self.cfg["levels"]} levels, ${i.usdt:.0f} per order'})
        if i.task is None: i.task = asyncio.create_task(self._worker(i))
        if self.timer is None: self.timer = asyncio.create_task(self._timer())

    async def disable(self, key):
        i = self.insts.get(key)
        if i is None or i.eng is None: return
        i.wanted = False; i.eng.accepting = False
        await i.q.put(('cancel', None, None))
        self.log({'ts': self.d['now'](), 'ev': 'ENGINE_OFF', 'candle': i.eng.idx, 'sym': i.sym, 'iv': i.iv,
                  'msg': f'{i.sym} stopped: pending orders cancelled'})

    async def disable_all(self):
        for k in list(self.insts):
            await self.disable(k)

    async def stop(self):
        for i in self.insts.values():
            if i.task: i.task.cancel(); i.task = None
        if self.timer: self.timer.cancel(); self.timer = None

    def kline(self, e, k, closed):
        if e['type'] != 'real' or e['mkt'] != 'futures': return
        i = self.insts.get(f"{e['sym']}|{e['iv']}")
        if i is None or i.eng is None: return
        i.q.put_nowait(('kline', {'t': k['t'] / 1000, 'o': float(k['o']), 'h': float(k['h']), 'l': float(k['l']), 'c': float(k['c']), 'x': bool(k['x'])}, list(closed) if k['x'] else None))

    async def _timer(self):
        while True:
            await asyncio.sleep(0.5)
            for i in self.insts.values():
                if i.eng is not None and i.q.qsize() < 4:
                    i.q.put_nowait(('time', None, None))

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
                if not i.accepting and not i.eng.pos and not i.x.open_orders() and not i.eng.entry:
                    i.eng = i.x = None; i.task = None; return
                i.err = ''
            except Exception as e:
                i.err = str(e)[:200]; self.d['ev']('error', f'BOOK {i.sym}: {e}')

    def log(self, e):
        self.seq += 1; e = {**e, 'seq': self.seq, 'wall': time.strftime('%H:%M:%S')}
        self.logs.append(e); del self.logs[:-600]; self.evf.write(json.dumps(e) + '\n')
        msg = self.line(e)
        if msg: self.d['ev']('book', msg, sym=e.get('sym'))

    def trade(self, t, i):
        t = {**t, 'sym': i.sym, 'iv': i.iv}
        self.trades.append(t); del self.trades[:-500]
        w = csv.DictWriter(open(self.csvp, 'a', newline=''), fieldnames=list(t) + ['wall'])
        if self.csv_new: w.writeheader(); self.csv_new = False
        w.writerow({**t, 'wall': time.strftime('%Y-%m-%d %H:%M:%S')})

    @staticmethod
    def line(e):
        v, y = e['ev'], e.get('sym', '')
        if v == 'SIGNAL_ENTRY': return f"BOOK {y} {e['side']} signal @ {e['signal_px']}, SL {e['sl']}"
        if v == 'ORDER_PLACED': return f"BOOK {y} {e['side']} #{e['id']} limit @ {e['price']} qty {e['qty']}"
        if v == 'ORDER_FILLED': return f"BOOK {y} {e['side']} #{e['id']} EXECUTED @ {e['price']} qty {e['qty']}"
        if v == 'ORDER_CANCELED': return f"BOOK {y} #{e['id']} cancelled: {e['reason']}"
        if v == 'TRADE_CLOSED': return f"BOOK {y} {e['side']} CLOSED @ {e['exit']} ({e['exit_reason']}): {e['pnl_usdt']:+.2f} USDT"
        if v in ('ENGINE_ON', 'ENGINE_OFF'): return 'BOOK ' + e['msg']
        return None

    def view(self, pxf=lambda sym, iv: None):
        out_i, orders, pos = [], [], []
        for i in self.insts.values():
            px = pxf(i.sym, i.iv); e = i.eng
            row = {'key': i.key, 'sym': i.sym, 'iv': i.iv, 'usdt': i.usdt, 'running': i.running, 'accepting': i.accepting,
                   'err': i.err, 'price': px, 'positions': 0, 'orders': 0}
            if e:
                for o in i.x.open_orders():
                    orders.append({**o, 'sym': i.sym})
                if e.pos:
                    p = e.pos; d = 1 if p['side'] == 'BUY' else -1; px_ = px or p['avg']
                    pos.append({**p, 'sym': i.sym, 'now_pts': round((px_ - p['avg']) * d, 4)})
                row.update(positions=1 if e.pos else 0, orders=len(i.x.open_orders()))
            out_i.append(row)
        t = self.trades
        tot = {'n': len(t), 'pnl_usdt': round(sum(x['pnl_usdt'] for x in t), 4), 'wins': sum(1 for x in t if x['pnl_usdt'] > 0)}
        return {'cfg': self.cfg, 'instruments': out_i, 'orders': orders, 'positions': pos,
                'trades': t[-150:], 'totals': tot, 'logs': self.logs[-300:],
                'any_running': any(i.accepting for i in self.insts.values())}
