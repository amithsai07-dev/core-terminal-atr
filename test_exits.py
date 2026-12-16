#!/usr/bin/env python3
"""Offline tests (no network, no keys): the SL / TP rule and the exit manager talking to a stub engine. Run: python3 test_exits.py"""
import asyncio, os, stat, sys, tempfile
from pathlib import Path
from indicators import sltp_resolve
from exits import Exits

N = F = 0
def ok(c, m):
    global N, F; N += 1
    if not c: F += 1; print('  FAIL', m)
def cd(o, h, l, c, t=0): return {'t': t, 'o': o, 'h': h, 'l': l, 'c': c}
def series(rows): return [cd(*r, t=i * 60000) for i, r in enumerate(rows)]

# ── rule ──
G, R = (10, 12, 9.5, 11), (11, 11.5, 10.2, 10.4)           # green / red candles that stay above 9
sig = (10, 11, 9, 10.8)                                     # signal candle, low = 9
c = series([sig, G, G, R]); r = sltp_resolve(c, c, 0, 'BUY')
ok(r['sl'] == 9 and r['kind'] == 'TP' and r['end'] == 3 and r['px'] == 10.4 and r['trend'] == 2, 'BUY: SL = signal low, TP = close of the first red after the trend')
c = series([sig, R, G, R]); r = sltp_resolve(c, c, 0, 'BUY'); ok(r['kind'] == 'TP' and r['end'] == 3, 'red before the trend restarts the count')
c = series([sig, G]); ok(sltp_resolve(c, c, 0, 'BUY')['kind'] is None, 'trend running, no TP yet')
c = series([sig, G, (11, 11.5, 8.9, 10.4)]); r = sltp_resolve(c, c, 0, 'BUY'); ok(r['kind'] == 'SL' and r['px'] == 9, 'red candle that also trades through SL counts as SL')
c = series([sig, G, (11, 12, 9, 10.5)]); ok(sltp_resolve(c, c, 0, 'BUY')['kind'] == 'SL', 'low exactly at SL is a hit')
ssig = (10, 11, 9, 9.2); S1, S2 = (10, 10.5, 8.5, 9), (9, 9.8, 8.6, 9.6)   # sell: signal high = 11
c = series([ssig, S1, S1, S2]); r = sltp_resolve(c, c, 0, 'SELL'); ok(r['sl'] == 11 and r['kind'] == 'TP' and r['px'] == 9.6, 'SELL mirrors BUY')
ha = series([sig, G, R]); real = series([sig, (10, 12, 8, 11), R]); ok(sltp_resolve(ha, real, 0, 'BUY')['kind'] == 'SL', 'SL hit is judged on REAL candles even on a HA chart')
c = series([sig, R]); ok(sltp_resolve(c, c, 0, 'BUY', 0)['kind'] == 'TP', 'minTrend 0: first opposite candle')
c = series([sig, G, R, G, R]); ok(sltp_resolve(c, c, 0, 'BUY', 1, limit=1)['kind'] is None and sltp_resolve(c, c, 0, 'BUY', 1, limit=2)['end'] == 2, 'limit = next signal candle')

# ── manager with a stub engine ──
STUB = '''#!/usr/bin/env python3
import sys
print("12:00:00.000 READY stub", flush=True)
for l in sys.stdin:
    l = l.strip(); t = l.split()
    open(sys.argv[0] + ".log", "a").write(l + "\\n")
    if t[0] == "ARM": print("12:00:01.000 ARMED %s %s sl %s feed futures" % (t[1], t[2], t[3]), flush=True)
    elif t[0] in ("TP", "SL"): print("12:00:02.000 TRIGGER %s %s" % (t[1], t[0]), flush=True); print("12:00:02.100 DISARMED %s (%s executed)" % (t[1], t[0]), flush=True)
    elif t[0] == "DISARM": print("12:00:03.000 DISARMED %s (manual)" % t[1], flush=True)
'''
async def manager():
    d = Path(tempfile.mkdtemp()); (d / 'engine').mkdir(); p = d / 'engine' / 'exit_engine'; p.write_text(STUB); p.chmod(p.stat().st_mode | stat.S_IEXEC)
    evs = []; pos = {'BTCUSDT': 1.0}; cfg = {'minTrend': 1, 'priceFeed': 'chart'}
    async def netp(sym): return pos.get(sym, 0.0), 100.0
    x = dict(root=d, ev=lambda k, m, **a: evs.append((k, m)), net_position=netp, testnet='https://testnet.binancefuture.com', cfg=lambda: cfg, recheck=lambda: None)
    ex = Exits(x); await ex.start(); await asyncio.sleep(0.4)
    bar = cd(100, 101, 99.123456789, 100.5, t=600000)
    await ex.arm('BTCUSDT', 'BUY', bar, '5m', 'futures', 'real'); await asyncio.sleep(0.4)
    log = (d / 'engine' / 'exit_engine.log').read_text().splitlines()
    ok(log[0] == 'ARM BTCUSDT LONG 99.123456789 feed=futures', f'ARM carries the exact SL: {log}')
    ok(ex.armed.get('BTCUSDT') == 99.123456789 and 'BTCUSDT' in ex.jobs and ex.file.exists(), 'job stored and persisted')
    await ex.arm('ETHUSDT', 'BUY', bar, '5m', 'futures', 'real'); ok('ETHUSDT' not in ex.jobs, 'no position on that side: nothing armed')
    # candles: signal at t=600000, then green, then red -> TP
    raw = [cd(100, 101, 99.123456789, 100.5, t=600000), cd(100.5, 103, 100, 102, t=660000)]
    e = dict(sym='BTCUSDT', iv='5m', mkt='futures', type='real', raw=raw)
    ex.check(e, raw); await asyncio.sleep(0.2); ok(len((d / 'engine' / 'exit_engine.log').read_text().splitlines()) == 1, 'no command while the trend runs')
    raw.append(cd(102, 102.5, 100.8, 101.0, t=720000)); ex.check(e, raw); ex.check(e, raw); await asyncio.sleep(0.4)
    log = (d / 'engine' / 'exit_engine.log').read_text().splitlines()
    ok(log[1] == 'TP BTCUSDT ref=101.0' and len(log) == 2, f'TP sent once when the first red candle closed: {log}')
    ok('BTCUSDT' not in ex.jobs and 'BTCUSDT' not in ex.exiting, 'job cleared after the engine reported DISARMED')
    # backstop SL on a closed candle through the level
    await ex.arm('BTCUSDT', 'BUY', bar, '5m', 'futures', 'real'); await asyncio.sleep(0.3)
    raw2 = [bar, cd(100, 100.2, 98.0, 99, t=660000)]; ex.check(dict(e, raw=raw2), raw2); await asyncio.sleep(0.3)
    ok((d / 'engine' / 'exit_engine.log').read_text().splitlines()[-1] == 'SL BTCUSDT', 'closed candle through the SL sends the SL backstop')
    # signal for another feed is ignored
    await ex.arm('BTCUSDT', 'BUY', bar, '5m', 'futures', 'real'); await asyncio.sleep(0.3)
    ex.check(dict(e, iv='1m', raw=raw), raw); await asyncio.sleep(0.2); ok(ex.jobs['BTCUSDT']['state'] == 'watching', 'other timeframe feed does not touch the job')
    ex.cancel('BTCUSDT'); await asyncio.sleep(0.3); ok('BTCUSDT' not in ex.jobs, 'cancel')
    await ex.stop(); await asyncio.sleep(0.2)
asyncio.run(manager())
print(f'test_exits: {N} checks, {F} failed'); sys.exit(1 if F else 0)
