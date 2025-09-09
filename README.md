# Lovi Page Status Monitor — Documentación

**Última actualización:** 29-08-2025

> Esta documentación describe cómo funciona la aplicación, cómo instalarla y administrarla en local, las variables de entorno necesarias, la estructura de datos (Supabase), la integración con Discord y tareas operativas comunes.

---

## Resumen

Lovi Page Status Monitor es un servicio escrito con **FastAPI** que realiza monitorización de endpoints, gestiona incidentes y notifica a través de Discord.

El sistema se basa en una arquitectura modular con varias fuentes de verdad:

*   **Supabase (REST)** — Cuando está disponible, actúa como fuente canónica y almacena `services`, `checks`, `daily_status`, `incidents` y `incident_updates`.
*   **Snapshots locales** — `services.json`, `incidents.json` y `pending_inserts.json` son copias locales que sirven como fallback cuando Supabase no está accesible, garantizando la continuidad operativa.

Tiene varios workers en segundo plano:

*   **monitor\_loop**: Chequeos rápidos y periódicos (cada `POLL_INTERVAL`) que actualizan `services.json`. **Gestiona la creación y resolución automática de incidentes** si un servicio falla repetidamente.
*   **hourly\_checks\_loop**: Cada `HOURLY_INTERVAL`, realiza `HEAD` y `GET` a todos los endpoints y registra los resultados detallados en la tabla `checks`.
*   **daily\_aggregate\_loop**: A la medianoche (según `TZ`), agrega un resumen ponderado del día en la tabla `daily_status`.
*   **sync\_pending\_loop**: Intenta sincronizar operaciones fallidas (guardadas en `pending_inserts.json`) con Supabase cuando la conexión se restablece.
*   **discord\_bot**: Un bot de Discord que **notifica sobre nuevos incidentes** y permite interactuar con el sistema mediante comandos slash (ej. `/updatereport`).

Además, expone una UI estática en `/` (carpeta `static`) y una API REST para administrar servicios e incidentes.

---

## Requisitos

*   Python 3.10+ (recomendado 3.11)
*   pip
*   Opcional: Proyecto en Supabase (URL + API Key)
*   Opcional: Token de bot de Discord y ID de canal para notificaciones
*   Opcional: Sentry DSN para observabilidad

Dependencias principales (ejemplo para `requirements.txt`):

```
fastapi
uvicorn[standard]
httpx
pydantic
sentry-sdk
python-dotenv
discord.py
```

---

## Estructura del repositorio

El proyecto ha sido refactorizado en una estructura modular para mayor claridad y mantenimiento:

```
.
├─ main.py                 # Punto de entrada de la app, inicia los workers y routers
├─ config.py               # Variables de entorno y constantes de configuración
├─ models.py               # Modelos de datos Pydantic (Service, Incident, etc.)
├─ local_storage.py        # Helpers para leer/escribir en ficheros JSON locales
├─ supabase_client.py      # Lógica centralizada para todas las llamadas a Supabase
│
├─ bots/
│  ├─ discord_bot.py       # Lógica principal del bot de Discord y sus comandos
│  └─ notifier.py          # Sistema de notificación para enviar mensajes a Discord
│
├─ routers/
│  ├─ services.py          # Endpoints API para /api/services
│  ├─ incidents.py         # Endpoints API para /api/incidents
│  └─ admin.py             # Endpoints de administración (ej. forzar agregación)
│
├─ workers/
│  ├─ monitor.py           # Worker de monitoreo rápido y gestión de incidentes
│  ├─ hourly.py            # Worker de chequeos detallados
│  ├─ daily_aggregator.py  # Worker de agregación diaria
│  └─ pending_sync.py      # Worker para sincronizar operaciones pendientes
│
├─ static/
│  ├─ index.html
│  ├─ styles.css
│  └─ app.js
│
├─ services.json           # Snapshot local de servicios
├─ incidents.json          # Snapshot local de incidentes
├─ pending_inserts.json    # Cola de operaciones a sincronizar con Supabase
├─ discord_envs.json       # Fichero para configurar múltiples entornos Supabase vía Discord
├─ requirements.txt
└─ README.md
```

---

## Variables de entorno y Configuración

La configuración se gestiona principalmente a través de variables de entorno, centralizadas en `config.py`.

### Supabase y Sentry (Core)

*   `SUPABASE_URL` — **(Obligatoria)** URL base de Supabase, p.ej. `https://xxxx.supabase.co`
*   `SUPABASE_KEY` — **(Obligatoria)** API key (anon/public o service role).
*   `SENTRY_DSN` — DSN de Sentry; si se configura, la app captura errores y mensajes.
*   `SUPABASE_BEARER` — Token Bearer para llamadas a Supabase Functions protegidas o para endpoints de API internos.

