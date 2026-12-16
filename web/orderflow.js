// Order-Flow Engine panel: polls /api/orderflow/signal and /api/orderflow/zones from the local XAUUSDT engine.
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const kv = (rows) => rows.map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join('');

  let lastPreferredEntry = null;

  function renderOffline(msg) {
    const stateEl = $('ofState');
    if (!stateEl) return;
    stateEl.dataset.state = 'offline';
    stateEl.textContent = 'OFFLINE';
    $('ofScore').textContent = '0 / 100';
    $('ofScoreBar').style.width = '0%';
    $('ofCopy').disabled = true;
    $('ofMeta').innerHTML = kv([['Status', msg || 'Start ./start.sh in orderbook engine'], ['Endpoint', '127.0.0.1:8002']]);
    $('ofPlan').innerHTML = '<div class="dim">Waiting for order-flow engine…</div>';
    $('ofBreakdown').innerHTML = '';
    $('ofMicro').innerHTML = '';
    $('ofZones').innerHTML = '<p class="empty">No zones available</p>';
    $('ofReasons').innerHTML = '';
  }

  function renderSignal(s, zones) {
    if (!s || s.status === 'offline') { renderOffline(s && s.error); return; }
    if (s.status === 'warming_up') { renderOffline('Warming up order book…'); return; }

    const score = Number(s.entry_quality_score || 0);
    const stateEl = $('ofState');
    stateEl.dataset.state = s.state || 'WAIT';
    stateEl.textContent = s.state || 'WAIT';
    $('ofScore').textContent = `${score.toFixed(1)} / 100`;
    $('ofScoreBar').style.width = `${Math.max(0, Math.min(100, score))}%`;

    lastPreferredEntry = s.preferred_entry_price || null;
    $('ofCopy').disabled = !lastPreferredEntry;

    $('ofMeta').innerHTML = kv([
      ['Instrument', s.instrument || 'XAUUSDT'],
      ['Direction', s.direction || 'NEUTRAL'],
      ['Confirm', s.price_confirmation_status || '–'],
      ['Freshness / Latency', `${s.data_freshness_ms ?? '–'}ms / ${s.latency_ms ?? '–'}ms`],
    ]);

    const ez = Array.isArray(s.entry_zone) && s.entry_zone.length === 2 ? `${s.entry_zone[0]} – ${s.entry_zone[1]}` : '–';
    $('ofPlan').innerHTML = kv([
      ['Entry Zone', ez],
      ['Preferred Entry', s.preferred_entry_price ? `${s.preferred_entry_price} (${s.entry_method})` : '–'],
      ['Max Acceptable', s.max_acceptable_entry_price || '–'],
      ['Invalidation', s.invalidation_price || '–'],
      ['Target Ref', s.target_reference || '–'],
      ['Net R:R', s.reward_to_risk != null ? `${Number(s.reward_to_risk).toFixed(2)} : 1` : '–'],
    ]);

    const bd = s.score_breakdown || {};
    const bars = [
      ['Zone Quality', bd.zone_quality || 0, 20],
      ['Absorption', bd.absorption_evidence || 0, 25],
      ['Delta Flow', bd.delta_reversal_flow || 0, 20],
      ['OFI / Depth', bd.order_flow_imbalance || 0, 15],
      ['Price Reclaim', bd.price_reclaim || 0, 15],
      ['Execution', bd.execution_quality || 0, 5],
    ];
    $('ofBreakdown').innerHTML = bars.map(([lbl, val, mx]) => {
      const pct = Math.max(0, Math.min(100, (Number(val) / mx) * 100));
      return `<div class="of-bd-row"><span>${esc(lbl)}</span><div class="of-bd-track"><div class="of-bd-fill" style="width:${pct}%"></div></div><b>${Number(val).toFixed(1)}/${mx}</b></div>`;
    }).join('');

    $('ofMicro').innerHTML = kv([
      ['Best Bid / Ask', `${s.best_bid ?? '–'} / ${s.best_ask ?? '–'}`],
      ['Spread / Mid', `${s.spread ?? '–'} / ${s.current_price ?? '–'}`],
      ['Absorption Score', `${Number(s.absorption_score || 0).toFixed(1)} / 100`],
      ['15s Delta', s.delta_15s ?? '–'],
      ['Depth Imbalance', Number(s.depth_imbalance || 0).toFixed(3)],
      ['Persistence', Number(s.liquidity_persistence_score || 0).toFixed(2)],
    ]);

    if (Array.isArray(zones) && zones.length) {
      const rows = zones.slice(0, 8).map((z) =>
        `<tr><td class="${z.side === 'BID' ? 'pos' : 'neg'}">${esc(z.side)}</td><td>${esc((z.center_ticks / 100).toFixed(2))}</td><td>${Number(z.strength_score).toFixed(0)}</td><td>${esc((z.sources || []).join(', '))}</td></tr>`
      ).join('');
      $('ofZones').innerHTML = `<table><thead><tr><th>Side</th><th>Price</th><th>Str</th><th>Sources</th></tr></thead><tbody>${rows}</tbody></table>`;
    } else {
      $('ofZones').innerHTML = '<p class="empty">No active dynamic zones</p>';
    }

    const ok = (s.supporting_reasons || []).map((r) => `<div class="of-r-ok">+ ${esc(r)}</div>`).join('');
    const bad = (s.invalidation_reasons || []).map((r) => `<div class="of-r-bad">- ${esc(r)}</div>`).join('');
    $('ofReasons').innerHTML = (ok + bad) || '<div class="dim">No active signal rationale</div>';
  }

  async function poll() {
    try {
      const [rSig, rZones] = await Promise.all([
        fetch('/api/orderflow/signal', { cache: 'no-store' }),
        fetch('/api/orderflow/zones', { cache: 'no-store' }),
      ]);
      const sig = await rSig.json();
      const zones = rZones.ok ? await rZones.json() : [];
      renderSignal(sig, Array.isArray(zones) ? zones : []);
    } catch {
      renderOffline('Unable to reach /api/orderflow');
    }
  }

  $('ofRefresh').onclick = poll;
  $('ofCopy').onclick = async () => {
    if (!lastPreferredEntry) return;
    try {
      await navigator.clipboard.writeText(String(lastPreferredEntry));
      const b = $('ofCopy');
      b.textContent = 'Copied!';
      setTimeout(() => { b.textContent = 'Copy Entry'; }, 1200);
    } catch {}
  };

  const tabBtn = document.querySelector('#railTabs button[data-t="orderflow"]');
  if (tabBtn) tabBtn.addEventListener('click', poll);

  poll();
  setInterval(() => {
    const page = document.querySelector('.rpage[data-p="orderflow"]');
    if (page && !page.hidden) poll();
  }, 1000);
})();
