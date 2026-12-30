from __future__ import annotations

import os
import sys
import time
from typing import Any

import httpx

from .db import RadarDB, approx_group_key
from .realty import fetch_properties


def _parse_keys(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [p.strip() for p in raw.replace("\n", ",").split(",") if p and p.strip()]


def _env_int(name: str, default: int) -> int:
    val = (os.getenv(name) or "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


def _send_telegram(text: str) -> bool:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return False
    try:
        resp = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text[:4000],
                "disable_web_page_preview": True,
            },
            timeout=15.0,
        )
        return resp.status_code == 200
    except httpx.HTTPError as exc:
        print(f"TELEGRAM_WARN error={exc}", file=sys.stderr, flush=True)
        return False


def _format_msg(item: dict[str, Any]) -> str:
    title = str(item.get("title") or "Inmueble").strip()
    price = item.get("price")
    size = item.get("size")
    district = str(item.get("district") or "").strip()
    neighborhood = str(item.get("neighborhood") or "").strip()
    url = str(item.get("url") or "").strip()

    loc = " / ".join(p for p in (district, neighborhood) if p) or "Madrid"
    lines = [
        f"Nuevo inmueble: {title}",
        f"Zona: {loc}",
        f"Precio: {price if price is not None else 'N/D'} EUR | Superficie: {size if size is not None else 'N/D'} m2",
    ]
    if url:
        lines.append(url)
    return "\n".join(lines)


def main() -> int:
    started = time.monotonic()
    max_fichas = _env_int("MAX_FICHAS", 20)
    max_pendientes = _env_int("MAX_PENDIENTES", 15)
    time_budget = _env_int("TIME_BUDGET_SECONDS", 240)

    db_path = (os.getenv("RADAR_DB_PATH") or "data/estado.db").strip()
    db = RadarDB(db_path)

    fetched = 0
    saved = 0
    alerts = 0
    error_msg = ""

    try:
        keys = _parse_keys(os.getenv("REALTY_KEYS"))
        if not keys:
            error_msg = "missing_realty_keys"
            print("RADAR_WARN sin REALTY_KEYS configuradas.", flush=True)
            return 0

        items = fetch_properties(keys=keys, db=db, limit=max_fichas)
        fetched = len(items)
        print(f"RADAR_FETCHED count={fetched}", flush=True)

        remaining_pending = max_pendientes
        for item in items:
            if (time.monotonic() - started) >= time_budget or remaining_pending <= 0:
                break

            prop_id = str(item.get("id") or item.get("propertyCode") or "").strip()
            if not prop_id:
                continue

            existing = db.get_property(prop_id)
            group_key = approx_group_key(item)
            already_notified = (existing is not None and existing["status"] == "notified") or (
                db.is_group_already_notified(group_key)
            )

            db.upsert_property(prop_id=prop_id, prop=item, status="seen", reason="fetched")
            saved += 1
            remaining_pending -= 1

            if not already_notified and _send_telegram(_format_msg(item)):
                db.upsert_property(prop_id=prop_id, prop=item, status="notified", reason="telegram_ok")
                alerts += 1

        return 0
    except Exception as exc:
        error_msg = type(exc).__name__
        print(f"RADAR_ERROR {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        db.close()
        elapsed = round(time.monotonic() - started, 2)
        print(
            f"RADAR_METRICS fetched={fetched} saved={saved} alerts={alerts} "
            f"elapsed_s={elapsed} error={error_msg or 'none'}",
            flush=True,
        )


if __name__ == "__main__":
    sys.exit(main())
