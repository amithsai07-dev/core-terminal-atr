#!/usr/bin/env python3
"""Core Terminal backend: serves web/, feeds, execution and the HTTP API (Binance USDT-M Futures testnet)."""
import asyncio, hashlib, hmac, json, math, os, re, sys, time
from pathlib import Path
from urllib.parse import urlencode, urlparse
import aiohttp
from aiohttp import web
from trades import build_trips, reason_of
from indicators import to_ha, run_breakout, run_instant, run_trend, run_reversal, run_wick
from exits import Exits
from book import Recorder
from bracket.live import Bracket           # ATR bracket engine (the new execution engine); the signal engine below is the previous one
from book_engine.live import BookLive    # Order-book multi-level ladder engine

ROOT = Path(__file__).parent
f = next((p for p in (ROOT / '.env', ROOT / 'env.txt') if p.exists()), ROOT / '.env')
if f.exists():
    for l in f.read_text().splitlines():
        if '=' in l and not l.strip().startswith('#'):
            k, v = l.split('=', 1); os.environ.setdefault(k.strip(), v.strip().strip('"\''))
C = {'watch': [{'symbol': 'BTCUSDT', 'interval': '5m'}], 'candles': 'ha', 'sizeUsdt': 200, 'port': 8001,
     'testnet': 'https://testnet.binancefuture.com', **json.loads((ROOT / 'config.json').read_text())}
host = urlparse(C['testnet']).hostname or ''
if not ('testnet' in host or 'demo' in host): sys.exit('Refusing to start: "testnet" in config.json must be a testnet/demo host.')

# settings: all indicators and auto-trading start OFF; the page pushes its indicator switches here
S = {'engine': 'signal', 'bracket': {}, 'armed': False, 'sizeUsdt': C['sizeUsdt'], 'candles': C['candles'],
     'sig': {k: False for k in ('breakout', 'instant', 'trend', 'reversal', 'wick', 'sltp')},   # 'sltp' = the SL / TP indicator: arms the exit engine after an entry
     'exitCfg': {'minTrend': 1, 'priceFeed': 'chart'},
     'trendCfg': {'min': 3, 'pull': 3, 'resume': 2}, 'revCfg': {'big': 5, 'run': 2, 'pull': 2, 'resume': 2},
     'wickCfg': {'ratio': 1.0, 'trend': 1, 'confirm': 1},
     'exec': {'mode': 'market', 'target': 0.9, 'horizon': 5.0, 'deadline': 20.0, 'levels': 4, 'sweep': True},
     'pinnedWatch': []}
SF = ROOT / 'state.json'
try:
    o = json.loads(SF.read_text())
    for k in ('sizeUsdt', 'candles'): S[k] = o.get(k) or S[k]
    for k in ('sig', 'trendCfg', 'revCfg', 'wickCfg', 'exec', 'exitCfg'): S[k].update({a: v for a, v in o.get(k, {}).items() if a in S[k]})
    if isinstance(o.get('pinnedWatch'), list): S['pinnedWatch'] = [w for w in o['pinnedWatch'] if isinstance(w, dict) and 'symbol' in w and 'interval' in w]
except Exception: pass
def save(): SF.write_text(json.dumps({**S, 'armed': False, 'engine': 'signal', 'bracket': BR.saved(), 'book': BK.saved()}, indent=1))   # auto-trading and engines always start OFF

LOG, CLIENTS = [], set()
def ev(kind, msg, **x):
    e = {'ts': int(time.time() * 1000), 'type': kind, 'msg': msg, **x}; LOG.append(e); del LOG[:-300]
    for q in CLIENTS: q.put_nowait(e)
    print(time.strftime('%H:%M:%S'), kind.upper(), msg, flush=True)

SESSION = None; OFF = 0; INFO = None
async def sync_time():
    global OFF
    async with SESSION.get(C['testnet'] + '/fapi/v1/time') as r: OFF = (await r.json())['serverTime'] - int(time.time() * 1000)
async def time_loop():
    while True:                                          # the PC clock drifts: re-sync every 5 minutes or signed requests start failing with -1021
        await asyncio.sleep(300)
        try: await sync_time()
        except Exception as x: ev('error', f'testnet time re-sync failed: {x}')
async def signed(method, path, **p):
    key, sec = os.getenv('BINANCE_TESTNET_API_KEY'), os.getenv('BINANCE_TESTNET_API_SECRET')
    if not key or not sec: raise RuntimeError('API credentials missing: paste them in Execution > API credentials')
    q = urlencode({**p, 'timestamp': int(time.time() * 1000) + OFF, 'recvWindow': 5000})
    sig = hmac.new(sec.encode(), q.encode(), hashlib.sha256).hexdigest()
    async with SESSION.request(method, f"{C['testnet']}{path}?{q}&signature={sig}", headers={'X-MBX-APIKEY': key}) as r:
        j = await r.json(content_type=None)
        if r.status != 200: raise RuntimeError(f"{j.get('code', r.status)} {j.get('msg', '')}")
        return j

async def info(sym):
    global INFO
    if INFO is None:
        async with SESSION.get(C['testnet'] + '/fapi/v1/exchangeInfo') as r: j = await r.json(content_type=None)
        INFO = {}
        for s in j['symbols']:
            fl = {x['filterType']: x for x in s['filters']}; L = fl.get('MARKET_LOT_SIZE') or fl['LOT_SIZE']
            INFO[s['symbol']] = {'step': float(L['stepSize']), 'min': float(L['minQty']),
                                 'dec': len(L['stepSize'].split('.')[1].rstrip('0')) if '.' in L['stepSize'] else 0,
                                 'notional': float((fl.get('MIN_NOTIONAL') or {}).get('notional', 5)),
                                 'tick': float(fl['PRICE_FILTER']['tickSize']),
                                 'pdec': len(fl['PRICE_FILTER']['tickSize'].split('.')[1].rstrip('0')) if '.' in fl['PRICE_FILTER']['tickSize'] else 0}
    if sym not in INFO: raise RuntimeError(sym + ' is not on the testnet')
    return INFO[sym]

def qty_for(f, px, usd):
    q = math.floor(usd / px / f['step'] + 1e-9) * f['step']
    if q * px < f['notional'] * 1.01: q = math.ceil(f['notional'] * 1.02 / px / f['step']) * f['step']  # below exchange minimum: raise
    return f"{max(q, f['min']):.{f['dec']}f}"

async def trade_market(sym, src, side, px, bar=None, iv=None, mkt=None, typ=None):
    try:
        q = qty_for(await info(sym), px, S['sizeUsdt'])
        o = await signed('POST', '/fapi/v1/order', symbol=sym, side=side, type='MARKET', quantity=q, newOrderRespType='RESULT')
        ev('order', f"{side} {q} {sym} MARKET ({src}) -> {o.get('status')}, avg {o.get('avgPrice')}", sym=sym)
    except Exception as x: ev('error', f'ORDER FAILED {side} {sym}: {x}', sym=sym); return
    await arm_exits(sym, side, bar, iv, mkt, typ)               # separate from the order: a failure here must not look like a failed order


# ── smart limit engine ──────────────────────────────────────────────────────────────────────────
# After a signal: read the live testnet book, estimate each price level's fill probability, place a probability-weighted
# ladder of limit orders (total size = one order, so nothing can over-fill), re-ladder around the new book when the price
# runs away or the round times out, and sweep any remainder at the deadline so the signal is always executed.
STATS = {'orders': 0, 'qty': 0.0, 'limit': 0.0, 'swept': 0.0}
async def pub(path, **p):
    async with SESSION.get(C['testnet'] + path, params=p) as r: return await r.json(content_type=None)

