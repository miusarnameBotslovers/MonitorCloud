# supabase_client.py
"""
Módulo para gestionar todas las interacciones con la API REST de Supabase.
Incluye funciones para obtener, insertar, actualizar y eliminar registros,
así como funciones específicas para la lógica de negocio como crear y cerrar incidentes.
"""
import httpx
import sentry_sdk
from typing import Optional, List, Dict, Any
from datetime import datetime
from uuid import uuid4

# Importaciones de nuestros propios módulos
from config import SUPABASE_URL, SUPABASE_KEY, SUPABASE_TIMEOUT, SENTRY_DSN
from local_storage import append_pending, read_incidents_local, write_incidents_local


# ---- Helpers base para la API de Supabase ----

def supabase_headers() -> Dict[str, str]:
    """Genera los encabezados de autenticación necesarios para las peticiones a Supabase."""
    headers = {
        "apikey": SUPABASE_KEY or "",
        "Authorization": f"Bearer {SUPABASE_KEY or ''}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",  # Devuelve la fila creada/actualizada
    }
    return headers


async def supabase_is_available(client: httpx.AsyncClient) -> bool:
    """Chequea rápidamente si Supabase responde intentando leer 1 fila de la tabla services."""
    if not SUPABASE_URL or not SUPABASE_KEY:
        return False
    try:
        url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?select=id&limit=1"
        r = await client.get(url, headers=supabase_headers(), timeout=5.0)
        return 200 <= r.status_code < 300
    except Exception:
        return False


async def supabase_insert(table: str, payload: Dict, client: httpx.AsyncClient) -> Optional[Dict]:
    """
    Intenta insertar un registro en una tabla de Supabase.
    Devuelve la fila insertada (si 'Prefer: return=representation' funciona) o None en caso de error.
    Reporta errores a Sentry si está configurado.
    """
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None

    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{table}"
    try:
        resp = await client.post(url, headers=supabase_headers(), json=payload, timeout=SUPABASE_TIMEOUT)

        if 200 <= resp.status_code < 300:
            try:
                body = resp.json()
                # La respuesta suele ser una lista con un solo elemento
                return body[0] if isinstance(body, list) and body else {}
            except Exception as e_json:
                print(f"supabase_insert: JSON parse error: {e_json}")
                if SENTRY_DSN:
                    sentry_sdk.capture_exception(e_json)
                return {}  # Inserción exitosa pero no se pudo parsear el cuerpo
        else:
            # Error de API (no 2xx)
            snippet = resp.text[:1200]
            print(f"supabase_insert a tabla '{table}' falló: {resp.status_code} {snippet}")
            if SENTRY_DSN:
                sentry_sdk.capture_message(f"supabase_insert failed for table {table}", level="error")
            return None

    except Exception as e:
        print(f"supabase_insert error: {e}")
        if SENTRY_DSN:
            sentry_sdk.capture_exception(e)
        return None

# ---- Funciones específicas para la lógica de la aplicación ----

