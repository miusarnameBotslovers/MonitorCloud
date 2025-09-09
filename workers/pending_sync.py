# workers/pending_sync.py
"""
Este módulo contiene el worker para sincronizar operaciones pendientes con Supabase.
Lee el archivo `pending_inserts.json`, intenta ejecutar cada operación y elimina
las que se completan con éxito, asegurando que los datos eventualmente lleguen
a la base de datos.
"""
import asyncio
import httpx
import json
import sentry_sdk

# Importaciones de nuestros propios módulos
from config import SUPABASE_URL, SUPABASE_TIMEOUT, PENDING_FILE, SENTRY_DSN
from local_storage import pop_pending_all, clear_pending_file, pending_lock
from sentry_deduper import report_exception
from supabase_client import supabase_is_available, supabase_insert, supabase_headers

# ---- Lógica del worker de sincronización ----

async def process_pending_entry(entry: dict, client: httpx.AsyncClient) -> bool:
    """
    Procesa una única entrada del archivo de pendientes y devuelve True si tuvo éxito.
    """
    op = entry.get("op")
    table = entry.get("table")
    
    try:
        if op == "insert":
            payload = entry.get("payload")
            result = await supabase_insert(table, payload, client)
            return result is not None

        elif op == "update":
            row_id = entry.get("id")
            payload = entry.get("payload")
            if table and row_id:
                url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{table}?id=eq.{row_id}"
                r = await client.patch(url, headers=supabase_headers(), json=payload, timeout=SUPABASE_TIMEOUT)
                return 200 <= r.status_code < 300
            return False # Entrada mal formada

        elif op == "delete":
            row_id = entry.get("id")
            if table and row_id:
                url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{table}?id=eq.{row_id}"
                r = await client.delete(url, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
                return 200 <= r.status_code < 400 # Aceptamos 404 como "éxito" (ya no existe)
            return False # Entrada mal formada

        else:
            print(f"Operación pendiente desconocida: '{op}'. Saltando.")
            return True  # Marcamos como procesada para no volver a intentarlo
            
    except Exception as e:
        print(f"Error procesando entrada pendiente (op: {op}, table: {table}): {e}")
        return False


async def sync_pending_loop():
    """
    Bucle infinito que intenta sincronizar el archivo de pendientes (`pending_inserts.json`)
    con Supabase a intervalos cortos.
    """
    # El intervalo de sueño es corto porque queremos sincronizar tan pronto como sea posible
    # una vez que Supabase vuelva a estar en línea.
    SYNC_INTERVAL = 10 
    
    async with httpx.AsyncClient() as client:
        while True:
            try:
                pending_ops = await pop_pending_all()
                if not pending_ops:
                    await asyncio.sleep(SYNC_INTERVAL)
                    continue

                if not await supabase_is_available(client):
                    # No intentar sincronizar si Supabase no está disponible
                    await asyncio.sleep(SYNC_INTERVAL)
                    continue

                print(f"Sincronizador: {len(pending_ops)} operaciones pendientes encontradas. Intentando sincronizar...")
                
                remaining_ops = []
                success_count = 0
                
                for entry in pending_ops:
                    success = await process_pending_entry(entry, client)
                    if not success:
                        remaining_ops.append(entry)
                    else:
                        success_count += 1
                
                # Actualizar el archivo de pendientes
                if not remaining_ops:
                    # Si todo se sincronizó, limpiar el archivo
                    await clear_pending_file()
                    if success_count > 0:
                         print(f"Sincronizador: {success_count} operaciones sincronizadas. Archivo de pendientes limpiado.")
                elif len(remaining_ops) < len(pending_ops):
                    # Si algo se sincronizó pero no todo, sobreescribir con lo que queda
                    async with pending_lock:
                        loop = asyncio.get_event_loop()
                        content = json.dumps(remaining_ops, indent=2, ensure_ascii=False)
                        await loop.run_in_executor(None, lambda: open(PENDING_FILE, "w", encoding="utf-8").write(content))
                    print(f"Sincronizador: {success_count} operaciones sincronizadas. {len(remaining_ops)} operaciones restantes.")
                
            except Exception as e:
                print(f"Error en sync_pending_loop: {e}")
                try:
                    await report_exception(e)
                except Exception:
                    pass

            await asyncio.sleep(SYNC_INTERVAL)