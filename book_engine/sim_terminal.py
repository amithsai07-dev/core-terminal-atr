"""Order-book multi-level engine: standalone test terminal (not integrated with main terminal).
Run from project root: .venv/bin/python -m book_engine.sim_terminal   then open http://localhost:8011
"""
import asyncio, json, pathlib, random, time
from dataclasses import fields
from aiohttp import web
from .engine import BookEngine, BookConfig
from .sim import SimBookExchange, PriceSim

HERE = pathlib.Path(__file__).parent
ROOT = HERE.parent
LOGS = ROOT / 'logs'
PORT = 8011
T0 = 1_800_000_000
START_PX = 3688.29
SYMBOL, TF = 'XAUUSDT', '5M'
HIST = 60
TICK_WALL = 0.1


class Session:
    def __init__(self):
        self.clients, self.logs, self.seq = set(), [], 0
        LOGS.mkdir(exist_ok=True)
        self.file = open(LOGS / time.strftime('book-sim-%Y%m%d-%H%M%S.jsonl'), 'a', buffering=1)
        self.running, self.speed = False, 20.0
        self.sim = PriceSim(start=START_PX, vol=0.18, bias=0.08)
        sig = {'breakout': False, 'instant': False, 'trend': False, 'reversal': False, 'wick': True}
        wc = {'ratio': 0.5, 'trend': 1, 'confirm': 1}
        tc = {'min': 3, 'pull': 3, 'resume': 2}
        rc = {'big': 5, 'run': 2, 'pull': 2, 'resume': 2}
        sz = 200.0
        try:
            st = json.loads((ROOT / 'state.json').read_text())
            for k in sig:
                if k in (st.get('sig') or {}): sig[k] = bool(st['sig'][k])
            if not any(sig.values()): sig['wick'] = True
            wc.update(st.get('wickCfg') or {})
            tc.update(st.get('trendCfg') or {})
            rc.update(st.get('revCfg') or {})
            if float(st.get('sizeUsdt') or 0) > 0: sz = float(st['sizeUsdt'])
        except Exception:
            pass
        self.cfg = BookConfig(
            candle_sec=300, levels=4, target_p=0.90, reprice_sec=5.0, deadline_sec=20.0, size_usdt=sz,
            indicator='terminal', sig=sig, wick_ratio=float(wc['ratio']), wick_trend=int(wc['trend']),
            wick_confirm=int(wc['confirm']), trend_min=int(tc['min']), trend_pull=int(tc['pull']),
            trend_resume=int(tc['resume']), rev_big=int(rc['big']), rev_run=int(rc['run']),
            rev_pull=int(rc['pull']), rev_resume=int(rc['resume']),
        )
        self.reset()

    def reset(self):
        c = self.cfg
        self.sim.px = START_PX
        hist, tmp = [], PriceSim(start=START_PX, vol=self.sim.vol, seed=random.random())
        n = 12
        for i in range(HIST):
            o = tmp.px; hi = lo = o
            for _ in range(n):
                p = tmp.step(c.candle_sec / n); hi, lo = max(hi, p), min(lo, p)
            hist.append({'t': T0 - (HIST - i) * c.candle_sec, 'o': o, 'h': hi, 'l': lo, 'c': tmp.px})
        shift = START_PX - tmp.px
        for k in hist:
            k.update(o=round(k['o'] + shift, 2), h=round(k['h'] + shift, 2), l=round(k['l'] + shift, 2), c=round(k['c'] + shift, 2))
        self.sim.px = START_PX
        self.ex = SimBookExchange(tick=c.tick)
        self.eng = BookEngine(self.ex, c, self.log, hist)
        self.ts = float(T0); self.running = False; self.ex.px = round(self.sim.px, 2)
        p0 = round(self.sim.px, 2)
        self.eng.cur = {'t': T0 // c.candle_sec * c.candle_sec, 'o': p0, 'h': p0, 'l': p0, 'c': p0}
        self.logs.clear(); self.seq = 0
        self.log({'ts': self.ts, 'ev': 'RESET', 'candle': self.eng.idx, 'msg': 'session reset'})
        self.push_logs()

    def log(self, e):
        self.seq += 1
        e = {**e, 'seq': self.seq, 'wall': time.strftime('%H:%M:%S')}
        self.logs.append(e)
        del self.logs[:-500]
        self.file.write(json.dumps(e) + '\n')
        for q in self.clients:
            q.put_nowait(('log', e))

    def push_logs(self):
        for q in self.clients:
            q.put_nowait(('logs', self.logs))

    async def step(self):
        if not self.running:
            return
        dt = TICK_WALL * self.speed
        n = max(1, int(round(dt / 0.1)))
        for _ in range(n):
            self.ts += dt / n
            px = self.sim.step(dt / n)
            await self.eng.on_tick(self.ts, px)

    def state(self):
        s = self.eng.snapshot()
        k = s['cur']
        return {
            'ts': self.ts, 'running': self.running, 'speed': self.speed, 'price': round(self.sim.px, 2),
            'sim': {'direction': self.sim.direction, 'bias': self.sim.bias, 'vol': self.sim.vol},
            'eng': s, 'ex': self.ex.state(), 'symbol': SYMBOL, 'tf': TF,
            'to_close': round(k['t'] + self.cfg.candle_sec - self.ts, 1) if k else None,
        }


S = None


async def loop():
    while True:
        await S.step()
        st = json.dumps(S.state())
        for q in S.clients:
            q.put_nowait(('tick', st))
        await asyncio.sleep(TICK_WALL)


async def events(req):
    r = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache'})
    await r.prepare(req)
    q = asyncio.Queue()
    S.clients.add(q)
    q.put_nowait(('logs', S.logs))
    try:
        while True:
            kind, data = await q.get()
            if kind == 'tick' and q.qsize() > 20:
                continue
            await r.write(f"event: {kind}\ndata: {data if isinstance(data, str) else json.dumps(data)}\n\n".encode())
    except (asyncio.CancelledError, ConnectionResetError):
        pass
    finally:
        S.clients.discard(q)
    return r


CFG_KEYS = {f.name: f.type for f in fields(BookConfig)}


async def control(req):
    b = await req.json()
    a = b.get('action')
    sim, eng = S.sim, S.eng
    if a == 'start': S.running = True
    elif a == 'pause': S.running = False
    elif a == 'reset': S.reset()
    elif a == 'direction' and b.get('v') in ('up', 'down', 'flat', 'random'): sim.direction = b['v']
    elif a == 'bias': sim.bias = max(0.0, float(b['v']))
    elif a == 'vol': sim.vol = max(0.0, float(b['v']))
    elif a == 'speed': S.speed = max(0.1, min(60.0, float(b['v'])))
    elif a == 'jump': await eng.on_tick(S.ts, sim.jump(float(b['v'])))
    elif a == 'force':
        eng.force = None if b['v'] == 'AUTO' else b['v']
        eng.force_sticky = bool(b.get('sticky', False))
    elif a == 'close_now' and eng.pos:
        await eng.exit_position(S.ts, sim.px, 'manual close')
    elif a == 'sig':
        S.cfg.sig = {**(S.cfg.sig or {}), **(b.get('v') or {})}
        S.eng.emit(S.ts, 'CONFIG', msg='indicators: ' + ', '.join(k for k, v in S.cfg.sig.items() if v))
    elif a == 'cfg':
        reset = False
        for k, v in (b.get('v') or {}).items():
            if k not in CFG_KEYS: continue
            t = CFG_KEYS[k]
            v = (str(v).lower() in ('1', 'true', 'yes')) if t in (bool, 'bool') else (type(getattr(S.cfg, k)))(v)
            if k in ('candle_sec', 'tick') and getattr(S.cfg, k) != v: reset = True
            setattr(S.cfg, k, v)
        if reset: S.reset()
        else: S.eng.emit(S.ts, 'CONFIG', msg=json.dumps(b['v']))
    else:
        return web.json_response({'error': 'bad action'}, status=400)
    return web.json_response({'ok': True})


async def index(req):
    return web.FileResponse(HERE / 'sim_web' / 'index.html', headers={'Cache-Control': 'no-store'})


async def lwc(req):
    return web.FileResponse(ROOT / 'web' / 'vendor' / 'lightweight-charts.js')


async def start(app):
    app['loop'] = asyncio.create_task(loop())


async def stop(app):
    app['loop'].cancel()


def main():
    global S
    S = Session()
    app = web.Application()
    app.add_routes([
        web.get('/', index),
        web.get('/lightweight-charts.js', lwc),
        web.get('/events', events),
        web.post('/api/control', control),
    ])
    app.on_startup.append(start)
    app.on_cleanup.append(stop)
    print(f'Order-Book Engine Simulator: http://localhost:{PORT}   (log: {S.file.name})', flush=True)
    web.run_app(app, host='127.0.0.1', port=PORT, print=None)


if __name__ == '__main__':
    main()