### Configuración de Incidentes

*   `INCIDENT_FAILS_THRESHOLD` — Número de fallos consecutivos para crear un incidente (por defecto `2`).

### Configuración del Bot de Discord

*   `DISCORD_BOT_ENABLED` — Poner a `"true"` para activar el bot.
*   `DISCORD_TOKEN_PROD` — Token del bot para el entorno de producción.
*   `DISCORD_TOKEN_DEV` — Token del bot para el entorno de desarrollo.
*   `DISCORD_ENV` — `"production"` o `"develop"`. Determina qué token se usa.
*   `DISCORD_NOTIFY_CHANNEL_ID` — ID del canal de Discord donde se enviarán las notificaciones de incidentes.
*   `DISCORD_ENVS_FILE` — Nombre del fichero JSON para guardar configuraciones de Supabase (por defecto `discord_envs.json`).

### Constantes de Configuración (en `config.py`)

*   `SERVICES_FILE`, `INCIDENTS_FILE`, `PENDING_FILE` — Nombres de los ficheros de snapshot local.
*   `POLL_INTERVAL` — Intervalo en segundos del `monitor_loop` (por defecto `30`).
*   `HOURLY_INTERVAL` — Intervalo del worker horario (por defecto `900` = 15min).
*   `TZ` — Zona horaria para los cortes diarios (por defecto `America/Bogota`).

**Ejemplo `.env` (local)**:

```
# Supabase
SUPABASE_URL=https://xxxx.supabase.co
SUPABASE_KEY=eyJhbGciOi...yourkey...
SUPABASE_BEARER=...secret_token...

# Incidentes
INCIDENT_FAILS_THRESHOLD=3

# Discord
DISCORD_BOT_ENABLED=true
DISCORD_ENV=develop
DISCORD_TOKEN_DEV=...your_dev_bot_token...
DISCORD_TOKEN_PROD=
DISCORD_NOTIFY_CHANNEL_ID=123456789012345678
```

---

## Esquema de tablas esperadas en Supabase

La app asume las siguientes tablas: `services`, `checks`, `daily_status`, y las nuevas `incidents` y `incident_updates`.

### Tabla `services`

*   `id` (text/uuid) PK
*   `name` (text)
*   `healthcheck_endpoint` (text)
*   `status` (text) — `unknown`, `online`, `degraded`, `offline`
*   `consecutive_failures` (int) — **Nuevo**: contador de fallos seguidos.
*   `active_incident_id` (text/uuid) — **Nuevo**: ID del incidente activo.
*   `last_checked` (timestamptz)

### Tabla `checks`

*   ... (sin cambios) ...

### Tabla `daily_status`

*   ... (sin cambios) ...

### Tabla `incidents` (Nueva)

*   `id` (uuid) PK
*   `service_id` (text/uuid) FK a `services.id`
*   `title` (text)
*   `description` (text)
*   `status` (text) — `open`, `resolved`, `acknowledged`
*   `severity` (text) — `major`, `minor`, etc.
*   `reporter` (text) — `system` o nombre del usuario.
*   `metadata` (json)
*   `created_at` (timestamptz)
*   `updated_at` (timestamptz)

### Tabla `incident_updates` (Nueva)

*   `id` (uuid) PK
*   `incident_id` (uuid) FK a `incidents.id`
*   `author` (text)
*   `body` (text)
*   `kind` (text) — `note`, `status_change`, `Investigating`, `Resolved`, etc.
*   `created_at` (timestamptz)

> **Recomendación**: Crear índices en `incidents(service_id, created_at)` y en `incident_updates(incident_id, created_at)`.

---

## API pública (endpoints relevantes)

### Endpoints de Servicios (`/api/services`)

*   `GET /` — Sirve la UI. Un número de visitas seguidas fuerza un re-chequeo.
*   `GET /api/services` — Devuelve la lista de servicios con su historial de 30 días (desde `daily_status`).
*   `POST /api/services` — Crea un nuevo servicio.
*   `PUT /api/services/{service_id}` — Actualiza un servicio.
*   `DELETE /api/services/{service_id}` — Elimina un servicio.
*   `GET /api/source` — Devuelve `{ source: 'supabase' }` o `{ source: 'local' }`.

### Endpoints de Incidentes (`/api/incidents`)

