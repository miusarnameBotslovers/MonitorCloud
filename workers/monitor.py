# workers/monitor.py
"""
Este módulo contiene el worker principal para el monitoreo rápido y frecuente de servicios.
- `monitor_loop`: Bucle principal que se ejecuta cada `POLL_INTERVAL` segundos.
- `check_health_quick`: Realiza una comprobación de estado rápida para un único servicio.
- `recheck_services_now`: Función para forzar una comprobación inmediata de todos los servicios.
"""
import asyncio
import os
import httpx
from datetime import datetime

# Importaciones de nuestros propios módulos
from config import (
    POLL_INTERVAL, 
    SUPABASE_URL, 
    SUPABASE_KEY, 
    SUPABASE_TIMEOUT, 
    SUPABASE_BEARER,
    INCIDENT_FAILS_THRESHOLD
)
from local_storage import read_services_local, write_services_local, append_pending
from supabase_client import (
    supabase_get_services, 
    supabase_headers, 
    create_incident_for_service, 
    close_incident
)


async def check_health_quick(client: httpx.AsyncClient, s: dict) -> dict:
    """
    Realiza una comprobación de estado rápida de un servicio y actualiza su diccionario.
    Maneja la lógica de fallos consecutivos y la creación/resolución de incidentes.
    """
    now_iso = datetime.utcnow().isoformat() + "Z"
    endpoint = s.get("healthcheck_endpoint")
    if not endpoint:
        s["status"] = "unknown"
        s["last_checked"] = now_iso
        return s

    try:
        # Caso especial para el endpoint de health de Supabase Functions
        if endpoint.rstrip("/").endswith("functions/v1/health"):
            try:
                headers = {"Content-Type": "application/json"}
                if SUPABASE_BEARER:
                    headers["Authorization"] = f"Bearer {SUPABASE_BEARER}"
                r = await client.get(endpoint, headers=headers, timeout=8.0)
            except Exception:
                s["status"] = "offline"
                s["last_checked"] = now_iso
                return s

            if 200 <= r.status_code < 300:
                try:
                    payload = r.json()
                    s["health_raw"] = payload  # Guardar para UI/debug
                    checks = payload.get("checks", {})
                    any_fail = any(v.get("ok") is False for v in checks.values() if isinstance(v, dict))
                    s["status"] = "degraded" if any_fail else "online"
                except Exception:
                    s["status"] = "offline" # No se pudo parsear el JSON
            else:
                s["status"] = "offline"
            s["last_checked"] = now_iso
            return s

        # Caso general para cualquier otro endpoint
        try:
            r = await client.get(endpoint, timeout=8.0)
            s["status"] = "online" if 200 <= r.status_code < 300 else "offline"
        except Exception:
            s["status"] = "offline"
        
        s["last_checked"] = now_iso

    except Exception as e:
        print(f"Error inesperado en check_health_quick para {s.get('name')}: {e}")
        s["status"] = "offline"
        s["last_checked"] = now_iso

    # Lógica de gestión de incidentes basada en el estado
    s.setdefault("consecutive_failures", 0)
    s.setdefault("active_incident_id", None)

    if s.get("status") != "online":
        s["consecutive_failures"] = s.get("consecutive_failures", 0) + 1
    else:
        # El servicio se ha recuperado
        if s.get("active_incident_id"):
            try:
                await close_incident(client, s.get("active_incident_id"), note=f"El servicio se recuperó en {now_iso}")
            except Exception as e:
                print(f"Error cerrando incidente en recuperación: {e}")
            finally:
                s["active_incident_id"] = None
        s["consecutive_failures"] = 0

    # Crear un incidente si se alcanza el umbral de fallos
    if s.get("consecutive_failures", 0) >= INCIDENT_FAILS_THRESHOLD and not s.get("active_incident_id"):
        reason = f"Detectados {s.get('consecutive_failures')} fallos consecutivos (umbral={INCIDENT_FAILS_THRESHOLD})."
        try:
            inc_id = await create_incident_for_service(client, s, reason)
            s["active_incident_id"] = inc_id
            s["last_incident_created_at"] = now_iso
        except Exception as e:
            print(f"Error creando incidente: {e}")

    return s


async def recheck_services_now():
    """
    Fuerza una comprobación de estado inmediata de todos los servicios.
    Esta función es llamada por el endpoint raíz cuando se alcanza un umbral de visitas.
    """
    print("Forzando re-check de todos los servicios...")
    async with httpx.AsyncClient() as client:
        # Usar la lista de Supabase como fuente de verdad si está disponible
        services = await supabase_get_services(client) or await read_services_local()
        if not services:
            print("No hay servicios que comprobar.")
            return

        tasks = [check_health_quick(client, s) for s in services]
        updated_services = await asyncio.gather(*tasks, return_exceptions=False)

        try:
            await write_services_local(updated_services)
        except Exception as e:
            print(f"Error al escribir services.json durante el re-check forzado: {e}")

        # Intentar actualizar los estados en Supabase
        if SUPABASE_URL and SUPABASE_KEY:
            for s in updated_services:
                patch_body = {
                    "status": s.get("status"),
                    "last_checked": s.get("last_checked"),
                    "consecutive_failures": s.get("consecutive_failures", 0),
                    "active_incident_id": s.get("active_incident_id")
                }
                try:
                    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?id=eq.{s['id']}"
                    r = await client.patch(url, headers=supabase_headers(), json=patch_body, timeout=SUPABASE_TIMEOUT)
                    if not (200 <= r.status_code < 300):
                        await append_pending({"op": "update", "table": "services", "id": s["id"], "payload": patch_body, "ts": datetime.utcnow().isoformat() + "Z"})
                except Exception:
                    await append_pending({"op": "update", "table": "services", "id": s["id"], "payload": patch_body, "ts": datetime.utcnow().isoformat() + "Z"})
        
        print(f"Re-check forzado completado para {len(updated_services)} servicios.")


async def monitor_loop():
    """
    Bucle infinito que se ejecuta en segundo plano para monitorizar los servicios
    a intervalos regulares (`POLL_INTERVAL`).
    """
    async with httpx.AsyncClient() as client:
        while True:
            try:
                services = await read_services_local()
                if not services:
                    await asyncio.sleep(POLL_INTERVAL)
                    continue

                tasks = [check_health_quick(client, s) for s in services]
                updated_services = await asyncio.gather(*tasks, return_exceptions=False)

                await write_services_local(updated_services)

                # Intentar actualizar el estado en Supabase para cada servicio
                if SUPABASE_URL and SUPABASE_KEY:
                    for s in updated_services:
                        patch_body = {
                            "status": s.get("status"),
                            "last_checked": s.get("last_checked")
                        }
                        try:
                            url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?id=eq.{s['id']}"
                            r = await client.patch(url, headers=supabase_headers(), json=patch_body, timeout=SUPABASE_TIMEOUT)
                            if not (200 <= r.status_code < 300):
                                await append_pending({"op": "update", "table": "services", "id": s["id"], "payload": patch_body, "ts": datetime.utcnow().isoformat() + "Z"})
                        except Exception:
                            await append_pending({"op": "update", "table": "services", "id": s["id"], "payload": patch_body, "ts": datetime.utcnow().isoformat() + "Z"})
            except Exception as e:
                print(f"Error en monitor_loop: {e}")
            
            await asyncio.sleep(POLL_INTERVAL)