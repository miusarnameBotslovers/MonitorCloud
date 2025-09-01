# main.py
import asyncio
import json
import os
import logging
import time
from datetime import datetime
from typing import List, Optional
from uuid import uuid4

import httpx
import sentry_sdk
from typing import Any
from fastapi import FastAPI, HTTPException,Request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.fastapi import FastApiIntegration
from fastapi import Query
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, HttpUrl, Field

INCIDENT_FAILS_THRESHOLD = int(os.getenv("INCIDENT_FAILS_THRESHOLD", "2"))
INCIDENTS_FILE = "incidents.json"

# CONFIG (usa variables de entorno)
SUPABASE_URL = os.getenv("SUPABASE_URL")  # ej: https://xxxx.supabase.co
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
SENTRY_DSN = 'https://104b4873d7e3c74dc650d46c648ffb55@o1145282.ingest.us.sentry.io/4509909634056192'  # opcional
SUPABASE_BEARER = os.getenv("SUPABASE_BEARER")  # opcional, para funciones protegidas
TZ = "America/Bogota"   # zona para cortes diarios; cámbiala si necesitas otra
EPS = 0.05

if SENTRY_DSN:
    # Capturar breadcrumbs de logging (level) y enviar errores como eventos (event_level)
    sentry_logging = LoggingIntegration(
        level=logging.INFO,       # breadcrumbs: capturar info+ como breadcrumbs
        event_level=logging.ERROR # enviar como evento los errores a partir de ERROR
    )

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        send_default_pii=True
    )
else:
    print("SENTRY_DSN no configurado; Sentry deshabilitado en este entorno.")

SERVICES_FILE = "services.json"            # copia local canonical
PENDING_FILE = "pending_inserts.json"      # fila de reintentos cuando supabase falle
POLL_INTERVAL = 30                         # segundos entre rondas de chequeo "rápido"
HOURLY_INTERVAL = 900                      # 15 min para los checks GET/HEAD
SUPABASE_TIMEOUT = 8.0                     # tiempo de espera para hablar con supabase/servicios

# --- NUEVAS CONFIGS para el comportamiento pedido ---
ROOT_HIT_THRESHOLD = 15    # cuando el root recibe estas peticiones seguidas -> forzar re-check
root_hit_count = 0
root_hit_lock = asyncio.Lock()
# ---------------------------------------------------

app = FastAPI(title="Lovi Page Status Monitor")

# CORS (en producción restringir origenes)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# servir estáticos en /static
if not os.path.exists("static"):
    os.makedirs("static")
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def root():
    """
    Servimos el index.html. Además llevamos un contador de hits seguidos:
    si se alcanzan ROOT_HIT_THRESHOLD peticiones, forzamos una comprobación
    inmediata del estado de todos los servicios y actualizamos services.json.
    """
    global root_hit_count
    # increment hit counter de forma segura
    async with root_hit_lock:
        root_hit_count += 1
        should_recheck = root_hit_count >= ROOT_HIT_THRESHOLD

    if should_recheck:
        try:
            # forzamos un recheck de todos los servicios (sin bloquear el server globalmente)
            # esto actualizará services.json con los estados actuales
            await recheck_services_now()
        except Exception as e:
            print("Error during forced recheck on root threshold:", e)
        finally:
            # resetear contador para no re-checkear continuamente
            async with root_hit_lock:
                root_hit_count = 0

    # Devolvemos el index estático (la UI usará /api/services para mostrar estados)
    return FileResponse("static/index.html")


lock = asyncio.Lock()
pending_lock = asyncio.Lock()
monitor_task: Optional[asyncio.Task] = None
hourly_task: Optional[asyncio.Task] = None
sync_pending_task: Optional[asyncio.Task] = None


# ---- Models ----
class ServiceIn(BaseModel):
    name: str = Field(..., example="Mi Servicio")
    healthcheck_endpoint: HttpUrl = Field(..., example="https://mi.api/health")
    service_url: Optional[HttpUrl] = Field(None, example="https://mi.api")


class Service(ServiceIn):
    id: str
    status: str = "unknown"
    last_checked: Optional[str] = None
    history: Optional[List[dict]] = None
    consecutive_failures: int = 0
    active_incident_id: Optional[str] = None

class IncidentIn(BaseModel):
    service_id: Optional[str]
    title: str
    description: Optional[str] = None
    severity: Optional[str] = "major"
    reporter: Optional[str] = None

class Incident(IncidentIn):
    id: str
    status: str = "open"
    metadata: Optional[dict] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

class IncidentUpdateIn(BaseModel):
    author: Optional[str] = None
    body: str
    kind: Optional[str] = "note"

# ---- Helpers: local file storage ----
async def read_services_local() -> List[dict]:
    if not os.path.exists(SERVICES_FILE):
        return []
    async with lock:
        loop = asyncio.get_event_loop()
        content = await loop.run_in_executor(None, lambda: open(SERVICES_FILE, "r", encoding="utf-8").read())
        if not content:
            return []
        return json.loads(content)


async def write_services_local(services: List[dict]):
    async with lock:
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(
            None,
            lambda: open(SERVICES_FILE, "w", encoding="utf-8").write(json.dumps(services, indent=2, ensure_ascii=False)),
        )


async def append_pending(record: dict):
    """Añade un record al archivo pending_inserts.json (array JSON)."""
    async with pending_lock:
        data = []
        if os.path.exists(PENDING_FILE):
            loop = asyncio.get_event_loop()
            content = await loop.run_in_executor(None, lambda: open(PENDING_FILE, "r", encoding="utf-8").read())
            if content:
                try:
                    data = json.loads(content)
                except Exception:
                    data = []
        data.append(record)
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, lambda: open(PENDING_FILE, "w", encoding="utf-8").write(json.dumps(data, indent=2, ensure_ascii=False)))

