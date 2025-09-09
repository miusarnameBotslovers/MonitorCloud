# routers/admin.py (Opcional, si quieres mantener el endpoint de admin)
import httpx
import sentry_sdk
from fastapi import APIRouter, Query, HTTPException
from datetime import datetime, timedelta
from utils.tzutils import get_zoneinfo 
from sentry_deduper import report_exception
from typing import Optional

from config import TZ, SENTRY_DSN
from workers.daily_aggregator import aggregate_day_for_date
# Necesitarás proteger este endpoint de alguna manera, por ejemplo con la misma lógica
# de _is_internal_request o una contraseña simple.

router = APIRouter(prefix="/api/admin", tags=["Admin"])

@router.post("/aggregate", status_code=202)
async def admin_force_aggregate(day: Optional[str] = Query(None, description="Formato YYYY-MM-DD. Si no se provee, se agrega el día anterior.")):
    try:
        if day:
            target_date = datetime.fromisoformat(day).date()
        else:
            tz = get_zoneinfo(TZ)
            now_local = datetime.now(tz)
            target_date = (now_local - timedelta(days=1)).date()

        async with httpx.AsyncClient() as client:
            await aggregate_day_for_date(target_date, client)
        
        return {"status": "ok", "day_processed": target_date.isoformat()}
    except Exception as e:
        try:
            await report_exception(e)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=str(e))