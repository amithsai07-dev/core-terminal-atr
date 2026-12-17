"""Simulator for the order-book multi-level engine: live steerable price, dynamic L2 order book, and fake exchange."""
import random


class SimBookExchange:
    """Simulates a live L2 order book, trade flow, limit order fills, and market exits."""

    def __init__(self, tick=0.01, levels=8, base_qty=0.5, rng_seed=42):
        self.tick = tick
        self.levels = levels
        self.base_qty = base_qty
        self.rng = random.Random(rng_seed)
        self.n = 0
        self._orders = {}
        self.on_fill = None
        self.px = 3688.0
        self.ts = 0.0
        self.pos = 0.0
        self.avg = 0.0
        self.realized = 0.0

    def book(self):
        """Generate a live L2 book centered around current price `self.px`."""
        t = self.tick
        b0 = round(self.px - t, 8)
        a0 = round(self.px + t, 8)
        bids = [[round(b0 - i * t, 8), round(self.base_qty * (0.6 + 0.8 * self.rng.random()) * (1 + i * 0.25), 4)] for i in range(self.levels)]
        asks = [[round(a0 + i * t, 8), round(self.base_qty * (0.6 + 0.8 * self.rng.random()) * (1 + i * 0.25), 4)] for i in range(self.levels)]
        return {'bids': bids, 'asks': asks}

    def flow(self, side, horizon):
        return max(0.2, self.base_qty * horizon * 0.4)

    def place(self, side, kind, price, qty, tag=''):
        self.n += 1
        o = {'id': self.n, 'side': side, 'kind': kind, 'price': float(price), 'qty': float(qty), 'tag': tag, 'ts': self.ts}
        self._orders[o['id']] = o
        # Immediate fill if marketable against current price
        if (side == 'BUY' and self.px <= o['price']) or (side == 'SELL' and self.px >= o['price']):
            self._fill(o, min(self.px, o['price']) if side == 'BUY' else max(self.px, o['price']))
        return dict(o)

    def cancel(self, oid, reason=''):
        return self._orders.pop(oid, None) is not None

    def market(self, side, qty, tag=''):
        self._apply(side, qty, self.px)
        return self.px

    def _apply(self, side, qty, px):
        s = qty if side == 'BUY' else -qty
        if self.pos == 0 or (self.pos > 0) == (s > 0):
            tot = abs(self.pos) + abs(s)
            self.avg = (self.avg * abs(self.pos) + px * abs(s)) / tot
        else:
            closed = min(abs(self.pos), abs(s))
            self.realized += closed * (px - self.avg) * (1 if self.pos > 0 else -1)
            if abs(s) > abs(self.pos):
                self.avg = px
        self.pos = round(self.pos + s, 10)
        if self.pos == 0:
            self.avg = 0.0

    def _fill(self, o, fp):
        self._orders.pop(o['id'], None)
        o.update(fill_px=round(fp, 8), fill_ts=self.ts)
        self._apply(o['side'], o['qty'], fp)
        if self.on_fill:
            self.on_fill(o)

    def on_tick(self, ts, px):
        self.ts, self.px = ts, px
        for o in list(self._orders.values()):
            b = o['side'] == 'BUY'
            hit = (px <= o['price']) if b else (px >= o['price'])
            if hit:
                self._fill(o, o['price'])

    def orders(self):
        return [dict(o) for o in self._orders.values()]

    def state(self):
        upnl = (self.px - self.avg) * self.pos if self.pos else 0.0
        return {'orders': self.orders(), 'book': self.book(), 'pos': self.pos, 'avg': round(self.avg, 4),
                'realized': round(self.realized, 4), 'upnl': round(upnl, 4), 'price': self.px}


class PriceSim:
    """Steerable price generator: direction = up | down | flat | random."""

    def __init__(self, start=3688.0, vol=0.18, bias=0.05, seed=None):
        self.px, self.vol, self.bias, self.direction = start, vol, bias, 'random'
        self.rng = random.Random(seed)

    def step(self, dt):
        d = {'up': 1, 'down': -1}.get(self.direction, 0)
        drift = d * self.bias * dt
        shock = 0.0 if self.direction == 'flat' else self.vol * (dt ** 0.5) * self.rng.gauss(0, 1)
        self.px = round(max(1.0, self.px + drift + shock), 2)
        return self.px

    def jump(self, delta):
        self.px = round(max(1.0, self.px + delta), 2)
        return self.px
