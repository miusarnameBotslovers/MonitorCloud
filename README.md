# Lovi Page Status Monitor — Documentación

**Última actualización:** 28-08-2025

> Esta documentación describe cómo funciona la aplicación `main.py`, cómo instalarla y administrarla en local, las variables de entorno necesarias, la estructura de datos (Supabase), y tareas operativas comunes.

---

## Resumen

Lovi Page Status Monitor es un servicio pequeño escrito con **FastAPI** que realiza monitorización de endpoints (healthchecks) y mantiene dos fuentes de verdad:

* **Supabase (REST)** — cuando está disponible actúa como fuente canonical y almacena `services`, `checks` y `daily_status`.
* **Local snapshot** — `services.json` es una copia local que sirve como fallback cuando Supabase no está accesible.

Tiene varios workers en background:

* **monitor\_loop**: chequeos rápidos periódicos (cada `POLL_INTERVAL`) que actualizan `services.json` (y actualizan Supabase si es posible).
* **hourly\_checks\_loop**: cada `HOURLY_INTERVAL` hace `HEAD` y `GET` a todos los endpoints y registra filas en `checks` (o en `pending_inserts.json` si Supabase está caído).
* **daily\_aggregate\_loop**: espera a la medianoche (según TZ) y agrega un resumen ponderado del día en `daily_status`.
* **sync\_pending\_loop**: intenta sincronizar operaciones fallidas almacenadas en `pending_inserts.json` con Supabase.

Además expone una UI estática en `/` (carpeta `static`) y API REST para administrar servicios.

---

## Requisitos

* Python 3.10+ (recomendado 3.11)
* pip
* Opcional: Supabase project (URL + API Key)
* Opcional: Sentry DSN para observabilidad

Dependencias principales (ejemplo para `requirements.txt`):

```
fastapi
uvicorn[standard]
httpx
pydantic
sentry-sdk
python-dotenv
```

---

## Estructura del repositorio (ficheros relevantes)

```
.
├─ main.py                
├─ services.json          
├─ static/
│  ├─ styles.css
│  ├─ index.html
│  └─ app.js
├─ requirements.txt
└─ README.md
```

> Nota: Si no existe `static/` la app la crea al arrancar (ver `main.py`).

---

## Variables de entorno (CONFIG)

**Obligatorias** (para usar Supabase):

* `SUPABASE_URL` — URL base de Supabase, p.ej. `https://xxxx.supabase.co`
* `SUPABASE_KEY` — API key (anon/public o service role según tu política). Usada en cabeceras.

**Opcionales**:

* `SENTRY_DSN` — DSN de Sentry; si se configura la app captura errores y messages.
* `SUPABASE_BEARER` — token Bearer para llamadas a Supabase Functions protegidas (se usa para endpoints que terminan en `functions/v1/health`).

**Configuración dentro del código (constantes)**:

* `SERVICES_FILE` — `services.json` por defecto.
* `PENDING_FILE` — `pending_inserts.json`.
* `POLL_INTERVAL` — intervalo en segundos del `monitor_loop` (por defecto 30).
* `HOURLY_INTERVAL` — intervalo del worker horario (por defecto 900 = 15min; en el código está usado para checks periódicos).
* `SUPABASE_TIMEOUT` — timeout para peticiones a Supabase.
* `ROOT_HIT_THRESHOLD` — umbral de hits seguidos al `/` para forzar recheck (por defecto 15).
* `TZ` — zona horaria para cortes diarios; por defecto `America/Bogota`.

**Ejemplo `.env` (local)**:

```
SUPABASE_URL=https://xxxx.supabase.co
SUPABASE_KEY=eyJhbGciOi...yourkey...
SUPABASE_BEARER=eyJhbGc...
SENTRY_DSN=
```

---

## Esquema de tablas esperadas en Supabase

La app asume las siguientes tablas (nombres usados en las consultas REST): `services`, `checks`, `daily_status`.

### Tabla `services` (ejemplo de columnas)

* `id` (text/uuid) PK
* `name` (text)
* `healthcheck_endpoint` (text)
* `service_url` (text)
* `status` (text) — valores `unknown`, `online`, `degraded`, `offline`
* `last_checked` (timestamptz)
* `created_at` (timestamptz)

### Tabla `checks`

* `id` (uuid)
* `service_id` (text/uuid) — FK a services.id
* `method` (text) — e.g. `GET`/`HEAD`
* `status_code` (int)
* `success` (boolean)
* `latency_ms` (float)
* `checked_at` (timestamptz)
* `meta` (json)

### Tabla `daily_status`

* `id` (uuid)
* `service_id` (text/uuid)
* `day` (date) — p.ej. `2025-08-27`
* `percent_up` (float) — 0..1 o NULL
* `total_checks` (int)
* `status_label` (text) — `up` | `down` | `degraded` | `unknown`
* `created_at` (timestamptz)

> **Recomendación**: crear índices en `checks(service_id, checked_at)` y en `daily_status(service_id, day)` para acelerar consultas.

---

## API pública (endpoints relevantes)

* `GET /` — sirve `static/index.html`. Además mantiene un contador `root_hit_count`; si se supera `ROOT_HIT_THRESHOLD` fuerza `recheck_services_now()` para actualizar estados inmediatamente.

* `GET /api/services` — devuelve lista de servicios. Intenta leer de Supabase; si no está disponible devuelve `services.json`. Añade campo `history` (últimos 30 días) usando `daily_status` si está en Supabase.

* `GET /api/source` — devuelve `{ source: 'supabase' }` o `{ source: 'local' }` indicando la fuente.

* `POST /api/services` — crear servicio. Requiere body con `name`, `healthcheck_endpoint`, `service_url` (opcional). Siempre añade a `services.json`; intenta insertar en Supabase o encola en `pending_inserts.json`.

