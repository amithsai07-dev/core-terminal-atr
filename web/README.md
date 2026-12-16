# Core Terminal: web UI

Static front end served by `server.py`. No build step; the chart library is bundled in `vendor/`.

## Layout

```
┌──────────────────────────────────────────────────────────────┐
│ CORE TERMINAL │ symbol │ market │ interval │ type │ ARM │ ☾  │  header
├──────────────────────────────────────────────────────────────┤
│ windows · sync · replay · inspect · scale · screenshot       │  toolbar
├────┬───────────────────────────────────────┬─────────────────┤
│    │                                       │ Signals         │
│ ✎  │              Charts                   │ Indicators      │  right rail
│    │                                       │ Execution       │
│    ├───────────────────────────────────────┤ Exits           │
│    │ Positions │ Activity │ History        │                 │  dock
└────┴───────────────────────────────────────┴─────────────────┘
```

## Panels

| Panel | Where | Purpose |
|---|---|---|
| Signals | Rail | Signal cards per window, price, alerts, signal log |
| Indicators | Rail | Indicator switches and settings, chart indicators, levels |
| Execution | Rail | API credentials, order size, order type, trade windows, connection |
| Exits | Rail | Exit engine status, price source, armed exits |
| Positions | Dock | Balance and open positions |
| Activity | Dock | Live order / event feed |
| History | Dock | Closed trades and PnL (also at `/trades.html`) |

The selected tab of the rail and the dock, the dock height and its collapsed state are remembered.

## Hooter

Two separate controls in the header:

- **HOOTER ON / OFF** turns the feature itself on or off.
- **SILENCE** stops the alarm that is sounding now; the hooter stays on and sounds again for the next signal.

The alarm length is a percentage of the signal window's timeframe (default 20%: 1 min on 5m, 12 s on 1m), set in **Signals → Alerts**. Browsers only allow sound after one click on the page.

## Manual trading

The **Manual** link in the header opens `/manual.html` in a new tab:

- four entry buttons (Market Buy, Limit Buy, Market Sell, Limit Sell) with symbol, size and leverage fields
- **Stop loss** and **Take profit** fields, each as a price or a percent of the entry price, and each as a market or limit order
- an **Open positions** table: tick the positions to close and press *Exit selected*, or press *Exit all*; exit with market or limit orders
- a live order-status table

## Shortcuts

| Keys | Action |
|---|---|
| `Alt` + `1`–`6` | Focus window |
| `Alt` + `M` | Maximize / restore window |
| `Alt` + `R` | Reset view |

## Files

| File | Role |
|---|---|
| `index.html`, `style.css` | Page and theme (dark / light) |
| `main.js`, `app.js` | Workspace and chart windows |
| `dock.js` | Rail tabs, dock tabs, dock resize |
| `hooter.js` | Hooter: alarm, on/off, silence |
| `trade.js` | ARM switch, Execution / Exits panels, Positions / Activity |
| `indicator.js`, `panel.js`, `levels.js`, `sltp.js` | Indicators |
| `tools.js`, `replay.js`, `inspector.js` | Drawing tools, replay, inspector |
| `trades.html` | History page |
| `manual.html` | Manual trading page: entries, exits, SL / TP, positions, order status |
