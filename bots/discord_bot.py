# bots/discord_bot.py
import os
import json
import asyncio
from uuid import uuid4
from datetime import datetime
from typing import Optional

import httpx
import discord
from discord import app_commands
from discord.ext import commands

# Importa tus helpers del proyecto
from supabase_client import supabase_insert
from bots.notifier import register_bot
from config import SENTRY_DSN

# -----------------------
# Config desde env
# -----------------------
DISCORD_BOT_ENABLED = os.getenv("DISCORD_BOT_ENABLED", "false").lower() == "true"
DISCORD_ENV = os.getenv("DISCORD_ENV", "production").lower()  # "production" or "develop"
DISCORD_TOKEN_PROD = os.getenv("DISCORD_TOKEN_PROD", "")
DISCORD_TOKEN_DEV = os.getenv("DISCORD_TOKEN_DEV", "")
DISCORD_ENVS_FILE = os.getenv("DISCORD_ENVS_FILE", "discord_envs.json")  # archivo para /addStatus

# Seleccionar token según el env
DISCORD_TOKEN = DISCORD_TOKEN_PROD if DISCORD_ENV == "production" else DISCORD_TOKEN_DEV

# Status options (label, emoji, kind value)
STATUS_OPTIONS = [
    ("Investigating", "🔎", "Investigating"),
    ("Monitoring", "👀", "Monitoring"),
    ("Resolved", "✅", "Resolved"),
    ("Identified", "🧾", "Identified"),
    ("Update", "ℹ️", "Update"),
]

