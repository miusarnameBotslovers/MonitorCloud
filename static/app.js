// static/app.js (versión read-only para incidentes + Sentry errors)

const servicesList = document.getElementById('servicesList');
const globalBanner = document.getElementById('globalBanner');
const incidentsList = document.getElementById('incidentsList');
const incidentForm = document.getElementById('incidentForm');
const openIncidentFormBtn = document.getElementById('openIncidentFormBtn');
const incCreateBtn = document.getElementById('inc_create_btn');
const incCancelBtn = document.getElementById('inc_cancel_btn');
const dataSourceBadge = document.getElementById('dataSourceBadge');
const errorsList = document.getElementById('errorsList');
const refreshErrorsBtn = document.getElementById('refreshErrorsBtn');

const DEFAULT_DAYS = 30;

// ---------- Badge helpers ----------
function setSourceBadge(source, hasData) {
  if (!dataSourceBadge) return;
  dataSourceBadge.classList.remove('hidden');
  dataSourceBadge.className = 'ml-4 px-3 py-1 rounded-full text-sm font-medium';
  if (!hasData) {
    dataSourceBadge.style.backgroundColor = '#9CA3AF';
    dataSourceBadge.style.color = '#fff';
    dataSourceBadge.textContent = 'No data';
    return;
  }
  if (source === 'supabase') {
    dataSourceBadge.style.backgroundColor = '#16A34A';
    dataSourceBadge.style.color = '#fff';
    dataSourceBadge.textContent = 'Supabase (live)';
    return;
  }
  dataSourceBadge.style.backgroundColor = '#EF4444';
  dataSourceBadge.style.color = '#fff';
  dataSourceBadge.textContent = 'Local (offline)';
}

// ---------- Date ----------
function friendlyDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleString();
}

// ---------- history helpers (same logic as before) ----------
function normalizeHistoryArray(history, days = DEFAULT_DAYS) {
  if (!Array.isArray(history) || history.length === 0) return null;
  const map = {};
  history.forEach(h => { if (h && h.day) map[h.day] = h.status || 'unknown'; });
  const out = [];
  const today = new Date();
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date();
    d.setDate(today.getDate() - i);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const da = String(d.getDate()).padStart(2, '0');
    const key = `${y}-${m}-${da}`;
    out.push(map[key] || 'unknown');
  }
  return out;
}
function barsFromService(service, days = DEFAULT_DAYS) {
  const history = service.history ? normalizeHistoryArray(service.history, days) : null;
  if (history) return history;
  const arr = new Array(days).fill('unknown');
  const lastIdx = days - 1;
  if (service.status === 'online') arr[lastIdx] = 'up';
  else if (service.status === 'degraded') arr[lastIdx] = 'degraded';
  else if (service.status === 'offline') arr[lastIdx] = 'down';
  else arr[lastIdx] = 'unknown';
  return arr;
}
function barColor(state) {
  if (state === 'up') return '#34D399';
  if (state === 'degraded') return '#FBBF24';
  if (state === 'down') return '#F87171';
  return '#D1D5DB';
}
function barHeight(state) {
  if (state === 'up') return 28;
  if (state === 'degraded') return 18;
  if (state === 'down') return 8;
  return 8;
}
function computeUptimePercentFromBars(bars) {
  if (!Array.isArray(bars) || bars.length === 0) return 0;
  const up = bars.filter(b => b === 'up').length;
  return (up / bars.length) * 100;
}