def flow_mu(trades, side, horizon):
    """Expected volume of AGGRESSOR flow that can hit our side within the horizon (sell-aggressors for a BUY, m==True)."""
    if not isinstance(trades, list) or len(trades) < 2: return 0.0
    vol = sum(float(x['q']) for x in trades if x['m'] == (side == 'BUY'))
    return vol / max((trades[-1]['T'] - trades[0]['T']) / 1000, 10) * horizon

def ladder(side, book, f, total, mu, X):
    """Return (legs, info). leg = {price, qty, p}. P(fill within horizon) = exp(-(queue ahead + our size) / mu), mu = expected flow."""
    bids = [(float(p), float(q)) for p, q in book['bids']]; asks = [(float(p), float(q)) for p, q in book['asks']]
    buy = side == 'BUY'; b0, a0, tick = bids[0][0], asks[0][0], f['tick']
    cross = a0 if buy else b0                                  # marketable limit at the touch: fills now, pays the spread
    inside = a0 - b0 > tick * 1.5                               # room to step in front of the queue
    first = (b0 + tick if inside else b0) if buy else (a0 - tick if inside else a0)
    prices = [round(first - j * tick if buy else first + j * tick, f['pdec']) for j in range(X['levels'])]
    own = bids if buy else asks
    ahead = lambda p: sum(q for pp, q in own if (pp > p + tick / 2 if buy else pp < p - tick / 2) or abs(pp - p) < tick / 2)
    est = total / len(prices)
    P = [math.exp(-(ahead(p) + est) / mu) if mu > 0 else 0.0 for p in prices]
    sw = sum(P); w = [x / sw for x in P] if sw > 1e-9 else [1 / len(P)] * len(P)
    ep = sum(a * b for a, b in zip(w, P))                       # expected passive fill fraction
    c = min(1.0, max(0.0, (X['target'] - ep) / (1 - ep))) if ep < 1 else 0.0   # cross share needed to reach the target
    legs = [{'price': cross, 'qty': c * total, 'p': 1.0}] + [{'price': p, 'qty': (1 - c) * total * wk, 'p': pk} for p, wk, pk in zip(prices, w, P)]
    ok = lambda l: l['qty'] >= f['min'] and l['qty'] * l['price'] >= f['notional'] * 1.01
    for l in legs: l['qty'] = math.floor(l['qty'] / f['step'] + 1e-9) * f['step']
    good = [l for l in legs if ok(l)]
    if not good:                                                # too small to split: one order at the cheapest level that reaches the target
        l = next((l for l in legs[1:] if l['p'] >= X['target']), legs[0]); good = [l]
    top = max(good, key=lambda l: l['p'] if l is not legs[0] else 2)
    top['qty'] += total - sum(l['qty'] for l in good)           # rounding dust and dropped tiny legs go to the likeliest leg
    for l in good: l['qty'] = round(l['qty'], f['dec'])
    return good, {'mu': mu, 'passive_p': round(ep, 3), 'cross': round(c, 3), 'bid': b0, 'ask': a0}

async def limit_exec(sym, src, side, px, bar=None, iv=None, mkt=None, typ=None):
    X = dict(S['exec']); t0 = time.time(); filled = cost = swept = 0.0; dead = 0
    try:
        f = await info(sym); total = float(qty_for(f, px, S['sizeUsdt'])); STATS['orders'] += 1; STATS['qty'] += total
        fmt = lambda v, d: f'{v:.{d}f}'
        while True:
            rem = total - filled; left = X['deadline'] - (time.time() - t0)
            if rem < f['min'] * 0.999 or left <= 0.5: break
            h = min(X['horizon'], left)
            book, trades = await asyncio.gather(pub('/fapi/v1/depth', symbol=sym, limit=20), pub('/fapi/v1/aggTrades', symbol=sym, limit=500))
            legs, d = ladder(side, book, f, rem, flow_mu(trades, side, h), X)
            res = await asyncio.gather(*[signed('POST', '/fapi/v1/order', symbol=sym, side=side, type='LIMIT', timeInForce='GTC', price=fmt(l['price'], f['pdec']),
                                                quantity=fmt(l['qty'], f['dec']), newOrderRespType='RESULT') for l in legs], return_exceptions=True)
            live = [(l, r['orderId']) for l, r in zip(legs, res) if isinstance(r, dict)]
            for r in res:
                if isinstance(r, Exception): ev('error', f'{sym} limit leg rejected: {r}', sym=sym)
            if not live:                                        # every leg was rejected (margin, filters...): do not hammer the API, go to the sweep after 3 tries
                dead += 1
                if dead >= 3: break
                await asyncio.sleep(1.0); continue
            ev('plan', f"{side} {sym} ladder " + ' '.join(f"{l['qty']}@{l['price']}(p{l['p']:.2f})" for l in legs) + f" | passive fill est {d['passive_p']}, cross share {d['cross']}", sym=sym)
            end = time.time() + h; nxt = time.time() + 1.5
            while live and time.time() < end:
                await asyncio.sleep(0.5)
                st = await asyncio.gather(*[signed('GET', '/fapi/v1/order', symbol=sym, orderId=i) for _, i in live], return_exceptions=True)
                if all(isinstance(o, dict) and o['status'] == 'FILLED' for o in st): break
                if time.time() > nxt:                           # price ran away from the ladder: stop waiting and re-ladder around the new book
                    nxt = time.time() + 1.5; nb = await pub('/fapi/v1/depth', symbol=sym, limit=5)
                    nb0, na0 = float(nb['bids'][0][0]), float(nb['asks'][0][0])
                    if (side == 'BUY' and nb0 > d['bid'] + 2 * f['tick']) or (side == 'SELL' and na0 < d['ask'] - 2 * f['tick']): break
            for _, i in live:                                   # cancel what is left, then read the final fill of every leg
                try: await signed('DELETE', '/fapi/v1/order', symbol=sym, orderId=i)
                except Exception: pass
            for _, i in live:
                o = await signed('GET', '/fapi/v1/order', symbol=sym, orderId=i)
                filled += float(o['executedQty']); cost += float(o.get('cumQuote') or 0)
        rem = math.floor((total - filled) / f['step'] + 1e-9) * f['step']
        if rem >= f['min'] and X['sweep']:                      # deadline: guarantee execution
            o = await signed('POST', '/fapi/v1/order', symbol=sym, side=side, type='MARKET', quantity=fmt(rem, f['dec']), newOrderRespType='RESULT')
            swept = float(o['executedQty']); cost += float(o.get('cumQuote') or 0) or swept * float(o.get('avgPrice') or px); filled += swept
        STATS['limit'] += filled - swept; STATS['swept'] += swept
        avg = cost / filled if filled else 0
        ev('order', f"{side} {sym} SMART LIMIT ({src}): {filled:.{f['dec']}f}/{total:.{f['dec']}f} filled, avg {avg:.{f['pdec']}f} vs signal {px}, "
                    f"limit {100 * (filled - swept) / total:.0f}% / swept {100 * swept / total:.0f}% in {time.time() - t0:.1f}s", sym=sym)
    except Exception as x: ev('error', f'LIMIT EXEC FAILED {side} {sym}: {x}', sym=sym)
    finally:
        if filled > 0:                                  # arm even if the ladder threw half-way: a partly filled position must never be left without its stop
            try: await arm_exits(sym, side, bar, iv, mkt, typ)
            except Exception as x: ev('error', f'{sym}: arming exits failed: {x}', sym=sym)

