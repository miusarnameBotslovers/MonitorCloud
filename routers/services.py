# routers/services.py
"""
Este módulo contiene todos los endpoints de la API relacionados con la gestión de servicios.
Incluye operaciones para listar, agregar, actualizar y eliminar servicios.
"""
import httpx
from fastapi import APIRouter, HTTPException
from typing import List, Optional, Dict
from uuid import uuid4
from datetime import datetime, timedelta
from utils.tzutils import get_zoneinfo 

# Importaciones de nuestros propios módulos
from models import Service, ServiceIn
from local_storage import read_services_local, write_services_local, append_pending
from supabase_client import (
    supabase_get_services, 
    supabase_insert, 
    supabase_get_daily_statuses_for_services, 
    supabase_headers
)
from config import TZ, SUPABASE_URL, SUPABASE_KEY, SUPABASE_TIMEOUT

# Creamos un router de FastAPI. Todos los endpoints aquí definidos tendrán el prefijo /api/services
router = APIRouter(
    prefix="/api/services",
    tags=["Services"]
)

@router.get("", response_model=List[Service])
async def get_services():
    """
    Primero intenta leer de Supabase; si no está disponible, devuelve el archivo local services.json.
    Si se usa Supabase, se adjunta un campo `history` a cada servicio con los últimos 30 días de estado.
    """
    async with httpx.AsyncClient() as client:
        services = await supabase_get_services(client)
        if services is None:
            # Fallback a la copia local si Supabase no está disponible
            return await read_services_local()

        try:
            DEFAULT_DAYS = 30
            tz = get_zoneinfo(TZ)
            today_local = datetime.now(tz).date()
            start_date_obj = today_local - timedelta(days=DEFAULT_DAYS - 1)
            start_date_iso = start_date_obj.isoformat()

            service_ids = [s.get("id") for s in services if s.get("id")]
            if not service_ids:
                return services

            daily_rows = await supabase_get_daily_statuses_for_services(client, service_ids, start_date_iso) or []

            rows_by_service: Dict[str, Dict[str, str]] = {}
            for r in daily_rows:
                sid, day = r.get("service_id"), r.get("day")
                if sid and day:
                    rows_by_service.setdefault(sid, {})[day] = r.get("status_label")

            def map_service_status_to_daily_label(svc_status: Optional[str]) -> str:
                if svc_status == "online": return "up"
                if svc_status == "degraded": return "degraded"
                if svc_status == "offline": return "down"
                return "unknown"

            for s in services:
                sid = s.get("id")
                svc_map = rows_by_service.get(sid, {})
                history = []
                for i in range(DEFAULT_DAYS):
                    d = start_date_obj + timedelta(days=i)
                    day_str = d.isoformat()
                    if day_str in svc_map:
                        history.append({"day": day_str, "status": svc_map[day_str]})
                    elif day_str == today_local.isoformat():
                        history.append({"day": day_str, "status": map_service_status_to_daily_label(s.get("status"))})
                    else:
                        history.append({"day": day_str, "status": "unknown"})
                s["history"] = history

        except Exception as e:
            print(f"Error fetching/attaching daily_status history: {e}")
            # No bloqueamos la respuesta principal si el historial falla

        return services


@router.get("/source")
async def get_data_source():
    """
    Indica si la fuente principal de datos es 'supabase' o 'local' (fallback).
    Útil para que la UI muestre si está viendo datos en tiempo real o una copia cachead.
    """
    async with httpx.AsyncClient() as client:
        svc_from_supabase = await supabase_get_services(client)
        if svc_from_supabase is not None:
            return {"source": "supabase"}
    return {"source": "local"}


@router.post("", response_model=Service, status_code=201)
async def add_service(svc: ServiceIn):
    """
    Agrega un nuevo servicio. Intenta guardarlo en Supabase, y si falla, lo guarda
    localmente y en la cola de pendientes para sincronizar más tarde.
    """
    services = await read_services_local()
    new_id = str(uuid4())
    new_obj = Service(**svc.dict(), id=new_id, status="unknown", last_checked=None)
    
    # Añadir siempre al local para que la UI lo vea inmediatamente
    services.append(new_obj.dict())
    await write_services_local(services)

    # Intentar insertar en Supabase
    payload = new_obj.dict()
    async with httpx.AsyncClient() as client:
        inserted = await supabase_insert("services", payload, client)
        if inserted is None:
            # Si falla, encolar para reintentar
            await append_pending({"op": "insert", "table": "services", "payload": payload, "ts": datetime.utcnow().isoformat() + "Z"})
            print(f"Supabase unavailable: queued insert for service {new_id}")
        else:
            print(f"Service inserted in supabase: {inserted.get('id', '<no-id>')}")

    return new_obj


@router.put("/{service_id}", response_model=Service)
async def update_service(service_id: str, svc: ServiceIn):
    """
    Actualiza la información de un servicio existente.
    """
    services = await read_services_local()
    for i, s in enumerate(services):
        if s["id"] == service_id:
            services[i].update(svc.dict())
            await write_services_local(services)

            # Intentar actualizar en Supabase (o encolar si falla)
            async with httpx.AsyncClient() as client:
                if SUPABASE_URL and SUPABASE_KEY:
                    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?id=eq.{service_id}"
                    try:
                        r = await client.patch(url, headers=supabase_headers(), json=svc.dict(), timeout=SUPABASE_TIMEOUT)
                        if not (200 <= r.status_code < 300):
                            await append_pending({"op": "update", "table": "services", "id": service_id, "payload": svc.dict(), "ts": datetime.utcnow().isoformat() + "Z"})
                    except Exception:
                        await append_pending({"op": "update", "table": "services", "id": service_id, "payload": svc.dict(), "ts": datetime.utcnow().isoformat() + "Z"})
            return services[i]
            
    raise HTTPException(status_code=404, detail="Service not found")


@router.delete("/{service_id}", status_code=204)
async def delete_service(service_id: str):
    """
    Elimina un servicio.
    """
    services = await read_services_local()
    service_to_delete = next((s for s in services if s["id"] == service_id), None)
    
    if not service_to_delete:
        raise HTTPException(status_code=404, detail="Service not found")

    new_services = [s for s in services if s["id"] != service_id]
    await write_services_local(new_services)

    # Intentar eliminar en Supabase (o encolar si falla)
    async with httpx.AsyncClient() as client:
        if SUPABASE_URL and SUPABASE_KEY:
            url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/services?id=eq.{service_id}"
            try:
                r = await client.delete(url, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
                if not (200 <= r.status_code < 300):
                    await append_pending({"op": "delete", "table": "services", "id": service_id, "ts": datetime.utcnow().isoformat() + "Z"})
            except Exception:
                await append_pending({"op": "delete", "table": "services", "id": service_id, "ts": datetime.utcnow().isoformat() + "Z"})
    
    return None # FastAPI convertirá esto en una respuesta 204 No Content