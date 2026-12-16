"""ATR bracket engine: standalone test terminal. Not connected to the main terminal, no exchange, no API keys.
Run from the project root: python -m bracket.sim_terminal   then open http://localhost:8010"""
import asyncio, json, time, pathlib, random, sys
from dataclasses import fields
from aiohttp import web
from .engine import Engine, Config
from .sim import SimExchange, PriceSim
from .signals import INDICATORS

HERE = pathlib.Path(__file__).parent; LOGS = HERE.parent / 'logs'
PORT = 8010
T0 = 1_800_000_000          # simulated clock start (aligned to any candle length that divides 3600)
START_PX = 3688.29           # last price on the screenshot
SYMBOL, TF = 'XAUUSDT', '5M'
HIST = 60                   # seeded history candles
TICK_WALL = 0.1             # wall seconds per loop step

class Session:
    def __init__(self):
        self.clients, self.logs, self.seq = set(), [], 0
        LOGS.mkdir(exist_ok=True)
        self.file = open(LOGS / time.strftime('sim-%Y%m%d-%H%M%S.jsonl'), 'a', buffering=1)
        self.running, self.speed = False, 20.0
        # market preset copied from the terminal screenshot: XAUUSDT USDT-M futures, 5m, Heikin Ashi, Wick Reversal 0.5 / 1 / 1
        self.sim = PriceSim(start=START_PX, vol=0.18, bias=0.05)   # vol 0.18 pts/sqrt(s) gives 5m candles about 4-6 pts tall, like the chart
        self.cfg = Config(candle_sec=300, lead_sec=15, candle_type='ha', indicator='wick', wick_ratio=0.5, wick_trend=1, wick_confirm=1)
        self.reset()

    def reset(self):
        c = self.cfg; sim = self.sim
        sim.px = START_PX
        hist, tmp = [], PriceSim(start=sim.px, vol=sim.vol, seed=random.random())
        n = 12                                                        # sub-steps per history candle
        for i in range(HIST):
            o = tmp.px; hi = lo = o
            for _ in range(n):
                p = tmp.step(c.candle_sec / n); hi, lo = max(hi, p), min(lo, p)
            hist.append({'t': T0 - (HIST - i) * c.candle_sec, 'o': o, 'h': hi, 'l': lo, 'c': tmp.px})
        shift = START_PX - tmp.px                                      # history ends exactly at the start price
        for k in hist: k.update(o=k['o'] + shift, h=k['h'] + shift, l=k['l'] + shift, c=k['c'] + shift)
        sim.px = START_PX
        self.ex = SimExchange(tick=c.tick)
        self.eng = Engine(self.ex, c, self.log, hist)
        self.ts = float(T0); self.running = False; self.ex.px = round(sim.px, 2)
        p0 = round(sim.px, 2); self.eng.cur = {'t': T0 // c.candle_sec * c.candle_sec, 'o': p0, 'h': p0, 'l': p0, 'c': p0}
        self.logs.clear(); self.seq = 0
        self.log({'ts': self.ts, 'ev': 'RESET', 'candle': self.eng.idx, 'msg': 'session reset'})
        self.push_logs()

    def log(self, e):
        self.seq += 1; e = {**e, 'seq': self.seq, 'wall': time.strftime('%H:%M:%S')}
        self.logs.append(e); self.file.write(json.dumps(e) + '\n')
        for q in self.clients: q.put_nowait(('log', e))
        print(f"{time.strftime('%H:%M:%S')} {e['ev']:<14} " + ' '.join(f'{k}={v}' for k, v in e.items() if k not in ('ts', 'ev', 'seq', 'wall', 'candle')), flush=True)

    def push_logs(self):
        for q in self.clients: q.put_nowait(('logs', self.logs))

    async def step(self):
        if not self.running: return
        dt = TICK_WALL * self.speed; n = max(1, int(round(dt / 0.1)))
        for _ in range(n):
            self.ts += dt / n
            px = self.sim.step(dt / n)
            await self.eng.on_tick(self.ts, px)

    def state(self):
        s = self.eng.snapshot(); k = s['cur']
        return {'ts': self.ts, 'running': self.running, 'speed': self.speed, 'price': round(self.sim.px, 2),
                'sim': {'direction': self.sim.direction, 'bias': self.sim.bias, 'vol': self.sim.vol},
                'eng': s, 'ex': self.ex.state(), 'indicators': INDICATORS, 'symbol': SYMBOL, 'tf': TF,
                'to_close': round(k['t'] + self.cfg.candle_sec - self.ts, 1) if k else None}

S = None

async def loop():
    while True:
        await S.step()
        st = json.dumps(S.state())
        for q in S.clients: q.put_nowait(('tick', st))
        await asyncio.sleep(TICK_WALL)

async def events(req):
    r = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache'}); await r.prepare(req)
    q = asyncio.Queue(); S.clients.add(q); q.put_nowait(('logs', S.logs))
    try:
        while True:
            kind, data = await q.get()
            if kind == 'tick' and q.qsize() > 20: continue            # slow client: drop tick frames
            await r.write(f"event: {kind}\ndata: {data if isinstance(data, str) else json.dumps(data)}\n\n".encode())
    except (asyncio.CancelledError, ConnectionResetError): pass
    finally: S.clients.discard(q)
    return r

CFG_KEYS = {f.name: f.type for f in fields(Config)}
async def control(req):
    b = await req.json(); a = b.get('action'); sim, eng = S.sim, S.eng
    if a == 'start': S.running = True
    elif a == 'pause': S.running = False
    elif a == 'reset': S.reset()
    elif a == 'direction' and b['v'] in ('up', 'down', 'flat', 'random'): sim.direction = b['v']
    elif a == 'bias': sim.bias = max(0.0, float(b['v']))
    elif a == 'vol': sim.vol = max(0.0, float(b['v']))
    elif a == 'speed': S.speed = max(0.1, min(60.0, float(b['v'])))
    elif a == 'jump':
        await eng.on_tick(S.ts, sim.jump(float(b['v'])))      # also works while paused
    elif a == 'force':
        eng.force = None if b['v'] == 'AUTO' else b['v']; eng.force_sticky = bool(b.get('sticky', False))
    elif a == 'cfg':
        reset = False
        for k, v in b['v'].items():
            if k not in CFG_KEYS: continue
            t = CFG_KEYS[k]; v = (str(v).lower() in ('1', 'true', 'yes')) if t in (bool, 'bool') else (type(getattr(S.cfg, k)))(v)
            if k in ('candle_sec', 'tick') and getattr(S.cfg, k) != v: reset = True
            setattr(S.cfg, k, v)
        if reset: S.reset()
        else: S.eng.emit(S.ts, 'CONFIG', msg=json.dumps(b['v']))
    else: return web.json_response({'error': 'bad action'}, status=400)
    return web.json_response({'ok': True})

async def index(req): return web.FileResponse(HERE / 'sim_web' / 'index.html', headers={'Cache-Control': 'no-store'})

async def start(app): app['loop'] = asyncio.create_task(loop())
async def stop(app): app['loop'].cancel()

def main():
    global S
    S = Session()
    app = web.Application()
    app.add_routes([web.get('/', index), web.get('/events', events), web.post('/api/control', control)])
    app.on_startup.append(start); app.on_cleanup.append(stop)
    print(f'ATR bracket simulator: http://localhost:{PORT}   (log file: {S.file.name})', flush=True)
    web.run_app(app, host='127.0.0.1', port=PORT, print=None)

if __name__ == '__main__': main()