async def trade(sym, src, side, px, bar=None, iv=None, mkt=None, typ=None):
    await (limit_exec if S['exec']['mode'] == 'limit' else trade_market)(sym, src, side, px, bar, iv, mkt, typ)

# signal engine: only a candle that just CLOSED, only enabled indicators, each signal fires once
E, DONE = {}, set()
def base_of(e): return to_ha(e['raw']) if e['type'] == 'ha' else e['raw']    # the candles as the chart window shows them
def recheck():
    for e in list(E.values()):
        if e['raw']: EX.check(e, base_of(e))
def evaluate(e):
    base = base_of(e); last = len(base) - 1; sg = S['sig']; out = []
    EX.check(e, base)                                         # exit rule first: a TP / SL on this candle goes out before any new entry
    if sg['breakout']: out += [('breakout', i, s) for i, s in run_breakout(base)]
    if sg['instant']: out += [('instant', i, s) for i, s in run_instant(base)]
    if sg['trend']: out += [('trend', i, s) for i, s in run_trend(base, S['trendCfg'])]
    if sg['reversal']: out += [('reversal', i, s) for i, s in run_reversal(base, S['revCfg'])]
    if sg['wick']: out += [('wick', i, s) for i, s in run_wick(base, S['wickCfg'])]
    for src, i, side in out:
        key = (e['sym'], e['iv'], e['mkt'], e['type'], src, side, base[i]['t'])
        if i != last or key in DONE: continue
        DONE.add(key); px = e['raw'][last]['c']
        e['sig'] = {'src': src, 'type': side, 'px': px, 'ts': int(time.time() * 1000)}
        if len(DONE) > 5000:                                  # forget old candles so the set cannot grow for ever
            cut = time.time() * 1000 - 7 * 864e5; DONE.difference_update({k for k in DONE if k[-1] < cut})
        ev('signal', f"{e['sym']} {e['iv']} {e['mkt']} {e['type'].upper()} {src.upper()} {side} @ {px}", sym=e['sym'])
        if S['engine'] != 'signal': ev('skip', f"{e['sym']} {src} {side}: the ATR bracket engine is selected, the signal engine sends no order")
        elif S['armed']: asyncio.create_task(trade(e['sym'], src, side, px, base[i], e['iv'], e['mkt'], e['type']))
        else: ev('skip', f"{e['sym']} {src} {side}: auto-trading is OFF, no order sent")

BOOKS = Recorder(ROOT / 'books.db', ev, hours=C.get('bookHours', 6))
async def book_get(req):
    """Recorded order book. ?from=&to= lists the snapshot times in that range, ?t= returns one snapshot."""
    try:
        q = req.query; sym = q['symbol'].upper(); mkt = 'futures' if q.get('market') == 'futures' else 'spot'
        if 't' in q: return web.json_response(BOOKS.at(sym, mkt, int(q['t'])) or {})
        return web.json_response({'times': BOOKS.times(sym, mkt, int(q['from']), int(q['to'])), 'hours': BOOKS.hours})
    except (KeyError, ValueError): return web.json_response({'error': 'bad request'}, status=400)

URLS = {'futures': ('https://fapi.binance.com/fapi/v1', ['wss://fstream.binance.com/public/ws', 'wss://fstream.binance.com/ws']),
        'spot': ('https://api.binance.com/api/v3', ['wss://stream.binance.com:9443/ws', 'wss://data-stream.binance.vision/ws'])}
W = {}
def _on_kline_bar(e, k):
    e['px'] = float(k['c'])
    if not k['x']: BR.kline(e, k, None); BK.kline(e, k, None); return   # engines also read the forming candle; the signal engine acts on candle CLOSE only
    c = {'t': k['t'], 'o': float(k['o']), 'h': float(k['h']), 'l': float(k['l']), 'c': float(k['c'])}
    if e['raw'] and e['raw'][-1]['t'] == c['t']: e['raw'][-1] = c
    else: e['raw'].append(c)
    del e['raw'][:-1500]
    BR.kline(e, k, e['raw'])
    BK.kline(e, k, e['raw'])
    evaluate(e)

async def _sync_rest(rest, sym, iv, e):
    async with SESSION.get(f'{rest}/klines', params={'symbol': sym, 'interval': iv, 'limit': 3}) as r: rows = await r.json(content_type=None)
    if not isinstance(rows, list): return
    now = time.time() * 1000 + OFF
    last_t = e['raw'][-1]['t'] if e['raw'] else 0
    for row in rows:
        closed = row[6] < now
        if closed and row[0] <= last_t: continue
        _on_kline_bar(e, {'t': row[0], 'o': row[1], 'h': row[2], 'l': row[3], 'c': row[4], 'x': closed})
        if closed: last_t = row[0]

async def watch(sym, iv, mkt, typ):
    e = E[(sym, iv, mkt, typ)] = {'sym': sym, 'iv': iv, 'mkt': mkt, 'type': typ, 'raw': [], 'px': 0, 'sig': None}
    rest, wss = URLS[mkt]; n = 0; silent_logged = False
    while True:
        try:
            async with SESSION.get(f'{rest}/klines', params={'symbol': sym, 'interval': iv, 'limit': 1000}) as r: rows = await r.json(content_type=None)
            if not isinstance(rows, list): raise RuntimeError(str(rows.get('msg', rows)))
            now = time.time() * 1000 + OFF   # history never trades
            e['raw'] = [{'t': k[0], 'o': float(k[1]), 'h': float(k[2]), 'l': float(k[3]), 'c': float(k[4])} for k in rows if k[6] < now]
            if e['raw']: EX.check(e, base_of(e))             # a TP / SL that formed while the feed was down still goes out (never a new entry)
            async with SESSION.ws_connect(f'{wss[n % len(wss)]}/{sym.lower()}@kline_{iv}', heartbeat=20) as ws:
                ev('feed', f'{sym} {iv} {mkt} {typ} stream live')
                while True:
                    m = await asyncio.wait_for(ws.receive(), timeout=6)
                    if m.type != aiohttp.WSMsgType.TEXT: break
                    d = json.loads(m.data)
                    k = d.get('k') or (d.get('data') or {}).get('k')
                    if not k: continue
                    silent_logged = False
                    _on_kline_bar(e, k)
        except asyncio.CancelledError: raise
        except TimeoutError:
            if not silent_logged:
                ev('feed', f'{sym} {iv} {mkt} {typ} WS silent, polling REST every 1.5s'); silent_logged = True
            for _ in range(40):                      # poll REST cleanly for 60s before trying WS again
                try: await _sync_rest(rest, sym, iv, e)
                except Exception as x: ev('error', f'{sym} {iv} {mkt} REST: {x}'); break
                await asyncio.sleep(1.5)
        except Exception as x:
            ev('error', f'{sym} {iv} {mkt} feed: {x or type(x).__name__}')
            for _ in range(3):
                try: await _sync_rest(rest, sym, iv, e)
                except Exception: pass
                await asyncio.sleep(2)
        n += 1

LASTW = []
def _watch_tuple(w):
    sym, iv = str(w.get('symbol', '')).upper(), str(w.get('interval', ''))
    if not (re.fullmatch(r'[A-Z0-9]{3,20}', sym) and re.fullmatch(r'\d+[smhdwM]', iv)): return None
    return (sym, iv, 'futures', 'real' if w.get('type') == 'real' else 'ha')

