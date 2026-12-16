"""Live adapter test against an in-process fake Binance testnet. From the project root: python -m bracket.test_live"""
import asyncio, tempfile, json
from bracket.live import Bracket

class FakeBinance:
    def __init__(s): s.algo, s.orders, s.n, s.fail_delete, s.log, s.px, s.slow = {}, {}, 100, 0, [], 3700.0, {}
    async def signed(s, method, path, **p):
        s.log.append((method, path, p))
        if path == '/fapi/v1/algoOrder':
            if method == 'POST':
                if s.slow.get(p['symbol']): await asyncio.sleep(s.slow[p['symbol']])
                s.n += 1; s.algo[s.n] = {**p, 'algoId': s.n, 'algoStatus': 'NEW'}; return {'algoId': s.n, 'algoStatus': 'NEW'}
            a = s.algo[int(p['algoId'])]
            if method == 'DELETE':
                if s.fail_delete: s.fail_delete -= 1; raise RuntimeError('network down')
                if a['algoStatus'] != 'NEW': raise RuntimeError('-2011 order not found / already triggered')
                a['algoStatus'] = 'CANCELED'; return {'algoStatus': 'CANCELED'}
            return a
        if path == '/fapi/v1/order':
            if method == 'POST':
                s.n += 1; px = s.px; s.orders[s.n] = {'orderId': s.n, 'avgPrice': f'{px}', 'executedQty': p['quantity'], 'status': 'FILLED', **p}; return s.orders[s.n]
            return s.orders[int(p['orderId'])]
        raise RuntimeError('unexpected ' + path)
    def trigger(s, algo_id, px):
        s.n += 1; s.orders[s.n] = {'orderId': s.n, 'avgPrice': f'{px}', 'executedQty': s.algo[algo_id]['quantity'], 'status': 'FILLED'}
        s.algo[algo_id].update(algoStatus='TRIGGERED', actualOrderId=s.n)

