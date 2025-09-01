# local_storage.py
import asyncio
import json
import os
from typing import List
from config import SERVICES_FILE, PENDING_FILE, INCIDENTS_FILE

lock = asyncio.Lock()
pending_lock = asyncio.Lock()

async def read_local_file(file_path: str) -> List[dict]:
    if not os.path.exists(file_path):
        return []
    async with lock:
        loop = asyncio.get_event_loop()
        try:
            content = await loop.run_in_executor(None, lambda: open(file_path, "r", encoding="utf-8").read())
            return json.loads(content) if content else []
        except (IOError, json.JSONDecodeError):
            return []

async def write_local_file(file_path: str, data: List[dict]):
    async with lock:
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(
            None,
            lambda: open(file_path, "w", encoding="utf-8").write(json.dumps(data, indent=2, ensure_ascii=False)),
        )

# Funciones específicas para cada archivo
read_services_local = lambda: read_local_file(SERVICES_FILE)
write_services_local = lambda services: write_local_file(SERVICES_FILE, services)
read_incidents_local = lambda: read_local_file(INCIDENTS_FILE)
write_incidents_local = lambda incidents: write_local_file(INCIDENTS_FILE, incidents)

async def append_pending(record: dict):
    async with pending_lock:
        data = await read_local_file(PENDING_FILE)
        data.append(record)
        await write_local_file(PENDING_FILE, data)

async def pop_pending_all() -> List[dict]:
    async with pending_lock:
        if not os.path.exists(PENDING_FILE):
            return []
        return await read_local_file(PENDING_FILE)

async def clear_pending_file():
    async with pending_lock:
        if os.path.exists(PENDING_FILE):
            os.remove(PENDING_FILE)