def reconcile(items):
    """Make the live feeds match the terminal's windows + pinned background feeds: start new feeds, stop removed ones."""
    global LASTW; LASTW = items
    want = {t for w in (list(items) + list(S['pinnedWatch'])) if (t := _watch_tuple(w))}
    want |= BR.feeds() | BK.feeds() | EX.feeds()                           # candle feeds of armed positions stay alive even if their window is closed
    for k in list(W):
        if k not in want: W.pop(k).cancel(); E.pop(k, None); ev('feed', f'stopped watching {k[0]} {k[1]} {k[2]}')
    for k in want:
        if k not in W: W[k] = asyncio.create_task(watch(*k))
    BOOKS.follow(SESSION, {(k[0], k[2]) for k in want})        # record the order book of every symbol on screen

# ── SL / TP exits (exits.py + C++ engine engine/exit_engine.cpp) ──────────────────────────────────
# After an entry fills, the SL / TP indicator arms the engine with the signal candle's low (long) / high (short). The engine watches the
# live price and exits at MARKET the moment it reaches that level; when the first opposite candle closes after the trend, TP goes to the
# engine and it exits at MARKET immediately. Nothing is placed on Binance beforehand.
async def net_position(sym):
    p = await signed('GET', '/fapi/v2/positionRisk', symbol=sym)
    return sum(float(x['positionAmt']) for x in p), (float(p[0]['markPrice']) if p else 0.0)

BR = Bracket(dict(root=ROOT, ev=lambda *a, **k: ev(*a, **k), signed=lambda *a, **k: signed(*a, **k), info=lambda s: info(s), qty_for=lambda *a: qty_for(*a), now=lambda: time.time() + OFF / 1000))
try: BR.load(json.loads(SF.read_text()).get('bracket'))
except Exception: pass
BK = BookLive(dict(root=ROOT, ev=lambda *a, **k: ev(*a, **k), signed=lambda *a, **k: signed(*a, **k), pub=pub, flow_mu=flow_mu, info=lambda s: info(s), now=lambda: time.time() + OFF / 1000))
try: BK.load(json.loads(SF.read_text()).get('book'))
except Exception: pass
EX = Exits(dict(root=ROOT, ev=ev, net_position=net_position, testnet=C['testnet'], cfg=lambda: S['exitCfg'], recheck=recheck, engine=C.get('exitEngine', 'engine/exit_engine')))

async def arm_exits(sym, side, bar, iv, mkt, typ):
    if not S['sig']['sltp']:
        ev('skip', f'{sym}: the SL / TP indicator is OFF, this position has no stop and no take-profit'); return
    await EX.arm(sym, side, bar, iv, mkt, typ)

# ── HTTP ──
async def events(req):
    r = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache'}); await r.prepare(req)
    q = asyncio.Queue()
    for e in LOG: q.put_nowait(e)
    CLIENTS.add(q)
    try:
        while True: await r.write(f'data: {json.dumps(await q.get())}\n\n'.encode())
    except (ConnectionResetError, asyncio.CancelledError): pass
    finally: CLIENTS.discard(q)
    return r

async def state(req):
    return web.json_response({'S': S, 'stats': STATS, 'exit': EX.view(),
        'testnet': C['testnet'], 'keys': bool(os.getenv('BINANCE_TESTNET_API_KEY')), 'keyHint': (os.getenv('BINANCE_TESTNET_API_KEY') or '')[-4:],
        'watch': [{'sym': e['sym'], 'iv': e['iv'], 'mkt': e['mkt'], 'type': e['type'], 'px': e['px'], 'sig': e['sig']} for e in E.values()]})

async def settings(req):
    try:
        b = await req.json(); was = S['armed']
        if 'armed' in b:
            if b['armed'] and S['engine'] != 'signal': ev('config', 'ARM refused: the ATR bracket engine is selected. Switch to the signal engine first.')
            else: S['armed'] = bool(b['armed'])
        if float(b.get('sizeUsdt') or 0) > 0: S['sizeUsdt'] = float(b['sizeUsdt'])
        if b.get('candles') in ('ha', 'real'): S['candles'] = b['candles']
        sltp_was = S['sig']['sltp']
        for k in ('sig', 'trendCfg', 'revCfg', 'wickCfg'):
            for a, v in (b.get(k) or {}).items():
                if a in S[k]: S[k][a] = bool(v) if isinstance(S[k][a], bool) else float(v) if a == 'ratio' else int(v)
        for a, v in (b.get('exitCfg') or {}).items():
            if a == 'minTrend': S['exitCfg'][a] = min(20, max(0, int(v)))
            elif a == 'priceFeed': S['exitCfg'][a] = 'testnet' if v == 'testnet' else 'chart'
        if S['sig']['sltp'] and not sltp_was:
            if EX.proc is None: asyncio.create_task(EX.start())
            ev('sl', 'SL / TP indicator ON: every new entry gets its SL (signal candle low / high) and its TP signal, exits at MARKET')
        if sltp_was and not S['sig']['sltp']: EX.disarm_all('indicator switched OFF')
        for a, v in (b.get('exec') or {}).items():
            if a in S['exec']: S['exec'][a] = ('limit' if v == 'limit' else 'market') if a == 'mode' else bool(v) if a == 'sweep' else int(v) if a == 'levels' else float(v)
        X = S['exec']; X['target'] = min(.99, max(.5, X['target'])); X['horizon'] = min(60, max(1, X['horizon']))
        X['deadline'] = min(300, max(X['horizon'], X['deadline'])); X['levels'] = min(8, max(1, X['levels']))
        BR.sync_from_terminal(S, LASTW)
        BK.sync_from_terminal(S, LASTW)
        save()
        if was != S['armed']: ev('config', 'AUTO-TRADING ARMED: new signals place testnet orders' if S['armed'] else 'auto-trading OFF')
        return web.json_response({'ok': True})
    except Exception as x: return web.Response(status=400, text=str(x))

# ── execution engine switch: the previous SIGNAL engine (indicator signal -> market / smart-limit order + SL / TP) or the new ATR BRACKET engine ──
async def engine_post(req):
    if not same_origin(req): return web.json_response({'error': 'cross-origin request refused'}, status=403)
    try:
        name = (await req.json()).get('engine')
        if name not in ('signal', 'bracket', 'book'): return web.json_response({'error': 'engine must be signal, bracket or book'}, status=400)
        if name != S['engine']:
            if S['armed'] and name != 'signal': S['armed'] = False; ev('config', f'auto-trading disarmed: switching to {name}')
            if S['engine'] == 'bracket': await BR.disable_all()
            elif S['engine'] == 'book': await BK.disable_all()
            S['engine'] = name
            if name == 'bracket':
                BR.sync_from_terminal(S, LASTW)
                ev('engine', 'EXECUTION ENGINE: ATR bracket. Open the Bracket page and press Start. The signal engine sends no orders.')
            elif name == 'book':
                BK.sync_from_terminal(S, LASTW)
                ev('engine', 'EXECUTION ENGINE: Book ladder. Open the Book page and press Start. The signal engine sends no orders.')
            else:
                ev('engine', 'EXECUTION ENGINE: signal engine. Other engines stopped, pending orders cancelled. Auto-trading is OFF until you ARM it.')
            save()
        return web.json_response({'ok': True, 'engine': S['engine']})
    except Exception as x: return web.json_response({'error': str(x)}, status=400)

