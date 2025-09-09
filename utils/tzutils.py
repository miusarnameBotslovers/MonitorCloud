# tzutils.py
from datetime import timezone

def get_zoneinfo(tz_name: str):
    # 1) try stdlib zoneinfo (py3.9+)
    try:
        from zoneinfo import ZoneInfo
    except Exception:
        ZoneInfo = None

    if ZoneInfo:
        try:
            return ZoneInfo(tz_name)
        except Exception:
            pass

    # 2) try backports (py<3.9 or when stdlib missing tzdata)
    try:
        from backports.zoneinfo import ZoneInfo as BackZoneInfo  # pip install backports.zoneinfo
    except Exception:
        BackZoneInfo = None

    if BackZoneInfo:
        try:
            return BackZoneInfo(tz_name)
        except Exception:
            pass

    # 3) try dateutil (pip install python-dateutil)
    try:
        from dateutil import tz as dateutil_tz
        z = dateutil_tz.gettz(tz_name)
        if z is not None:
            return z
    except Exception:
        pass

    # 4) último recurso: UTC (evita que la app rompa)
    return timezone.utc