// ---------- Service card renderer (adds incident badge link) ----------
function createStatusCard(service) {
  const days = DEFAULT_DAYS;
  const bars = barsFromService(service, days);
  const uptime = computeUptimePercentFromBars(bars);

  const card = document.createElement('div');
  card.className = 'border rounded-md p-4 bg-white shadow-sm';

  // header
  const header = document.createElement('div');
  header.className = 'flex items-center justify-between text-sm mb-2';

  const left = document.createElement('div');
  left.className = 'flex items-center space-x-2';

  const title = document.createElement('h3');
  title.className = 'font-semibold text-gray-700';
  title.textContent = service.name || 'Sin nombre';

  left.appendChild(title);

  const statusLabel = document.createElement('div');
  let label = 'Unknown';
  let cls = 'text-gray-400';
  if (service.status === 'online') {
    label = 'Operational'; cls = 'text-green-500';
  } else if (service.status === 'degraded') {
    label = 'Degraded'; cls = 'text-yellow-500';
  } else if (service.status === 'offline') {
    label = 'Partial outage'; cls = 'text-red-500';
  } else {
    label = 'Unknown'; cls = 'text-gray-400';
  }
  statusLabel.className = `text-sm font-medium ${cls}`;
  statusLabel.textContent = label;

  header.appendChild(left);

  // incident badge (if exists) - links to incident list entry (read-only)
  const rightWrap = document.createElement('div');
  rightWrap.className = 'flex items-center space-x-2';
  if (service.active_incident_id) {
    const incBtn = document.createElement('a');
    incBtn.href = '#';
    incBtn.className = 'text-xs px-2 py-1 rounded bg-red-500 text-white';
    incBtn.textContent = 'Incident active';
    incBtn.addEventListener('click', (e) => {
      e.preventDefault();
      // scroll to incidents list and highlight
      const el = document.querySelector(`[data-incident-id="${service.active_incident_id}"]`);
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        el.classList.add('ring-4', 'ring-red-200');
        setTimeout(() => el.classList.remove('ring-4', 'ring-red-200'), 2500);
      } else {
        // if not found, refresh incidents
        fetchIncidents();
      }
    });
    rightWrap.appendChild(incBtn);
  }
  rightWrap.appendChild(statusLabel);
  header.appendChild(rightWrap);

  // meta row
  const metaRow = document.createElement('div');
  metaRow.className = 'flex items-center justify-between mb-3 text-xs text-gray-400';
  const startLabel = document.createElement('span'); startLabel.textContent = `${days} days ago`;
  const uptimeLabel = document.createElement('span'); uptimeLabel.className = 'font-medium';
  uptimeLabel.textContent = `${uptime.toFixed(2)} % uptime`;
  const endLabel = document.createElement('span'); endLabel.textContent = 'Today';
  metaRow.appendChild(startLabel); metaRow.appendChild(uptimeLabel); metaRow.appendChild(endLabel);

  // bars container
  const barsWrap = document.createElement('div');
  barsWrap.className = 'w-full overflow-hidden';
  const barsInner = document.createElement('div');
  barsInner.className = 'flex items-end space-x-1 h-8';

  bars.forEach(state => {
    const b = document.createElement('div');
    b.style.width = '6px';
    b.style.height = `${barHeight(state)}px`;
    b.style.backgroundColor = barColor(state);
    b.style.borderRadius = '3px';
    b.title = state;
    b.style.opacity = state === 'unknown' ? '0.5' : '1';
    barsInner.appendChild(b);
  });

  barsWrap.appendChild(barsInner);

  // footer
  const footer = document.createElement('div');
  footer.className = 'mt-3 flex items-center justify-between text-sm';

  const leftFooter = document.createElement('div');
  leftFooter.className = 'text-sm text-gray-600';
  const serviceLink = document.createElement('a');
  serviceLink.href = service.service_url || '#';
  serviceLink.target = '_blank';
  serviceLink.rel = 'noopener noreferrer';
  serviceLink.textContent = 'ver';
  serviceLink.className = 'underline mr-3';
  const healthSpan = document.createElement('span');
  healthSpan.className = 'text-xs text-gray-400';
  healthSpan.textContent = `Health: ${service.healthcheck_endpoint || '—'}`;

  leftFooter.appendChild(serviceLink);
  leftFooter.appendChild(healthSpan);

  const rightFooter = document.createElement('div');
  rightFooter.className = 'text-xs text-gray-400';
  rightFooter.textContent = `Últ. check: ${friendlyDate(service.last_checked)}`;

  footer.appendChild(leftFooter);
  footer.appendChild(rightFooter);

  // assemble
  card.appendChild(header);
  card.appendChild(metaRow);
  card.appendChild(barsWrap);
  card.appendChild(footer);

  return card;
}

// ---------- Global banner ----------
function setGlobalBanner(services) {
  if (!services || services.length === 0) {
    globalBanner.className = 'rounded-md p-6 text-lg font-semibold shadow-sm bg-gray-100 text-gray-700';
    globalBanner.textContent = 'No hay servicios registrados';
    return;
  }
  const anyDown = services.some(s => s.status === 'offline');
  const anyUnknown = services.some(s => s.status === 'unknown');
  if (anyDown) {
    globalBanner.className = 'rounded-md p-6 text-lg font-semibold shadow-sm bg-red-500 text-white';
    globalBanner.textContent = 'Some systems are experiencing issues';
  } else if (anyUnknown) {
    globalBanner.className = 'rounded-md p-6 text-lg font-semibold shadow-sm bg-yellow-400 text-white';
    globalBanner.textContent = 'Some systems have unknown state';
  } else {
    globalBanner.className = 'rounded-md p-6 text-lg font-semibold shadow-sm bg-blue-400 text-white';
    globalBanner.textContent = 'All Systems Operational';
  }
}