async def main():
    fb = FakeBinance(); clock = [0.0]; evs = []
    d = dict(root=tempfile.mkdtemp(), ev=lambda k, m, **x: evs.append((k, m)), signed=fb.signed, now=lambda: clock[0],
             info=lambda sym: asyncio.sleep(0, {'step': .01, 'min': .01, 'dec': 2, 'notional': 5, 'tick': .01, 'pdec': 2}),
             qty_for=lambda f, px, usd: f"{usd / px:.2f}")
    br = Bracket(d); br.update({'leadSec': 15, 'exitOn': 'opposite_signal'})
    br.insts.clear(); xau = br.add_inst('XAUUSDT', '5m', 3700); eth = br.add_inst('ETHUSDT', '5m', 3000)
    try: br.add_inst('xauusdt', '1m', 100); raise SystemExit('duplicate symbol accepted')
    except ValueError: print('0 one instrument per symbol ok')
    hist = [{'t': i * 1000, 'o': 3698, 'h': 3699, 'l': 3697, 'c': 3698} for i in range(-20, 0)]
    await br.enable(xau.key, hist); await br.enable(eth.key, hist)
    ex, ee = xau.eng, eth.eng
    def k(sym, t, o, h, l, c, x, now, closed=None):
        clock[0] = now; br.kline({'sym': sym, 'iv': '5m', 'mkt': 'futures', 'type': 'real'}, {'t': t * 1000, 'o': o, 'h': h, 'l': l, 'c': c, 'x': x}, closed)
    async def settle(t=0.25): await asyncio.sleep(t)
    # both instruments, same candle, different prices; ETH orders are slow (0.6 s each) and must not delay XAU
    fb.slow['ETHUSDT'] = 0.6
    k('XAUUSDT', 0, 3698.5, 3700.05, 3697.77, 3699, False, 286); k('ETHUSDT', 0, 3000, 3010, 2990, 3005, False, 286); await settle(0.4)
    posts = [x for x in fb.log if x[0] == 'POST' and x[1] == '/fapi/v1/algoOrder']
    xp = [(p[2]['side'], p[2]['triggerPrice']) for p in posts if p[2]['symbol'] == 'XAUUSDT']
    assert xp == [('BUY', '3702.33'), ('SELL', '3695.49')], xp; print('1 XAU orders placed while ETH is still slow ok')
    await settle(1.5)
    ep = [(p[2]['side'], p[2]['triggerPrice']) for p in posts + [x for x in fb.log if x[0] == 'POST' and x[1] == '/fapi/v1/algoOrder' and x not in posts] if p[2]['symbol'] == 'ETHUSDT']
    assert sorted(set(ep)) == [('BUY', '3030.00'), ('SELL', '2970.00')], ep; print('2 ETH orders at its own range (20 -> 3030 / 2970) ok')
    fb.slow.clear(); ex.force = 'BUY'; ee.force = 'SELL'
    c0 = {'t': 0, 'o': 3698.5, 'h': 3700.05, 'l': 3697.77, 'c': 3699}; e0 = {'t': 0, 'o': 3000, 'h': 3010, 'l': 2990, 'c': 3005}
    k('XAUUSDT', 0, 3698.5, 3700.05, 3697.77, 3699, True, 300.2, [c0]); k('ETHUSDT', 0, 3000, 3010, 2990, 3005, True, 300.2, [e0]); await settle(0.8)
    st = {(a['symbol'], a['side']): a['algoStatus'] for a in fb.algo.values()}
    assert st[('XAUUSDT', 'BUY')] == 'NEW' and st[('XAUUSDT', 'SELL')] == 'CANCELED' and st[('ETHUSDT', 'SELL')] == 'NEW' and st[('ETHUSDT', 'BUY')] == 'CANCELED', st
    print('3 XAU kept BUY, ETH kept SELL (independent signals) ok')
    # XAU BUY triggers and runs to 3712; ETH SELL triggers and runs down to 2980
    k('XAUUSDT', 300, 3699, 3701, 3698, 3700, False, 400); k('ETHUSDT', 300, 3005, 3006, 3000, 3002, False, 400); await settle()
    fb.trigger(next(i for i, a in fb.algo.items() if a['symbol'] == 'XAUUSDT' and a['side'] == 'BUY'), 3702.4)
    fb.trigger(next(i for i, a in fb.algo.items() if a['symbol'] == 'ETHUSDT' and a['side'] == 'SELL'), 2970.0)
    k('XAUUSDT', 300, 3699, 3712, 3698, 3710, False, 450); k('ETHUSDT', 300, 3005, 3006, 2965, 2975, False, 450); await settle(1.3)
    k('XAUUSDT', 300, 3699, 3712, 3698, 3706, False, 500); k('ETHUSDT', 300, 3005, 3006, 2960, 2965, False, 500); await settle(1.3)
    assert len(ex.pos) == 1 and len(ee.pos) == 1; print('4 both fills detected independently ok')
    ex.force = 'SELL'; ee.force = 'BUY'; fb.px = 3705.0
    k('XAUUSDT', 300, 3699, 3712, 3698, 3705, True, 600.3, [c0, {'t': 300, 'o': 3699, 'h': 3712, 'l': 3698, 'c': 3705}])
    k('ETHUSDT', 300, 3005, 3006, 2960, 2968, True, 600.3, [e0, {'t': 300, 'o': 3005, 'h': 3006, 'l': 2960, 'c': 2968}]); await settle(0.8)
    by = {t['sym']: t for t in br.trades}; assert set(by) == {'XAUUSDT', 'ETHUSDT'}, br.trades
    x, e = by['XAUUSDT'], by['ETHUSDT']
    assert x['max_price'] == 3712 and x['max_pts'] == 9.6 and e['side'] == 'SELL' and e['max_price'] == 2960 and e['max_pts'] == 10.0, (x, e)
    print('5 both exited on their reversal candle; XAU max', x['max_usdt'], 'made', x['pnl_usdt'], '| ETH max', e['max_usdt'], 'made', e['pnl_usdt'])
    v = br.view(lambda s, i: 3705.0); assert v['totals']['n'] == 2 and {r['sym'] for r in v['instruments']} == {'XAUUSDT', 'ETHUSDT'} and all(r['totals']['n'] == 1 for r in v['instruments']); print('6 view: per-instrument and combined totals ok')
    csv = (__import__('pathlib').Path(d['root']) / 'logs' / 'bracket_trades.csv').read_text(); assert 'XAUUSDT' in csv and 'ETHUSDT' in csv; print('7 trades.csv has both symbols ok')
    # stop one instrument only: ETH engine winds down, XAU untouched
    await br.disable(eth.key); await settle(0.6)
    assert xau.accepting and not eth.accepting and eth.eng is None; print('8 stop one instrument, the other keeps running ok')
    try: br.remove_inst(xau.key); raise SystemExit('removed running instrument')
    except ValueError: pass
    br.remove_inst(eth.key); assert eth.key not in br.insts; print('9 remove only when stopped ok')
    await br.disable_all(); await settle(0.6); await br.stop(); print('ALL PASS')
asyncio.run(main())
