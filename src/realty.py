from __future__ import annotations

import os
import time
from typing import Any

import httpx

from src.db import RadarDB


def fetch_properties(
    keys: list[str],
    db: RadarDB | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """
    Consulta RealtyAPI rotando entre claves disponibles (no en cuarentena).
    Ajusta URL, headers y payload a tu contrato exacto de RealtyAPI.
    """
    endpoint = (os.getenv("REALTY_API_URL") or "").strip()
    if not endpoint or not keys:
        return []

    usable_keys = [k for k in keys if (db is None or db.is_key_available(k))]
    if not usable_keys:
        return []

    last_error: str | None = None

    with httpx.Client(timeout=25.0) as client:
        for key in usable_keys:
            try:
                # Ejemplo de cabecera/parámetro: adapta a tu src/realty.py actual
                resp = client.get(
                    endpoint,
                    headers={"X-RapidAPI-Key": key},
                    params={"limit": limit},
                )

                if resp.status_code == 200:
                    if db is not None:
                        db.mark_key_ok(key)
                    data = resp.json()
                    if isinstance(data, list):
                        return data[:limit]
                    if isinstance(data, dict):
                        items = data.get("items") or data.get("elementList") or data.get("results") or []
                        if isinstance(items, list):
                            return items[:limit]
                    return []

                if resp.status_code in (401, 403):
                    last_error = f"HTTP {resp.status_code}"
                    if db is not None:
                        db.quarantine_key(key, reason=last_error, cooldown_seconds=86400.0)
                    continue

                if resp.status_code == 429:
                    last_error = "HTTP 429 rate limit/quota"
                    if db is not None:
                        db.quarantine_key(key, reason=last_error, cooldown_seconds=21600.0)
                    continue

                if resp.status_code >= 500:
                    last_error = f"HTTP {resp.status_code} server error"
                    if db is not None:
                        db.quarantine_key(key, reason=last_error, cooldown_seconds=1800.0)
                    continue

                last_error = f"HTTP {resp.status_code}"

            except httpx.TimeoutException:
                last_error = "timeout"
                if db is not None:
                    db.quarantine_key(key, reason=last_error, cooldown_seconds=900.0)
            except Exception as exc:
                last_error = f"error: {type(exc).__name__}"
                if db is not None:
                    db.quarantine_key(key, reason=last_error, cooldown_seconds=900.0)

    if last_error:
        print(f"REALTY_WARN all_keys_failed last_error={last_error} ts={int(time.time())}")
    return []
