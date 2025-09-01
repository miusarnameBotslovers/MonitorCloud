// static/app.js (versión diaria y determinista)
// Reemplaza todo el app.js anterior por éste.

const servicesList = document.getElementById('servicesList');
const globalBanner = document.getElementById('globalBanner');
const subscribeBtn = document.getElementById('subscribeBtn');
const errorsList = document.getElementById('errorsList');

// ------------------ Helpers para el badge (sin cambios) ------------------
function ensureSourceBadge() {
  let badge = document.getElementById('dataSourceBadge');
  if (badge) return badge;
  const header = document.querySelector('header') || document.getElementById('app');
  badge = document.createElement('div');
  badge.id = 'dataSourceBadge';
  badge.className = 'ml-4 px-3 py-1 rounded-full text-sm font-medium';
  badge.style.minWidth = '140px';
  badge.style.textAlign = 'center';
  badge.title = 'Indica si los datos vienen de Supabase (live) o de la copia local (fallback).';
  const subscribe = document.getElementById('subscribeBtn');
  if (subscribe && subscribe.parentNode) {
    subscribe.parentNode.insertBefore(badge, subscribe.nextSibling);
  } else if (header) {
    header.appendChild(badge);
  }
  return badge;
}

function setSourceBadge(source, hasData) {
  const badge = ensureSourceBadge();
  badge.className = 'ml-4 px-3 py-1 rounded-full text-sm font-medium';
  if (!hasData) {
    badge.style.backgroundColor = '#9CA3AF'; // gray
    badge.style.color = '#ffffff';
    badge.textContent = 'No data (gray)';
    badge.title = 'No hay registros disponibles.';
    return;
  }
  if (source === 'supabase') {
    badge.style.backgroundColor = '#16A34A'; // green
    badge.style.color = '#ffffff';
    badge.textContent = 'Supabase (live)';
    badge.title = 'Los datos provienen de Supabase (conexión estable).';
    return;
  } else if (source === 'local') {
    badge.style.backgroundColor = '#EF4444'; // red
    badge.style.color = '#ffffff';
    badge.textContent = 'Local (offline)';
    badge.title = 'Se están mostrando datos de la copia local (Supabase no disponible).';
    return;
  } else {
    badge.style.backgroundColor = '#6B7280';
    badge.style.color = '#ffffff';
    badge.textContent = 'Source unknown';
    badge.title = 'Fuente desconocida.';
  }
}

function createErrorCard(issue) {
  const card = document.createElement('div');
  card.className = 'border rounded-md p-3 bg-white shadow-sm';

  const title = document.createElement('div');
  title.className = 'font-medium text-sm text-gray-800';
  title.textContent = issue.title || 'Sin título';

  const meta = document.createElement('div');
  meta.className = 'text-xs text-gray-500 mt-1';
  meta.textContent = `${issue.shortId ? issue.shortId + ' · ' : ''}${issue.count || 0} occurrences · ${issue.level || ''}`;

  const times = document.createElement('div');
  times.className = 'text-xs text-gray-400 mt-1';
  times.textContent = `Primera: ${issue.firstSeen || '—'} · Última: ${issue.lastSeen || '—'}`;

  const actions = document.createElement('div');
  actions.className = 'mt-2 flex items-center space-x-2';

  const open = document.createElement('a');
  open.href = issue.permalink || '#';
  open.target = '_blank';
  open.rel = 'noopener noreferrer';
  open.textContent = 'Abrir en Sentry';
  open.className = 'underline text-sm';

  const detailsBtn = document.createElement('button');
  detailsBtn.textContent = 'Ver eventos';
  detailsBtn.className = 'text-sm underline';
  detailsBtn.onclick = async () => {
    detailsBtn.disabled = true;
    const resp = await fetch(`/api/errors/${issue.id}/events`);
    if (!resp.ok) {
      alert('No se pudieron cargar eventos');
      detailsBtn.disabled = false;
      return;
    }
    const json = await resp.json();
    if (!json.available || !Array.isArray(json.events) || json.events.length === 0) {
      alert('No hay eventos disponibles.');
      detailsBtn.disabled = false;
      return;
    }
    // mostrar en modal simple (alert por simplicidad) o render inline
    const txt = json.events.map(e => `${e.timestamp || e.event_id}\n${e.message || JSON.stringify(e)}\n---`).join('\n');
    // para prototipo: usar window.alert; reemplázalo por modal bonito si quieres
    alert(txt);
    detailsBtn.disabled = false;
  };

  actions.appendChild(open);
  actions.appendChild(detailsBtn);

  card.appendChild(title);
  card.appendChild(meta);
  card.appendChild(times);
  card.appendChild(actions);
  return card;
}

