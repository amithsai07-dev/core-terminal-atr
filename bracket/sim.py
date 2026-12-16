"""Simulator: a price generator you steer, and a fake exchange that fills / cancels orders against it."""
import math, random


class SimExchange:
    """Open orders fill against ticks. stop: BUY fills when price >= level, SELL when price <= level (at the worse of
    level / tick price). limit: BUY fills when price <= level, SELL when price >= level (at the level)."""
    def __init__(self, tick=0.01):
        self.tick, self.n, self._orders, self.on_fill = tick, 0, {}, None
        self.pos, self.avg, self.realized, self.px, self.ts = 0.0, 0.0, 0.0, 0.0, 0.0
        self.fills = []

    def place(self, side, kind, price, qty, tag=''):
        self.n += 1
        o = {'id': self.n, 'side': side, 'kind': kind, 'price': price, 'qty': qty, 'tag': tag, 'ts': self.ts}
        self._orders[o['id']] = o; return dict(o)

    def cancel(self, oid, reason=''):
        return self._orders.pop(oid, None) is not None

    def orders(self): return [dict(o) for o in self._orders.values()]

    def market(self, side, qty, tag=''):
        self._apply(side, qty, self.px); return self.px

    def _apply(self, side, qty, px):
        s = qty if side == 'BUY' else -qty
        if self.pos == 0 or (self.pos > 0) == (s > 0):
            tot = abs(self.pos) + abs(s); self.avg = (self.avg * abs(self.pos) + px * abs(s)) / tot
        else:
            closed = min(abs(self.pos), abs(s)); self.realized += closed * (px - self.avg) * (1 if self.pos > 0 else -1)
            if abs(s) > abs(self.pos): self.avg = px
        self.pos = round(self.pos + s, 10)
        if self.pos == 0: self.avg = 0.0

    def on_tick(self, ts, px):
        self.ts, self.px = ts, px
        for o in list(self._orders.values()):
            b = o['side'] == 'BUY'
            if o['kind'] == 'stop': hit, fp = (px >= o['price'], max(px, o['price'])) if b else (px <= o['price'], min(px, o['price']))
            else:                   hit, fp = (px <= o['price'], o['price']) if b else (px >= o['price'], o['price'])
            if not hit: continue
            del self._orders[o['id']]
            o.update(fill_px=round(fp, 8), fill_ts=ts); self._apply(o['side'], o['qty'], fp); self.fills.append(o)
            if self.on_fill: self.on_fill(o)

    def state(self):
        upnl = (self.px - self.avg) * self.pos if self.pos else 0.0
        return {'orders': self.orders(), 'pos': self.pos, 'avg': round(self.avg, 4), 'realized': round(self.realized, 4),
                'upnl': round(upnl, 4), 'price': self.px}


class PriceSim:
    """Random-walk price with a steerable bias. direction: up | down | flat | random."""
    def __init__(self, start=3698.0, vol=0.25, bias=0.05, seed=None):
        self.px, self.vol, self.bias, self.direction = start, vol, bias, 'random'
        self.rng = random.Random(seed); self.noise = 1.0

    def step(self, dt):
        d = {'up': 1, 'down': -1}.get(self.direction, 0)
        vol = self.vol * (0.25 if self.direction == 'flat' else 1.0) * self.noise
        self.px = max(0.01, self.px + d * self.bias * dt + vol * math.sqrt(dt) * self.rng.gauss(0, 1))
        return round(self.px, 2)

    def jump(self, pts): self.px = max(0.01, self.px + pts); return round(self.px, 2)
