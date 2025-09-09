# workers/hourly.py
"""
Este módulo contiene el worker para realizar comprobaciones de estado detalladas
a intervalos más largos (cada hora por defecto).

- `hourly_checks_loop`: Bucle principal que se ejecuta cada `HOURLY_INTERVAL` segundos.
- `perform_check`: Realiza una petición HTTP (GET o HEAD) y mide la latencia.
- `record_check_result`: Guarda el resultado de una comprobación en la tabla `checks` de Supabase.
"""
import asyncio
import httpx
import sentry_sdk
import time
import json
from datetime import datetime
from uuid import uuid4

# Importaciones de nuestros propios módulos
from config import HOURLY_INTERVAL, SENTRY_DSN, SUPABASE_TIMEOUT,SUPABASE_BEARER
from local_storage import read_services_local, append_pending
from typing import Optional, Dict, Any
from sentry_deduper import report_message, report_exception
from supabase_client import supabase_get_services, supabase_insert

# ---- Funciones de ayuda para las comprobaciones ----

async def perform_check(method: str, url: str, client: httpx.AsyncClient, headers: Optional[Dict[str, Any]] = None) -> dict:
    """
    Realiza una única petición HTTP (GET o HEAD) a un endpoint y devuelve un diccionario con los resultados.
    Se pueden pasar headers opcionales.
    """
    start_time = time.time()
    try:
        if method.upper() == "HEAD":
            r = await client.head(url, headers=headers, timeout=SUPABASE_TIMEOUT, follow_redirects=True)
        else:
            r = await client.get(url, headers=headers, timeout=SUPABASE_TIMEOUT, follow_redirects=True)

        latency_ms = (time.time() - start_time) * 1000.0
        return {
            "method": method,
            "url": url,
            "status_code": r.status_code,
            "success": 200 <= r.status_code < 400,
            "latency_ms": latency_ms,
            "body_len": len(r.content) if hasattr(r, "content") else None
        }
    except Exception as e:
        latency_ms = (time.time() - start_time) * 1000.0
        # log simple para debug
        print(f"perform_check error para {url}: {e}")
        return {
            "method": method,
            "url": url,
            "status_code": None,
            "success": False,
            "latency_ms": latency_ms,
            "error": str(e)
        }


async def record_check_result(service_id: str, method: str, result: dict, client: httpx.AsyncClient):
    """
    Formatea y guarda el resultado de `perform_check` en la tabla `checks` de Supabase.
    Si Supabase no está disponible, encola la inserción.
    """
    now_iso = datetime.utcnow().isoformat() + "Z"
    payload = {
        "id": str(uuid4()),
        "service_id": service_id,
        "method": method,
        "status_code": result.get("status_code"),
        "success": bool(result.get("success")),
        "latency_ms": result.get("latency_ms"),
        "checked_at": now_iso,
        "meta": {
            k: v for k, v in result.items()
            if k not in ("status_code", "success", "latency_ms")
        },
    }
    
    inserted = await supabase_insert("checks", payload, client)
    if inserted is None:
        await append_pending({"op": "insert", "table": "checks", "payload": payload, "ts": now_iso})
    return inserted


# ---- Bucle del worker horario ----

async def hourly_checks_loop():
    """
    Bucle infinito que realiza comprobaciones detalladas (GET y HEAD) para cada servicio
    y guarda los resultados. Se ejecuta cada `HOURLY_INTERVAL` segundos.
    """
    async with httpx.AsyncClient() as client:
        while True:
            print("Iniciando ronda de comprobaciones horarias...")
            try:
                # Priorizar la lista de servicios de Supabase como fuente canónica
                services = await supabase_get_services(client) or await read_services_local()
                if not services:
                    print("Comprobaciones horarias: no se encontraron servicios.")
                
                for s in services:
                    endpoint = s.get("healthcheck_endpoint")
                    service_id = s.get("id")
                    if not endpoint or not service_id:
                        continue

                    # Realizar comprobación HEAD y GET para cada servicio
                    method = "GET"
                    hdrs = None
                    if endpoint and endpoint.rstrip("/").endswith("functions/v1/health"):
                        hdrs = {"Content-Type": "application/json"}
                        if SUPABASE_BEARER:
                            hdrs["Authorization"] = f"Bearer {SUPABASE_BEARER}"

                    print(f"[hourly] Haciendo GET {endpoint} (service={service_id}) headers={'YES' if hdrs else 'NO'}")
                    result = await perform_check(method, endpoint, client, headers=hdrs)
                    print(f"[hourly] Resultado {service_id}: status={result.get('status_code')} success={result.get('success')} latency={result.get('latency_ms')}")


                    # Si el resultado es un error (4xx/5xx o error de red), notificar a Sentry
                    status_code = result.get("status_code")
                    if status_code is not None and (400 <= status_code < 600):
                        msg = f"Health check '{method}' falló para {s.get('name')} ({service_id}): status={status_code}, url={endpoint}"
                        try:
                            await report_message(msg, level="warning")
                        except Exception:
                            pass
                        print(f"Sentry: reportado fallo para {service_id}, status {status_code}")
                    elif status_code is None:
                        try:
                            await report_message(
                                f"Health check '{method}' con error de red para {s.get('name')} ({service_id}): {result.get('error')}",
                                level="error"
                            )
                        except Exception:
                            pass

                    # Guardar el resultado en la base de datos (o en la cola de pendientes)
                    await record_check_result(service_id, method, result, client)

            except Exception as e:
                print(f"Error en hourly_checks_loop: {e}")
                try:
                    await report_exception(e)
                except Exception:
                    pass

            print(f"Ronda de comprobaciones horarias completada. Esperando {HOURLY_INTERVAL} segundos.")
            await asyncio.sleep(HOURLY_INTERVAL)