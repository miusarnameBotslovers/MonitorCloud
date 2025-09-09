# bots/notifier.py
import asyncio
from typing import Optional
from discord import Embed

_bot = None
_channel_id: Optional[int] = None
_pending = []  # lista simple de payloads a reintentar

def register_bot(bot, channel_id: Optional[int]):
    """
    Registrar el bot y el canal donde se enviarán las notificaciones.
    Se llama desde bots/discord_bot.py cuando el bot esté listo.
    """
    global _bot, _channel_id
    _bot = bot
    _channel_id = int(channel_id) if channel_id is not None else None
    # arrancar el flush en background (no bloqueante)
    try:
        asyncio.create_task(_flush_pending())
    except RuntimeError:
        # Si no hay loop corriendo (p. ej. ejecución fuera de proceso), se ignora
        pass

async def _flush_pending():
    # intentar vaciar la cola de pendientes mientras bot esté listo
    while _pending and _bot and _bot.is_ready():
        payload = _pending.pop(0)
        await _send(payload)

async def _send(payload: dict) -> bool:
    """Intentar enviar el embed al canal registrado. Devuelve True si tuvo éxito."""
    if _bot is None or _channel_id is None:
        _pending.append(payload)
        return False

    try:
        channel = _bot.get_channel(_channel_id)
        if channel is None:
            channel = await _bot.fetch_channel(_channel_id)

        embed = Embed(
            title=payload.get("title", "New incident"),
            description=payload.get("description", ""),
            timestamp=None
        )

        # Campos adicionales (opcional)
        fields = payload.get("fields", [])
        for f in fields:
            embed.add_field(name=f.get("name", "field"), value=f.get("value", ""), inline=f.get("inline", False))

        # color optional (omitir si no quieres color)
        # embed.colour = 0xFF0000

        await channel.send(embed=embed)
        return True
    except Exception as e:
        print("notifier._send error:", e)
        # re-encolar para reintentar más tarde
        _pending.append(payload)
        return False

async def notify_incident_async(payload: dict) -> bool:
    """
    Corutina pública que intenta enviar la notificación inmediatamente.
    Si el bot/no canal no están listos, la función encola el payload para reintentos.
    """
    return await _send(payload)

def notify_incident(payload: dict):
    """
    API sincrónica (útil si quieres llamarla desde código no-async).
    Internamente crea una tarea que encola/invoca la corutina.
    """
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            # meter en pendientes y lanzar flush
            _pending.append(payload)
            asyncio.create_task(_flush_pending())
        else:
            # Si no hay loop, intentar enviar (no recomendado)
            loop.run_until_complete(_send(payload))
    except Exception as e:
        print("notifier.notify_incident error:", e)
        _pending.append(payload)
