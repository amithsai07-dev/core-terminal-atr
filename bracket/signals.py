"""Signal check for the bracket engine. Uses the terminal's own indicators (indicators.py in the project root).
A candle is a signal candle when the chosen indicator fires on it at its close."""
from indicators import to_ha, run_breakout, run_instant, run_trend, run_reversal, run_wick

DEFAULTS = {
    'trend':    {'min': 3, 'pull': 3, 'resume': 2},
    'reversal': {'big': 5, 'run': 2, 'pull': 2, 'resume': 2},
    'wick':     {'ratio': 0.5, 'trend': 1, 'confirm': 1},
}
INDICATORS = ['wick', 'instant', 'breakout', 'trend', 'reversal']   # wick = Wick Reversal (change of direction)


def signal_on_last(candles, indicator='wick', candle_type='ha', cfg=None):
    """Return 'BUY', 'SELL' or None for the LAST candle in `candles` (closed candles only)."""
    if len(candles) < 3: return None
    c = to_ha(candles) if candle_type == 'ha' else candles
    cfg = {**DEFAULTS.get(indicator, {}), **(cfg or {})}
    if indicator == 'instant':    out = run_instant(c)
    elif indicator == 'breakout': out = run_breakout(c)
    elif indicator == 'trend':    out = run_trend(c, cfg)
    elif indicator == 'reversal': out = run_reversal(c, cfg)
    elif indicator == 'wick':     out = run_wick(c, cfg)
    else: raise ValueError('unknown indicator ' + indicator)
    last = len(c) - 1
    for i, side in out:
        if i == last: return side
    return None


def colour(candles, candle_type='ha'):
    """+1 green, -1 red, 0 doji for the last candle (Heikin Ashi or real)."""
    c = (to_ha(candles) if candle_type == 'ha' else candles)[-1]
    return 1 if c['c'] > c['o'] else -1 if c['c'] < c['o'] else 0
