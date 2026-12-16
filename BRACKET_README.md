# ATR bracket engine: integration

Copy these into your project (same folders), replacing `server.py` and `web/index.html`:

    bracket/            new package (engine, live adapter, simulator, tests)
    server.py           patched (engine switch, bracket routes, feed hooks)
    web/index.html      patched (header: engine switch + Bracket link)
    web/bracket.html    new page
    web/engine.js       new (header switch)

No new packages. Restart `./start.sh`.

## Switch between the two engines
Header, left of ARM: **SIGNAL ENGINE | ATR BRACKET** (also on the Bracket page). Only one runs.

| | Signal engine (previous) | ATR bracket (new) |
|---|---|---|
| Orders | after a signal candle closes: market / smart-limit, then SL / TP | before the candle closes: stop order each side, kept only for the signal side |
| Needs | ARM | Start on the Bracket page |
| Exit | SL / TP indicator | close of the first reversal candle |

- Both always start OFF after a restart (engine = signal, ARM off, bracket stopped).
- Switching to ATR bracket disarms auto-trading. ARM is refused while bracket is selected.
- Switching to signal engine cancels pending bracket orders. Open bracket positions are still closed on their reversal candle. Auto-trading stays OFF until you ARM it.

## Multiple instruments
The Bracket page has an **Instruments** list. Add as many as you like (max 20): symbol, interval and size in USDT per order. Each instrument runs its **own engine, orders and exit at the same time**, with its own queue, so a slow order on one symbol never delays another.
- Start / Stop / Remove per instrument, or **Start all / Stop all**. Change the size any time (applies to new orders).
- Shared settings (signal, lead time, mode, exit rule) apply to every instrument.
- One instrument per symbol (the exchange position is per symbol). Each can use a different interval.
- Stop = cancel pending orders; open positions are still closed on their reversal candle. Remove only when stopped and flat.
- The **Show** filter limits orders, positions, trades and log to one symbol. Totals are per instrument and combined.
- Each instrument opens a candle feed for its symbol / interval automatically. Your instruments list is saved; they always start stopped.

## Bracket engine rules
1. `lead_sec` (default 15 s) before the close: range = high - low of the forming candle. BUY stop at high + range, SELL stop at low - range (testnet, STOP_MARKET, last price trigger).
2. Close: BUY signal keeps BUY and cancels SELL. SELL signal keeps SELL and cancels BUY. No signal cancels both. A side that already executed but is not kept is closed at market.
3. Signal = Wick Reversal (change of direction) by default, 0.5 / 1 / 1, Heikin Ashi. Any terminal indicator can be picked.
4. Exit: an executed order is closed at market (reduce-only) at the close of the first reversal candle. Choose *Opposite signal* (default: the signal fires the other way) or *Opposite colour*.
5. Kept orders live 1 more candle, then expire.

## Max-profit log
Every closed trade is logged with: entry, exit, made (pts, USDT), **max possible** (best price from fill to exit, its time, pts, USDT), max against, left on the table, % captured, candles held, exit reason.
Shown on the Bracket page, in the Activity feed, and saved to `logs/bracket_trades.csv`. Events: `logs/bracket_events.jsonl`.
Accuracy: a stop order fills the first time price crosses its level, so every later high / low counts exactly. Max-against in the fill candle is sampled (about 4 per second), so it can be slightly understated.

## Test without risk
    python -m bracket.sim_terminal      # http://localhost:8010, one simulated instrument: steer the price, force signals
    python -m bracket.test_bracket      # engine tests
    python -m bracket.test_live         # live adapter vs a fake exchange, two instruments at once

## Not verified
The live adapter was tested against a fake exchange only (no network here). First real run: use a small `Size per order`, watch the first cycle.