async function fetchErrors() {
  try {
    const res = await fetch('/api/errors');
    if (!res.ok) throw new Error('no ok');
    const json = await res.json();
    if (!json.available) {
      errorsList.innerHTML = '<div class="p-3 bg-white rounded-md text-sm text-gray-500">Sentry no disponible o sin configuración.</div>';
      return;
    }
    renderErrors(json.errors || []);
  } catch (err) {
    console.warn('fetchErrors error', err);
    errorsList.innerHTML = '<div class="p-3 bg-white rounded-md text-sm text-red-500">Error cargando errores de Sentry.</div>';
  }
}

function renderErrors(items) {
  if (!errorsList) return;
  errorsList.innerHTML = '';
  if (!items || items.length === 0) {
    errorsList.innerHTML = '<div class="p-3 bg-white rounded-md text-sm text-gray-500">No hay errores recientes.</div>';
    return;
  }
  items.forEach(i => {
    errorsList.appendChild(createErrorCard(i));
  });
}

// ------------------ Fecha legible ------------------
function friendlyDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleString();
}

// ------------------ Interpretación de estados diarios ------------------
// Estados permitidos: 'up' | 'degraded' | 'down' | 'unknown'
// Si el backend provee `service.history` usamos eso; si no, creamos un array
// con N días: todas 'unknown' excepto la última que refleja service.status.

const DEFAULT_DAYS = 30;

function normalizeHistoryArray(history, days = DEFAULT_DAYS) {
  // Esperamos history = [{ day: "YYYY-MM-DD", status: "up" }, ...]
  // Devolvemos un array length=days ordenado de oldest -> newest (today at end)
  // Si history es vacío o inexistente, devolvemos array con days-1 'unknown' y última = 'lastStatus'
  if (!Array.isArray(history) || history.length === 0) return null;
  // Crear un mapa por day
  const map = {};
  history.forEach(h => {
    if (!h || !h.day) return;
    map[h.day] = h.status || 'unknown';
  });
  // generar days días terminando en hoy
  const out = [];
  const today = new Date();
  // start from (days-1) days ago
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
  // Try normalized history first
  const history = service.history ? normalizeHistoryArray(service.history, days) : null;
  if (history) return history; // oldest->newest
  // otherwise create days array: all unknown except last which maps from service.status
  const arr = new Array(days).fill('unknown');
  const lastIdx = days - 1;
  if (service.status === 'online') arr[lastIdx] = 'up';
  else if (service.status === 'degraded') arr[lastIdx] = 'degraded';
  else if (service.status === 'offline') arr[lastIdx] = 'down';
  else arr[lastIdx] = 'unknown';
  return arr;
}

// ------------------ Visual constants (fijas para mantener líneas quietas) ------------------
function barColor(state) {
  if (state === 'up') return '#34D399';      // green-400
  if (state === 'degraded') return '#FBBF24';// yellow-400
  if (state === 'down') return '#F87171';    // red-400
  return '#D1D5DB';                          // gray-300 for unknown
}
function barHeight(state) {
  // px heights fixed -> line looks steady
  if (state === 'up') return 28;
  if (state === 'degraded') return 18;
  if (state === 'down') return 8;
  return 8; // unknown small but gray
}

