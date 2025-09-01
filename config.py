# config.py
import os
import logging
import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

# --- Umbrales y archivos ---
INCIDENT_FAILS_THRESHOLD = int(os.getenv("INCIDENT_FAILS_THRESHOLD", "2"))
SERVICES_FILE = "services.json"
INCIDENTS_FILE = "incidents.json"
PENDING_FILE = "pending_inserts.json"
ROOT_HIT_THRESHOLD = 15

# --- Configuración de servicios externos ---
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
SUPABASE_BEARER = os.getenv("SUPABASE_BEARER")
SENTRY_DSN = 'https://104b4873d7e3c74dc650d46c648ffb55@o1145282.ingest.us.sentry.io/4509909634056192'

# --- Configuración de comportamiento ---
TZ = "America/Bogota"
EPS = 0.05
POLL_INTERVAL = 30
HOURLY_INTERVAL = 900
SUPABASE_TIMEOUT = 8.0

# --- Inicialización de Sentry ---
if SENTRY_DSN:
    sentry_logging = LoggingIntegration(
        level=logging.INFO,
        event_level=logging.ERROR
    )
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        send_default_pii=True
    )
else:
    print("SENTRY_DSN no configurado; Sentry deshabilitado en este entorno.")