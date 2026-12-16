// Bar-replay, one independent replay per window. S.raw becomes a view that ends at the cursor, so signals, indicators,
// levels, zig-zag and the TP/SL box all recalculate from only what has been revealed (no look-ahead).
(() => {
  const H = window.HA;

  H.plugins.push((p) => {
    const { chart, candles, S, plot } = p;
    const R = p.R = { on: false, picking: false, loading: false, snap: [], cursor: 0, timer: 0, startLen: 0 };
    const q = (s) => bar.querySelector(s);

    const bar = document.createElement('div'); bar.className = 'rbar'; bar.hidden = true;
    bar.innerHTML = '<span class="rmsg"></span><button class="rBack" title="Step back (Left arrow)">◀</button><button class="rPlay" title="Play / pause (Space)">Play</button>' +
      '<button class="rStep" title="Step forward (Right arrow)">▶|</button><select class="rSpeed" aria-label="Speed"><option value="1">1x</option><option value="2">2x</option><option value="5">5x</option><option value="10">10x</option></select>' +
      '<button class="rExit ghost">Exit replay</button>';
    plot.appendChild(bar);
    const msg = (t) => { q('.rmsg').textContent = t; };
    const changed = () => { if (H.active === p && H.refreshControls) H.refreshControls(); };

    function paintAll() {
      candles.setData(p.barsFor()); S.shown = S.raw.length;
      S.lastKey = null; p.recompute(true);
      if (S.lastKey === null) S.lastKey = 'none'; // so the first signal found while stepping flashes
      p.livePrice(); chart.timeScale().scrollToRealTime();
    }
    function pause() { clearInterval(R.timer); R.timer = 0; q('.rPlay').textContent = 'Play'; }
    function play() {
      if (!R.on) return;
      if (R.cursor >= R.snap.length - 1) return msg('End of loaded data');
      pause(); q('.rPlay').textContent = 'Pause';
      R.timer = setInterval(() => step(1), 1000 / +q('.rSpeed').value);
    }
    function step(dir) {
      if (!R.on) return;
      if (dir > 0) {
        if (R.cursor >= R.snap.length - 1) { pause(); return msg('End of loaded data'); }
        R.cursor++; S.raw.push(R.snap[R.cursor]);
        try { candles.update(p.lastBar()); } catch { candles.setData(p.barsFor()); }
        S.shown = S.raw.length; p.livePrice(); p.recompute(false);
      } else {
        if (S.raw.length <= R.startLen) return; // can't go back past where the replay began
        R.cursor--; S.raw.pop(); paintAll();
      }
      msg(new Date(S.raw[S.raw.length - 1].t).toLocaleString());
    }

    async function start(idx) {
      const live = S.live.filter((c) => c.closed);
      idx = Math.max(1, Math.min(idx, live.length - 2));
      R.picking = false; R.loading = true; bar.dataset.mode = 'run'; msg('Loading earlier history…');
      const id = ++R.job, startT = live[idx].t, at = () => snap.findIndex((c) => c.t === startT);
      let snap = live.map((c) => ({ ...c, closed: true }));
      try { // indicators need warm-up, and daily levels need the start of the day
        for (let n = 0; n < 6 && (snap[0].t > startT - 864e5 || at() < 300); n++) {
          const r = await fetch(`${p.api().rest}/klines?symbol=${S.symbol}&interval=${S.interval}&endTime=${snap[0].t - 1}&limit=1000`);
          if (!r.ok) break;
          const d = (await r.json()).map((k) => ({ t: k[0], o: +k[1], h: +k[2], l: +k[3], c: +k[4], v: +k[5], closed: true }));
          if (!d.length) break; snap = d.concat(snap);
        }
      } catch {}
      if (id !== R.job || p.dead || !R.loading) return; // cancelled while loading
      R.loading = false;
      R.snap = snap; R.cursor = at(); R.startLen = R.cursor + 1; R.on = true; S.replay = true; S.replayId++;
      S.raw = snap.slice(0, R.cursor + 1);
      paintAll(); msg(new Date(S.raw[S.raw.length - 1].t).toLocaleString());
      changed();
    }
    R.job = 0;

    function exit(silent) {
      if (!R.on && !R.picking && !R.loading && bar.hidden) return;
      pause(); R.job++; R.on = false; R.picking = false; R.loading = false; S.replay = false; bar.hidden = true; plot.style.cursor = '';
      S.raw = S.live;
      if (!silent && S.raw.length) { paintAll(); }
      changed();
    }
    p.exitReplay = exit;
    p.replayActive = () => R.on || R.picking || R.loading;
    p.toggleReplay = () => {
      if (p.replayActive()) return exit();
      if (!S.ready || S.live.length < 60) return;
      R.picking = true; bar.hidden = false; bar.dataset.mode = 'pick'; plot.style.cursor = 'crosshair';
      msg('Click a candle to start from (Esc cancels)');
      changed();
    };
    p.on('destroy', () => { exit(true); });

    // capture on the window so a pick click never reaches the chart or the drawing tools
    p.el.addEventListener('mousedown', (e) => {
      if (!R.picking || bar.contains(e.target) || e.target.closest('.phead')) return;
      const r = plot.getBoundingClientRect(); if (e.clientX < r.left || e.clientY < r.top) return;
      e.stopPropagation(); e.preventDefault();
      const lg = chart.timeScale().coordinateToLogical(e.clientX - r.left);
      if (lg != null) start(Math.round(lg));
    }, true);

    q('.rPlay').onclick = () => (R.timer ? pause() : play());
    q('.rStep').onclick = () => { pause(); step(1); };
    q('.rBack').onclick = () => { pause(); step(-1); };
    q('.rSpeed').onchange = () => { if (R.timer) play(); };
    q('.rExit').onclick = () => exit();
    const onKey = (e) => {
      if (H.active !== p || (!R.on && !R.picking) || /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
      if (e.key === 'Escape' && R.picking) exit();
      else if (R.on && e.key === 'ArrowRight') { pause(); step(1); e.preventDefault(); }
      else if (R.on && e.key === 'ArrowLeft') { pause(); step(-1); e.preventDefault(); }
      else if (R.on && e.key === ' ') { R.timer ? pause() : play(); e.preventDefault(); }
    };
    window.addEventListener('keydown', onKey);
    p.cleanup.push(() => window.removeEventListener('keydown', onKey));
  });
})();