async def read_incidents_local() -> List[dict]:
    if not os.path.exists(INCIDENTS_FILE):
        return []
    async with lock:
        loop = asyncio.get_event_loop()
        content = await loop.run_in_executor(None, lambda: open(INCIDENTS_FILE, "r", encoding="utf-8").read())
        if not content:
            return []
        return json.loads(content)

async def write_incidents_local(items: List[dict]):
    async with lock:
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, lambda: open(INCIDENTS_FILE, "w", encoding="utf-8").write(json.dumps(items, indent=2, ensure_ascii=False)))

async def pop_pending_all() -> List[dict]:
    """Lee y devuelve todos los pendientes (sin eliminarlos automáticamente)."""
    async with pending_lock:
        if not os.path.exists(PENDING_FILE):
            return []
        loop = asyncio.get_event_loop()
        content = await loop.run_in_executor(None, lambda: open(PENDING_FILE, "r", encoding="utf-8").read())
        if not content:
            return []
        try:
            return json.loads(content)
        except Exception:
            return []


async def clear_pending_file():
    async with pending_lock:
        if os.path.exists(PENDING_FILE):
            os.remove(PENDING_FILE)


# ---- Helpers: Supabase REST API (async via httpx) ----
def supabase_headers():
    headers = {
        "apikey": SUPABASE_KEY or "",
        "Authorization": f"Bearer {SUPABASE_KEY or ''}",
        "Content-Type": "application/json",
        # prefer returns representation so we can read created row if needed
        "Prefer": "return=representation",
    }
    return headers


async def supabase_is_available(client: httpx.AsyncClient) -> bool:
    """Chequea rápidamente si Supabase responde (intenta leer 1 row de services)."""
    if not SUPABASE_URL or not SUPABASE_KEY:
        return False
    try:
        url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?select=id&limit=1"
        r = await client.get(url, headers=supabase_headers(), timeout=5.0)
        return r.status_code >= 200 and r.status_code < 300
    except Exception:
        return False


