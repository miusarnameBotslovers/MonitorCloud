# workers/daily_aggregator.py
"""
Este módulo contiene el worker para la agregación diaria de datos de estado.
Se activa poco después de la medianoche (según la zona horaria configurada) para procesar
los datos del día que acaba de terminar.
"""
import asyncio
import httpx
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
from utils.tzutils import get_zoneinfo
from sentry_deduper import report_exception 
from uuid import uuid4
import sentry_sdk

# Importaciones de nuestros propios módulos
from config import TZ, EPS, SENTRY_DSN
from local_storage import read_services_local, append_pending
from supabase_client import supabase_get_services, supabase_get_checks_for_service, supabase_insert

# ---- Funciones de lógica de agregación ----

def decide_daily_label(percent_up: float) -> str:
    """
    Determina la etiqueta de estado diario ('up', 'down', 'degraded') basada en
    el porcentaje de éxito, con una tolerancia (EPS).
    """
    if percent_up is None:
        return "unknown"
    if percent_up >= 0.5 + EPS:
        return "up"
    if percent_up <= 0.5 - EPS:
        return "down"
    return "degraded"


async def aggregate_day_for_date(target_date: date, client: httpx.AsyncClient):
    """
    Agrega los checks para cada servicio en la `target_date` y guarda el resultado
    en la tabla `daily_status`.
    """
    tz = get_zoneinfo(TZ)
    # Define la ventana de tiempo en la zona horaria local y la convierte a UTC
    start_local = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    start_utc = start_local.astimezone(ZoneInfo("UTC"))
    end_utc = end_local.astimezone(ZoneInfo("UTC"))
    start_iso = start_utc.isoformat().replace("+00:00", "Z")
    end_iso = end_utc.isoformat().replace("+00:00", "Z")

    print(f"Iniciando agregación para el día {target_date.isoformat()} (UTC: {start_iso} a {end_iso})")

    # Obtener la lista de servicios a procesar
    services = await supabase_get_services(client) or await read_services_local()
    if not services:
        print("Agregación diaria: no se encontraron servicios.")
        return

    for s in services:
        service_id = s.get("id")
        if not service_id:
            continue

        print(f"Procesando servicio '{s.get('name')}' ({service_id}) para el {target_date.isoformat()}")
        
        # Obtener todos los checks para este servicio en la ventana de tiempo
        checks = await supabase_get_checks_for_service(client, service_id, start_iso, end_iso)
        if checks is None:
            # Si no podemos obtener los checks (ej. Supabase caído), encolamos un "intento" de agregación.
            # Nota: Esto es un caso complejo. En un sistema más robusto, podríamos reintentar esta lógica.
            # Por ahora, simplemente lo marcamos como 'unknown' para no perder el día.
            print(f"No se pudieron obtener los checks para {service_id}. Encolando como 'unknown'.")
            row_payload = {
                "id": str(uuid4()),
                "service_id": service_id,
                "day": target_date.isoformat(),
                "percent_up": None,
                "total_checks": 0,
                "status_label": "unknown",
                "created_at": datetime.utcnow().isoformat() + "Z"
            }
            await append_pending({"op": "insert", "table": "daily_status", "payload": row_payload, "ts": datetime.utcnow().isoformat() + "Z"})
            continue
        
        total_checks = len(checks)
        successful_checks = sum(1 for c in checks if c.get("success") is True)
        
        print(f"-> Encontrados {total_checks} checks ({successful_checks} exitosos).")
        
        percent_up = None
        status_label = "unknown"
        if total_checks > 0:
            percent_up = successful_checks / total_checks
            status_label = decide_daily_label(percent_up)
        
        # Crear la fila para `daily_status`
        row_payload = {
            "id": str(uuid4()),
            "service_id": service_id,
            "day": target_date.isoformat(),
            "percent_up": percent_up,
            "total_checks": total_checks,
            "status_label": status_label,
            "created_at": datetime.utcnow().isoformat() + "Z"
        }
        
        inserted = await supabase_insert("daily_status", row_payload, client)
        if inserted is None:
            await append_pending({"op": "insert", "table": "daily_status", "payload": row_payload, "ts": datetime.utcnow().isoformat() + "Z"})
            print(f"-> Inserción a Supabase falló. Encolado para {service_id} el día {target_date.isoformat()}.")
        else:
            print(f"-> Agregación para {service_id} guardada: status='{status_label}' ({percent_up:.2f}%).")


# ---- Bucle del worker de agregación diaria ----

async def daily_aggregate_loop():
    """
    Bucle infinito que se ejecuta en segundo plano. Espera hasta la medianoche en la
    zona horaria local (TZ) y luego llama a `aggregate_day_for_date` para el día que
    acaba de terminar.
    """
    tz = get_zoneinfo(TZ)
    while True:
        try:
            now_local = datetime.now(tz)
            # Calcula la próxima medianoche en la zona horaria local
            tomorrow = now_local.date() + timedelta(days=1)
            next_midnight_local = datetime(tomorrow.year, tomorrow.month, tomorrow.day, 0, 0, 5, tzinfo=tz) # 5 segundos de margen
            
            wait_seconds = (next_midnight_local - now_local).total_seconds()
            
            print(f"Agregador diario durmiendo por {wait_seconds / 3600:.2f} horas hasta {next_midnight_local.isoformat()}")
            await asyncio.sleep(wait_seconds)

            # Cuando despierta, el día a agregar es "hoy" (el día de la medianoche) menos un día.
            target_date_to_process = next_midnight_local.date() - timedelta(days=1)
            
            async with httpx.AsyncClient() as client:
                await aggregate_day_for_date(target_date_to_process, client)
                
        except asyncio.CancelledError:
            print("El agregador diario fue cancelado.")
            raise
        except Exception as e:
            print(f"Error en daily_aggregate_loop: {e}")
            try:
                await report_exception(e)
            except Exception:
                pass
            # En caso de un error inesperado, esperar un poco antes de reintentar
            await asyncio.sleep(60)