* `PUT /api/services/{service_id}` — actualiza servicio. Actualiza `services.json` y hace `PATCH` en Supabase (o encola si falla).

* `DELETE /api/services/{service_id}` — borra servicio localmente y en Supabase (o encola si falla).

* `POST /api/admin/aggregate?day=YYYY-MM-DD` — endpoint admin para forzar la agregación diaria de una fecha específica (útil para recrear filas `daily_status` faltantes). Si `day` no se pasa, agrega el día anterior en la zona `TZ`.

---

## Cómo funciona internamente (resumen técnico)

1. **Monitor rápido (`monitor_loop`)**

   * Lee `services.json` (o lista canonical desde Supabase si disponible).
   * Para cada servicio ejecuta `check_health_quick()` (GET o caso especial para supabase functions health).
   * Actualiza `services.json` con estado y `last_checked`.
   * Intenta parchear `services` en Supabase; si falla, encola el `update` en `pending_inserts.json`.

2. **Checks horarios (`hourly_checks_loop`)**

   * Por cada servicio hace `HEAD` y `GET` y registra el resultado con `record_check_result()` (intenta insertar en `checks` o encola si falla).
   * En caso de respuestas 4xx/5xx envía mensaje a Sentry si está configurado.

3. **Agregación diaria**

   * `daily_aggregate_loop` espera hasta medianoche en `TZ` y ejecuta `aggregate_day_for_date()` para el día que acaba de terminar.
   * Se calculan `% up` y `status_label` según las reglas (función `decide_daily_label`) y se inserta en `daily_status`.
   * Si Supabase no responde se encola una entrada `daily_aggregate` en `pending_inserts.json` con `status_label: unknown`.

4. **Sincronización de pendientes (`sync_pending_loop`)**

   * Lee `pending_inserts.json` y, si Supabase está disponible, procesa cada entrada (insert/update/delete). Conserva lo que falle.

5. **Recheck forzado**

   * Si la ruta `/` recibe `ROOT_HIT_THRESHOLD` hits seguidos (contador seguro con lock), la app ejecuta `recheck_services_now()` para actualizar estados inmediatamente.

---

## Ejemplos de uso (curl)

**Agregar servicio**:

```bash
curl -X POST http://localhost:8000/api/services \
  -H "Content-Type: application/json" \
  -d '{"name":"Mi API","healthcheck_endpoint":"https://mi.api/health","service_url":"https://mi.api"}'
```

**Listar servicios**:

```bash
curl http://localhost:8000/api/services
```

**Forzar agregación para el 2025-08-26**:

```bash
curl -X POST "http://localhost:8000/api/admin/aggregate?day=2025-08-26"
```

**Borrar servicio**:

```bash
curl -X DELETE http://localhost:8000/api/services/<service_id>
```

---

## Instalación y ejecución en local

1. **Clonar repo**

```bash
git clone https://github.com/Botslovers-SL/MonitorCloud
cd MonitorCloud
```

2. **Crear entorno y dependencias**

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
```

3. **Configurar variables de entorno** (ejemplo `.env` mostrado arriba). Puedes usar `python-dotenv` o exportarlas manualmente:

```bash
export SUPABASE_URL=https://xxxx.supabase.co
export SUPABASE_KEY=eyJ...
export TZ=America/Bogota
```

4. **Crear archivos locales vacíos (opcional)**

```bash
touch services.json
echo "[]" > services.json
touch pending_inserts.json
echo "[]" > pending_inserts.json
mkdir -p static
```

5. **Arrancar la app (desarrollo)**

```bash
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

Luego abre `http://localhost:8000/`.

---

## Administración y operaciones

* **Ver si la app usa Supabase o local**: `GET /api/source`.
* **Forzar re-check manual**: visitar `/` repetidamente hasta alcanzar el umbral (no ideal) o invocar `recheck_services_now()` manualmente si tienes acceso al proceso (REPL). Se podría añadir endpoint admin para forzar recheck si quieres.
* **Forzar agregación diaria**: `POST /api/admin/aggregate?day=YYYY-MM-DD`.
* **Revisar `pending_inserts.json`**: si hay muchas entradas pendientes revisar conectividad/keys a Supabase.
* **Logs y Sentry**: si `SENTRY_DSN` configurado, errores y mensajes importantes se enviarán a Sentry. Además la app imprime logs por stdout.

---

## Escenarios y recomendaciones

* **Supabase caído**: la app sigue funcionando con `services.json` y acumula `pending_inserts.json`. Cuando Supabase vuelva, `sync_pending_loop` intentará sincronizar.
* **Integridad de datos**: `services.json` es la copia local inmediata — se recomienda hacer backups periódicos (copias simples del fichero) si se considera crítico.
* **Seguridad**:

  * **CORS** está abierto (`allow_origins=["*"]`) en el código: **en producción restringe orígenes**.
  * Protege `SUPABASE_KEY` y no la subas a repos públicos.
  * Considera usar roles/keys con permisos mínimos para las llamadas desde la app.
* **Rate limits**: la app hace requests en paralelo — si monitorizas muchos servicios ajusta `POLL_INTERVAL` y considera limitar concurrencia para no saturar la red o servidores externos.

---

## Troubleshooting rápido

* **No aparecen servicios en la UI**: comprobar `services.json` y `GET /api/services`. Revisa logs de la app.
* **Errores al insertar en Supabase**: revisar `pending_inserts.json` y los mensajes impresos (o Sentry). Verificar `SUPABASE_KEY` y `SUPABASE_URL`.
* **Tareas background no arrancan**: confirmar que `startup_event()` se ejecuta; si ejecutas tests unitarios el `--reload` de uvicorn crea múltiples procesos (usa `--reload` solo en dev).

