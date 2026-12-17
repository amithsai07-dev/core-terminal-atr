"""Offline tests for the order-book multi-level engine."""
import asyncio
from book_engine.engine import BookEngine, BookConfig
from book_engine.sim import SimBookExchange


def seed():
    return [
        {'t': 0,   'o': 100.0, 'h': 101.0, 'l': 99.0, 'c': 100.5},
        {'t': 60,  'o': 100.5, 'h': 101.5, 'l': 99.5, 'c': 101.0},
        {'t': 120, 'o': 101.0, 'h': 102.0, 'l': 100.0, 'c': 101.5},
    ]


async def test_buy_ladder_5_green_then_red_ha_exit():
    events = []
    ex = SimBookExchange(tick=0.01, levels=6, base_qty=2.0, rng_seed=1)
    cfg = BookConfig(candle_sec=60, size_usdt=200.0, levels=4, target_p=0.90, reprice_sec=5.0, deadline_sec=15.0,
                     exit_candle='ha', trail_trigger_pts=0.0)
    eng = BookEngine(ex, cfg, log=events.append, history=seed())

    # Green signal candle (t=180..240) with low=99.20, close=102.00
    await eng.on_tick(180.0, 100.00)
    await eng.on_tick(195.0, 99.20)
    await eng.on_tick(235.0, 102.00)
    eng.force = 'BUY'
    await eng.on_tick(240.0, 102.00)

    placed = [e for e in events if e['ev'] == 'ORDER_PLACED']
    assert len(placed) >= 1, 'must place multi-level ladder orders from live order book'
    assert eng.pos is not None or eng.entry is not None
    # Sweep / fill remaining on deadline
    await eng.on_tick(256.0, 102.20)
    assert eng.pos is not None and eng.pos['side'] == 'BUY'
    assert eng.pos['sl'] == 99.20, f"SL should be signal candle low 99.20, got {eng.pos['sl']}"

    # 5 consecutive green candles -> position must stay open!
    px = 102.50
    for i in range(5):
        t0 = 240.0 + i * 60.0
        await eng.on_tick(t0 + 10.0, px)
        px += 1.0
        await eng.on_tick(t0 + 50.0, px)
        await eng.on_tick(t0 + 60.0, px)
    assert eng.pos is not None, 'must stay in trade during 5 green HA candles'
    assert len(eng.trades) == 0

    # Next candle closes strongly down -> RED Heikin Ashi candle -> must exit!
    t_red = 240.0 + 5 * 60.0
    await eng.on_tick(t_red + 10.0, 100.00)
    await eng.on_tick(t_red + 60.0, 100.00)
    assert eng.pos is None, 'must exit on opposite-color (RED) HA candle close'
    assert len(eng.trades) == 1
    assert 'opposite HA candle (RED)' in eng.trades[0]['exit_reason']
    print('1 buy multi-level + 5 green HA + red HA exit ok')


async def test_sell_sl_at_signal_high():
    events = []
    ex = SimBookExchange(tick=0.01, levels=6, base_qty=2.0, rng_seed=2)
    cfg = BookConfig(candle_sec=60, size_usdt=200.0, levels=4, target_p=0.90, reprice_sec=5.0, deadline_sec=15.0,
                     exit_candle='ha', trail_trigger_pts=0.0)
    eng = BookEngine(ex, cfg, log=events.append, history=seed())

    # Red signal candle (t=180..240) with high=104.50, close=101.00
    await eng.on_tick(180.0, 103.00)
    await eng.on_tick(195.0, 104.50)
    await eng.on_tick(235.0, 101.00)
    eng.force = 'SELL'
    await eng.on_tick(240.0, 101.00)
    await eng.on_tick(256.0, 100.80)
    assert eng.pos is not None and eng.pos['side'] == 'SELL'
    assert eng.pos['sl'] == 104.50

    # Price hits SL at 104.50 -> immediate exit
    await eng.on_tick(260.0, 104.55)
    assert eng.pos is None
    assert len(eng.trades) == 1 and 'SL hit' in eng.trades[0]['exit_reason']
    print('2 sell SL at signal candle high ok')


async def test_reprice_and_cancel_logged():
    events = []
    ex = SimBookExchange(tick=0.01, levels=6, base_qty=2.0, rng_seed=3)
    cfg = BookConfig(candle_sec=60, size_usdt=200.0, levels=4, target_p=0.50, reprice_sec=3.0, deadline_sec=10.0)
    eng = BookEngine(ex, cfg, log=events.append, history=seed())

    await eng.on_tick(180.0, 100.00)
    eng.force = 'BUY'
    await eng.on_tick(240.0, 100.00)
    # Move price slightly up (> 2 ticks) so unfilled passive legs cancel and reprice
    await eng.on_tick(241.0, 100.10)
    await eng.on_tick(251.0, 100.15)
    canceled = [e for e in events if e['ev'] == 'ORDER_CANCELED']
    filled = [e for e in events if e['ev'] == 'ORDER_FILLED']
    assert len(canceled) >= 1, 'unfilled orders must log ORDER_CANCELED on reprice/deadline'
    assert len(filled) >= 1, 'fills must log ORDER_FILLED'
    print('3 reprice + cancel + fill logging ok')