// ---------- Fetch source ----------
async function fetchDataSource() {
  try {
    const res = await fetch('/api/services/source');
    if (!res.ok) throw new Error('No source');
    const json = await res.json();
    return json && json.source ? json.source : null;
  } catch (err) {
    return null;
  }
}

// ---------- Fetch services ----------
async function fetchServices() {
  const [src, svcResp] = await Promise.allSettled([fetchDataSource(), fetch('/api/services')]);

  let source = null;
  if (src.status === 'fulfilled') source = src.value;

  if (svcResp.status !== 'fulfilled') {
    servicesList.innerHTML = `<div class="p-4 bg-white rounded-md text-sm text-red-500">No se pudieron cargar servicios.</div>`;
    globalBanner.className = 'rounded-md p-6 text-lg font-semibold shadow-sm bg-gray-100 text-gray-700';
    globalBanner.textContent = 'Error cargando estado';
    setSourceBadge(source || 'local', false);
    return;
  }

  try {
    const data = await svcResp.value.json();
    const hasData = Array.isArray(data) && data.length > 0;
    setSourceBadge(source || 'local', hasData);
    renderServices(data);
  } catch (err) {
    servicesList.innerHTML = `<div class="p-4 bg-white rounded-md text-sm text-red-500">Respuesta inválida del servidor.</div>`;
    setSourceBadge(source || 'local', false);
  }
}

function renderServices(items) {
  servicesList.innerHTML = '';
  setGlobalBanner(items);
  if (!items || items.length === 0) {
    servicesList.innerHTML = '<div class="p-4 bg-white rounded-md text-sm text-gray-500">No hay servicios registrados.</div>';
    return;
  }
  items.forEach(s => {
    const card = createStatusCard(s);
    servicesList.appendChild(card);
  });
}

// ---------- Incidents handling (READ-ONLY in UI) ----------
// reemplaza fetchIncidents() por esta versión
async function fetchIncidents() {
  try {
    const res = await fetch('/api/incidents');
    if (!res.ok) throw new Error('no incidents');
    const data = await res.json();

    // Si los items ya traen updates, render normal
    const needsDetails = data.filter(i => !Array.isArray(i.updates) || i.updates.length === 0).slice(0, 30);
    if (needsDetails.length > 0) {
      // Haz fetch de detalles para cada incidente (paralelo pero limitado a 30)
      const detailPromises = needsDetails.map(i =>
        fetch(`/api/incidents/${encodeURIComponent(i.id)}`)
          .then(r => r.ok ? r.json() : null)
          .catch(() => null)
      );
      const details = await Promise.allSettled(detailPromises);
      // mezclar updates devueltos (si hay)
      details.forEach((d, idx) => {
        if (d.status === 'fulfilled' && d.value) {
          const id = needsDetails[idx].id;
          const full = d.value;
          const pos = data.findIndex(x => x.id === id);
          if (pos !== -1) {
            data[pos].updates = full.updates || data[pos].updates || [];
          }
        }
      });
    }

    renderIncidents(data);
  } catch (err) {
    incidentsList.innerHTML = `<div class="p-3 text-sm text-gray-500">No hay incidents (o backend no responde).</div>`;
  }
}

