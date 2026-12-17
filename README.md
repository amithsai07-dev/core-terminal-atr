# Core Terminal

Live charting, mathematical Heikin-Ashi signal evaluation, and automated order execution terminal for **Binance USDT-M Futures Testnet** — featuring a browser front end, Python (`aiohttp`) backend, C++ exit engine, **ATR Bracket Engine**, and **Book Ladder Engine**.

> **Testnet only.** The backend refuses to start unless `testnet` in `config.json` points to a testnet/demo host. Nothing here is financial advice.

---

## System Architecture

```mermaid
flowchart LR
    subgraph UI["Browser UI (localhost:8001)"]
        IDX["Terminal (index.html)\nCharts · Signals · Orders · Positions"]
        BRK["ATR Bracket (bracket.html)\nPre-Close Stop Brackets"]
        BKP["Book Ladder (book.html)\nMulti-Level L2 Execution"]
        MAN["Manual Trade (manual.html)"]
        SIM1["ATR Bracket Sim (:8010)"]
        SIM2["Book Ladder Sim (:8011)"]
    end

    subgraph BE["Python Backend (server.py)"]
        FEED["Kline Feed Watcher\nFutures WS (/public/ws)\n+ 1.5s REST Fallback"]
        PIN["Pinned Background Watch\n(state.json)"]
        SIG["Signal Engine\n(indicators.py)"]
        BR["ATR Bracket Engine\n(bracket/live.py + engine.py)"]
        BK["Book Ladder Engine\n(book_engine/live.py + engine.py)"]
        EX["Exit Manager\n(exits.py)"]
    end

    subgraph BIN["Binance USDT-M Futures Testnet"]
        REST["REST API\n/fapi/v1/order · /algoOrder"]
        MKT["Market Data\n/fapi/v1/klines · depth · aggTrades"]
    end

    CPP["C++ Exit Engine\n(engine/exit_engine)"]

    IDX <-->|REST + SSE /events| BE
    BRK <-->|/api/bracket| BE
    BKP <-->|/api/book_engine| BE
    MAN <-->|/api/manual| BE
    MKT -->|WS / REST| FEED
    PIN --> FEED
    FEED --> SIG
    FEED --> BR
    FEED --> BK
    SIG -->|Market / Smart Limit| REST
    BR -->|STOP_MARKET / MARKET| REST
    BK -->|L2 LIMIT Ladder / MARKET| REST
    EX <-->|stdin / stdout| CPP
    SIG --> EX
```

---

## Book Ladder Engine Lifecycle

```mermaid
flowchart TD
    A["Closed Heikin-Ashi Candle"] --> B["Evaluate Mathematical HA Indicators\n(Wick · Instant · Breakout · Trend · Reversal)"]
    B -->|"No Signal"| A
    B -->|"BUY / SELL Signal"| C["Arm Stop Loss\nBUY: SL = Signal Low\nSELL: SL = Signal High"]
    C --> D["Read Live L2 Order Book & Flow μ\nCompute Probability-Weighted LIMIT Ladder"]
    D --> E["Place Multi-Level LIMIT Orders\n(+ Marketable Cross Share if needed)"]
    E --> F{"Filled?"}
    F -->|"Price moved > 2 ticks\nor reprice_sec elapsed"| G["Cancel Unfilled Legs\nRe-Ladder on New Book"] --> E
    F -->|"deadline_sec elapsed"| H["Cancel Unfilled Legs\nSweep Remainder @ MARKET"] --> I["Open Position"]
    F -->|"Yes"| I
    I --> J{"Exit Condition"}
    J -->|"Live Tick hits SL"| K["MARKET Exit (SL Hit)"]
    J -->|"Opposite-Color HA\nCandle Closes"| L["MARKET Exit (HA Reversal)"]
```

---

## ATR Bracket Engine Lifecycle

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

## Mathematical Formulation

### 1. Heikin-Ashi Bars & Geometry
Given raw OHLC bar $(O_t, H_t, L_t, C_t)$:

$$\text{HA}_{C,t} = \frac{O_t + H_t + L_t + C_t}{4}, \qquad \text{HA}_{O,t} = \begin{cases} \frac{O_0 + C_0}{2} & t = 0 \\ \frac{\text{HA}_{O,t-1} + \text{HA}_{C,t-1}}{2} & t > 0 \end{cases}$$

$$\text{HA}_{H,t} = \max(H_t, \text{HA}_{O,t}, \text{HA}_{C,t}), \qquad \text{HA}_{L,t} = \min(L_t, \text{HA}_{O,t}, \text{HA}_{C,t})$$

$$\text{dir}_t = \operatorname{sgn}(\text{HA}_{C,t} - \text{HA}_{O,t}) \in \{-1, 0, +1\}, \qquad \text{Body}_t = |\text{HA}_{C,t} - \text{HA}_{O,t}|$$

