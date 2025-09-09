# utils/tzutils.py
from datetime import timezone

def get_zoneinfo(tz_name: str):
    # 1) stdlib zoneinfo
    try:
        from zoneinfo import ZoneInfo
        try:
            return ZoneInfo(tz_name)
        except Exception:
            # si falla al resolver (ej. falta tzdata), fallback abajo
            pass
    except Exception:
        pass

    # 2) dateutil
    try:
        from dateutil import tz as dateutil_tz
        z = dateutil_tz.gettz(tz_name)
        if z is not None:
            return z
    except Exception:
        pass

    # 3) último recurso: UTC
    return timezone.utc