def bracket_px(sym, iv):
    e = E.get((sym, iv, 'futures', 'real'))
    return e['px'] if e and e['px'] else None
async def bracket_get(req): return web.json_response({**BR.view(bracket_px), 'engine': S['engine']})

async def _mgr_start(mgr, key):
    i = mgr.insts[key]; fk = (i.sym, i.iv, 'futures', 'real')
    i.wanted = True; reconcile(LASTW)
    for _ in range(60):
        if E.get(fk, {}).get('raw'): break
        await asyncio.sleep(0.25)
    else:
        i.wanted = False; reconcile(LASTW); raise RuntimeError(f'No candle feed for {i.sym} {i.iv}. Check the symbol / interval.')
    await mgr.enable(key, E[fk]['raw'])

async def bracket_start(key): await _mgr_start(BR, key)
async def book_get_engine(req): return web.json_response({**BK.view(bracket_px), 'engine': S['engine']})

async def book_post(req):
    if not same_origin(req): return web.json_response({'error': 'cross-origin request refused'}, status=403)
    try:
        b = await req.json(); a = b.get('action'); key = b.get('key')
        if a == 'config':
            BK.update(b.get('cfg') or {})
            if (b.get('cfg') or {}).get('syncTerminal'): BK.sync_from_terminal(S, LASTW, force=True)
        elif a == 'sync_terminal': BK.sync_from_terminal(S, LASTW, force=True)
        elif a == 'add': BK.add_inst(b.get('symbol'), b.get('interval') or '5m', b.get('sizeUsdt') or 200)
        elif a == 'remove': BK.remove_inst(key)
        elif a == 'size': BK.set_size(key, b.get('sizeUsdt'))
        elif a == 'start':
            if S['engine'] != 'book': return web.json_response({'error': 'Switch the execution engine to Book ladder first.'}, status=400)
            if not os.getenv('BINANCE_TESTNET_API_KEY'): return web.json_response({'error': 'No testnet API key in env.txt.'}, status=400)
            keys = [k for k, i in BK.insts.items() if not i.accepting] if b.get('all') else [key]
            if not keys or any(k not in BK.insts for k in keys): return web.json_response({'error': 'unknown instrument'}, status=400)
            res = await asyncio.gather(*[_mgr_start(BK, k) for k in keys], return_exceptions=True)
            bad = [f'{k.split("|")[0]}: {r}' for k, r in zip(keys, res) if isinstance(r, Exception)]
            if bad: ev('error', 'BOOK start failed: ' + '; '.join(bad)); save(); return web.json_response({'error': '; '.join(bad)}, status=400)
        elif a == 'stop':
            if b.get('all'): await BK.disable_all()
            else: await BK.disable(key)
        else: return web.json_response({'error': 'bad action'}, status=400)
        save(); return web.json_response({'ok': True})
    except Exception as x:
        ev('error', f'BOOK: {x}'); return web.json_response({'error': str(x)}, status=400)

async def bracket_post(req):
    if not same_origin(req): return web.json_response({'error': 'cross-origin request refused'}, status=403)
    try:
        b = await req.json(); a = b.get('action'); key = b.get('key')
        if a == 'config':
            BR.update(b.get('cfg') or {})
            if (b.get('cfg') or {}).get('syncTerminal'): BR.sync_from_terminal(S, LASTW, force=True)
        elif a == 'sync_terminal': BR.sync_from_terminal(S, LASTW, force=True)
        elif a == 'add': BR.add_inst(b.get('symbol'), b.get('interval') or '5m', b.get('sizeUsdt') or 200)
        elif a == 'remove': BR.remove_inst(key)
        elif a == 'size': BR.set_size(key, b.get('sizeUsdt'))
        elif a == 'start':
            if S['engine'] != 'bracket': return web.json_response({'error': 'Switch the execution engine to ATR bracket first.'}, status=400)
            if not os.getenv('BINANCE_TESTNET_API_KEY'): return web.json_response({'error': 'No testnet API key in env.txt.'}, status=400)
            keys = [k for k, i in BR.insts.items() if not i.accepting] if b.get('all') else [key]
            if not keys or any(k not in BR.insts for k in keys): return web.json_response({'error': 'unknown instrument'}, status=400)
            res = await asyncio.gather(*[bracket_start(k) for k in keys], return_exceptions=True)
            bad = [f'{k.split("|")[0]}: {r}' for k, r in zip(keys, res) if isinstance(r, Exception)]
            if bad: ev('error', 'BRACKET start failed: ' + '; '.join(bad)); save(); return web.json_response({'error': '; '.join(bad)}, status=400)
        elif a == 'stop':
            if b.get('all'): await BR.disable_all()
            else: await BR.disable(key)
        else: return web.json_response({'error': 'bad action'}, status=400)
        save(); return web.json_response({'ok': True})
    except Exception as x:
        ev('error', f'BRACKET: {x}'); return web.json_response({'error': str(x)}, status=400)

async def watchset(req):
    try:
        b = await req.json()
        if 'pin' in b:
            t = _watch_tuple(b['pin'])
            if not t: raise ValueError('bad watch item')
            item = {'symbol': t[0], 'interval': t[1], 'market': t[2], 'type': t[3]}
            if all(_watch_tuple(x) != t for x in S['pinnedWatch']):
                S['pinnedWatch'].append(item); save()
            reconcile(LASTW); return web.json_response({'ok': True, 'pinnedWatch': S['pinnedWatch']})
        if 'unpin' in b:
            t = _watch_tuple(b['unpin'])
            S['pinnedWatch'] = [x for x in S['pinnedWatch'] if _watch_tuple(x) != t]; save()
            reconcile(LASTW); return web.json_response({'ok': True, 'pinnedWatch': S['pinnedWatch']})
        reconcile(b['list']); BR.sync_from_terminal(S, LASTW); BK.sync_from_terminal(S, LASTW); save(); return web.json_response({'ok': True})
    except Exception as x: return web.Response(status=400, text=str(x))

async def exitset(req):
    """Remove the SL / TP of one symbol by hand (the position stays open and unprotected)."""
    try:
        b = await req.json(); sym = str(b['cancel']).upper()
        if not re.fullmatch(r'[A-Z0-9]{3,20}', sym): raise ValueError('bad symbol')
        EX.cancel(sym, 'removed by hand'); return web.json_response({'ok': True})
    except Exception as x: return web.Response(status=400, text=str(x))

async def history(req):
    """Executed trades of the testnet account: every fill, grouped into round trips (flat -> position -> flat) with realized PnL."""
    try:
        days = min(7, max(1, int(req.query.get('days', 7)))); since = int((time.time() - days * 86400) * 1000)
        inc, pos = await asyncio.gather(signed('GET', '/fapi/v1/income', incomeType='REALIZED_PNL', startTime=since, limit=1000), signed('GET', '/fapi/v2/positionRisk'))
        syms = {x['symbol'] for x in inc} | {x['symbol'] for x in pos if float(x['positionAmt']) != 0} | {k[0] for k in E} | set(EX.jobs)
        async def one(sym):
            ut, orders = await asyncio.gather(signed('GET', '/fapi/v1/userTrades', symbol=sym, startTime=since, limit=1000), signed('GET', '/fapi/v1/allOrders', symbol=sym, startTime=since, limit=1000))
            cid = {o['orderId']: o.get('clientOrderId', '') for o in orders}
            return [{'symbol': sym, 'time': t['time'], 'id': t['id'], 'side': t['side'], 'price': float(t['price']), 'qty': float(t['qty']), 'pnl': float(t['realizedPnl']),
                     'fee': float(t['commission']) if t.get('commissionAsset') in ('USDT', 'USDC', 'BUSD') else 0.0, 'maker': bool(t.get('maker')), 'reason': reason_of(cid.get(t['orderId']))} for t in ut]
        res = await asyncio.gather(*[one(x) for x in sorted(syms)], return_exceptions=True)
        fills = [f for r in res if isinstance(r, list) for f in r]; errs = [str(r) for r in res if isinstance(r, Exception)]
        closed, opened = build_trips(fills)
        return web.json_response({'days': days, 'trips': closed, 'open': opened, 'errors': errs, 'fills': sorted(fills, key=lambda f: (f['time'], f['id']), reverse=True),
            'positions': [{'symbol': x['symbol'], 'amt': float(x['positionAmt']), 'entry': float(x['entryPrice']), 'mark': float(x['markPrice']), 'upnl': float(x['unRealizedProfit'])} for x in pos if float(x['positionAmt']) != 0]})
    except Exception as x: return web.json_response({'error': str(x)})

