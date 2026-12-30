from __future__ import annotations

import os
import re
import time
from typing import Any

from src.ai import analyze_property_text, inspect_property_images
from src.db import RadarDB, approx_group_key
from src.filters import hard_filter
from src.telegram_notifier import send_telegram_report


def parse_realty_keys(raw: str | None) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[,\s;]+", raw.strip())
    return [p.strip() for p in parts if p.strip()]


def fetch_listings_from_realty(keys: list[str], db: RadarDB, max_fichas: int) -> list[dict[str, Any]]:
    """
    Placeholder de integración con RealtyAPI respetando cuarentena de claves en SQLite.
    Si tu módulo src/realty.py ya existe, conecta aquí su llamada y usa db.quarantine_key / db.mark_key_ok.
    """
    usable_keys = [k for k in keys if db.is_key_available(k)]
    if not usable_keys:
        return []

    try:
        from src import realty  # type: ignore

        if hasattr(realty, "fetch_properties"):
            return realty.fetch_properties(keys=usable_keys, db=db, limit=max_fichas)
    except ImportError:
        pass

    # Si no hay cliente realty configurado en el repo, devuelve lista vacía sin romper el pipeline.
    return []


def run() -> None:
    t0 = time.monotonic()
    time_budget = float(os.getenv("TIME_BUDGET_SECONDS", "240"))
    max_fichas = int(os.getenv("MAX_FICHAS", "20"))
    max_pendientes = int(os.getenv("MAX_PENDIENTES", "15"))

    db = RadarDB(os.getenv("RADAR_DB_PATH", "data/estado.db"))

    metrics = {
        "fetched": 0,
        "deduped": 0,
        "hard_filtered": 0,
        "ai_scored": 0,
        "vision_checked": 0,
        "notified": 0,
    }

    candidates: list[dict[str, Any]] = []
    confirm_list: list[dict[str, Any]] = []
    seen_groups_in_run: set[str] = set()
    truncated_by_budget = False

    try:
        keys = parse_realty_keys(os.getenv("REALTY_KEYS"))
        fetched = fetch_listings_from_realty(keys, db, max_fichas)
        metrics["fetched"] = len(fetched)

        # Incluir reintentables previos (missing_data / pending_ai) respetando límite
        retries = db.get_retryable_properties(("missing_data", "pending_ai"), max_pendientes)
        batch: list[dict[str, Any]] = list(fetched)
        existing_ids = {str(p.get("id") or p.get("propertyCode") or "") for p in batch}
        for r in retries:
            rid = str(r.get("id") or "")
            if rid and rid not in existing_ids:
                batch.append(r)
                existing_ids.add(rid)

        for prop in batch:
            if (time.monotonic() - t0) >= time_budget:
                truncated_by_budget = True
                break

            prop_id = str(prop.get("id") or prop.get("propertyCode") or "").strip()
            if not prop_id:
                continue

            group_key = approx_group_key(prop)
            if group_key in seen_groups_in_run or db.is_group_already_notified(group_key):
                db.upsert_property(prop_id, prop, status="rejected_hard", reason="duplicado aproximado")
                continue
            seen_groups_in_run.add(group_key)
            metrics["deduped"] += 1

            status, reason = hard_filter(prop)
            if status == "rejected_hard":
                db.upsert_property(prop_id, prop, status="rejected_hard", reason=reason)
                continue
            if status == "missing_data":
                db.upsert_property(
                    prop_id,
                    prop,
                    status="missing_data",
                    reason=reason,
                    retry_after_seconds=43200.0,
                    increment_attempts=True,
                )
                confirm_list.append({"id": prop_id, "title": prop.get("title"), "url": prop.get("url"), "reason": reason})
                continue
            metrics["hard_filtered"] += 1

            if (time.monotonic() - t0) >= time_budget:
                truncated_by_budget = True
                db.upsert_property(prop_id, prop, status="pending_ai", reason="presupuesto de tiempo")
                break

            ai_res = analyze_property_text(prop)
            metrics["ai_scored"] += 1

            if ai_res["decision"] == "reject":
                db.upsert_property(prop_id, prop, status="rejected_ai", reason=ai_res["notes"])
                continue

            if (time.monotonic() - t0) >= time_budget:
                truncated_by_budget = True
                db.upsert_property(prop_id, prop, status="pending_ai", reason="presupuesto de tiempo")
                break

            vision_ok, vision_reason = inspect_property_images(prop, db)
            metrics["vision_checked"] += 1

            if not vision_ok:
                db.upsert_property(prop_id, prop, status="rejected_vision", reason=vision_reason)
                continue

            db.upsert_property(prop_id, prop, status="notified", reason="ok")
            item = dict(prop)
            item["suggested_offer"] = ai_res.get("suggested_offer")
            item["ai_notes"] = ai_res.get("notes")
            candidates.append(item)
            metrics["notified"] += 1

        districts = {
            str(c.get("district") or "").strip().lower()
            for c in candidates
            if c.get("district")
        }
        medians = {d: db.district_median_ppm2(d) for d in districts}

        send_telegram_report(
            candidates=candidates,
            confirm_list=confirm_list,
            district_medians=medians,
            truncated_by_budget=truncated_by_budget,
        )
    finally:
        db.close()

    elapsed = time.monotonic() - t0
    print(
        "RADAR_METRICS "
        f"fetched={metrics['fetched']} "
        f"deduped={metrics['deduped']} "
        f"hard_filtered={metrics['hard_filtered']} "
        f"ai_scored={metrics['ai_scored']} "
        f"vision_checked={metrics['vision_checked']} "
        f"notified={metrics['notified']} "
        f"truncated={int(truncated_by_budget)} "
        f"elapsed_s={elapsed:.1f}"
    )


if __name__ == "__main__":
    run()
