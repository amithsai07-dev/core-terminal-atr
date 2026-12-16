// Execution engine switch (header): previous SIGNAL engine or the new ATR BRACKET engine. The two never run together.
(() => {
  const $ = (i) => document.getElementById(i), sw = $('engSw');
  if (!sw) return;
  let cur = null;
  const paint = (e) => {
    cur = e;
    sw.querySelectorAll('button').forEach((b) => { const on = b.dataset.e === e; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on); });
    const arm = $('tArm'); if (arm) { arm.disabled = e === 'bracket'; arm.title = e === 'bracket' ? 'Auto-trading is off while the ATR bracket engine is selected' : 'Arm / disarm auto-trading'; arm.style.opacity = e === 'bracket' ? .45 : ''; }
  };
  const poll = () => fetch('/api/state').then((r) => r.json()).then((d) => paint(d.S.engine || 'signal')).catch(() => {});
  sw.addEventListener('click', async (ev) => {
    const b = ev.target.closest('button[data-e]'); if (!b || b.dataset.e === cur) return;
    if (b.dataset.e === 'signal' && !confirm('Switch to the previous signal engine? Pending bracket orders are cancelled. Open bracket positions are still closed on their reversal candle. Auto-trading stays OFF until you ARM it.')) return;
    const r = await fetch('/api/engine', { method: 'POST', body: JSON.stringify({ engine: b.dataset.e }) });
    if (!r.ok) alert((await r.json()).error || 'switch failed');
    poll();
  });
  poll(); setInterval(poll, 2000);
})();