*   `GET /api/incidents` — Lista todos los incidentes. Se puede filtrar por `status` o `service_id`.
*   `POST /api/incidents` — **(Protegido)** Crea un incidente manualmente. Requiere token de autorización.
*   `GET /api/incidents/{incident_id}` — Obtiene los detalles de un incidente, incluyendo sus actualizaciones (`incident_updates`).
*   `POST /api/incidents/{incident_id}/updates` — **(Protegido)** Añade una nota o actualización a un incidente.

### Endpoints de Administración (`/api/admin`)

*   `POST /api/admin/aggregate?day=YYYY-MM-DD` — Fuerza la agregación diaria para una fecha específica.

---

## Cómo funciona internamente (resumen técnico)

1.  **Monitor rápido y Gestión de Incidentes (`monitor_loop`)**
    *   Lee `services.json` y realiza un chequeo rápido para cada servicio.
    *   **Lógica de incidentes**:
        *   Si un servicio falla, incrementa `consecutive_failures`.
        *   Si un servicio se recupera, resetea el contador a `0` y, si había un incidente activo, lo cierra (`close_incident`).
        *   Si `consecutive_failures` alcanza `INCIDENT_FAILS_THRESHOLD`, crea un nuevo incidente (`create_incident_for_service`).
        *   Al crear un incidente, se envía una notificación a Discord a través del `notifier`.
    *   Actualiza `services.json` y parchea el estado en Supabase (o encola la operación).

2.  **Bot de Discord (`discord_bot`)**
    *   Se conecta a Discord usando el token correspondiente al entorno (`DISCORD_ENV`).
    *   Escucha notificaciones del `notifier` para publicar mensajes sobre nuevos incidentes.
    *   Ofrece comandos slash:
        *   `/updatereport <incident_id> <body> [env]`: Permite añadir una actualización a un incidente, seleccionando el tipo de estado (Investigating, Resolved, etc.). Puede apuntar a diferentes BBDD de Supabase si se configura con `env`.
        *   `/addstatus <env_name> <url> <key>`: (Admin) Guarda credenciales de Supabase para un entorno específico en `discord_envs.json`, permitiendo que `/updatereport` sea multi-entorno.

3.  **Checks horarios (`hourly_checks_loop`)**
    *   Realiza `GET` y `HEAD` detallados para cada servicio.
    *   Guarda cada resultado en la tabla `checks` (o lo encola si Supabase falla).

4.  **Agregación diaria (`daily_aggregate_loop`)**
    *   Espera a la medianoche (`TZ`) y calcula el resumen del día para cada servicio a partir de la tabla `checks`.
    *   Inserta el resultado en `daily_status`.

5.  **Sincronización de pendientes (`sync_pending_loop`)**
    *   Periódicamente, revisa `pending_inserts.json`. Si Supabase está disponible, procesa cada operación (insert/update/delete) y elimina las que tengan éxito del fichero.

---

## Instalación y ejecución en local

1.  **Clonar repo y entrar en la carpeta.**

2.  **Crear entorno virtual y instalar dependencias:**
    ```bash
    python -m venv .venv
    source .venv/bin/activate   # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    ```

3.  **Configurar variables de entorno:** Crea un fichero `.env` con el contenido del ejemplo de arriba o expórtalas manualmente.

4.  **Crear archivos locales vacíos (opcional, la app los crea si no existen):**
    ```bash
    echo "[]" > services.json
    echo "[]" > incidents.json
    echo "[]" > pending_inserts.json
    echo "{}" > discord_envs.json
    mkdir -p static
    ```

5.  **Arrancar la app (desarrollo):**
    ```bash
    uvicorn main:app --reload --host 0.0.0.0 --port 8000
    ```
    Luego abre `http://localhost:8000/`.

---

## Administración y operaciones

*   **Ver estado de la fuente de datos**: `GET /api/source`.
*   **Interactuar con incidentes**: Usa los comandos del bot de Discord para añadir actualizaciones (`/updatereport`).
*   **Forzar agregación diaria**: `POST /api/admin/aggregate?day=YYYY-MM-DD`.
*   **Revisar `pending_inserts.json`**: Si este fichero crece, indica problemas de conectividad o de credenciales con Supabase.
*   **Logs y Sentry**: La aplicación imprime logs en la consola. Si `SENTRY_DSN` está configurado, los errores se enviarán a Sentry.

---

## Escenarios y recomendaciones