async def account(req):
    try:
        b, p, oo, ao = await asyncio.gather(
            signed('GET', '/fapi/v2/balance'), signed('GET', '/fapi/v2/positionRisk'),
            signed('GET', '/fapi/v1/openOrders'), signed('GET', '/fapi/v1/openAlgoOrders'), return_exceptions=True)
        if isinstance(b, Exception): raise b
        if isinstance(p, Exception): raise p
        orders = []
        if isinstance(oo, list):
            for o in oo:
                orders.append({'symbol': o.get('symbol'), 'id': o.get('orderId'), 'side': o.get('side'),
                               'type': o.get('type'), 'price': float(o.get('stopPrice') or o.get('price') or 0),
                               'qty': float(o.get('origQty') or 0), 'status': o.get('status') or 'NEW'})
        if isinstance(ao, list):
            for o in ao:
                orders.append({'symbol': o.get('symbol'), 'id': o.get('algoId'), 'side': o.get('side'),
                               'type': o.get('orderType') or o.get('type') or 'STOP_MARKET',
                               'price': float(o.get('triggerPrice') or o.get('price') or 0),
                               'qty': float(o.get('quantity') or 0), 'status': o.get('algoStatus') or 'NEW'})
        if not orders:
            for o in BR.view(bracket_px).get('orders', []):
                orders.append({'symbol': o['sym'], 'id': o['id'], 'side': o['side'], 'type': o['kind'].upper(),
                               'price': float(o['price']), 'qty': float(o['qty']), 'status': 'KEPT' if o.get('kept') else 'WAITING'})
        return web.json_response({'usdt': next((x for x in b if x['asset'] == 'USDT'), None),
                                  'pos': [x for x in p if float(x['positionAmt']) != 0], 'orders': orders})
    except Exception as x: return web.json_response({'error': str(x)})

KEY_VARS = ('BINANCE_TESTNET_API_KEY', 'BINANCE_TESTNET_API_SECRET')
KEY_RE = re.compile(r'^[A-Za-z0-9]{16,128}$')
def write_keys(pairs):
    """Rewrite the credential lines in .env (and env.txt if it exists) without touching other lines. pairs=None removes them."""
    for name in ('.env', 'env.txt'):
        f = ROOT / name
        if not f.exists() and not (name == '.env' and pairs): continue
        old = f.read_text(encoding='utf-8').splitlines() if f.exists() else []
        keep = [l for l in old if l.split('=', 1)[0].strip() not in KEY_VARS]
        if pairs and name == '.env': keep += [f'{k}={v}' for k, v in pairs.items()]
        f.write_text('\n'.join(keep) + ('\n' if keep else ''), encoding='utf-8')
        try: os.chmod(f, 0o600)
        except OSError: pass
async def restart_engine():
    p = EX.proc                                            # the engine reads its credentials at launch: relaunch it (it re-arms open exits itself)
    if p is not None:
        try: p.terminate()
        except ProcessLookupError: pass
    else:
        await EX.start(); asyncio.create_task(EX.restore())
async def keys(req):
    o = req.headers.get('Origin')
    if o and urlparse(o).netloc != req.host: return web.json_response({'error': 'cross-origin request refused'}, status=403)
    try: b = await req.json()
    except Exception: return web.json_response({'error': 'bad request'}, status=400)
    if b.get('clear'):
        for k in KEY_VARS: os.environ.pop(k, None)
        write_keys(None); S['armed'] = False
        ev('start', 'API credentials removed; auto-trading OFF'); asyncio.create_task(restart_engine())
        return web.json_response({'ok': True, 'keys': False})
    key, sec = str(b.get('key') or '').strip(), str(b.get('secret') or '').strip()
    if not KEY_RE.match(key) or not KEY_RE.match(sec): return web.json_response({'error': 'Key and secret must each be 16+ letters / digits (no spaces or quotes).'}, status=400)
    old = [os.environ.get(k) for k in KEY_VARS]
    os.environ[KEY_VARS[0]], os.environ[KEY_VARS[1]] = key, sec
    try: await signed('GET', '/fapi/v2/balance')           # only credentials that work are kept
    except Exception as x:
        for k, v in zip(KEY_VARS, old):
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
        return web.json_response({'error': f'Not saved: {x}'}, status=400)
    write_keys(dict(zip(KEY_VARS, (key, sec)))); S['armed'] = False
    ev('start', f'API credentials saved (key ...{key[-4:]}); auto-trading OFF, arm it again'); asyncio.create_task(restart_engine())
    return web.json_response({'ok': True, 'keys': True, 'keyHint': key[-4:]})

# ── manual trading (manual.html): independent of ARM. Optional SL / TP are exchange-side conditional (algo) orders ──
MANUAL, OPEN_ST, RID, POS, ALLPOS = [], ('NEW', 'PARTIALLY_FILLED', 'TRIGGERING'), [0], {}, {'t': 0.0, 'v': []}
SYM_RE = re.compile(r'^[A-Z0-9]{2,20}$')
def same_origin(req):
    o = req.headers.get('Origin'); return not o or urlparse(o).netloc == req.host
def mrec(**x):
    RID[0] += 1
    r = {'rid': RID[0], 'ts': int(time.time() * 1000), 'status': 'NEW', 'executed': 0.0, 'avg': 0.0, 'price': None, 'lev': None, 'role': 'entry', 'otype': None, 'note': '', **x}
    MANUAL.insert(0, r); del MANUAL[80:]; return r
def mput(rec, o):
    if rec.get('algo'):
        st = str(o.get('algoStatus') or '').upper(); rec['status'] = 'TRIGGERED' if st in ('TRIGGERED', 'FINISHED') else (st or rec['status']); return
    rec.update(status=o.get('status', rec['status']), executed=float(o.get('executedQty') or 0), avg=float(o.get('avgPrice') or 0) or rec['avg'])
def dirty(sym): POS.pop(sym, None); ALLPOS['t'] = 0.0
def pos_of(x): return {'sym': x['symbol'], 'amt': float(x['positionAmt']), 'entry': float(x['entryPrice']), 'upnl': float(x['unRealizedProfit']), 'lev': int(x['leverage'])}
async def posinfo(sym, fresh=False):
    c = POS.get(sym)
    if c and not fresh and time.time() - c[0] < 2: return c[1]
    x = next((r for r in await signed('GET', '/fapi/v2/positionRisk', symbol=sym) if r['symbol'] == sym), None)
    d = pos_of(x) if x else None; POS[sym] = (time.time(), d); return d
