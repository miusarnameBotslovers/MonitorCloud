# models.py
from typing import List, Optional
from pydantic import BaseModel, HttpUrl, Field

class ServiceIn(BaseModel):
    name: str = Field(..., example="Mi Servicio")
    healthcheck_endpoint: HttpUrl = Field(..., example="https://mi.api/health")
    service_url: Optional[HttpUrl] = Field(None, example="https://mi.api")

class Service(ServiceIn):
    id: str
    status: str = "unknown"
    last_checked: Optional[str] = None
    history: Optional[List[dict]] = None
    consecutive_failures: int = 0
    active_incident_id: Optional[str] = None

class IncidentIn(BaseModel):
    service_id: Optional[str]
    title: str
    description: Optional[str] = None
    severity: Optional[str] = "major"
    reporter: Optional[str] = None

class Incident(IncidentIn):
    id: str
    status: str = "open"
    metadata: Optional[dict] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

class IncidentUpdateIn(BaseModel):
    author: Optional[str] = None
    body: str
    kind: Optional[str] = "note"