// ------------------ Uptime percent (calculable even with unknowns) ------------------
function computeUptimePercentFromBars(bars) {
  if (!Array.isArray(bars) || bars.length === 0) return 0;
  const up = bars.filter(b => b === 'up').length;
  return (up / bars.length) * 100;
}

// ------------------ Card renderer ------------------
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

  const help = document.createElement('span');
  help.className = 'text-gray-400 text-xs';
  help.textContent = '?';

  left.appendChild(title);
  left.appendChild(help);

  const statusLabel = document.createElement('div');
  // Decide label based on explicit service.status first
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
  header.appendChild(statusLabel);

  // meta row
  const metaRow = document.createElement('div');
  metaRow.className = 'flex items-center justify-between mb-3 text-xs text-gray-400';
  const startLabel = document.createElement('span'); startLabel.textContent = `${days} days ago`;
  const uptimeLabel = document.createElement('span'); uptimeLabel.className = 'font-medium';
  uptimeLabel.textContent = `${uptime.toFixed(2)} % uptime`;
  const endLabel = document.createElement('span'); endLabel.textContent = 'Today';
  metaRow.appendChild(startLabel); metaRow.appendChild(uptimeLabel); metaRow.appendChild(endLabel);

  // bars container (oldest -> newest left->right)
  const barsWrap = document.createElement('div');
  barsWrap.className = 'w-full overflow-hidden';
  const barsInner = document.createElement('div');
  barsInner.className = 'flex items-end space-x-1 h-8'; // fixed height container

  // render each day deterministically (no randomness)
  bars.forEach(state => {
    const b = document.createElement('div');
    b.style.width = '6px';
    b.style.height = `${barHeight(state)}px`;
    b.style.backgroundColor = barColor(state);
    b.style.borderRadius = '3px';
    b.title = state;
    // for unknown make it lighter / semi-transparent
    if (state === 'unknown') {
      b.style.opacity = '0.5';
    } else {
      b.style.opacity = '1';
    }
    barsInner.appendChild(b);
  });

  barsWrap.appendChild(barsInner);

  // footer with links and last_checked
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

  // compose
  card.appendChild(header);
  card.appendChild(metaRow);
  card.appendChild(barsWrap);
  card.appendChild(footer);

  return card;
}

// ------------------ Banner logic (sin cambios) ------------------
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

// ------------------ Backend source fetcher ------------------
async function fetchDataSource() {
  try {
    const res = await fetch('/api/source');
    if (!res.ok) throw new Error('No source');
    const json = await res.json();
    return json && json.source ? json.source : null;
  } catch (err) {
    console.warn('fetchDataSource error', err);
    return null;
  }
}

// ------------------ main fetch: services + source ------------------
async function fetchServices() {
  const [src, svcResp] = await Promise.allSettled([fetchDataSource(), fetch('/api/services')]);

  let source = null;
  if (src.status === 'fulfilled') source = src.value;

  if (svcResp.status !== 'fulfilled') {
    console.error(svcResp.reason);
    servicesList.innerHTML = `<div class="p-4 bg-white rounded-md text-sm text-red-500">No se pudieron cargar servicios.</div>`;
    globalBanner.className = 'rounded-md p-6 text-lg font-semibold shadow-sm bg-gray-100 text-gray-700';
    globalBanner.textContent = 'Error cargando estado';
    setSourceBadge(source || 'local', false);
    return;
  }

  try {
    const data = await svcResp.value.json();
    const hasData = Array.isArray(data) && data.length > 0;
    if (!hasData) {
      setSourceBadge(null, false); // gris
    } else {
      setSourceBadge(source || 'local', true);
    }
    renderServices(data);
  } catch (err) {
    console.error('Error parsing services response', err);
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

// initial load + refresh
fetchServices();
fetchErrors();
setInterval(fetchServices, 5000);
setInterval(fetchErrors, 30 * 1000);