async def supabase_get_services(client: httpx.AsyncClient) -> Optional[List[Dict]]:
    """Obtiene la lista completa de servicios desde Supabase."""
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None
    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?select=*"
    try:
        r = await client.get(url, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
        if 200 <= r.status_code < 300:
            return r.json()
        else:
            print(f"supabase_get_services non-2xx: {r.status_code} {r.text}")
            return None
    except Exception as e:
        print(f"supabase_get_services error: {e}")
        return None

async def create_incident_for_service(client: httpx.AsyncClient, service: Dict, reason: str) -> Optional[str]:
    """Crea un nuevo incidente para un servicio, con fallback a almacenamiento local si falla."""
    inc_id = str(uuid4())
    now_iso = datetime.utcnow().isoformat() + "Z"
    payload = {
        "id": inc_id,
        "service_id": service.get("id"),
        "title": f"{service.get('name')} reportado como {service.get('status')}",
        "description": reason,
        "status": "open",
        "severity": "major",
        "reporter": "system",
        "metadata": {"detected_at": now_iso},
        "created_at": now_iso,
        "updated_at": now_iso,
    }

    inserted = await supabase_insert("incidents", payload, client)
    if inserted is None:
        # Fallback: encolar para reintento y guardar en el archivo local de incidentes
        await append_pending({"op": "insert", "table": "incidents", "payload": payload, "ts": now_iso})
        local_incidents = await read_incidents_local()
        local_incidents.append(payload)
        await write_incidents_local(local_incidents)
        return inc_id
    else:
        return inserted.get("id") if isinstance(inserted, dict) else inc_id


async def close_incident(client: httpx.AsyncClient, incident_id: str, note: Optional[str] = None):
    """Marca un incidente como resuelto y añade una nota, con fallback a almacenamiento local."""
    if not incident_id:
        return

    now_iso = datetime.utcnow().isoformat() + "Z"
    patch_payload = {"status": "resolved", "updated_at": now_iso}
    try:
        url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?id=eq.{incident_id}"
        r = await client.patch(url, headers=supabase_headers(), json=patch_payload, timeout=SUPABASE_TIMEOUT)
        if not (200 <= r.status_code < 300):
            await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch_payload, "ts": now_iso})

        # Añadir una actualización al historial del incidente
        update_payload = {
            "id": str(uuid4()),
            "incident_id": incident_id,
            "author": "system",
            "body": note or "Auto-resuelto por los monitores",
            "kind": "status_change",
            "created_at": now_iso
        }
        inserted_update = await supabase_insert("incident_updates", update_payload, client)
        if inserted_update is None:
            await append_pending({"op": "insert", "table": "incident_updates", "payload": update_payload, "ts": now_iso})
            # Fallback local: actualizar el incidents.json
            local_incidents = await read_incidents_local()
            for inc in local_incidents:
                if inc.get("id") == incident_id:
                    inc["status"] = "resolved"
                    inc.setdefault("updates", []).append(update_payload)
            await write_incidents_local(local_incidents)

    except Exception as e:
        print(f"close_incident error: {e}")
        # Encolar la actualización del incidente principal en caso de error de red
        await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch_payload, "ts": now_iso})


async def supabase_get_daily_statuses_for_services(client: httpx.AsyncClient, service_ids: List[str], start_day_iso: str) -> Optional[List[Dict]]:
    """Obtiene los registros de 'daily_status' para una lista de servicios a partir de una fecha."""
    if not SUPABASE_URL or not SUPABASE_KEY or not service_ids:
        return None

    base_url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/daily_status"
    ids_filter = "(" + ",".join(f'"{sid}"' for sid in service_ids) + ")"
    params = [
        ("service_id", f"in.{ids_filter}"),
        ("day", f"gte.{start_day_iso}"),
        ("order", "day.asc")
    ]
    try:
        r = await client.get(base_url, headers=supabase_headers(), params=params, timeout=SUPABASE_TIMEOUT)
        if 200 <= r.status_code < 300:
            return r.json()
        else:
            print(f"supabase_get_daily_statuses_for_services non-2xx: {r.status_code} {r.text}")
            return None
    except Exception as e:
        print(f"supabase_get_daily_statuses_for_services error: {e}")
        return None


async def supabase_get_checks_for_service(client: httpx.AsyncClient, service_id: str, start_iso: str, end_iso: str) -> Optional[List[Dict]]:
    """Obtiene los checks para un servicio en un rango de tiempo (UTC ISO format)."""
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None

    base_url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/checks"
    params = [
        ("service_id", f"eq.{service_id}"),
        ("checked_at", f"gte.{start_iso}"),
        ("checked_at", f"lt.{end_iso}")
    ]
    try:
        r = await client.get(base_url, headers=supabase_headers(), params=params, timeout=SUPABASE_TIMEOUT)
        if 200 <= r.status_code < 300:
            return r.json()
        else:
            print(f"supabase_get_checks_for_service non-2xx: {r.status_code} {r.text}")
            return None
    except Exception as e:
        print(f"supabase_get_checks_for_service error: {e}")
        return None