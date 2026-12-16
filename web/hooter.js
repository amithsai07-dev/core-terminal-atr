// Hooter: an alarm on every fresh BUY / SELL signal. Two separate controls:
//   HOOTER on/off  : the feature itself (off = never sounds)
//   SILENCE        : stops the alarm that is sounding now; the hooter stays on and sounds again for the next signal
// It rings for a share of the signal window's timeframe (default 20%: 1 min on 5m, 12 s on 1m).
(() => {
  const H = window.HA, store = H.store, $ = (i) => document.getElementById(i);
  const clampPct = (v) => { v = Math.round(+v); return v >= 1 && v <= 100 ? v : 20; };
  const T = { on: !!store.get('hootOn', false), pct: clampPct(store.get('hootPct', 20)) };
  let ctx = null, osc = null, gain = null, flip = 0, tmo = 0, tick = 0, endAt = 0, info = null, unlocked = false;

  const ensure = () => {
    try { ctx = ctx || new (window.AudioContext || window.webkitAudioContext)(); if (ctx.state === 'suspended') ctx.resume().catch(() => {}); } catch { ctx = null; }
    return ctx;
  };
  const ms = (iv) => (H.IV_MS[iv] || 60e3) * T.pct / 100;
  const mmss = (t) => { const s = Math.max(0, Math.ceil(t / 1000)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };

  function tone(type) {                      // two-tone siren: rising pair for BUY, low falling pair for SELL
    stopTone(); if (!ensure()) return;
    osc = ctx.createOscillator(); gain = ctx.createGain(); osc.type = 'square'; gain.gain.value = 0.0001;
    osc.connect(gain); gain.connect(ctx.destination); osc.start(); gain.gain.setTargetAtTime(0.1, ctx.currentTime, 0.02);
    const f = type === 'BUY' ? [880, 1175] : [392, 294]; let i = 0, o = osc;
    const step = () => { try { o.frequency.setValueAtTime(f[i++ % 2], ctx.currentTime); } catch {} };
    step(); flip = setInterval(step, 350);
  }
  function stopTone() {
    clearInterval(flip); flip = 0;
    if (osc) { try { gain.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.02); osc.stop(ctx.currentTime + 0.1); } catch {} osc = gain = null; }
  }

  const ringing = () => endAt > Date.now();
  function silence() {                        // only this alarm: the hooter itself stays on
    stopTone(); clearTimeout(tmo); clearInterval(tick); tmo = tick = 0; endAt = 0; info = null; render();
  }
  function fire(type, interval, symbol) {
    if (!T.on) return;
    endAt = Math.max(ringing() ? endAt : 0, Date.now() + ms(interval)); info = { type, interval, symbol };
    tone(type); clearTimeout(tmo); tmo = setTimeout(silence, endAt - Date.now());
    clearInterval(tick); tick = setInterval(render, 500); render();
  }
  function toggle() {
    T.on = !T.on; store.set('hootOn', T.on);
    if (T.on) { unlocked = true; ensure(); } else silence();
    render();
  }

  function render() {
    const on = T.on, ring = ringing(), left = ring ? endAt - Date.now() : 0;
    const t = $('hootToggle'); t.classList.toggle('on', on); t.classList.toggle('locked', on && !unlocked); t.setAttribute('aria-pressed', on);
    t.querySelector('span').textContent = on ? 'HOOTER ON' : 'HOOTER OFF';
    t.title = on ? (unlocked ? 'Hooter is on: it sounds on every BUY / SELL signal. Click to turn it off.' : 'Hooter is on. Click anywhere on the page once so the browser allows sound.') : 'Turn the hooter on: it sounds on every BUY / SELL signal.';
    const s = $('hootStop'); s.disabled = !ring; s.classList.toggle('ring', ring);
    s.querySelector('span').textContent = ring ? 'SILENCE ' + mmss(left) : 'SILENCE';
    const a = H.active, iv = a && a.S.interval;
    const blocked = ring && ctx && ctx.state !== 'running';
    $('hootInfo').textContent = ring ? `${info.type} ${info.symbol} ${info.interval.toUpperCase()} · ${mmss(left)} left` + (blocked ? ' · sound blocked: click anywhere on the page' : '')
      : (iv ? `Active window ${iv.toUpperCase()} → ${mmss(ms(iv))}` : '') + (on ? '' : ' · hooter is off');
  }

  $('hootToggle').onclick = toggle;
  $('hootStop').onclick = silence;
  $('hootPct').value = T.pct;
  $('hootPct').onchange = () => { T.pct = clampPct($('hootPct').value); $('hootPct').value = T.pct; store.set('hootPct', T.pct); render(); };
  $('hootTest').onclick = () => { if (ringing()) return; unlocked = true; tone('BUY'); setTimeout(() => { if (!ringing()) stopTone(); }, 1500); render(); };
  // browsers only allow sound after a click: the first click anywhere unlocks it
  const unlock = () => { unlocked = true; if (T.on || ctx) ensure(); render(); };
  document.addEventListener('pointerdown', unlock, { capture: true, once: true });
  document.addEventListener('keydown', unlock, { capture: true, once: true });
  setInterval(render, 2000); render();

  H.hooter = { fire, silence, toggle, get on() { return T.on; }, get ringing() { return ringing(); } };
})();