function renderIncidents(items) {
  incidentsList.innerHTML = '';
  if (!Array.isArray(items) || items.length === 0) {
    incidentsList.innerHTML = `<div class="text-sm text-gray-500">No incidents registrados.</div>`;
    return;
  }
  items.slice(0, 30).forEach(inc => {
    const wrap = document.createElement('div');
    wrap.className = 'border rounded p-3';
    wrap.setAttribute('data-incident-id', inc.id);

    const top = document.createElement('div');
    top.className = 'flex items-start justify-between';

    const left = document.createElement('div');
    const title = document.createElement('div');
    title.className = 'font-semibold text-sm';
    title.textContent = inc.title || '(sin título)';
    const meta = document.createElement('div');
    meta.className = 'text-xs text-gray-400';
    meta.textContent = `Service: ${inc.service_id || '—'} · ${inc.status || 'open'} · ${friendlyDate(inc.created_at)}`;

    left.appendChild(title);
    left.appendChild(meta);

    // No actions in read-only UI
    const actions = document.createElement('div');
    actions.className = 'flex items-center space-x-2';

    // dynamic badge based on last update.kind (or fallback "Read-only")
    const badge = document.createElement('div');
    badge.className = 'text-xs px-2 py-1 rounded whitespace-nowrap';
    badge.textContent = 'Read-only';
    // default styles (equivalente a bg-gray-200 text-gray-600)
    badge.style.backgroundColor = '#E5E7EB';
    badge.style.color = '#4B5563';

    // if there are updates, take the last one and try to normalize its kind
    if (Array.isArray(inc.updates) && inc.updates.length > 0) {
      const last = inc.updates[inc.updates.length - 1];
      // prefer last.kind but fallback to body if kind missing; normalize whitespace
      let kindRaw = (last.kind || last.body || '').toString().trim().replace(/\s+/g, ' ');
      // show the original raw string on hover if present
      if (kindRaw) badge.title = kindRaw;

      const k = kindRaw.toLowerCase();

      // heurísticos para mapear variantes a uno de los 5 estados esperados
      let norm = null;
      if (/invest/i.test(k)) norm = 'Investigating';
      else if (/monitor/i.test(k)) norm = 'Monitoring';
      else if (/resolv/i.test(k)) norm = 'Resolved';
      else if (/ident/i.test(k)) norm = 'Identified';
      else if (/update/i.test(k)) norm = 'Update';

      if (norm) {
        badge.textContent = norm;
        switch (norm) {
          case 'Investigating':
            // amarillo / texto oscuro
            badge.style.backgroundColor = '#FBBF24';
            badge.style.color = '#1F2937';
            break;
          case 'Monitoring':
            // azul / texto blanco
            badge.style.backgroundColor = '#60A5FA';
            badge.style.color = '#FFFFFF';
            break;
          case 'Resolved':
            // verde / texto blanco
            badge.style.backgroundColor = '#34D399';
            badge.style.color = '#FFFFFF';
            break;
          case 'Identified':
            // morado / texto blanco
            badge.style.backgroundColor = '#8B5CF6';
            badge.style.color = '#FFFFFF';
            break;
          case 'Update':
            // gris oscuro / texto blanco
            badge.style.backgroundColor = '#6B7280';
            badge.style.color = '#FFFFFF';
            break;
          default:
            break;
        }
      }
    }

    actions.appendChild(badge);

    top.appendChild(left);
    top.appendChild(actions);

    const desc = document.createElement('div');
    desc.className = 'mt-2 text-sm text-gray-700';
    desc.textContent = inc.description || '';

    // updates preview if any (show only)
    const updWrap = document.createElement('div');
    updWrap.className = 'mt-2 text-xs text-gray-500';
    if (Array.isArray(inc.updates) && inc.updates.length > 0) {
      updWrap.innerHTML = inc.updates.slice(-10).map(u => `<div class="py-0.5">• ${u.author || 'anon'} — ${u.body} <span class="text-xs text-gray-400">(${friendlyDate(u.created_at)})</span></div>`).join('');
    } else {
      updWrap.textContent = 'Sin actualizaciones.';
    }

    wrap.appendChild(top);
    wrap.appendChild(desc);
    wrap.appendChild(updWrap);
    incidentsList.appendChild(wrap);
  });
}

// Since manual creation / updates are disabled from UI, these functions show an explanatory message.
function promptAddUpdate(incidentId) {
  alert("La creación/actualización manual de incidentes está deshabilitada en la interfaz. Usa Supabase o la API interna con token para crear/actualizar incidentes.");
}
function quickResolve(incidentId) {
  alert("La resolución manual de incidentes está deshabilitada en la interfaz. Usa Supabase o la API interna con token para actualizar el estado.");
}

// create incident form behaviors - remove/hide in read-only UI
if (incidentForm) {
  // hide the form if present
  try { incidentForm.classList.add('hidden'); } catch (e) { }
}
if (openIncidentFormBtn) {
  openIncidentFormBtn.style.display = 'none';
}
if (incCreateBtn) {
  incCreateBtn?.removeEventListener?.('click', () => { });
}
if (incCancelBtn) {
  incCancelBtn?.removeEventListener?.('click', () => { });
}

// ---------- initial load + intervals ----------
fetchServices();
fetchIncidents();

setInterval(fetchServices, 5000);
setInterval(fetchIncidents, 15000);
