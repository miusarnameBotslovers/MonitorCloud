# workers/pending_sync.py
"""
Este módulo contiene el worker para sincronizar operaciones pendientes con Supabase.
Lee el archivo `pending_inserts.json`, intenta ejecutar cada operación y elimina
las que se completan con éxito. Si una entrada falla 3 veces, se "rinde" y se
marca como procesada (se elimina) para evitar reintentos infinitos.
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

# Número máximo de intentos por operación antes de "rendirse"
MAX_ATTEMPTS = 1

# ---- Lógica del worker de sincronización ----

async def process_pending_entry(entry: dict, client: httpx.AsyncClient) -> bool:
    """
    Procesa una única entrada del archivo de pendientes y devuelve True si tuvo éxito o
    si se decidió rendirse tras MAX_ATTEMPTS intentos (marcar como "procesada").
    Devuelve False si la operación falló pero aún no alcanzó el máximo de intentos.
    """
    op = entry.get("op")
    table = entry.get("table")

    # Incrementar contador de intentos (se persiste en el dict y se escribirá si queda como pendiente)
    attempts = entry.get("_attempts", 0) + 1
    entry["_attempts"] = attempts

    # Si ya excedimos MAX_ATTEMPTS, nos rendimos y tratamos la entrada como "procesada".
    if attempts > MAX_ATTEMPTS:
        print(f"Pendiente: operación en {table} (op={op}) excedió {MAX_ATTEMPTS} intentos. Se descarta y se marca como sincronizada.")
        # Opcional: reportar a Sentry un breadcrumb o aviso
        if SENTRY_DSN:
            sentry_sdk.add_breadcrumb(
                category="pending_sync",
                message=f"Give up after {MAX_ATTEMPTS} attempts for op={op} table={table} id={entry.get('id')}",
                level="info"
            )
        return True

    try:
        if op == "insert":
            payload = entry.get("payload")
            result = await supabase_insert(table, payload, client)
            if result is not None:
                return True
            else:
                # fallo en insert pero contamos el intento
                print(f"Insert fallido para tabla {table}. Intento {attempts}/{MAX_ATTEMPTS}.")
                return False

        elif op == "update":
            row_id = entry.get("id")
            payload = entry.get("payload")
            if table and row_id:
                url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{table}?id=eq.{row_id}"
                r = await client.patch(url, headers=supabase_headers(), json=payload, timeout=SUPABASE_TIMEOUT)
                if 200 <= r.status_code < 300:
                    return True
                else:
                    print(f"Update fallido para {table} id={row_id} status={r.status_code}. Intento {attempts}/{MAX_ATTEMPTS}.")
                    return False
            print(f"Update: entrada mal formada para {entry}. Se cuenta como intento {attempts}/{MAX_ATTEMPTS}.")
            return False

        elif op == "delete":
            row_id = entry.get("id")
            if table and row_id:
                url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{table}?id=eq.{row_id}"
                r = await client.delete(url, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
                # Aceptamos 2xx como éxito; 404 también lo consideramos éxito (ya no existe)
                if 200 <= r.status_code < 300 or r.status_code == 404:
                    return True
                else:
                    print(f"Delete fallido para {table} id={row_id} status={r.status_code}. Intento {attempts}/{MAX_ATTEMPTS}.")
                    return False
            print(f"Delete: entrada mal formada para {entry}. Se cuenta como intento {attempts}/{MAX_ATTEMPTS}.")
            return False

        else:
            print(f"Operación pendiente desconocida: '{op}'. Saltando y marcando como procesada para evitar reintentos.")
            return True  # Marcamos como procesada para no volver a intentarlo

    except Exception as e:
        # En caso de excepción contamos el intento y decidimos si rendirnos o reintentar después
        print(f"Error procesando entrada pendiente (op: {op}, table: {table}, intento {attempts}/{MAX_ATTEMPTS}): {e}")
        if SENTRY_DSN:
            sentry_sdk.capture_exception(e)

        # Si ya alcanzamos MAX_ATTEMPTS en este intento, nos rendimos (devolvemos True)
        if attempts >= MAX_ATTEMPTS:
            print(f"Pendiente: after exception, exceeded attempts for op={op} table={table}. Descartando entrada.")
            return True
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
                    # Si todo se sincronizó (o se descartó tras reintentos), limpiar el archivo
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