# -----------------------
# Util: manejar archivo de envs
# -----------------------
def load_envs():
    if not os.path.exists(DISCORD_ENVS_FILE):
        return {}
    try:
        with open(DISCORD_ENVS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_envs(data: dict):
    with open(DISCORD_ENVS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

# -----------------------
# Client Discord
# -----------------------
intents = discord.Intents.default()
intents.message_content = True  # necesario para leer respuestas del usuario al pedir "autor"
bot = commands.Bot(command_prefix="/", intents=intents)
tree = bot.tree

# Reuse a single httpx.AsyncClient for supabase_insert calls
_httpx_client: Optional[httpx.AsyncClient] = None

async def get_httpx_client():
    global _httpx_client
    if _httpx_client is None:
        _httpx_client = httpx.AsyncClient(timeout=8.0)
    return _httpx_client

# -----------------------
# Helper: insertar update en la tabla incident_updates
# -----------------------
async def create_incident_update_db(incident_id: str, author: str, body: str, kind: str = "note", env_name: Optional[str] = None) -> bool:
    client = await get_httpx_client()

    # Buscar credenciales si env_name fue pasado
    supabase_url = None
    supabase_key = None
    if env_name:
        envs = load_envs()
        cfg = envs.get(env_name)
        if cfg:
            supabase_url = cfg.get("supabase_url")
            supabase_key = cfg.get("supabase_key")

    payload = {
        "id": str(uuid4()),
        "incident_id": incident_id,
        "author": author,
        "body": body,
        "kind": kind,
        "created_at": datetime.utcnow().isoformat() + "Z"
    }
    try:
        inserted = await supabase_insert("incident_updates", payload, client, supabase_url=supabase_url, supabase_key=supabase_key)
        return inserted is not None
    except Exception as e:
        print("create_incident_update_db error:", e)
        return False

# -----------------------
# UI View: Select para estados
# -----------------------
class StatusSelect(discord.ui.Select):
    def __init__(self, incident_id: str, author: str, body: str):
        options = [
            discord.SelectOption(label=f"{label}", emoji=emoji, description=f"{label}")
            for label, emoji, _kind in STATUS_OPTIONS
        ]
        super().__init__(placeholder="Selecciona el estado...", min_values=1, max_values=1, options=options)
        self.incident_id = incident_id
        self.author = author
        self.body = body

    async def callback(self, interaction: discord.Interaction):
        selected_label = self.values[0]
        # map to kind
        kind = next((_k for _l, _e, _k in STATUS_OPTIONS if _l == selected_label), selected_label)

        await interaction.response.defer(ephemeral=True)  # mostrar mensajes sólo al usuario (opcional)
        env_name = getattr(self, "env_name", None)
        success = await create_incident_update_db(self.incident_id, self.author, self.body, kind, env_name=env_name)
        if success:
            await interaction.followup.send("La actualización ha sido guardada satisfactoriamente en la Base de datos.", ephemeral=True)
        else:
            await interaction.followup.send("Error guardando la actualización. Revisar logs.", ephemeral=True)

class StatusView(discord.ui.View):
    def __init__(self, incident_id: str, author: str, body: str, timeout: Optional[float] = 120.0):
        super().__init__(timeout=timeout)
        self.add_item(StatusSelect(incident_id, author, body))

# -----------------------
# Slash command: updatereport
# -----------------------
@tree.command(name="updatereport", description="Guardar una actualización sobre una incidencia (incident_updates).")
@app_commands.describe(incident_id="ID de la incidencia (uuid)", body="Texto de la actualización", env="Entorno Supabase a usar (ej: develop)")
async def updatereport(interaction: discord.Interaction, incident_id: str, body: str, env: Optional[str] = None):
    await interaction.response.send_message("Texto guardado. ¿Quién es el autor? Responde en este canal (60s).", ephemeral=True)

    author = None
    try:
        def check(msg: discord.Message):
            return msg.author.id == interaction.user.id and msg.channel.id == interaction.channel_id

        msg = await bot.wait_for("message", check=check, timeout=60.0)
        author = msg.content.strip() or interaction.user.display_name
    except asyncio.TimeoutError:
        await interaction.followup.send("Tiempo de espera agotado. Ejecuta el comando nuevamente.", ephemeral=True)
        return

    # pedir seleccionar estado; cuando el select hace callback, debe recibir 'env' de alguna forma
    view = StatusView(incident_id=incident_id, author=author, body=body)
    # Guardar env en la view/select si quieres usarlo posteriormente — aquí pasamos env como atributo
    for item in view.children:
        if isinstance(item, discord.ui.Select):
            item.env_name = env  # el callback puede leer self.env_name
    await interaction.followup.send(f"Autor registrado como `{author}`. Ahora selecciona el estado (emoji incluido):", view=view, ephemeral=True)

# -----------------------
# Slash command: addStatus (guarda env supabase)
# -----------------------
@tree.command(name="addStatus", description="(Admin) Agrega o actualiza la configuración Supabase para un entorno (ej: develop).")
@app_commands.describe(env_name="Nombre del entorno (ej: develop)", supabase_url="URL Supabase (rest/v1)", supabase_key="API key de Supabase")
async def addstatus(interaction: discord.Interaction, env_name: str, supabase_url: str, supabase_key: str):
    # Permitido sólo si el usuario tiene permisos de gestionar servidor
    if not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message("Necesitas permisos de administrador (Manage Server) para usar este comando.", ephemeral=True)
        return

    data = load_envs()
    data[env_name] = {"supabase_url": supabase_url, "supabase_key": supabase_key}
    save_envs(data)
    await interaction.response.send_message(f"Configuración para entorno `{env_name}` guardada en `{DISCORD_ENVS_FILE}`.", ephemeral=True)

# -----------------------
# Evento ready
# -----------------------
@bot.event
async def on_ready():
    print(f"Discord bot listo. Logged in as {bot.user} (env={DISCORD_ENV}).")
    try:
        await tree.sync()
        print("Comandos sincronizados con Discord.")
    except Exception as e:
        print("Error sincronizando comandos:", e)
    
    notify_chan = os.getenv("DISCORD_NOTIFY_CHANNEL_ID")  # ID numérico del canal
    if notify_chan:
        try:
            register_bot(bot, int(notify_chan))
            print(f"Notifier registrado para canal {notify_chan}")
        except Exception as e:
            print("No se pudo registrar notifier:", e)

# -----------------------
# Función para correr el bot desde otro módulo/loop
# -----------------------
async def run_discord_bot():
    if not DISCORD_BOT_ENABLED:
        print("DISCORD_BOT_ENABLED=false -> bot no arrancará.")
        return

    if not DISCORD_TOKEN:
        print("Token de Discord no configurado para el entorno actual. Revisar DISCORD_TOKEN_PROD / DISCORD_TOKEN_DEV.")
        return

    try:
        await bot.start(DISCORD_TOKEN)
    except asyncio.CancelledError:
        await bot.close()
    except Exception as e:
        print("Error arrancando Discord bot:", e)
        # no raise para no romper el startup del servidor
