/* AI Order Desk — Source-highlight pulse, drag-drop, and first-party event helper */

window.odPulseHighlight = function (hlKey, cellRef) {
  document.querySelectorAll('.hl-active').forEach(function (el) {
    el.classList.remove('hl-active');
  });

  let targets = [];
  if (hlKey) {
    targets = Array.from(document.querySelectorAll('[data-hl-key="' + hlKey + '"]'));
  }
  if (targets.length === 0 && cellRef) {
    targets = Array.from(document.querySelectorAll('[data-cell="' + cellRef + '"]'));
  }

  if (targets.length > 0) {
    targets.forEach(function (el) {
      el.classList.add('hl-active');
    });
    targets[0].scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'nearest' });
  }
};

window.odTrackEvent = function (slug, eventType, payload) {
  try {
    fetch('/api/demos/' + encodeURIComponent(slug) + '/events', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ event_type: eventType, payload: payload || {} }),
      keepalive: true,
    }).catch(function () {});
  } catch (e) {}
};

/* Keep ROI calculator synced with estimated minutes saved whenever a PO is processed */
document.addEventListener('htmx:afterSwap', function (evt) {
  const kpi = document.getElementById('od-kpi-bar');
  if (kpi && kpi.dataset.estMinutes) {
    const mins = parseFloat(kpi.dataset.estMinutes);
    if (!isNaN(mins) && mins > 0) {
      window.dispatchEvent(new CustomEvent('od:po-processed', { detail: { minutesPerOrder: mins } }));
    }
  }
});