$$\text{UpperWick}_t = \text{HA}_{H,t} - \max(\text{HA}_{O,t}, \text{HA}_{C,t}), \qquad \text{LowerWick}_t = \min(\text{HA}_{O,t}, \text{HA}_{C,t}) - \text{HA}_{L,t}$$

### 2. All Signal Indicators (Mathematical Definitions)

```mermaid
flowchart TD
    OHLC["Closed OHLC Bars"] --> HA["Heikin-Ashi Transform\n(dir, Body, UpperWick, LowerWick)"]
    HA --> W["Wick Reversal\nwick > ratio * body + confirm"]
    HA --> I["Instant 3rd\nGRG / RGR + High/Low break"]
    HA --> B["Wick Breakout\nGRG / RGR arm -> Close > Hi / < Lo"]
    HA --> T["Trend Capture\nRun >= min -> Pullback -> Resume"]
    HA --> R["Reversal Capture\nBig >= big -> Base -> Pullback -> Resume"]
    W & I & B & T & R -->|"Signal (BUY / SELL)"| EXEC["Active Execution Engine\n(Signal / ATR Bracket / Book Ladder)"]
```

1. **Wick Reversal (`run_wick`):** For signal bar $j = i - k_{\text{confirm}}$ after a same-direction streak $\text{run}_j \ge T_{\min}$:
   - **BUY:** $\text{dir}_j = -1$, $\text{LowerWick}_j > r \cdot \text{Body}_j$, and $\forall m \in \{j+1, \dots, i\}: \text{dir}_m = +1 \land \text{HA}_{L,m} > \text{HA}_{L,j}$.
   - **SELL:** $\text{dir}_j = +1$, $\text{UpperWick}_j > r \cdot \text{Body}_j$, and $\forall m \in \{j+1, \dots, i\}: \text{dir}_m = -1 \land \text{HA}_{H,m} < \text{HA}_{H,j}$.

2. **Instant 3rd-Candle (`run_instant`):** Non-overlapping 3-bar direction alternation at $(i-2, i-1, i)$:
   - **BUY:** $(\text{dir}_{i-2}, \text{dir}_{i-1}, \text{dir}_i) = (+1, -1, +1) \land \text{HA}_{H,i} > \text{HA}_{H,i-1}$.
   - **SELL:** $(\text{dir}_{i-2}, \text{dir}_{i-1}, \text{dir}_i) = (-1, +1, -1) \land \text{HA}_{L,i} < \text{HA}_{L,i-1}$.

3. **Wick Breakout (`run_breakout`):** 3-bar alternation $(+1,-1,+1)$ or $(-1,+1,-1)$ arms breakout levels $H_{\text{arm}} = \text{HA}_{H,i-1},\; L_{\text{arm}} = \text{HA}_{L,i-1}$. On any subsequent bar $m > i$:
   - **BUY** if $\text{HA}_{C,m} > H_{\text{arm}}$; **SELL** if $\text{HA}_{C,m} < L_{\text{arm}}$.

4. **Trend Capture (`run_trend`):** State machine over $\text{dir}_t$:
   - **Trend** accumulates $\text{run} \ge T_{\min}$ in direction $d \in \{-1, +1\}$ $\rightarrow$ **Pullback** of $1 \le \text{pb} \le P_{\max}$ opposite bars $\rightarrow$ **Resume** of $\text{res} \ge R_{\min}$ bars back in direction $d$ fires **BUY** ($d=+1$) or **SELL** ($d=-1$).

5. **Reversal Capture (`run_reversal`):** 3-stage state machine:
   - **Big Trend** ($\text{run} \ge B_{\min}$ in $d$) arms reversal $\rightarrow$ **Base** ($\ge U_{\min}$ bars in $-d$) $\rightarrow$ **Pullback** ($\le P_{\max}$ bars in $d$) $\rightarrow$ **Resume** ($\ge R_{\min}$ bars in $-d$) fires **SELL** ($d=+1$) or **BUY** ($d=-1$).

6. **SL / TP & Chart Overlays:**
   - **SL / TP (`sltp_resolve`):** $\text{SL}$ at signal candle low/high (breach checked against real candles); $\text{TP}$ on first opposite-color candle after $\ge \text{minTrend}$ trend candles.
   - **Chart Overlays (`web/levels.js`, `web/indicator.js`):** `ADH` / `ADL` / `4H` / `1H HH/HL` levels, Zig-Zag, Volume, EMA 20/50, SMA 200, Bollinger Bands, VWAP, RSI 14.

### 3. Order-Book Multi-Level Ladder (Book Ladder Engine)
For $L$ price levels $\{p_1, \dots, p_L\}$ on our side of the book, queue ahead $Q_{\text{ahead}}(p_j)$, estimated order slice $q_{\text{est}} = Q_{\text{total}} / L$, and expected aggressor flow $\mu$ over horizon $\Delta t$:

