#!/usr/bin/env python3
"""exits.py - exit manager for Core Terminal. Supervises engine/exit_engine and keeps exits_state.json."""
import asyncio, json, os, re, time
from pathlib import Path
from urllib.parse import urlparse

from indicators import sltp_resolve

LINE = re.compile(r'\d\d:\d\d:\d\d\.\d{3}\s+(\S+)\s+(.*)')
KIND = {'ALERT': 'error', 'FATAL': 'error', 'ORDERR': 'error', 'ERROR': 'error', 'WARN': 'sl', 'EXITED': 'order'}


def side_of(j): return 'BUY' if j['long'] else 'SELL'


class Exits:
    """x = {root, ev, net_position, testnet, cfg(), recheck()}  (all provided by server.py)"""

    def __init__(self, x):
        self.x = x; self.proc = None; self.jobs = {}; self.saved = {}; self.exiting = set(); self.armed = {}
        self.stopping = False; self.lock = None; self.fails = 0; self.last_start = 0.0; self.file = Path(x['root']) / 'exits_state.json'
        self.path = Path(x['root']) / x.get('engine', 'engine/exit_engine')
        try: self.saved = json.loads(self.file.read_text()).get('jobs', {})
        except Exception: pass

    def ev(self, kind, msg, **k): self.x['ev'](kind, msg, **k)

    def save(self):
        try: self.file.write_text(json.dumps({'jobs': {s: {k: j[k] for k in ('long', 'sl', 'iv', 'mkt', 'type', 't0', 'feed')} for s, j in self.jobs.items()}}, indent=1))
        except Exception as e: self.ev('error', f'SL/TP: could not save state: {e}')

    def feeds(self):
        """candle feeds that must stay alive for armed positions (even if their chart window is closed)"""
        return {(s, j['iv'], j['mkt'], j['type']) for s, j in {**self.saved, **self.jobs}.items()}

    # ── the C++ engine process ────────────────────────────────────────────────────────────────
    async def start(self):
        if self.lock is None: self.lock = asyncio.Lock()      # created inside the running loop (Python 3.9 binds a Lock to the loop at creation)
        async with self.lock: await self._start()

    async def _start(self):
        if self.proc is not None: return
        if not self.path.exists(): self.ev('error', f'exit engine not built ({self.path.name} missing): run ./build_engine.sh, then restart'); return
        env = {**os.environ, 'SL_REST_HOST': urlparse(self.x['testnet']).hostname}
        try: self.proc = await asyncio.create_subprocess_exec(str(self.path), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env)
        except Exception as e: self.ev('error', f'could not start the exit engine: {e}'); return
        self.last_start = time.time(); asyncio.create_task(self.read(self.proc))

    def send(self, line):
        p = self.proc
        if p is None or p.stdin is None: return False
        try: p.stdin.write((line + '\n').encode()); return True
        except Exception as e: self.ev('error', f'exit engine pipe: {e}'); return False

    async def read(self, proc):
        while True:
            line = await proc.stdout.readline()
            if not line: break
            txt = line.decode(errors='replace').rstrip(); m = LINE.match(txt)
            if not m:                                                       # plain text (startup problems such as missing API keys)
                if txt: self.ev('error', f'EXIT ENGINE: {txt}')
                continue
            tag, msg = m.group(1), m.group(2); sym = msg.split()[0] if msg else ''
            if tag in ('ARMED', 'REARMED'):
                px = re.search(r' sl ([\d.]+)', msg); self.armed[sym] = float(px.group(1)) if px else None
            elif tag == 'TRIGGER': self.exiting.add(sym)
            elif tag == 'DISARMED':
                self.armed.pop(sym, None); self.exiting.discard(sym)
                if self.jobs.pop(sym, None) is not None: self.save()
            self.ev(KIND.get(tag, 'sl'), f'{tag}: {msg}')
        if self.proc is proc: self.proc = None
        self.armed.clear(); self.exiting.clear()
        code = await proc.wait()
        self.ev('error', f'exit engine process stopped (exit code {code}; negative = killed by that signal number)')
        if code == 2: self.ev('error', 'exit engine NOT restarted: configuration error (API credentials, or a mainnet order host). Fix it and restart the terminal.'); return
        if time.time() - self.last_start > 60: self.fails = 0
        self.fails += 1
        if not self.stopping:                                               # never leave positions without the engine: restart it (backoff 1s..30s) and re-arm what is still open
            await asyncio.sleep(min(30, 2 ** (self.fails - 1))); await self.start()
            if self.proc is not None: await asyncio.sleep(2); await self.restore(self.jobs)

    # ── arming (after an entry filled) ────────────────────────────────────────────────────────
    def feed_of(self, mkt):
        return 'testnet' if self.x['cfg']()['priceFeed'] == 'testnet' else ('spot' if mkt == 'spot' else 'futures')

    async def arm(self, sym, side, bar, iv, mkt, typ):
        """bar = the signal candle as the chart shows it (Heikin Ashi or normal): its low / high is the SL. Arms only if the NET position is on the signal's side."""
        if bar is None: return
        long_ = side == 'BUY'
        try:
            for _ in range(80):                                              # an exit on this symbol is still running: wait for it before arming the new entry
                if sym not in self.exiting: break
                await asyncio.sleep(0.1)
            if self.proc is None:
                self.ev('error', f'{sym}: exit engine was down, restarting it'); await self.start()
                if self.proc is None: self.ev('error', f'{sym}: SL/TP is ON but the exit engine is not running, position has NO stop and NO take-profit'); return
            amt, _ = await self.x['net_position'](sym)
            if not ((long_ and amt > 0) or (not long_ and amt < 0)):
                if sym in self.jobs: self.cancel(sym)
                self.ev('sl', f'{sym}: net position is not on the {side} side now, no SL/TP armed'); return
            sl = bar['l'] if long_ else bar['h']
            j = self.jobs[sym] = {'sym': sym, 'long': long_, 'sl': sl, 'iv': iv, 'mkt': mkt, 'type': typ, 't0': int(bar['t']), 'feed': self.feed_of(mkt), 'state': 'watching'}
            self.saved.pop(sym, None); self.save()
            self.send(f"ARM {sym} {'LONG' if long_ else 'SHORT'} {sl!r} feed={j['feed']}")
            self.ev('sl', f"{sym} {iv}: SL armed at {sl!r} ({'below the candle low' if long_ else 'above the candle high'}), exits at MARKET when the price reaches it; "
                          f"TP = close of the first {'red' if long_ else 'green'} candle after the trend")
            self.x['recheck']()                                              # TP / SL may already have formed while the entry was filling
        except Exception as e: self.ev('error', f'{sym}: SL/TP ARM FAILED, position has NO stop and NO take-profit: {e}')

    # ── the indicator rule on closed candles ──────────────────────────────────────────────────
    def check(self, e, base):
        """e = candle feed, base = its candles as the chart shows them (HA or normal). Sends TP when the indicator signals it, SL as a backstop."""
        cfg = self.x['cfg'](); raw = e['raw']
        if len(raw) != len(base): return
        for sym, j in list(self.jobs.items()):
            if j['state'] != 'watching' or (sym, j['iv'], j['mkt'], j['type']) != (e['sym'], e['iv'], e['mkt'], e['type']): continue
            i = next((k for k in range(len(base) - 1, -1, -1) if base[k]['t'] == j['t0']), None)
            if i is None: continue                                           # signal candle no longer in the loaded history: only the live SL protects
            r = sltp_resolve(base, raw, i, side_of(j), cfg['minTrend'])
            if r['kind'] == 'TP':
                j['state'] = 'exiting'; self.exiting.add(sym)
                self.ev('sl', f"{sym} {j['iv']}: TP signal: first {'red' if j['long'] else 'green'} candle closed after a {r['trend']}-candle trend (close {r['px']!r}) -> MARKET exit now")
                self.fire(j, f"TP {sym} ref={r['px']!r}")
            elif r['kind'] == 'SL':                                          # a closed candle traded through the SL and the engine has not exited (it was down / the feed missed it)
                j['state'] = 'exiting'; self.exiting.add(sym)
                self.ev('sl', f"{sym} {j['iv']}: candle traded through the SL {j['sl']!r} -> MARKET exit now")
                self.fire(j, f'SL {sym}')

    def fire(self, j, line):
        """send an exit command; if the engine cannot be reached, stay armed so the next candle retries (and the engine restart re-arms)"""
        if self.send(line): return
        j['state'] = 'watching'; self.exiting.discard(j['sym'])
        self.ev('error', f"{j['sym']}: exit engine is not reachable, the exit command was NOT sent (retrying on the next candle): {line}")

    # ── control ───────────────────────────────────────────────────────────────────────────────
    def cancel(self, sym, why=None):
        j = self.jobs.pop(sym, None); self.saved.pop(sym, None)
        if sym in self.armed or j: self.send(f'DISARM {sym}')
        self.save()
        if why: self.ev('sl', f'{sym}: SL/TP disarmed ({why})')

    def disarm_all(self, why):
        for s in list(set(self.jobs) | set(self.saved) | set(self.armed)): self.cancel(s)
        self.ev('sl', f'SL/TP {why}: armed stops disarmed, open positions are NOT protected')

    async def restore(self, jobs=None):
        """After a restart (or an engine restart): re-arm every remembered job whose position is still open on the same side."""
        await asyncio.sleep(1)
        src = dict(self.saved if jobs is None else jobs); self.saved = {}
        for sym, st in src.items():
            if self.proc is None: break
            try:
                amt, _ = await self.x['net_position'](sym)
                if (st['long'] and amt > 0) or (not st['long'] and amt < 0):
                    self.jobs[sym] = {**st, 'sym': sym, 'state': 'watching'}; self.send(f"ARM {sym} {'LONG' if st['long'] else 'SHORT'} {st['sl']!r} feed={st['feed']}")
                    self.ev('sl', f'{sym}: SL/TP restored (SL {st["sl"]!r})')
                else: self.jobs.pop(sym, None)
            except Exception as e: self.ev('error', f'{sym}: could not restore SL/TP: {e}')
        self.save(); self.x['recheck']()

    async def stop(self):
        self.stopping = True
        if self.proc is not None and self.proc.stdin is not None:
            if self.armed: print('NOTE: SL still armed inside exit_engine and keeps protecting:', ', '.join(sorted(self.armed)), '(a TP signal needs the terminal running)', flush=True)
            try: self.proc.stdin.close()                                      # armed stops keep running until they fire, then the engine exits
            except Exception: pass

    def view(self):
        return {'running': self.proc is not None,
                'jobs': {s: {'long': j['long'], 'sl': j['sl'], 'iv': j['iv'], 'state': 'exiting' if s in self.exiting else j['state'], 'feed': j['feed']} for s, j in self.jobs.items()}}