async def positions(fresh=False):
    if not fresh and time.time() - ALLPOS['t'] < 2: return ALLPOS['v']
    ALLPOS['v'] = sorted((pos_of(x) for x in await signed('GET', '/fapi/v2/positionRisk') if float(x['positionAmt']) != 0), key=lambda d: d['sym']); ALLPOS['t'] = time.time()
    return ALLPOS['v']
def prot_in(d):
    if not isinstance(d, dict) or not str(d.get('v') or '').strip(): return None
    return {'v': str(d['v']).strip()[:20], 'unit': 'pct' if d.get('unit') == 'pct' else 'price', 'ord': 'limit' if d.get('ord') == 'limit' else 'market'}
def levels(side, ref, sl, tp, f):
    """SL / TP as a price or as a percent of the entry price; each must sit on the correct side of it."""
    out = {}
    for role, d in (('sl', sl), ('tp', tp)):
        if not d: continue
        below = (role == 'sl') == (side == 'BUY')
        try: x = float(d['v'])
        except ValueError: raise RuntimeError(f'{role.upper()}: "{d["v"]}" is not a number')
        v = ref * (1 + (-1 if below else 1) * abs(x) / 100) if d['unit'] == 'pct' else x
        v = round(v / f['tick']) * f['tick']
        if v <= 0 or (v >= ref if below else v <= ref): raise RuntimeError(f"{role.upper()} must be {'below' if below else 'above'} the entry price ({ref}) for a {side}")
        out[role] = {'px': v, 'ord': d['ord']}
    return out
async def refresh_rec(r):
    if r.get('algo'): mput(r, await signed('GET', '/fapi/v1/algoOrder', algoId=r['id']))
    else: mput(r, await signed('GET', '/fapi/v1/order', symbol=r['sym'], orderId=r['id']))
async def cancel_rec(r):
    try:
        if r.get('algo'): await signed('DELETE', '/fapi/v1/algoOrder', algoId=r['id']); r['status'] = 'CANCELED'
        else: mput(r, await signed('DELETE', '/fapi/v1/order', symbol=r['sym'], orderId=r['id']))
    except Exception: await refresh_rec(r)                                 # it may have filled / triggered meanwhile
async def cancel_open_prot(sym):
    for r in [r for r in MANUAL if r['sym'] == sym and r['role'] in ('sl', 'tp') and r['status'] in OPEN_ST]: await cancel_rec(r)
async def place_prot(sym, side, lv):
    f = await info(sym); xs = 'SELL' if side == 'BUY' else 'BUY'; warn = []; qty = None
    for role in ('sl', 'tp'):
        if role not in lv: continue
        px, otype = f"{lv[role]['px']:.{f['pdec']}f}", lv[role]['ord']
        for r in [r for r in MANUAL if r['sym'] == sym and r['role'] == role and r['status'] in OPEN_ST]: await cancel_rec(r)    # replace the old one
        rec = mrec(sym=sym, side=xs, kind='algo', role=role, otype=otype, qty=0.0, price=float(px), algo=True, id=0)
        try:
            if otype == 'market':          # closes the whole position at market when the trigger price is hit
                o = await signed('POST', '/fapi/v1/algoOrder', algoType='CONDITIONAL', symbol=sym, side=xs, type='STOP_MARKET' if role == 'sl' else 'TAKE_PROFIT_MARKET', triggerPrice=px, closePosition='true', workingType='MARK_PRICE')
            else:                          # a reduce-only limit order at the trigger price for the current position size
                if qty is None:
                    p = await posinfo(sym, fresh=True)
                    if not p or not p['amt']: raise RuntimeError('no open position to protect')
                    qty = f"{abs(p['amt']):.{f['dec']}f}"
                o = await signed('POST', '/fapi/v1/algoOrder', algoType='CONDITIONAL', symbol=sym, side=xs, type='STOP' if role == 'sl' else 'TAKE_PROFIT', triggerPrice=px, price=px, quantity=qty, timeInForce='GTC', reduceOnly='true', workingType='MARK_PRICE')
            rec['id'] = o['algoId']; rec['status'] = str(o.get('algoStatus') or 'NEW').upper()
            ev('order', f"MANUAL {role.upper()} {sym} {otype.upper()} trigger {px}: {rec['status']}", sym=sym)
        except Exception as x:
            rec['status'] = 'REJECTED'; rec['note'] = str(x)[:140]; warn.append(f'{role.upper()} not placed: {x}'); ev('error', f'MANUAL {role.upper()} FAILED {sym}: {x}', sym=sym)
    return warn
async def after_status(r, was):
    if r['status'] == was or r['status'] in OPEN_ST: return
    ev('order', f"MANUAL {r['role'].upper()} {r['side']} {r['sym']} {r['kind'].upper()} {r['status']}" + (f": {r['executed']}/{r['qty']}" if not r.get('algo') else '') + (f", avg {r['avg']}" if r['avg'] else ''), sym=r['sym'])
    dirty(r['sym'])
    if r['role'] == 'entry' and r.get('prot'):                             # a resting limit entry got its fill: now the protection can go in
        lv = r.pop('prot')
        if r['status'] == 'FILLED' or r['executed'] > 0: await place_prot(r['sym'], r['side'], lv)
    elif r['role'] == 'exit' and r['status'] == 'FILLED': await cancel_open_prot(r['sym'])
async def manual_order(sym, side, kind, usdt, lev=None, sl=None, tp=None):
    f = await info(sym); book = await pub('/fapi/v1/depth', symbol=sym, limit=5)
    if 'bids' not in book or not book['bids'] or not book['asks']: raise RuntimeError(book.get('msg') or 'no order book')
    bid, ask = float(book['bids'][0][0]), float(book['asks'][0][0]); q = qty_for(f, (bid + ask) / 2, usdt)
    price = None if kind == 'market' else (bid if side == 'BUY' else ask)              # a limit rests on our side of the book
    lv = levels(side, (bid + ask) / 2 if price is None else price, sl, tp, f)          # validate everything before anything is sent
    if lev: await signed('POST', '/fapi/v1/leverage', symbol=sym, leverage=lev)        # a rejected leverage means no order is sent
    if price is None: o = await signed('POST', '/fapi/v1/order', symbol=sym, side=side, type='MARKET', quantity=q, newOrderRespType='RESULT')
    else: o = await signed('POST', '/fapi/v1/order', symbol=sym, side=side, type='LIMIT', timeInForce='GTC', price=f"{price:.{f['pdec']}f}", quantity=q, newOrderRespType='RESULT')
    rec = mrec(id=o['orderId'], sym=sym, side=side, kind=kind, qty=float(q), price=price, lev=lev); mput(rec, o); dirty(sym)
    ev('order', f"MANUAL {side} {q} {sym} {kind.upper()}" + (f' @ {price}' if price else '') + (f' {lev}x' if lev else '') + f" -> {rec['status']}" + (f", avg {rec['avg']}" if rec['avg'] else ''), sym=sym)
    warn = []
    if lv:
        if rec['status'] == 'FILLED': warn = await place_prot(sym, side, lv)
        else: rec['prot'] = lv
    return rec, warn
