# routers/incidents.py
"""
Este módulo contiene todos los endpoints de la API relacionados con la gestión de incidentes.
Incluye operaciones para crear, listar, ver detalles, actualizar y añadir notas a los incidentes.
"""
import httpx
from fastapi import APIRouter, HTTPException, Request, Query
from typing import List, Optional
from uuid import uuid4
from datetime import datetime

# Importaciones de nuestros propios módulos
from models import Incident, IncidentIn, IncidentUpdateIn
from supabase_client import supabase_is_available, supabase_insert, supabase_headers
from local_storage import append_pending, read_incidents_local, write_incidents_local
from config import SUPABASE_URL, SUPABASE_KEY, SUPABASE_BEARER, SUPABASE_TIMEOUT

# Creamos un router de FastAPI. Todos los endpoints aquí definidos tendrán el prefijo /api/incidents
router = APIRouter(
    prefix="/api/incidents",
    tags=["Incidents"]
)

# ---- Helper de autenticación para endpoints internos/privados ----

def _is_internal_request(request: Request) -> bool:
    """
    Verifica si la petición proviene de un cliente interno autorizado.
    Acepta un token en 'Authorization: Bearer <token>' o 'X-Internal-Token: <token>'.
    El token se compara con SUPABASE_BEARER o, como fallback, con SUPABASE_KEY.
    """
    token: Optional[str] = None
    auth_header = request.headers.get("authorization")
    if auth_header:
        parts = auth_header.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
    
    if not token:
        token = request.headers.get("x-internal-token")

    if not token:
        return False
        
    expected_token = SUPABASE_BEARER or SUPABASE_KEY
    return bool(expected_token) and token == expected_token


# ---- Endpoints de la API de Incidentes ----