async def test_math_ha_indicator_auto_triggers():
    events = []
    ex = SimBookExchange(tick=0.01, levels=6, base_qty=2.0, rng_seed=4)
    cfg = BookConfig(candle_sec=60, size_usdt=200.0, levels=4, target_p=0.90, reprice_sec=5.0, deadline_sec=10.0,
                     indicator='terminal', sig={'wick': True}, wick_ratio=0.5, wick_trend=1, wick_confirm=1)
    # Seed 2 bars, then form a red HA bar with deep lower wick, then a green HA confirm bar
    hist = [
        {'t': 0,  'o': 102.0, 'h': 102.5, 'l': 100.0, 'c': 100.5},
        {'t': 60, 'o': 100.5, 'h': 101.0, 'l': 94.0,  'c': 99.5},   # HA red with big lower wick
    ]
    eng = BookEngine(ex, cfg, log=events.append, history=hist)
    # Bar at t=120..180 closes strong green above low=94 -> triggers mathematical Wick Reversal BUY automatically
    await eng.on_tick(120.0, 99.5)
    await eng.on_tick(175.0, 103.5)
    await eng.on_tick(180.0, 103.5)
    sig_ev = [e for e in events if e['ev'] == 'SIGNAL_ENTRY']
    assert len(sig_ev) == 1 and sig_ev[0]['side'] == 'BUY', f'expected auto BUY signal, got {sig_ev}'
    print('4 mathematical HA wick indicator auto-triggers order ok')


async def test_immediate_buy_after_exit():
    events = []
    ex = SimBookExchange(tick=0.01, levels=6, base_qty=2.0, rng_seed=5)
    cfg = BookConfig(candle_sec=60, size_usdt=200.0, levels=4, target_p=0.90, reprice_sec=5.0, deadline_sec=10.0,
                     exit_candle='ha', trail_trigger_pts=0.0)
    eng = BookEngine(ex, cfg, log=events.append, history=seed())

    # Enter SELL
    await eng.on_tick(180.0, 102.0)
    eng.force = 'SELL'
    await eng.on_tick(240.0, 101.0)
    await eng.on_tick(251.0, 101.0)
    assert eng.pos is not None and eng.pos['side'] == 'SELL'

    # Next candle closes GREEN (exits SELL) AND fires immediate BUY signal
    await eng.on_tick(260.0, 103.5)
    eng.force = 'BUY'
    await eng.on_tick(300.0, 103.5)
    assert len(eng.trades) == 1 and eng.trades[0]['side'] == 'SELL'
    assert eng.entry is not None and eng.entry['side'] == 'BUY', 'must immediately start BUY entry after SELL exit'
    await eng.on_tick(311.0, 103.6)
    assert eng.pos is not None and eng.pos['side'] == 'BUY'
    print('5 immediate BUY after SELL exit on same candle ok')


async def test_trailing_stop_and_real_candle_exit():
    events = []
    ex = SimBookExchange(tick=0.01, levels=6, base_qty=2.0, rng_seed=6)
    cfg = BookConfig(candle_sec=60, size_usdt=200.0, levels=4, target_p=0.90, reprice_sec=5.0, deadline_sec=10.0,
                     exit_candle='real', trail_trigger_pts=4.0, trail_giveback_pct=0.40)
    eng = BookEngine(ex, cfg, log=events.append, history=seed())

    # Enter BUY around 101.0, SL at 99.0
    await eng.on_tick(180.0, 99.0)
    eng.force = 'BUY'
    await eng.on_tick(240.0, 101.0)
    await eng.on_tick(251.0, 101.0)
    assert eng.pos is not None and eng.pos['side'] == 'BUY'
    entry_px = eng.pos['avg']

    # Price rallies +6.0 pts -> MFE=6.0 >= 4.0 -> trail SL locks 60% of +6.0 (+3.6 above entry)
    await eng.on_tick(260.0, entry_px + 6.0)
    assert eng.pos['sl'] > entry_px + 3.0, f"expected trailed SL > entry+3.0, got {eng.pos['sl']}"
    # Pullback hits trailed SL -> exits in profit!
    await eng.on_tick(270.0, eng.pos['sl'] - 0.05)
    assert eng.pos is None and eng.trades[0]['pnl_pts'] > 3.0

    # Test real-candle exit: enter BUY at 105.0, next real candle is red (105.0 -> 104.2) -> exits immediately
    await eng.on_tick(295.0, 105.0)
    eng.force = 'BUY'
    await eng.on_tick(300.0, 105.0)
    await eng.on_tick(311.0, 105.0)
    await eng.on_tick(355.0, 104.2)
    await eng.on_tick(360.0, 104.2)
    assert eng.pos is None and 'opposite REAL candle (RED)' in eng.trades[1]['exit_reason']
    print('6 trailing stop profit lock + real-candle exit ok')


async def main():
    await test_buy_ladder_5_green_then_red_ha_exit()
    await test_sell_sl_at_signal_high()
    await test_reprice_and_cancel_logged()
    await test_math_ha_indicator_auto_triggers()
    await test_immediate_buy_after_exit()
    await test_trailing_stop_and_real_candle_exit()
    print('ALL PASS')


if __name__ == '__main__':
    asyncio.run(main())