async def manual_exit(sym, kind):
    f = await info(sym); p = await posinfo(sym, fresh=True)
    if not p or p['amt'] == 0: raise RuntimeError(f'No open position on {sym}')
    side = 'SELL' if p['amt'] > 0 else 'BUY'; q = f"{abs(p['amt']):.{f['dec']}f}"
    if kind == 'market': price = None; o = await signed('POST', '/fapi/v1/order', symbol=sym, side=side, type='MARKET', quantity=q, reduceOnly='true', newOrderRespType='RESULT')
    else:
        book = await pub('/fapi/v1/depth', symbol=sym, limit=5); price = float(book['asks'][0][0] if side == 'SELL' else book['bids'][0][0])
        o = await signed('POST', '/fapi/v1/order', symbol=sym, side=side, type='LIMIT', timeInForce='GTC', price=f"{price:.{f['pdec']}f}", quantity=q, reduceOnly='true', newOrderRespType='RESULT')
    rec = mrec(id=o['orderId'], sym=sym, side=side, kind=kind, role='exit', qty=float(q), price=price); mput(rec, o); dirty(sym)
    ev('order', f"MANUAL EXIT {side} {q} {sym} {kind.upper()}" + (f' @ {price}' if price else '') + f" -> {rec['status']}" + (f", avg {rec['avg']}" if rec['avg'] else ''), sym=sym)
    if rec['status'] == 'FILLED': await cancel_open_prot(sym)
    return rec
async def manual_loop():
    while True:
        await asyncio.sleep(1)
        for r in [r for r in MANUAL if r['status'] in OPEN_ST and r['id']]:
            try: was = r['status']; await refresh_rec(r); await after_status(r, was)
            except Exception: pass
        try:                                                               # protection must not outlive its position (the other leg after a trigger, a position closed elsewhere)
            for sym in {r['sym'] for r in MANUAL if r['role'] in ('sl', 'tp') and r['status'] in OPEN_ST}:
                if any(r['sym'] == sym and r['role'] == 'entry' and (r['status'] in OPEN_ST or r.get('prot')) for r in MANUAL): continue
                p = await posinfo(sym)
                if p is not None and p['amt'] == 0: await cancel_open_prot(sym)
        except Exception: pass
async def manual_get(req):
    out = {'orders': MANUAL}; sym = req.query.get('symbol', '')
    try: out['positions'] = await positions()
    except Exception: pass
    if SYM_RE.match(sym):
        try: p = await posinfo(sym); out['leverage'] = p['lev'] if p else None
        except Exception: pass
        try:
            b = await pub('/fapi/v1/depth', symbol=sym, limit=5); out['quote'] = {'bid': float(b['bids'][0][0]), 'ask': float(b['asks'][0][0])}
        except Exception: pass
    return web.json_response(out)
async def manual_post(req):
    if not same_origin(req): return web.json_response({'error': 'cross-origin request refused'}, status=403)
    try:
        b = await req.json(); sym = str(b.get('symbol') or '').strip().upper(); side = b.get('side'); kind = b.get('kind'); usdt = float(b.get('usdt') or 0)
        lev = int(b['leverage']) if b.get('leverage') not in (None, '') else None
        if not SYM_RE.match(sym) or side not in ('BUY', 'SELL') or kind not in ('market', 'limit') or not 0 < usdt <= 1_000_000 or (lev is not None and not 1 <= lev <= 125): return web.json_response({'error': 'Check symbol, size and leverage (1-125).'}, status=400)
        rec, warn = await manual_order(sym, side, kind, usdt, lev, prot_in(b.get('sl')), prot_in(b.get('tp')))
        return web.json_response({'ok': True, 'order': rec, 'warn': warn})
    except Exception as x:
        ev('error', f'MANUAL ORDER FAILED: {x}'); return web.json_response({'error': str(x)}, status=400)
async def manual_exit_post(req):
    """Exit the chosen positions (symbols=[...]) or every open position (all=true), at market or with a limit order."""
    if not same_origin(req): return web.json_response({'error': 'cross-origin request refused'}, status=403)
    try:
        b = await req.json(); kind = b.get('kind')
        if kind not in ('market', 'limit'): return web.json_response({'error': 'Choose market or limit.'}, status=400)
        if b.get('all'): syms = [p['sym'] for p in await positions(fresh=True)]
        else: syms = list(dict.fromkeys(str(x).strip().upper() for x in (b.get('symbols') or [])))[:50]
        if not syms or not all(SYM_RE.match(x) for x in syms): return web.json_response({'error': 'No positions to exit.'}, status=400)
        res = await asyncio.gather(*[manual_exit(x, kind) for x in syms], return_exceptions=True); out = []
        for x, r in zip(syms, res):
            if isinstance(r, Exception): ev('error', f'MANUAL EXIT FAILED {x}: {r}'); out.append({'sym': x, 'error': str(r)})
            else: out.append({'sym': x, 'order': r})
        return web.json_response({'ok': True, 'results': out})
    except Exception as x:
        ev('error', f'MANUAL EXIT FAILED: {x}'); return web.json_response({'error': str(x)}, status=400)
async def manual_cancel(req):
    if not same_origin(req): return web.json_response({'error': 'cross-origin request refused'}, status=403)
    try:
        b = await req.json(); r = next((r for r in MANUAL if r['rid'] == int(b.get('id', 0)) and r['status'] in OPEN_ST), None)
        if r is None: return web.json_response({'error': 'order is not open'}, status=400)
        was = r['status']; await cancel_rec(r); await after_status(r, was)
        return web.json_response({'ok': True, 'order': r})
    except Exception as x: return web.json_response({'error': str(x)}, status=400)

async def start(app):
    global SESSION
    SESSION = aiohttp.ClientSession()
    try: await sync_time()
    except Exception as x: ev('error', f'testnet time sync failed: {x}')
    asyncio.create_task(time_loop()); asyncio.create_task(manual_loop())
    await EX.start(); asyncio.create_task(EX.restore())
    reconcile([{'market': 'futures', 'type': C['candles'], **w} for w in C['watch']])   # default feeds until the terminal page connects
    ev('start', f"orders go to {C['testnet']}; auto-trading OFF; feeds follow the terminal's windows once the page is open")
async def stop(app):
    await BR.stop()
    await BK.stop()
    for t in W.values(): t.cancel()
    BOOKS.follow(SESSION, set())
    await EX.stop()
    await SESSION.close()

@web.middleware
async def nocache(req, handler):
    r = await handler(req)                              # always revalidate static files so an edited page or script shows up on the next reload
    if not getattr(r, 'prepared', False): r.headers['Cache-Control'] = 'no-cache'
    return r

app = web.Application(middlewares=[nocache])
app.on_startup.append(start); app.on_cleanup.append(stop)
app.add_routes([web.get('/events', events), web.get('/api/state', state), web.get('/api/book', book_get), web.post('/api/settings', settings), web.post('/api/watch', watchset), web.post('/api/exits', exitset), web.post('/api/engine', engine_post), web.get('/api/bracket', bracket_get), web.post('/api/bracket', bracket_post), web.get('/api/book_engine', book_get_engine), web.post('/api/book_engine', book_post), web.post('/api/keys', keys), web.get('/api/manual', manual_get), web.post('/api/manual', manual_post), web.post('/api/manual/cancel', manual_cancel), web.post('/api/manual/exit', manual_exit_post), web.get('/api/account', account), web.get('/api/history', history),
                web.get('/', lambda r: web.FileResponse(ROOT / 'web' / 'index.html')), web.static('/', ROOT / 'web')])
if __name__ == '__main__':
    print(f"Order terminal: http://localhost:{C['port']}"); web.run_app(app, host='127.0.0.1', port=C['port'], print=None)