@router.post("", response_model=Incident, status_code=201)
async def create_incident(inc_in: IncidentIn, request: Request):
    """
    Crea un nuevo incidente. Este endpoint está protegido y solo debe ser llamado por
    clientes internos autorizados, no desde la UI pública.
    """
    if not _is_internal_request(request):
        raise HTTPException(status_code=403, detail="Manual incident creation is restricted.")
    
    new_id = str(uuid4())
    now_iso = datetime.utcnow().isoformat() + "Z"
    
    payload = {
        "id": new_id,
        "service_id": inc_in.service_id,
        "title": inc_in.title,
        "description": inc_in.description,
        "status": "open",
        "severity": inc_in.severity,
        "reporter": inc_in.reporter or "api",
        "metadata": {},
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    
    async with httpx.AsyncClient() as client:
        inserted = await supabase_insert("incidents", payload, client)
        if inserted is None:
            # Fallback a almacenamiento local si Supabase falla
            await append_pending({"op": "insert", "table": "incidents", "payload": payload, "ts": now_iso})
            local_incidents = await read_incidents_local()
            local_incidents.append(payload)
            await write_incidents_local(local_incidents)
            
    return Incident(**payload)


@router.get("", response_model=List[Incident])
async def list_incidents(status: Optional[str] = Query(None), service_id: Optional[str] = Query(None)):
    """
    Lista los incidentes. Se puede filtrar por `status` y/o `service_id`.
    Intenta obtener los datos de Supabase y, si falla, usa la copia local.
    """
    async with httpx.AsyncClient() as client:
        if await supabase_is_available(client):
            base_url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?select=*"
            params = []
            if status:
                params.append(("status", f"eq.{status}"))
            if service_id:
                params.append(("service_id", f"eq.{service_id}"))
                
            try:
                r = await client.get(base_url, headers=supabase_headers(), params=params or None, timeout=SUPABASE_TIMEOUT)
                if 200 <= r.status_code < 300:
                    return r.json()
                else:
                    print(f"list_incidents supabase non-2xx: {r.status_code}")
            except Exception as e:
                print(f"Error fetching incidents from Supabase: {e}")

    # Fallback a la lectura local si Supabase no está disponible o falla la petición
    local = await read_incidents_local()
    if status:
        local = [i for i in local if i.get("status") == status]
    if service_id:
        local = [i for i in local if i.get("service_id") == service_id]
    return local


@router.get("/{incident_id}")
async def get_incident(incident_id: str):
    """
    Obtiene los detalles de un incidente específico, incluyendo sus actualizaciones (notas).
    """
    async with httpx.AsyncClient() as client:
        if await supabase_is_available(client):
            try:
                # Obtener el incidente
                inc_url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?id=eq.{incident_id}&select=*"
                r_inc = await client.get(inc_url, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
                
                if 200 <= r_inc.status_code < 300:
                    rows = r_inc.json()
                    if rows:
                        incident = rows[0]
                        # Obtener las actualizaciones del incidente
                        upd_url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incident_updates?incident_id=eq.{incident_id}&order=created_at.asc"
                        r_upd = await client.get(upd_url, headers=supabase_headers(), timeout=SUPABASE_TIMEOUT)
                        incident["updates"] = r_upd.json() if 200 <= r_upd.status_code < 300 else []
                        return incident
            except Exception as e:
                print(f"Error fetching incident {incident_id} from Supabase: {e}")

    # Fallback local
    local = await read_incidents_local()
    for inc in local:
        if inc.get("id") == incident_id:
            return inc
            
    raise HTTPException(status_code=404, detail="Incident not found")


@router.post("/{incident_id}/updates", status_code=201)
async def add_incident_update(incident_id: str, upd: IncidentUpdateIn, request: Request):
    """
    Añade una actualización (nota) a un incidente existente. Protegido para uso interno.
    """
    if not _is_internal_request(request):
        raise HTTPException(status_code=403, detail="Manual incident updates are restricted.")

    now_iso = datetime.utcnow().isoformat() + "Z"
    row = {
        "id": str(uuid4()),
        "incident_id": incident_id,
        "author": upd.author or "system",
        "body": upd.body,
        "kind": upd.kind or "note",
        "created_at": now_iso
    }

    async with httpx.AsyncClient() as client:
        inserted = await supabase_insert("incident_updates", row, client)
        if inserted is None:
            # Fallback local
            await append_pending({"op": "insert", "table": "incident_updates", "payload": row, "ts": now_iso})
            local_incidents = await read_incidents_local()
            for inc in local_incidents:
                if inc.get("id") == incident_id:
                    inc.setdefault("updates", []).append(row)
            await write_incidents_local(local_incidents)
        
        # Si la actualización cambia el estado, intentar actualizar también el incidente principal
        if upd.kind == "status_change" and upd.body:
            new_status = None
            body_lower = upd.body.lower()
            if "resolved" in body_lower: new_status = "resolved"
            elif "ack" in body_lower or "acknowledge" in body_lower: new_status = "acknowledged"
            
            if new_status:
                patch = {"status": new_status, "updated_at": now_iso}
                try:
                    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?id=eq.{incident_id}"
                    r = await client.patch(url, headers=supabase_headers(), json=patch, timeout=SUPABASE_TIMEOUT)
                    if not (200 <= r.status_code < 300):
                        await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": now_iso})
                except Exception:
                    await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": now_iso})
                    
    return row


@router.put("/{incident_id}")
async def update_incident(incident_id: str, inc_in: IncidentIn, request: Request):
    """
    Actualiza los detalles de un incidente (título, descripción, severidad, etc.). Protegido.
    """
    if not _is_internal_request(request):
        raise HTTPException(status_code=403, detail="Incident updates are restricted.")

    now_iso = datetime.utcnow().isoformat() + "Z"
    patch = {
        "title": inc_in.title,
        "description": inc_in.description,
        "severity": inc_in.severity,
        "reporter": inc_in.reporter,
        "updated_at": now_iso,
    }
    
    async with httpx.AsyncClient() as client:
        if await supabase_is_available(client):
            try:
                url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/incidents?id=eq.{incident_id}"
                r = await client.patch(url, headers=supabase_headers(), json=patch, timeout=SUPABASE_TIMEOUT)
                if not (200 <= r.status_code < 300):
                    await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": now_iso})
            except Exception:
                await append_pending({"op": "update", "table": "incidents", "id": incident_id, "payload": patch, "ts": now_iso})
        else:
             # Fallback local
            local_incidents = await read_incidents_local()
            updated = False
            for i, inc in enumerate(local_incidents):
                if inc.get("id") == incident_id:
                    local_incidents[i].update(patch)
                    updated = True
                    break
            if updated:
                await write_incidents_local(local_incidents)

    return {"status": "ok"}