async def supabase_get_services(client: httpx.AsyncClient) -> Optional[List[dict]]:
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None
    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?select=*"
    try:
        r = await client.get(url, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
        if 200 <= r.status_code < 300:
            return r.json()
        else:
            print("supabase_get_services non-2xx:", r.status_code, r.text)
            return None
    except Exception as e:
        print("supabase_get_services error:", e)
        return None

async def supabase_insert(table: str, payload: dict, client: httpx.AsyncClient) -> Optional[dict]:
    """Intenta insertar un registro en la tabla supabase; devuelve la fila insertada (representation) o None.
    Reporta errores a Sentry si SENTRY_DSN está configurado.
    """
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None

    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{table}"
    try:
        resp = await client.post(url, headers=supabase_headers(), json=payload, timeout=SUPABASE_TIMEOUT)

        if 200 <= resp.status_code < 300:
            # Supabase devuelve un array de filas cuando return=representation
            try:
                body = resp.json()
                if isinstance(body, list) and len(body) > 0:
                    return body[0]
                return body
            except Exception as e_json:
                print("supabase_insert: JSON parse error:", e_json)
                if SENTRY_DSN:
                    with sentry_sdk.push_scope() as scope:
                        scope.set_extra("table", table)
                        scope.set_extra("url", url)
                        # no incluir payload completo para no filtrar secretos; solo claves
                        scope.set_extra("payload_keys", list(payload.keys()) if isinstance(payload, dict) else None)
                        sentry_sdk.capture_exception(e_json)
                # devolvemos dic vacío para indicar insert OK pero sin cuerpo parseable
                return {}

        else:
            # Non-2xx: log + Sentry
            resp_text = ""
            try:
                resp_text = resp.text
            except Exception:
                resp_text = "<could not read response text>"

            snippet = resp_text[:1200]  # truncar para no enviar payload masivo
            print(f"supabase_insert {table} failed: {resp.status_code} {snippet}")
            if SENTRY_DSN:
                with sentry_sdk.push_scope() as scope:
                    scope.set_extra("table", table)
                    scope.set_extra("url", url)
                    scope.set_extra("status_code", resp.status_code)
                    scope.set_extra("response_snippet", snippet)
                    # solo las claves del payload para evitar fugas de secretos
                    scope.set_extra("payload_keys", list(payload.keys()) if isinstance(payload, dict) else None)
                    sentry_sdk.capture_message(f"supabase_insert failed for table {table}", level="error")
            return None

    except Exception as e:
        print("supabase_insert error:", e)
        if SENTRY_DSN:
            with sentry_sdk.push_scope() as scope:
                scope.set_extra("table", table)
                scope.set_extra("url", url)
                scope.set_extra("payload_keys", list(payload.keys()) if isinstance(payload, dict) else None)
                sentry_sdk.capture_exception(e)
        return None

async def create_incident_for_service(client: httpx.AsyncClient, service: dict, reason: str) -> Optional[str]:
    inc_id = str(uuid4())
    payload = {
        "id": inc_id,
        "service_id": service.get("id"),
        "title": f"{service.get('name')} reported as {service.get('status')}",
        "description": reason,
        "status": "open",
        "severity": "major",
        "reporter": "system",
        "metadata": {"detected_at": datetime.utcnow().isoformat() + "Z"},
        "created_at": datetime.utcnow().isoformat() + "Z",
        "updated_at": datetime.utcnow().isoformat() + "Z",
    }

    ins = await supabase_insert("incidents", payload, client)
    if ins is None:
        # supabase no disponible -> encolar y escribir local
        await append_pending({"op": "insert", "table": "incidents", "payload": payload, "ts": datetime.utcnow().isoformat() + "Z"})
        local = await read_incidents_local()
        local.append(payload)
        await write_incidents_local(local)
        return inc_id
    else:
        return ins.get("id") if isinstance(ins, dict) else inc_id

async def close_incident(client: httpx.AsyncClient, incident_id: str, note: Optional[str] = None):
    if not incident_id:
        return
    patch = {"status": "resolved", "updated_at": datetime.utcnow().isoformat() + "Z"}
    try:
        url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?id=eq.{incident_id}"
        r = await client.patch(url, headers=supabase_headers(), json=patch, timeout=SUPABASE_TIMEOUT)
        if not (200 <= r.status_code < 300):
            await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": datetime.utcnow().isoformat() + "Z"})

        # registrar update en incident_updates
        update_row = {"id": str(uuid4()), "incident_id": incident_id, "author": "system", "body": note or "Auto-resolved by monitors", "kind": "status_change", "created_at": datetime.utcnow().isoformat() + "Z"}
        ins2 = await supabase_insert("incident_updates", update_row, client)
        if ins2 is None:
            await append_pending({"op": "insert", "table": "incident_updates", "payload": update_row, "ts": datetime.utcnow().isoformat() + "Z"})
            # local fallback: update incidents.json
            local = await read_incidents_local()
            for inc in local:
                if inc.get("id") == incident_id:
                    inc["status"] = "resolved"
                    inc.setdefault("updates", []).append(update_row)
            await write_incidents_local(local)
    except Exception as e:
        print("close_incident error:", e)
        await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": datetime.utcnow().isoformat() + "Z"})


@app.get("/api/errors/{issue_id}/events")
async def get_error_events(issue_id: str, limit: int = Query(5, description="Número máximo de eventos por issue")):
    """
    Devuelve eventos (payloads) recientes de un issue para mostrar detalles.
    """
    async with httpx.AsyncClient() as client:
        ev = await sentry_get_issue_events(client, issue_id, per_page=limit)
        if ev is None:
            return {"available": False, "events": []}
        # mapear lo que necesites (timestamp, message, platform, user etc.)
        out = []
        for e in ev:
            out.append({
                "event_id": e.get("eventID") or e.get("id"),
                "timestamp": e.get("dateCreated") or e.get("timestamp"),
                "message": (e.get("entries") and next((x.get("data", {}).get("message") for x in e.get("entries", []) if x.get("type")=="message"), None)) or e.get("message"),
                "platform": e.get("platform"),
                "user": e.get("user"),
                "tags": e.get("tags"),
            })
        return {"available": True, "events": out}

# ---- API Endpoints ----
@app.get("/api/services", response_model=List[Service])
async def get_services():
    """Primero intenta leer de Supabase; si no está disponible, devuelve local services.json.
    Si usamos Supabase, adjuntamos un campo `history` por servicio con los últimos DEFAULT_DAYS registros de daily_status.
    """
    async with httpx.AsyncClient() as client:
        services = await supabase_get_services(client)
        if services is None:
            # fallback local
            return await read_services_local()

        try:
            # número de días que queremos en el historial (oldest -> newest)
            DEFAULT_DAYS = 30

            # fechas en TZ para alinear con los 'day' guardados en daily_status (YYYY-MM-DD)
            tz = ZoneInfo(TZ)
            today_local = datetime.now(tz).date()
            start_date_obj = today_local - timedelta(days=DEFAULT_DAYS - 1)
            start_date_iso = start_date_obj.isoformat()

            # obtener daily_status desde la DB para todos los servicios
            service_ids = [s.get("id") for s in services if s.get("id")]
            daily_rows = await supabase_get_daily_statuses_for_services(client, service_ids, start_date_iso) or []

            # construir mapa: rows_by_service[sid][day] = status_label
            rows_by_service: dict = {}
            for r in daily_rows:
                sid = r.get("service_id")
                day = r.get("day")
                if not sid or not day:
                    continue
                rows_by_service.setdefault(sid, {})[day] = r.get("status_label")

            # helper para mapear service.status -> etiqueta diaria
            def map_service_status_to_daily_label(svc_status: Optional[str]) -> str:
                if svc_status == "online":
                    return "up"
                if svc_status == "degraded":
                    return "degraded"
                if svc_status == "offline":
                    return "down"
                return "unknown"

            # construir history fijo de DEFAULT_DAYS por cada servicio (oldest -> newest)
            for s in services:
                sid = s.get("id")
                svc_map = rows_by_service.get(sid, {}) if sid else {}
                hist = []
                for i in range(DEFAULT_DAYS):
                    d = start_date_obj + timedelta(days=i)
                    day_str = d.isoformat()
                    if day_str in svc_map:
                        hist.append({"day": day_str, "status": svc_map[day_str]})
                    elif day_str == today_local.isoformat():
                        # para hoy, si no hay fila en daily_status, usamos el estado actual del servicio
                        hist.append({"day": day_str, "status": map_service_status_to_daily_label(s.get("status"))})
                    else:
                        hist.append({"day": day_str, "status": "unknown"})
                s["history"] = hist

        except Exception as e:
            # no bloquear la respuesta de services si hay error en daily_status
            print("Error fetching/attaching daily_status history:", e)

        return services

@app.get("/api/source")
async def get_data_source():
    """
    Indica si la fuente canónica de servicios es 'supabase' (si se puede leer)
    o 'local' (fallback a services.json).
    """
    async with httpx.AsyncClient() as client:
        # si supabase responde con lista -> usamos supabase
        svc_from_supabase = await supabase_get_services(client)
        if svc_from_supabase is not None:
            return {"source": "supabase"}
    return {"source": "local"}

@app.post("/api/services", response_model=Service, status_code=201)
async def add_service(svc: ServiceIn):
    """Agrega un servicio: intenta persistir en Supabase; si falla, lo guarda local + en pending."""
    services = await read_services_local()
    new_id = str(uuid4())
    new_obj = Service(**svc.dict(), id=new_id, status="unknown", last_checked=None)
    # añadir siempre al local services.json para que la UI lo vea inmediatamente
    services.append(new_obj.dict())
    await write_services_local(services)

    # intentar insertar en supabase
    payload = new_obj.dict()
    async with httpx.AsyncClient() as client:
        inserted = await supabase_insert("services", payload, client)
        if inserted is None:
            # Supabase no disponible -> guardar en pending para sincronizar luego
            await append_pending({"op": "insert", "table": "services", "payload": payload, "ts": datetime.utcnow().isoformat() + "Z"})
            print("Supabase unavailable: queued insert for service", new_id)
        else:
            print("Service inserted in supabase:", inserted.get("id", "<no-id>"))

    return new_obj

@app.post("/api/admin/aggregate", status_code=202)
async def admin_aggregate(day: Optional[str] = Query(None, description="Formato YYYY-MM-DD. Si no se provee, se agrega el día anterior")):
    """
    Endpoint admin para forzar la agregación diaria para una fecha.
    Usar ?day=2025-08-26 para crear la fila faltante.
    """
    try:
        if day:
            target_date = datetime.fromisoformat(day).date()
        else:
            # yesterday in TZ
            tz = ZoneInfo(TZ)
            now_local = datetime.now(tz)
            target_date = (now_local - timedelta(days=1)).date()

        async with httpx.AsyncClient() as client:
            await aggregate_day_for_date(target_date, client)
        return {"status": "ok", "day": target_date.isoformat()}
    except Exception as e:
        if SENTRY_DSN:
            sentry_sdk.capture_exception(e)
        raise HTTPException(status_code=500, detail=str(e))

def _is_internal_request(request: Request) -> bool:
    """
    Check headers for an internal token. We accept:
      - Authorization: Bearer <token>
      - X-Internal-Token: <token>
    Token is compared against SUPABASE_BEARER (if set) or SUPABASE_KEY as fallback.
    """
    token = None
    auth = request.headers.get("authorization")
    if auth:
        parts = auth.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
    if not token:
        token = request.headers.get("x-internal-token")
    if not token:
        return False
    expected = SUPABASE_BEARER or SUPABASE_KEY or ""
    return bool(expected) and token == expected

@app.post("/api/incidents", response_model=Incident, status_code=201)
async def create_incident(inc_in: IncidentIn, request: Request):
    if not _is_internal_request(request):
        raise HTTPException(status_code=403, detail="Manual incident creation via the public UI is disabled.")
    raise_on_forbidden = True
    new_id = str(uuid4())
    payload = {"id": new_id, "service_id": inc_in.service_id, "title": inc_in.title, "description": inc_in.description, "status": "open", "severity": inc_in.severity, "reporter": inc_in.reporter, "metadata": {}, "created_at": datetime.utcnow().isoformat() + "Z", "updated_at": datetime.utcnow().isoformat() + "Z"}
    async with httpx.AsyncClient() as client:
        ins = await supabase_insert("incidents", payload, client)
        if ins is None:
            await append_pending({"op": "insert", "table": "incidents", "payload": payload, "ts": datetime.utcnow().isoformat() + "Z"})
            local = await read_incidents_local()
            local.append(payload)
            await write_incidents_local(local)
    return {**payload}

@app.get("/api/incidents", response_model=List[Incident])
async def list_incidents(status: Optional[str] = Query(None), service_id: Optional[str] = Query(None)):
    async with httpx.AsyncClient() as client:
        if await supabase_is_available(client):
            base = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?select=*"
            params = []
            if status:
                params.append(("status", f"eq.{status}"))
            if service_id:
                params.append(("service_id", f"eq.{service_id}"))
            r = await client.get(base, headers=supabase_headers(), params=params or None, timeout=SUPABASE_TIMEOUT)
            if 200 <= r.status_code < 300:
                return r.json()
            else:
                print("list_incidents supabase non-2xx:", r.status_code)
        local = await read_incidents_local()
        if status:
            local = [i for i in local if i.get("status") == status]
        if service_id:
            local = [i for i in local if i.get("service_id") == service_id]
        return local

@app.get("/api/incidents/{incident_id}")
async def get_incident(incident_id: str):
    async with httpx.AsyncClient() as client:
        if await supabase_is_available(client):
            base = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?id=eq.{incident_id}&select=*"
            r = await client.get(base, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
            if 200 <= r.status_code < 300:
                rows = r.json()
                if rows:
                    inc = rows[0]
                    ur = await client.get(f"{SUPABASE_URL.rstrip('/')}/rest/v1/incident_updates?incident_id=eq.{incident_id}&order=created_at.asc", headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
                    if 200 <= ur.status_code < 300:
                        inc["updates"] = ur.json()
                    return inc
        local = await read_incidents_local()
        for inc in local:
            if inc.get("id") == incident_id:
                return inc
    raise HTTPException(404, "Incident not found")

@app.post("/api/incidents/{incident_id}/updates", status_code=201)
async def add_incident_update(incident_id: str, upd: IncidentUpdateIn, request: Request):
    if not _is_internal_request(request):
        raise HTTPException(status_code=403, detail="Manual incident updates via the public UI are disabled.")
    row = {"id": str(uuid4()), "incident_id": incident_id, "author": upd.author, "body": upd.body, "kind": upd.kind, "created_at": datetime.utcnow().isoformat() + "Z"}
    async with httpx.AsyncClient() as client:
        ins = await supabase_insert("incident_updates", row, client)
        if ins is None:
            await append_pending({"op": "insert", "table": "incident_updates", "payload": row, "ts": datetime.utcnow().isoformat() + "Z"})
            local = await read_incidents_local()
            for inc in local:
                if inc.get("id") == incident_id:
                    inc.setdefault("updates", []).append(row)
            await write_incidents_local(local)
        # si la update es cambio de estado, intentar patch en incidents
        if upd.kind == "status_change" and upd.body:
            status = None
            if "resolved" in upd.body.lower():
                status = "resolved"
            elif "ack" in upd.body.lower() or "acknowledge" in upd.body.lower():
                status = "acknowledged"
            if status:
                try:
                    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?id=eq.{incident_id}"
                    patch = {"status": status, "updated_at": datetime.utcnow().isoformat() + "Z"}
                    r = await client.patch(url, headers=supabase_headers(), json=patch, timeout=SUPABASE_TIMEOUT)
                    if not (200 <= r.status_code < 300):
                        await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": datetime.utcnow().isoformat() + "Z"})
                except Exception:
                    await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": datetime.utcnow().isoformat() + "Z"})
    return row

@app.put("/api/incidents/{incident_id}")
async def update_incident(incident_id: str, inc_in: IncidentIn):
    patch = {"title": inc_in.title, "description": inc_in.description, "severity": inc_in.severity, "reporter": inc_in.reporter, "updated_at": datetime.utcnow().isoformat() + "Z"}
    async with httpx.AsyncClient() as client:
        if SUPABASE_URL and SUPABASE_KEY:
            try:
                url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?id=eq.{incident_id}"
                r = await client.patch(url, headers=supabase_headers(), json=patch, timeout=SUPABASE_TIMEOUT)
                if not (200 <= r.status_code < 300):
                    await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": datetime.utcnow().isoformat() + "Z"})
            except Exception:
                await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": datetime.utcnow().isoformat() + "Z"})
        else:
            local = await read_incidents_local()
            for i, inc in enumerate(local):
                if inc.get("id") == incident_id:
                    local[i].update(patch)
            await write_incidents_local(local)
    return {"status": "ok"}

@app.put("/api/services/{service_id}", response_model=Service)
async def update_service(service_id: str, svc: ServiceIn):
    services = await read_services_local()
    for i, s in enumerate(services):
        if s["id"] == service_id:
            services[i].update(svc.dict())
            await write_services_local(services)

            # attempt update in supabase by upsert (PATCH)
            async with httpx.AsyncClient() as client:
                if SUPABASE_URL and SUPABASE_KEY:
                    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?id=eq.{service_id}"
                    try:
                        r = await client.patch(url, headers=supabase_headers(), json=svc.dict(), timeout=SUPABASE_TIMEOUT)
                        if not (200 <= r.status_code < 300):
                            # enqueue update
                            await append_pending({"op": "update", "table": "services", "id": service_id, "payload": svc.dict(), "ts": datetime.utcnow().isoformat() + "Z"})
                    except Exception as e:
                        await append_pending({"op": "update", "table": "services", "id": service_id, "payload": svc.dict(), "ts": datetime.utcnow().isoformat() + "Z"})
            return services[i]
    raise HTTPException(404, "Service not found")


@app.delete("/api/services/{service_id}", status_code=204)
async def delete_service(service_id: str):
    services = await read_services_local()
    new = [s for s in services if s["id"] != service_id]
    if len(new) == len(services):
        raise HTTPException(404, "Service not found")
    await write_services_local(new)

    # try delete in supabase, else enqueue
    async with httpx.AsyncClient() as client:
        if SUPABASE_URL and SUPABASE_KEY:
            url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?id=eq.{service_id}"
            try:
                r = await client.delete(url, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
                if not (200 <= r.status_code < 300):
                    await append_pending({"op": "delete", "table": "services", "id": service_id, "ts": datetime.utcnow().isoformat() + "Z"})
            except Exception:
                await append_pending({"op": "delete", "table": "services", "id": service_id, "ts": datetime.utcnow().isoformat() + "Z"})
    return None


# ---- Health check helpers ----
async def perform_check(method: str, url: str, client: httpx.AsyncClient) -> dict:
    start = time.time()
    try:
        if method == "HEAD":
            r = await client.head(url, timeout=SUPABASE_TIMEOUT)
        else:
            r = await client.get(url, timeout=SUPABASE_TIMEOUT)
        elapsed = (time.time() - start) * 1000.0  # ms
        status_code = r.status_code
        success = 200 <= status_code < 300
        return {"method": method, "url": url, "status_code": status_code, "success": success, "latency_ms": elapsed, "body_len": len(r.content) if hasattr(r, "content") else None}
    except Exception as e:
        elapsed = (time.time() - start) * 1000.0
        return {"method": method, "url": url, "status_code": None, "success": False, "latency_ms": elapsed, "error": str(e)}


async def record_check_result(service_id: str, method: str, result: dict, client: httpx.AsyncClient):
    row = {
        "id": str(uuid4()),
        "service_id": service_id,
        "method": method,
        "status_code": result.get("status_code"),
        "success": bool(result.get("success")),
        "latency_ms": result.get("latency_ms"),
        "checked_at": datetime.utcnow().isoformat() + "Z",
        "meta": json.dumps({k: v for k, v in result.items() if k not in ("status_code", "success", "latency_ms")}),
    }
    inserted = await supabase_insert("checks", row, client)
    if inserted is None:
        # supabase down -> queue
        await append_pending({"op": "insert", "table": "checks", "payload": row, "ts": datetime.utcnow().isoformat() + "Z"})
    return inserted


# ---- monitor loops ----
async def monitor_loop():
    async with httpx.AsyncClient() as client:
        while True:
            try:
                services = await read_services_local()
                if not services:
                    await asyncio.sleep(POLL_INTERVAL)
                    continue
                tasks = []
                for s in services:
                    tasks.append(check_health_quick(client, s))
                updated_services = await asyncio.gather(*tasks, return_exceptions=False)
                # write local snapshot
                await write_services_local(updated_services)
                # optionally try to update supabase service statuses (enqueue if fails)
                for s in updated_services:
                    # Attempt to patch status in supabase
                    if SUPABASE_URL and SUPABASE_KEY:
                        try:
                            url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?id=eq.{s['id']}"
                            patch_body = {"status": s.get("status"), "last_checked": s.get("last_checked")}
                            r = await client.patch(url, headers=supabase_headers(), json=patch_body, timeout=SUPABASE_TIMEOUT)
                            if not (200 <= r.status_code < 300):
                                await append_pending({"op": "update", "table": "services", "id": s["id"], "payload": patch_body, "ts": datetime.utcnow().isoformat() + "Z"})
                        except Exception:
                            await append_pending({"op": "update", "table": "services", "id": s["id"], "payload": {"status": s.get("status"), "last_checked": s.get("last_checked")}, "ts": datetime.utcnow().isoformat() + "Z"})
            except Exception as e:
                print("Monitor error:", e)
            await asyncio.sleep(POLL_INTERVAL)


async def check_health_quick(client: httpx.AsyncClient, s: dict) -> dict:
    now = datetime.utcnow().isoformat() + "Z"
    endpoint = s.get("healthcheck_endpoint")
    if not endpoint:
        s["status"] = "unknown"
        s["last_checked"] = now
        return s

    try:
        # Caso especial: supabase functions health format
        if endpoint.rstrip("/").endswith("functions/v1/health"):
            try:
                token = os.getenv("SUPABASE_BEARER")
                headers = {
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                }      
                r = await client.get(endpoint,headers=headers, timeout=8.0)
            except Exception:
                s["status"] = "offline"
                s["last_checked"] = now
                return s

            if 200 <= r.status_code < 300:
                try:
                    payload = r.json()
                except Exception:
                    # no JSON -> consider as offline/unparsable
                    s["status"] = "offline"
                    s["last_checked"] = now
                    return s

                # Guardamos el JSON crudo para debug/UI
                s["health_raw"] = payload

                checks = payload.get("checks", {}) if isinstance(payload, dict) else {}
                # Determinar si hay checks con `ok` y si alguno es False
                any_checked = False
                any_fail = False
                if isinstance(checks, dict):
                    for k, v in checks.items():
                        if isinstance(v, dict) and ("ok" in v):
                            any_checked = True
                            if v.get("ok") is not True:
                                any_fail = True
                # Si tenemos subchecks con ok -> degraded si alguno falla, online si todos ok.
                if any_checked:
                    s["status"] = "degraded" if any_fail else "online"
                else:
                    # No había subchecks con `ok` -> unknown (no info suficiente)
                    s["status"] = "unknown"
                s["last_checked"] = now
                return s
            else:
                s["status"] = "offline"
                s["last_checked"] = now
                return s

        # Caso general (no special function)
        try:
            r = await client.get(endpoint, timeout=8.0)
            if 200 <= r.status_code < 300:
                s["status"] = "online"
            else:
                s["status"] = "offline"
            s["last_checked"] = now
        except Exception:
            s["status"] = "offline"
            s["last_checked"] = now
    except Exception as e:
        print("check_health_quick unexpected error:", e)
        s["status"] = "offline"
        s["last_checked"] = now
    s.setdefault("consecutive_failures", 0)
    s.setdefault("active_incident_id", None)

    if s.get("status") != "online":
        s["consecutive_failures"] = s.get("consecutive_failures", 0) + 1
    else:
        # recovered -> reset contador y cerrar incidente si existía
        s["consecutive_failures"] = 0
        if s.get("active_incident_id"):
            try:
                await close_incident(client, s.get("active_incident_id"), note=f"Service recovered at {now}")
            except Exception as e:
                print("Error closing incident on recovery:", e)
            finally:
                s["active_incident_id"] = None

    # crear incidente si se alcanza threshold y no existe incidente activo
    if s.get("consecutive_failures", 0) >= INCIDENT_FAILS_THRESHOLD and not s.get("active_incident_id"):
        reason = f"Detected {s.get('consecutive_failures')} consecutive failures (threshold={INCIDENT_FAILS_THRESHOLD}). Last known status: {s.get('status')}"
        try:
            inc_id = await create_incident_for_service(client, s, reason)
            s["active_incident_id"] = inc_id
            s["last_incident_created_at"] = datetime.utcnow().isoformat() + "Z"
        except Exception as e:
            print("Error creating incident:", e)
    return s


# ---- NUEVO: función que fuerza re-check (llamada por el root cuando sucede N hits) ----
async def recheck_services_now():
    async with httpx.AsyncClient() as client:
        # preferir lista canonica de supabase si está disponible
        svc_from_supabase = await supabase_get_services(client)
        if svc_from_supabase is not None:
            services = svc_from_supabase
        else:
            services = await read_services_local()

        # Hacemos checks en paralelo (usamos check_health_quick que actualiza el dict)
        tasks = []
        for s in services:
            tasks.append(check_health_quick(client, s))
        updated_services = await asyncio.gather(*tasks, return_exceptions=False)

        # Guardar snapshot local para UI
        try:
            await write_services_local(updated_services)
        except Exception as e:
            print("Error writing services local during forced recheck:", e)

        # Intentar actualizar Supabase con los nuevos estados (enqueue si falla)
        if SUPABASE_URL and SUPABASE_KEY:
            for s in updated_services:
                try:
                    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?id=eq.{s['id']}"
                    patch_body = {"status": s.get("status"), "last_checked": s.get("last_checked"), "consecutive_failures": s.get("consecutive_failures", 0), "active_incident_id": s.get("active_incident_id")}
                    r = await client.patch(url, headers=supabase_headers(), json=patch_body, timeout=SUPABASE_TIMEOUT)
                    if not (200 <= r.status_code < 300):
                        await append_pending({"op": "update", "table": "services", "id": s["id"], "payload": patch_body, "ts": datetime.utcnow().isoformat() + "Z"})
                except Exception:
                    await append_pending({"op": "update", "table": "services", "id": s["id"], "payload": {"status": s.get("status"), "last_checked": s.get("last_checked"), "consecutive_failures": s.get("consecutive_failures", 0), "active_incident_id": s.get("active_incident_id")}, "ts": datetime.utcnow().isoformat() + "Z"})

        print(f"Forced recheck completed for {len(updated_services)} services.")

async def supabase_get_daily_statuses_for_services(client: httpx.AsyncClient, service_ids: List[str], start_day_iso: str) -> Optional[List[dict]]:
    if not SUPABASE_URL or not SUPABASE_KEY or not service_ids:
        return None
    base = f"{SUPABASE_URL.rstrip('/')}/rest/v1/daily_status"
    # construir filtro in.(id1,id2,...)
    ids_in = "(" + ",".join(service_ids) + ")"
    params = [
        ("service_id", f"in.{ids_in}"),
        ("day", f"gte.{start_day_iso}"),
        ("order", "day.asc")  # opcional: ordenar ascendente por día
    ]
    try:
        r = await client.get(base, headers=supabase_headers(), params=params, timeout=SUPABASE_TIMEOUT)
        if 200 <= r.status_code < 300:
            return r.json()
        else:
            print("supabase_get_daily_statuses_for_services non-2xx:", r.status_code, r.text)
            return None
    except Exception as e:
        print("supabase_get_daily_statuses_for_services error:", e)
        return None

async def hourly_checks_loop():
    """Cada hora hace GET y HEAD a cada servicio y guarda resultados (checks table)."""
    async with httpx.AsyncClient() as client:
        while True:
            try:
                services = []
                # try read from supabase first, for canonical list
                svc_from_supabase = await supabase_get_services(client)
                if svc_from_supabase is not None:
                    services = svc_from_supabase
                else:
                    services = await read_services_local()

                for s in services:
                    endpoint = s.get("healthcheck_endpoint")
                    sid = s.get("id")
                    if not endpoint or not sid:
                        continue
                    # HEAD then GET (o GET then HEAD; aquí hacemos HEAD y GET)
                    for method in ("HEAD", "GET"):
                        res = await perform_check(method, endpoint, client)
                        # if non-200 (4xx/5xx) -> send to sentry
                        sc = res.get("status_code")
                        if sc is not None and (400 <= sc < 600):
                            # capture a message in sentry
                            if SENTRY_DSN:
                                sentry_sdk.capture_message(
                                    f"Health {method} failed for service {sid}: status={sc}, url={endpoint}"
                                )
                            print(f"Sentry: reported failure for {sid} status {sc}")
                        elif sc is None:
                            # network error - treat as failure
                            if SENTRY_DSN:
                                sentry_sdk.capture_message(
                                    f"Health {method} error for service {sid}: error={res.get('error')}, url={endpoint}"
                                )

                        # record in checks table (or pending)
                        await record_check_result(sid, method, res, client)

                # after finishing the hour loop, sleep HOURLY_INTERVAL seconds
            except Exception as e:
                print("Hourly loop error:", e)
                if SENTRY_DSN:
                    sentry_sdk.capture_exception(e)
            await asyncio.sleep(HOURLY_INTERVAL)

# ---------------- Daily aggregation (ponderado) ----------------
TZ = "America/Bogota"   # zona para cortes diarios; cámbiala si necesitas otra
EPS = 0.05              # tolerancia para considerar "similar" (5%)

async def supabase_get_checks_for_service(client: httpx.AsyncClient, service_id: str, start_iso: str, end_iso: str) -> Optional[List[dict]]:
    """
    Obtiene los checks para un servicio entre start_iso (inclusive) y end_iso (exclusive).
    start_iso/end_iso deben estar en formato ISO (UTC).
    """
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None
    base = f"{SUPABASE_URL.rstrip('/')}/rest/v1/checks"
    # usamos params (lista de tuplas) para evitar problemas de encoding con las fechas ISO
    params = [
        ("service_id", f"eq.{service_id}"),
        ("checked_at", f"gte.{start_iso}"),
        ("checked_at", f"lt.{end_iso}")
    ]
    try:
        r = await client.get(base, headers=supabase_headers(), params=params, timeout=SUPABASE_TIMEOUT)
        if 200 <= r.status_code < 300:
            return r.json()
        else:
            print("supabase_get_checks_for_service non-2xx:", r.status_code, r.text)
            return None
    except Exception as e:
        print("supabase_get_checks_for_service error:", e)
        return None


def decide_daily_label(percent_up: float) -> str:
    """Devuelve 'up'|'down'|'degraded'|'unknown' según percent_up y EPS."""
    if percent_up is None:
        return "unknown"
    if percent_up >= 0.5 + EPS:
        return "up"
    if percent_up <= 0.5 - EPS:
        return "down"
    return "degraded"


async def aggregate_day_for_date(target_date: datetime.date, client: httpx.AsyncClient):
    """
    Agrega los checks del día target_date (en TZ) para cada servicio y escribe en daily_status.
    target_date: objeto date (p.ej. yesterday).
    """
    tz = ZoneInfo(TZ)
    start_local = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    start_utc = start_local.astimezone(ZoneInfo("UTC"))
    end_utc = end_local.astimezone(ZoneInfo("UTC"))
    start_iso = start_utc.isoformat()
    end_iso = end_utc.isoformat()
    print(f"Aggregating day {target_date.isoformat()} window UTC {start_iso} - {end_iso}")

    services = []
    svc_from_supabase = await supabase_get_services(client)
    if svc_from_supabase is not None:
        services = svc_from_supabase
    else:
        services = await read_services_local()

    for s in services:
        sid = s.get("id")
        if not sid:
            continue
        print(f"Aggregating service {sid} for day {target_date.isoformat()} (UTC window: {start_iso} - {end_iso})")
        checks = await supabase_get_checks_for_service(client, sid, start_iso, end_iso)
        if checks is None:
            print(f"No checks returned (checks is None) for {sid} -> queued aggregate entry")
            entry = {
                "op": "daily_aggregate",
                "table": "daily_status",
                "payload": {
                    "id": str(uuid4()),
                    "service_id": sid,
                    "day": target_date.isoformat(),
                    "percent_up": None,
                    "total_checks": None,
                    "status_label": "unknown",
                    "created_at": datetime.utcnow().isoformat() + "Z"
                },
                "ts": datetime.utcnow().isoformat() + "Z"
            }
            await append_pending(entry)
            print(f"Supabase unreachable when aggregating checks for service {sid} on {target_date.isoformat()}: queued aggregate")
            continue

        # Ahora sí, contamos de forma segura
        total = len(checks)
        success = sum(1 for c in checks if c.get("success") is True)

        print(f"Found {total} checks for service {sid} on {target_date.isoformat()}: success={success} total={total}")

        percent_up = None
        status_label = "unknown"
        if total > 0:
            percent_up = success / total
            status_label = decide_daily_label(percent_up)
        else:
            percent_up = None
            status_label = "unknown"

        row = {
            "id": str(uuid4()),
            "service_id": sid,
            "day": target_date.isoformat(),
            "percent_up": percent_up,
            "total_checks": total,
            "status_label": status_label,
            "created_at": datetime.utcnow().isoformat() + "Z"
        }

        ins = await supabase_insert("daily_status", row, client)
        if ins is None:
            await append_pending({"op": "insert", "table": "daily_status", "payload": row, "ts": datetime.utcnow().isoformat() + "Z"})
            print(f"Queued daily_status insert for service {sid} day {target_date.isoformat()}")
        else:
            print(f"Inserted daily_status for {sid} day {target_date.isoformat()} -> {status_label} ({percent_up})")


async def daily_aggregate_loop():
    """
    Worker que espera hasta la medianoche en TZ y luego agrega el día que acaba de terminar.
    Funciona en un bucle infinito.
    """
    tz = ZoneInfo(TZ)
    while True:
        try:
            now_local = datetime.now(tz)
            # calcular siguiente midnight local
            next_midnight_local = datetime(now_local.year, now_local.month, now_local.day, 0, 0, 0, tzinfo=tz) + timedelta(days=1)
            wait_seconds = (next_midnight_local - now_local).total_seconds()
            print(f"daily_aggregate_loop sleeping {wait_seconds}s until next midnight {next_midnight_local.isoformat()}")
            await asyncio.sleep(wait_seconds)

            # target_date = day that just finished = next_midnight_local - 1 day
            target_date = (next_midnight_local - timedelta(days=1)).date()
            async with httpx.AsyncClient() as client:
                # intentamos agregar
                await aggregate_day_for_date(target_date, client)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print("daily_aggregate_loop error:", e)
            if SENTRY_DSN:
                sentry_sdk.capture_exception(e)
            # en caso de error espera 1 minuto y reintenta
            await asyncio.sleep(60)

# ---- Pending sync worker ----
async def sync_pending_loop():
    """Intenta sincronizar el archivo pending_inserts.json con Supabase periódicamente."""
    async with httpx.AsyncClient() as client:
        while True:
            try:
                pending = await pop_pending_all()
                if not pending:
                    await asyncio.sleep(10)
                    continue

                # check connectivity
                if not await supabase_is_available(client):
                    # no hay supabase ahora mismo
                    await asyncio.sleep(10)
                    continue

                success_any = False
                # procesar cada entrada una por una
                remaining = []
                for entry in pending:
                    op = entry.get("op")
                    table = entry.get("table")
                    if op == "insert":
                        payload = entry.get("payload")
                        ins = await supabase_insert(table, payload, client)
                        if ins is None:
                            remaining.append(entry)
                        else:
                            success_any = True
                    elif op == "update":
                        row_id = entry.get("id")
                        payload = entry.get("payload")
                        if table and row_id:
                            url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{table}?id=eq.{row_id}"
                            try:
                                r = await client.patch(url, headers=supabase_headers(), json=payload, timeout=SUPABASE_TIMEOUT)
                                if not (200 <= r.status_code < 300):
                                    remaining.append(entry)
                                else:
                                    success_any = True
                            except Exception:
                                remaining.append(entry)
                        else:
                            # malformed -> skip
                            success_any = True
                    elif op == "delete":
                        row_id = entry.get("id")
                        if table and row_id:
                            url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{table}?id=eq.{row_id}"
                            try:
                                r = await client.delete(url, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
                                if not (200 <= r.status_code < 300):
                                    remaining.append(entry)
                                else:
                                    success_any = True
                            except Exception:
                                remaining.append(entry)
                        else:
                            success_any = True
                    else:
                        # unknown op -> skip
                        print("Unknown pending op:", op)

                if remaining:
                    # sobreescribimos file con lo que queda
                    async with pending_lock:
                        loop = asyncio.get_event_loop()
                        await loop.run_in_executor(None, lambda: open(PENDING_FILE, "w", encoding="utf-8").write(json.dumps(remaining, indent=2, ensure_ascii=False)))
                else:
                    # todo sincronizado: borramos file
                    await clear_pending_file()
                    if success_any:
                        print("Pending items synchronized to Supabase and pending file removed.")
            except Exception as e:
                print("sync_pending_loop error:", e)
                if SENTRY_DSN:
                    sentry_sdk.capture_exception(e)
            await asyncio.sleep(10)

daily_task: Optional[asyncio.Task] = None

# ---- Startup / Shutdown ----
@app.on_event("startup")
async def startup_event():
    global monitor_task, hourly_task, sync_pending_task, daily_task
    if monitor_task is None:
        monitor_task = asyncio.create_task(monitor_loop())
    if hourly_task is None:
        hourly_task = asyncio.create_task(hourly_checks_loop())
    if sync_pending_task is None:
        sync_pending_task = asyncio.create_task(sync_pending_loop())
    if daily_task is None:
        daily_task = asyncio.create_task(daily_aggregate_loop())
    print("Startup complete: monitor, hourly, sync and daily aggregation tasks launched.")


@app.on_event("shutdown")
async def shutdown_event():
    global monitor_task, hourly_task, sync_pending_task, daily_task
    for t in (monitor_task, hourly_task, sync_pending_task, daily_task):
        if t:
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
