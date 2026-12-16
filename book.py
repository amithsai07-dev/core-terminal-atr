"""Order book recorder. Binance has no history of the book, so it is recorded live: a local copy of the book is kept from the
depth stream and one snapshot per second is saved to books.db. Read-only market data: nothing here places orders."""
import asyncio, json, sqlite3, time, zlib
import aiohttp

FEEDS = {'futures': ('https://fapi.binance.com/fapi/v1/depth', 1000, 'wss://fstream.binance.com/public/ws'),
         'spot': ('https://api.binance.com/api/v3/depth', 5000, 'wss://stream.binance.com:9443/ws')}

class Gap(Exception): pass

class Book:
    def __init__(self, snap):
        self.bids = {float(p): float(q) for p, q in snap['bids']}; self.asks = {float(p): float(q) for p, q in snap['asks']}
        self.last = snap['lastUpdateId']; self.synced = False

    def apply(self, d, futures):
        """One diff event. Binance's sequencing rules; raises Gap if an update was missed (the book must be rebuilt)."""
        if d['u'] < (self.last if futures else self.last + 1): return        # older than the snapshot
        if not self.synced:
            if d['U'] > (self.last if futures else self.last + 1): raise Gap('snapshot is older than the stream')
        elif (d['pu'] != self.last if futures else d['U'] != self.last + 1): raise Gap('missed an update')
        for side, rows in ((self.bids, d['b']), (self.asks, d['a'])):
            for p, q in rows:
                if float(q): side[float(p)] = float(q)
                else: side.pop(float(p), None)
        self.last = d['u']; self.synced = True

    def top(self, n):
        return ([[p, self.bids[p]] for p in sorted(self.bids, reverse=True)[:n]], [[p, self.asks[p]] for p in sorted(self.asks)[:n]])

class Recorder:
    def __init__(self, path, ev, hours=6, levels=1000, every=1.0):
        self.ev, self.hours, self.levels, self.every, self.tasks = ev, hours, levels, every, {}
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL'); self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS book(sym TEXT, mkt TEXT, t INTEGER, data BLOB, PRIMARY KEY(sym, mkt, t)) WITHOUT ROWID')

    def follow(self, session, want):
        """Record exactly the (symbol, market) pairs in `want`."""
        for k in list(self.tasks):
            if k not in want: self.tasks.pop(k).cancel()
        for k in want:
            if k not in self.tasks: self.tasks[k] = asyncio.create_task(self.record(session, *k))

    def save(self, sym, mkt, t, book):
        bids, asks = book.top(self.levels)
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO book VALUES(?,?,?,?)', (sym, mkt, t, zlib.compress(json.dumps([bids, asks], separators=(',', ':')).encode(), 1)))

    def prune(self):
        with self.db: self.db.execute('DELETE FROM book WHERE t < ?', (int((time.time() - self.hours * 3600) * 1000),))

    async def record(self, session, sym, mkt):
        rest, limit, wss = FEEDS[mkt]; told = False
        while True:
            try:
                async with session.ws_connect(f'{wss}/{sym.lower()}@depth@100ms', heartbeat=20, max_msg_size=0) as ws:
                    queue = asyncio.Queue()
                    async def pump():                                   # buffer the stream while the snapshot downloads
                        async for m in ws:
                            if m.type != aiohttp.WSMsgType.TEXT: break
                            queue.put_nowait(json.loads(m.data))
                        queue.put_nowait(None)
                    reader = asyncio.create_task(pump())
                    try:
                        await asyncio.sleep(1)
                        async with session.get(rest, params={'symbol': sym, 'limit': limit}) as r: snap = await r.json(content_type=None)
                        if 'bids' not in snap: raise RuntimeError(snap.get('msg', 'no order book'))
                        book = Book(snap); nxt = pruned = 0.0
                        while True:
                            d = await asyncio.wait_for(queue.get(), 30)
                            if d is None: raise RuntimeError('stream closed')
                            book.apply(d, mkt == 'futures'); now = time.time()
                            if book.synced and now >= nxt:
                                self.save(sym, mkt, d.get('E') or int(now * 1000), book); nxt = now + self.every
                                if not told: self.ev('feed', f'{sym} {mkt} order book recording'); told = True
                                if now - pruned > 60: self.prune(); pruned = now
                    finally: reader.cancel()
            except asyncio.CancelledError: raise
            except Gap: pass                                            # rebuild from a fresh snapshot
            except Exception as x: self.ev('error', f'{sym} {mkt} order book: {x or type(x).__name__}'); told = False
            await asyncio.sleep(5)

    def times(self, sym, mkt, a, b):
        return [r[0] for r in self.db.execute('SELECT t FROM book WHERE sym=? AND mkt=? AND t BETWEEN ? AND ? ORDER BY t', (sym, mkt, a, b))]

    def at(self, sym, mkt, t):
        r = self.db.execute('SELECT data FROM book WHERE sym=? AND mkt=? AND t=?', (sym, mkt, t)).fetchone()
        if not r: return None
        bids, asks = json.loads(zlib.decompress(r[0])); return {'t': t, 'bids': bids, 'asks': asks}
