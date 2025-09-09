# main.py
import asyncio
import os
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# Importar configuraciones y routers
from config import ROOT_HIT_THRESHOLD
from routers import services as services_router, incidents as incidents_router
from workers.monitor import monitor_loop, recheck_services_now
from bots.discord_bot import run_discord_bot
from workers.hourly import hourly_checks_loop
from workers.daily_aggregator import daily_aggregate_loop
from workers.pending_sync import sync_pending_loop

# --- Estado de la aplicación ---
root_hit_count = 0
root_hit_lock = asyncio.Lock()
monitor_task: Optional[asyncio.Task] = None
hourly_task: Optional[asyncio.Task] = None
sync_pending_task: Optional[asyncio.Task] = None
daily_task: Optional[asyncio.Task] = None

# --- Creación de la app FastAPI ---
app = FastAPI(title="Lovi Page Status Monitor")

# --- Middlewares ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Montar archivos estáticos ---
if not os.path.exists("static"):
    os.makedirs("static")
app.mount("/static", StaticFiles(directory="static"), name="static")


# --- Endpoints principales ---
@app.get("/")
async def root():
    global root_hit_count
    async with root_hit_lock:
        root_hit_count += 1
        should_recheck = root_hit_count >= ROOT_HIT_THRESHOLD

    if should_recheck:
        try:
            await recheck_services_now()
        except Exception as e:
            print("Error during forced recheck on root threshold:", e)
        finally:
            async with root_hit_lock:
                root_hit_count = 0

    return FileResponse("static/index.html")

# --- Incluir routers de la API ---
app.include_router(services_router.router)
app.include_router(incidents_router.router)
# (Puedes añadir más routers aquí)


# --- Eventos de inicio y apagado ---
@app.on_event("startup")
async def startup_event():
    global monitor_task, hourly_task, sync_pending_task, daily_task
    monitor_task = asyncio.create_task(monitor_loop())
    hourly_task = asyncio.create_task(hourly_checks_loop())
    sync_pending_task = asyncio.create_task(sync_pending_loop())
    daily_task = asyncio.create_task(daily_aggregate_loop())
    
    # lanzar bot de Discord (si está habilitado)
    try:
        discord_task = asyncio.create_task(run_discord_bot())
    except Exception as e:
        print("No se pudo lanzar Discord bot:", e)
        
    print("Startup complete: All background tasks launched.")

@app.on_event("shutdown")
async def shutdown_event():
    tasks = [monitor_task, hourly_task, sync_pending_task, daily_task]
    for task in tasks:
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    print("Shutdown complete: All background tasks cancelled.")