*   **Supabase caído**: La app sigue monitorizando, gestionando incidentes localmente (en `incidents.json`) y acumulando operaciones en `pending_inserts.json`. Cuando Supabase se recupere, `sync_pending_loop` sincronizará los datos.
*   **Seguridad**:
    *   **CORS** está configurado para `allow_origins=["*"]`. **En producción, restringe esto a los dominios necesarios**.
    *   Protege tus tokens (`SUPABASE_KEY`, `SUPABASE_BEARER`, `DISCORD_TOKEN_*`) y no los subas a repositorios públicos.
    *   Los endpoints de incidentes para crear/actualizar están protegidos. Asegúrate de que el token `SUPABASE_BEARER` sea seguro.

---

### Funcionamiento del Bot de Discord

El bot de Discord es un componente clave del sistema, actuando como el principal canal de comunicación e interacción con el equipo. Cumple dos funciones principales: **notificar proactivamente** sobre nuevos incidentes y **permitir la interacción reactiva** a través de comandos slash.

#### 1. Notificaciones Automáticas de Incidentes

El sistema utiliza un módulo `notifier` desacoplado para enviar alertas. El flujo es el siguiente:

1.  **Creación del Incidente**: Cuando el `monitor_loop` detecta fallos consecutivos y decide crear un incidente, llama a la función `create_incident_for_service` (en `supabase_client.py`).
2.  **Llamada al Notifier**: Dentro de esta función, después de preparar el payload del incidente, se invoca a `notify_incident_async`.
3.  **Envío del Mensaje**: El `notifier` recibe los datos del incidente, los formatea como un `Embed` de Discord (un mensaje enriquecido con título, descripción y campos) y lo envía al canal especificado en la variable de entorno `DISCORD_NOTIFY_CHANNEL_ID`.
4.  **Cola de Reintentos**: Si el bot de Discord no está listo o la conexión falla, el `notifier` guarda el mensaje en una cola de pendientes (`_pending`) y reintentará enviarlo más tarde, asegurando que no se pierdan notificaciones.

#### 2. Comandos Slash para Interacción

El bot ofrece comandos para que los usuarios puedan gestionar y actualizar incidentes directamente desde Discord.

##### Comando `/updatereport`

Permite a un usuario añadir una actualización a un incidente existente.

*   **Propósito**: Registrar el progreso de un incidente (ej. "estamos investigando", "el problema ha sido resuelto").
*   **Parámetros**:
    *   `incident_id` (obligatorio): El ID del incidente al que se quiere añadir la nota.
    *   `body` (obligatorio): El texto de la actualización.
    *   `env` (opcional): Permite especificar un entorno de Supabase diferente (ej. `develop`, `staging`), útil si se gestionan múltiples instancias desde el mismo Discord.

*   **Flujo Interactivo**:
    1.  El usuario ejecuta el comando `/updatereport`.
    2.  El bot responde de forma efímera (solo visible para el usuario) pidiendo que se escriba el **nombre del autor** en el canal.
    3.  El bot espera 60 segundos a que el mismo usuario envíe un mensaje. El contenido de ese mensaje se registrará como el autor.
    4.  Una vez capturado el autor, el bot presenta un **menú desplegable** con diferentes estados (`Investigating`, `Monitoring`, `Resolved`, etc.).
    5.  El usuario selecciona un estado.
    6.  El bot guarda esta información como una nueva fila en la tabla `incident_updates` de Supabase, asociándola al `incident_id` correspondiente.

##### Comando `/addstatus` (Administradores)

Este comando es para configurar la funcionalidad multi-entorno del comando `/updatereport`.

*   **Propósito**: Guardar las credenciales (URL y Key) de una instancia de Supabase asociadas a un nombre de entorno.
*   **Parámetros**:
    *   `env_name`: Un nombre para el entorno (ej. `develop`).
    *   `supabase_url`: La URL de la API REST de esa instancia de Supabase.
    *   `supabase_key`: La API key de esa instancia.
*   **Funcionamiento**:
    *   Solo puede ser ejecutado por usuarios con permisos de "Gestionar Servidor".
    *   Guarda la configuración en el fichero local `discord_envs.json`.
    *   Cuando un usuario usa `/updatereport` con el parámetro `env`, el bot busca en este fichero las credenciales correspondientes para saber a qué base de datos debe enviar la actualización.

#### 3. Configuración y Ficheros Relevantes

*   **Variables de Entorno**: El comportamiento del bot se controla con las variables `DISCORD_*` (`DISCORD_BOT_ENABLED`, `DISCORD_TOKEN_PROD`/`DEV`, `DISCORD_NOTIFY_CHANNEL_ID`, etc.).
*   **`discord_envs.json`**: Este fichero almacena las credenciales para los diferentes entornos de Supabase. Es crucial para que la función multi-entorno de `/updatereport` funcione correctamente. No debe subirse a repositorios públicos si contiene claves sensibles.