$$P_j = \exp\!\left(-\frac{Q_{\text{ahead}}(p_j) + q_{\text{est}}}{\mu}\right), \qquad w_j = \frac{P_j}{\sum_{m=1}^{L} P_m}, \qquad E[P_{\text{passive}}] = \sum_{j=1}^{L} w_j P_j$$

To achieve target execution probability $P_{\text{target}}$ (default $0.90$), the marketable cross share $c$ at the touch (`ask_0` for BUY, `bid_0` for SELL) is:

$$c = \operatorname{clip}\!\left(\frac{P_{\text{target}} - E[P_{\text{passive}}]}{1 - E[P_{\text{passive}}]},\; 0,\; 1\right), \qquad q_j = (1 - c)\, Q_{\text{total}}\, w_j$$

### 4. Stop Loss, Trailing Profit Lock & Exit Rules (Book Ladder Engine)
- **Initial Stop Loss:** $\text{SL}_{\text{BUY}} = \min(\text{HA}_{L,j}, L_j) - \delta_{\text{buf}}$, $\quad \text{SL}_{\text{SELL}} = \max(\text{HA}_{H,j}, H_j) + \delta_{\text{buf}}$.
- **Trailing Profit Lock:** Once $\text{MFE} = (\text{Best} - \text{Entry}) \cdot d \ge \Delta_{\text{trigger}}$ (default $4.0\text{ pts}$), SL ratchets to lock $(1 - \gamma)$ of peak profit ($\gamma = 0.40$):
  $$\text{SL}_{\text{trail}} = \text{Best} - d \cdot \gamma \cdot \text{MFE}$$
- **Candle Exit:** Exit at market on the close of the first subsequent candle $t > t_{\text{entry}}$ with opposite **Real** (default) or **Heikin-Ashi** color.

### 5. ATR Bracket Projections (ATR Bracket Engine)
$$\text{Range} = H - L, \qquad \text{Upper} = H + \text{Range}, \qquad \text{Lower} = L - \text{Range}$$

---

## Project Structure

```text
core-terminal/
├── server.py                  Backend HTTP API, SSE events, WS + REST kline feeds
├── indicators.py              Main terminal indicators
├── exits.py                   Exit manager (bridges to C++ exit_engine)
├── trades.py                  Trade ledger & round-trip builder
├── book.py                    Order book snapshot recorder (SQLite)
├── config.json                Default terminal configuration
├── bracket/                   ATR Bracket Engine + simulator (:8010) + tests
├── book_engine/
│   ├── indicators.py          Self-contained mathematical Heikin-Ashi & 5 indicators
│   ├── engine.py              BookEngine (L2 ladder, SL, opposite-HA exit)
│   ├── live.py                BinanceBookExchange & BookLive adapter
│   ├── sim.py                 Steerable PriceSim & SimBookExchange
│   ├── sim_terminal.py        Standalone simulator web server (:8011)
│   ├── sim_web/index.html     Simulator UI (HA chart, markers, L2 book, controls)
│   └── test_book_engine.py    Offline unit tests
├── engine/                    C++20 exit engine source
├── web/                       Browser UI (index.html, bracket.html, book.html, manual.html)
├── test_exits.py              Offline exit engine tests
├── start.sh / start.bat       Launch scripts
└── build_engine.sh            C++ exit engine build script
```

---

## Quick Start

```bash
# 1. Start the main terminal (Signal + ATR Bracket + Book Ladder)
./start.sh                                 # http://localhost:8001

# 2. Standalone simulators (no API keys required)
.venv/bin/python -m bracket.sim_terminal   # http://localhost:8010
.venv/bin/python -m book_engine.sim_terminal  # http://localhost:8011
```

---

## Branches

| Branch | Description |
|---|---|
| `main` | Integrated terminal (Signal + ATR Bracket + Book Ladder + Futures-only + REST fallback + Orders dock) |
| `feat/atr-bracket-engine` | ATR Bracket engine (`bracket/`), simulator (`:8010`), and `bracket.html` |
| `feat/terminal-reliability` | Futures-only mode, 1.5s REST kline fallback, pinned background watch, and **Orders** dock tab |
| `feat/book-ladder-engine` | Mathematical HA indicators (`book_engine/`), L2 multi-level Book Ladder engine, simulator (`:8011`), and `book.html` |

---

## Tests

```bash
.venv/bin/python -m book_engine.test_book_engine   # Book Ladder engine tests
.venv/bin/python -m bracket.test_bracket           # ATR Bracket engine tests
.venv/bin/python -m bracket.test_live              # ATR Bracket live adapter tests
.venv/bin/python test_exits.py                     # C++ exit engine tests
```
