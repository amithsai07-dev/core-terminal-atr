"""Offline tests. From the project root: python -m bracket.test_bracket"""
import asyncio
from bracket.engine import Engine, Config
from bracket.sim import SimExchange

def run(path, cfg=None, force=None, hist=None, force_seq=None):
    logs = []; x = SimExchange(); e = Engine(x, cfg or Config(candle_sec=60, lead_sec=10, exit_on='none'), logs.append, hist); e.force = force
    async def go():
        for ts, px in path: await e.on_tick(ts, px)
    asyncio.run(go()); return e, x, logs

def ev(logs, name): return [l for l in logs if l['ev'] == name]
base = [(0, 3698.5), (5, 3700.05), (10, 3697.77), (49, 3699.0)]
N = Config(candle_sec=60, lead_sec=10, exit_on='none')

e, x, L = run(base + [(50, 3699.0)], N)
r = ev(L, 'RANGE')[0]; p = ev(L, 'ORDER_PLACED')
assert round(r['range'], 2) == 2.28 and r['upper'] == 3702.33 and r['lower'] == 3695.49, r
assert [(o['side'], o['price']) for o in p] == [('BUY', 3702.33), ('SELL', 3695.49)]; print('1 projections ok')
e, x, L = run(base + [(50, 3699.0), (60.1, 3699.2)], N, force='NONE'); assert len(ev(L, 'ORDER_CANCELED')) == 2 and not x.orders(); print('2 no signal ok')
e, x, L = run(base + [(50, 3699.0), (60.1, 3699.2)], N, force='BUY'); assert [o['side'] for o in x.orders()] == ['BUY']; print('3 buy keeps buy ok')
e, x, L = run(base + [(50, 3699.0), (60.1, 3699.2)], N, force='SELL'); assert [o['side'] for o in x.orders()] == ['SELL']; print('4 sell keeps sell ok')
e, x, L = run(base + [(50, 3699.0), (60.1, 3699.2), (70, 3703.0)], N, force='BUY')
f = ev(L, 'ORDER_FILLED'); assert len(f) == 1 and f[0]['price'] == 3703.0 and x.pos == 1; print('5 kept order fills ok')
e, x, L = run(base + [(50, 3699.0), (60.1, 3699.2), (121, 3699.0)], N, force='BUY'); assert sum('expired' in l['reason'] for l in ev(L, 'ORDER_CANCELED')) == 1; print('6 expiry ok')
e, x, L = run(base + [(50, 3699.0), (55, 3695.0), (60.1, 3696.0)], N, force='BUY')
assert ev(L, 'TRADE_CLOSED') and x.pos == 0 and ev(L, 'TRADE_CLOSED')[0]['exit_reason'].startswith('order filled but'); print('7 rejected fill closed ok')
e, x, L = run(base + [(50, 3699.0), (55, 3695.0), (60.1, 3696.0)], N, force='SELL'); assert x.pos == -1 and not ev(L, 'TRADE_CLOSED'); print('8 matching fill stays ok')
e, x, L = run(base + [(50, 3699.0)], Config(candle_sec=60, lead_sec=10, mode='fade')); assert [(o['side'], o['kind']) for o in ev(L, 'ORDER_PLACED')] == [('SELL', 'limit'), ('BUY', 'limit')]; print('9 fade ok')
e, x, L = run(base + [(50, 3699.0)], Config(candle_sec=60, lead_sec=10, atr_mode='wilder'), hist=[{'t': -60 * (i + 1), 'o': 3698, 'h': 3699, 'l': 3697, 'c': 3698} for i in range(5)]); assert ev(L, 'RANGE')[0]['range'] > 0; print('10 wilder ok')

# 11. EXIT on reversal candle + MAX PROFIT log. BUY kept at candle 0, fills at 3703 in candle 1, runs to 3712, falls back, candle 1 closes
#     with a SELL signal (forced) -> position closed at the close of that candle; max profit = 3712 - 3703 = 9.
Q = Config(candle_sec=60, lead_sec=10, exit_on='opposite_signal')
logs = []; x = SimExchange(); e = Engine(x, Q, logs.append)
async def go():
    e.force = 'BUY'; e.force_sticky = False
    for ts, px in base + [(50, 3699.0), (60.1, 3699.2), (70, 3703.0), (80, 3712.0), (100, 3706.0)]: await e.on_tick(ts, px)
    e.force = 'SELL'
    await e.on_tick(120.5, 3705.0)
asyncio.run(go())
t = ev(logs, 'TRADE_CLOSED'); assert len(t) == 1, logs
t = t[0]; assert t['side'] == 'BUY' and t['entry'] == 3703.0 and t['exit'] == 3706.0 and t['max_price'] == 3712.0, t
assert t['max_pts'] == 9.0 and t['pnl_pts'] == 3.0 and t['left_pts'] == 6.0 and t['captured_pct'] == 33.3 and 'reversal candle' in t['exit_reason'], t
assert x.pos == 0; print('11 exit on reversal + max profit log ok', t['max_usdt'], t['pnl_usdt'], t['left_usdt'])

# 12. opposite_color exit: kept BUY filled, next candle closes RED -> exit (candle_type real, no signal)
C = Config(candle_sec=60, lead_sec=10, exit_on='opposite_color', candle_type='real')
logs = []; x = SimExchange(); e = Engine(x, C, logs.append)
async def go2():
    e.force = 'BUY'
    for ts, px in base + [(50, 3699.0), (60.1, 3699.2), (70, 3703.0), (90, 3704.0), (119, 3697.0)]: await e.on_tick(ts, px)
    await e.on_tick(121, 3697.0)
asyncio.run(go2()); t = ev(logs, 'TRADE_CLOSED'); assert len(t) == 1 and 'red' in t[0]['exit_reason'], logs; print('12 opposite colour exit ok')

# 13. exit_on none keeps the position
e, x, L = run(base + [(50, 3699.0), (60.1, 3699.2), (70, 3703.0), (121, 3701.0), (181, 3690.0)], N, force='BUY'); assert x.pos == 1 and not ev(L, 'TRADE_CLOSED'); print('13 exit off ok')
print('ALL PASS')
