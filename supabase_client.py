# supabase_client.py
"""
Módulo para gestionar todas las interacciones con la API REST de Supabase.
Incluye funciones para obtener, insertar, actualizar y eliminar registros,
así como funciones específicas para la lógica de negocio como crear y cerrar incidentes.
"""
import httpx
import sentry_sdk
from typing import Optional, List, Dict, Any
from sentry_deduper import report_exception, report_message
from datetime import datetime
from uuid import uuid4

# Importaciones de nuestros propios módulos
from config import SUPABASE_URL, SUPABASE_KEY, SUPABASE_TIMEOUT, SENTRY_DSN
from local_storage import append_pending, read_incidents_local, write_incidents_local


# ---- Helpers base para la API de Supabase ----

def supabase_headers(supabase_key: Optional[str] = None) -> Dict[str, str]:
    """Genera los encabezados de autenticación; puede usar key explícita si se pasa."""
    key = supabase_key or SUPABASE_KEY or ""
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }


async def supabase_is_available(client: httpx.AsyncClient, supabase_url: Optional[str] = None, supabase_key: Optional[str] = None) -> bool:
    url_base = (supabase_url or SUPABASE_URL or "").rstrip("/")
    key = supabase_key or SUPABASE_KEY
    if not url_base or not key:
        return False
    try:
        url = f"{url_base}/rest/v1/services?select=id&limit=1"
        r = await client.get(url, headers=supabase_headers(key), timeout=5.0)
        return 200 <= r.status_code < 300
    except Exception:
        return False


async def supabase_insert(
    table: str,
    payload: Dict,
    client: httpx.AsyncClient,
    supabase_url: Optional[str] = None,
    supabase_key: Optional[str] = None,
) -> Optional[Dict]:
    """Insert que acepta URL/KEY opcionales (para multi-env)."""
    url_base = (supabase_url or SUPABASE_URL or "").rstrip("/")
    key = supabase_key or SUPABASE_KEY
    if not url_base or not key:
        return None

    url = f"{url_base}/rest/v1/{table}"
    try:
        resp = await client.post(url, headers=supabase_headers(key), json=payload, timeout=SUPABASE_TIMEOUT)

        if 200 <= resp.status_code < 300:
            try:
                body = resp.json()
                return body[0] if isinstance(body, list) and body else {}
            except Exception as e_json:
                print(f"supabase_insert: JSON parse error: {e_json}")
                try:
                    await report_exception(e_json)
                except Exception:
                    pass
                return {}
        else:
            snippet = resp.text[:1200]
            print(f"supabase_insert a tabla '{table}' falló: {resp.status_code} {snippet}")
            try:
                await report_message(f"supabase_insert failed for table {table}", level="error")
            except Exception:
                pass
            return None

    except Exception as e:
        print(f"supabase_insert error: {e}")
        try:
            await report_exception(e)
        except Exception:
            pass
        return None

# ---- Funciones específicas para la lógica de la aplicación ----

async def supabase_get_services(client: httpx.AsyncClient, supabase_url: Optional[str] = None, supabase_key: Optional[str] = None) -> Optional[List[Dict]]:
    url_base = (supabase_url or SUPABASE_URL or "").rstrip("/")
    key = supabase_key or SUPABASE_KEY
    if not url_base or not key:
        return None
    url = f"{url_base}/rest/v1/services?select=*"
    try:
        r = await client.get(url, headers=supabase_headers(key), timeout=SUPABASE_TIMEOUT)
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
        "title": f"{service.get('name')} reported as {service.get('status')}",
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
        try:
            import asyncio
            from bots.notifier import notify_incident_async
            # Preparamos un payload legible para Discord
            notify_payload = {
                "title": payload.get("title"),
                "description": payload.get("description"),
                "fields": [
                    {"name": "Service ID", "value": str(payload.get("service_id")), "inline": True},
                    {"name": "Severity", "value": payload.get("severity", "major"), "inline": True},
                    {"name": "Incident ID", "value": payload.get("id"), "inline": False},
                    {"name": "Created at (UTC)", "value": payload.get("created_at"), "inline": False},
                ],
            }
            # lanzar en background para no bloquear la ejecución principal
            asyncio.create_task(notify_incident_async(notify_payload))
        except Exception as e:
            print("No se pudo notificar a Discord (notifier):", e)
        await write_incidents_local(local_incidents)
        return inc_id
    else:
        try:
            import asyncio
            from bots.notifier import notify_incident_async
            notify_payload = {
                "title": payload.get("title"),
                "description": payload.get("description"),
                "fields": [
                    {"name": "Service ID", "value": str(payload.get("service_id")), "inline": True},
                    {"name": "Severity", "value": payload.get("severity", "major"), "inline": True},
                    {"name": "Incident ID", "value": payload.get("id"), "inline": False},
                    {"name": "Created at (UTC)", "value": payload.get("created_at"), "inline": False},
                ],
            }
            asyncio.create_task(notify_incident_async(notify_payload))
        except Exception as e:
            print("No se pudo notificar a Discord (notifier) en éxito:", e)
        return (inserted.get("id") if isinstance(inserted, dict) else None) or inc_id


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


async def supabase_get_checks_for_service(client: httpx.AsyncClient, service_id: str, start_iso: str, end_iso: str, supabase_url: Optional[str] = None, supabase_key: Optional[str] = None) -> Optional[List[Dict]]:
    url_base = (supabase_url or SUPABASE_URL or "").rstrip("/")
    key = supabase_key or SUPABASE_KEY
    if not url_base or not key:
        return None

    base_url = f"{url_base}/rest/v1/checks"
    params = [
        ("service_id", f"eq.{service_id}"),
        ("checked_at", f"gte.{start_iso}"),
        ("checked_at", f"lt.{end_iso}")
    ]
    try:
        r = await client.get(base_url, headers=supabase_headers(key), params=params, timeout=SUPABASE_TIMEOUT)
        if 200 <= r.status_code < 300:
            return r.json()
        else:
            print(f"supabase_get_checks_for_service non-2xx: {r.status_code} {r.text}")
            return None
    except Exception as e:
        print(f"supabase_get_checks_for_service error: {e}")
        return None