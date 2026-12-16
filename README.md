# Core Terminal

Live charting, signal evaluation, and automated order execution terminal for **Binance USDT-M Futures Testnet** — featuring a browser front end, Python (`aiohttp`) backend, C++ exit engine, and the **ATR Bracket Engine**.

> **Testnet only.** The backend refuses to start unless `testnet` in `config.json` points to a testnet/demo host. Nothing here is financial advice.

---

## System Architecture

```mermaid
flowchart LR
    subgraph UI["Browser UI (localhost:8001)"]
        IDX["Terminal (index.html)\nCharts · Signals · Orders · Positions"]
        BRK["ATR Bracket (bracket.html)\nMulti-Symbol Controls · MFE/MAE Log"]
        MAN["Manual Trade (manual.html)"]
        SIM["Simulator UI (:8010)\nSteerable Price · Event Log"]
    end

    subgraph BE["Python Backend (server.py)"]
        FEED["Kline Feed Watcher\nFutures WS (/public/ws)\n+ 1.5s REST Fallback"]
        PIN["Pinned Background Watch\n(state.json)"]
        SIG["Signal Engine\n(indicators.py)"]
        BR["ATR Bracket Engine\n(bracket/live.py + engine.py)"]
        EX["Exit Manager\n(exits.py)"]
    end

    subgraph BIN["Binance USDT-M Futures Testnet"]
        REST["REST API\n/fapi/v1/algoOrder · /order"]
        MKT["Market Data\n/fapi/v1/klines · depth"]
    end

    CPP["C++ Exit Engine\n(engine/exit_engine)"]

    IDX <-->|REST + SSE /events| BE
    BRK <-->|/api/bracket| BE
    MAN <-->|/api/manual| BE
    MKT -->|WS / REST| FEED
    PIN --> FEED
    FEED --> SIG
    FEED --> BR
    SIG -->|Market / Smart Limit| REST
    BR -->|STOP_MARKET / MARKET| REST
    EX <-->|stdin / stdout| CPP
    SIG --> EX
```

---

## ATR Bracket Engine Lifecycle

Every candle, `lead_sec` before close, the engine reads the forming candle's range (`ATR = high - low`) and places stop orders on both sides (`upper = high + range`, `lower = low - range`):

```mermaid
flowchart TD
    A["Forming Candle\n(lead_sec before close)"] --> B["Compute Range = High - Low\nUpper = High + Range\nLower = Low - Range"]
    B --> C["Place Pair (STOP_MARKET)\nBUY @ Upper | SELL @ Lower"]
    C --> D{"Candle Closes\nCheck Signal"}
    D -->|"No Signal"| E["Cancel Both Orders\n(Close any rejected fill)"]
    D -->|"BUY Signal"| F["Keep BUY Order\nCancel SELL Order\n(Close SELL if filled)"]
    D -->|"SELL Signal"| G["Keep SELL Order\nCancel BUY Order\n(Close BUY if filled)"]
    F --> H{"Kept Order Fills?"}
    G --> H
    H -->|"No (keep_candles)"| I["Expire & Cancel"]
    H -->|"Yes"| J["Open Position\nTrack MFE / MAE\nExit on Reversal Candle"]
```

---

## Modules

| Module | Purpose |
|---|---|
| **Charts** | Up to 6 windows, USDT-M Futures, Heikin Ashi / Candles, drawing tools, replay, candle order-book inspector |
| **Indicators** | Wick Breakout · Instant 3rd-candle · Trend Capture · Reversal Capture · Wick Reversal · SL/TP · Levels · Zig-zag |
| **Signal Engine** | Market & probability-weighted Smart Limit execution with C++ SL/TP exit engine |
| **ATR Bracket Engine** | Multi-instrument pre-close bracket stop orders, signal filtering, reversal exits, and MFE/MAE max-profit logging (`bracket.html`) |
| **Standalone Simulator** | Isolated test terminal (`python -m bracket.sim_terminal` on `:8010`) with steerable price direction and full event log |
| **Background Watch** | Pin any symbol/timeframe in **Execution → Trade windows** to keep evaluating signals and executing orders even when tabs/windows are closed |
| **Dock Ledger** | **Positions** · **Orders** (live open & algo orders) · **Activity** · **History** |

---

## Project Structure

```text
core-terminal/
├── server.py                  Backend HTTP API, SSE events, WS + REST kline feeds
├── indicators.py              Backend indicator calculations
├── exits.py                   Exit manager (bridges to C++ exit_engine)
├── trades.py                  Trade ledger & round-trip builder
├── book.py                    Order book snapshot recorder (SQLite)
├── config.json                Default terminal configuration
├── bracket/
│   ├── engine.py              Exchange-agnostic ATR bracket engine
│   ├── live.py                Binance Futures Testnet adapter + multi-instrument manager
│   ├── signals.py             Signal & candle-colour adapter
│   ├── sim.py                 Steerable PriceSim & SimExchange
│   ├── sim_terminal.py        Standalone simulator web server (:8010)
│   ├── sim_web/index.html     Simulator UI
│   ├── test_bracket.py        Engine unit tests
│   └── test_live.py           Multi-instrument live adapter tests
├── engine/                    C++20 exit engine source
├── web/                       Browser UI (index.html, bracket.html, manual.html, trades.html)
├── test_exits.py              Offline exit engine tests
├── start.sh / start.bat       Launch scripts
└── build_engine.sh            C++ exit engine build script
```

---

## Quick Start

Requirements: Python 3.9+ (and C++20 compiler, Boost ≥ 1.74 headers, OpenSSL for the C++ exit engine).

```bash
# 1. Start the terminal
./start.sh                  # macOS / Linux
start.bat                   # Windows

# 2. Open in browser
http://localhost:8001               # Main Terminal
http://localhost:8001/bracket.html  # ATR Bracket Engine

# 3. Optional: Run standalone ATR Bracket Simulator
.venv/bin/python -m bracket.sim_terminal   # http://localhost:8010
```

**API Credentials:** Open **Execution → API credentials**, paste your Binance Futures Testnet API key & secret, and click **Verify & save** (saved to `.env`, git-ignored).

---

## Branches

| Branch | Description |
|---|---|
| `main` | Integrated terminal (Signal Engine + ATR Bracket Engine + Futures-only + REST fallback + Orders dock) |
| `feat/atr-bracket-engine` | ATR Bracket engine (`bracket/`), standalone simulator, and `bracket.html` integration |
| `feat/terminal-reliability` | Futures-only mode, 1.5s REST kline fallback, pinned background watch, and **Orders** dock tab |

---

## Tests

```bash
.venv/bin/python -m bracket.test_bracket   # ATR bracket engine tests
.venv/bin/python -m bracket.test_live      # Live adapter multi-instrument tests
.venv/bin/python test_exits.py             # Exit engine tests
```

---

## Security

- API credentials live in `.env` / `env.txt` (git-ignored). Secrets are never sent back to the browser.
- The server binds to `127.0.0.1` only and refuses non-testnet hosts.
- Auto-trading and the ATR Bracket engine always start **OFF** on restart.
