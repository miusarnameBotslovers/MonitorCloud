# sentry_deduper.py
import os
import json
import time
import hashlib
import asyncio
import traceback
import sentry_sdk
from typing import Optional, Any

# Archivo local donde se guardan los timestamps por "clave de error"
CACHE_FILE = os.getenv("SENTRY_CACHE_FILE", ".sentry_reports.json")
# TTL por defecto: 24 horas (en segundos). Cambiar con SENTRY_REPORT_TTL_SECONDS.
TTL_SECONDS = int(os.getenv("SENTRY_REPORT_TTL_SECONDS", str(24 * 3600)))

_lock = asyncio.Lock()

def _make_key(obj: Any, fingerprint: Optional[str] = None) -> str:
    """
    Genera una clave basada en el tipo y el contenido del error/mensaje/fingerprint.
    """
    if isinstance(obj, BaseException):
        # Usar clase + mensaje + primera línea del traceback para más precisión
        cls = obj.__class__.__name__
        msg = str(obj)
        tb = "".join(traceback.format_exception_only(type(obj), obj)).strip()
        raw = f"{cls}|{msg}|{tb}"
    else:
        raw = str(obj)

    if fingerprint:
        raw = fingerprint + "|" + raw

    h = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return h

async def _load_cache() -> dict:
    loop = asyncio.get_event_loop()
    if not os.path.exists(CACHE_FILE):
        return {}
    try:
        data = await loop.run_in_executor(None, lambda: open(CACHE_FILE, "r", encoding="utf-8").read())
        return json.loads(data) if data else {}
    except Exception:
        # si el fichero está corrupto, lo ignoramos y reiniciamos
        return {}

async def _save_cache(cache: dict):
    loop = asyncio.get_event_loop()
    text = json.dumps(cache, indent=2, ensure_ascii=False)
    await loop.run_in_executor(None, lambda: open(CACHE_FILE, "w", encoding="utf-8").write(text))

async def _should_report_and_mark(key: str) -> bool:
    """
    Comprueba si debe reportarse (si no hay registro o pasó TTL). Si se reporta,
    marca la hora actual en el cache y persiste.
    """
    now = int(time.time())
    async with _lock:
        cache = await _load_cache()
        ts = cache.get(key)
        if ts and (now - int(ts) < TTL_SECONDS):
            # ya informado recientemente -> no reportar
            return False
        # marcar y guardar
        cache[key] = now
        await _save_cache(cache)
        return True

async def report_exception(exc: BaseException, fingerprint: Optional[str] = None) -> bool:
    """
    Reporta una excepción a Sentry solo si hace >= TTL_SECONDS desde la última vez
    que se reportó una excepción con la misma clave. Devuelve True si se envió.
    """
    try:
        # si Sentry no está inicializado, no hacemos nada
        if not sentry_sdk.Hub.current.client:
            return False
    except Exception:
        # si por alguna razón hub falla, evitamos romper el flujo principal
        return False

    key = _make_key(exc, fingerprint=fingerprint)
    should = await _should_report_and_mark(key)
    if not should:
        return False

    # enviar a Sentry en un hilo separado para no bloquear
    loop = asyncio.get_event_loop()
    try:
        await loop.run_in_executor(None, lambda: sentry_sdk.capture_exception(exc))
        return True
    except Exception:
        # si falla el envío, no queremos fallar la app; no actualizamos cache (ya fue marcado).
        return False

async def report_message(message: str, level: str = "error", fingerprint: Optional[str] = None) -> bool:
    """
    Reporta un mensaje (capture_message) con la misma lógica de deduplicado.
    level puede usarse para categorizar (warning/error/info).
    """
    try:
        if not sentry_sdk.Hub.current.client:
            return False
    except Exception:
        return False

    key = _make_key(message, fingerprint=fingerprint)
    should = await _should_report_and_mark(key)
    if not should:
        return False

    loop = asyncio.get_event_loop()
    try:
        await loop.run_in_executor(None, lambda: sentry_sdk.capture_message(message, level=level))
        return True
    except Exception:
        return False
