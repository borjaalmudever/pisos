from __future__ import annotations

import os
import sys
import time
from typing import Any

import httpx

from .ai import analyze_property_text, inspect_property_images
from .db import RadarDB, approx_group_key
from .filters import hard_filter
from .realty import fetch_properties
from .telegram_notifier import send_telegram_report

RETRY_COOLDOWN_SECONDS = 3600.0
MAX_AI_ATTEMPTS = 5
MISSING_DATA_RETRY_SECONDS = 21600.0
MAX_CONFIRM_IN_REPORT = 10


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


def _process_item(
    item: dict[str, Any],
    db: RadarDB,
    http: httpx.Client,
    candidates: list[dict[str, Any]],
    confirm_list: list[dict[str, Any]],
) -> tuple[str, bool]:
    """
    Evalúa un inmueble por el embudo completo:
      1. Comprueba si ya fue notificado (por ID o group_key).
      2. Aplica hard_filter.
      3. Inspecciona imágenes en caché visual.
      4. Evalúa texto con IA (Gemini / Claude / heurística).
    Devuelve (status_final, es_nuevo_para_notificar).
    """
    prop_id = str(item.get("id") or item.get("propertyCode") or "").strip()
    if not prop_id:
        return "skipped", False

    existing = db.get_property(prop_id)
    group_key = approx_group_key(item)
    already_notified = (existing is not None and existing["status"] == "notified") or (
        db.is_group_already_notified(group_key)
    )
    if already_notified:
        # Nunca degradar 'notified' ni re-notificar duplicados del mismo grupo
        if existing is None:
            db.upsert_property(
                prop_id=prop_id,
                prop=item,
                status="duplicate_notified",
                reason=f"grupo ya notificado ({group_key})",
            )
        return "already_notified", False

    filter_status, filter_reason = hard_filter(item)
    if filter_status == "rejected_hard":
        db.upsert_property(
            prop_id=prop_id,
            prop=item,
            status="rejected_hard",
            reason=filter_reason,
            preserve_statuses=("notified",),
        )
        return "rejected_hard", False

    if filter_status == "missing_data":
        attempts = int(item.get("_attempts") or (existing["attempts"] if existing else 0)) + 1
        db.upsert_property(
            prop_id=prop_id,
            prop=item,
            status="missing_data",
            reason=filter_reason,
            retry_after_seconds=MISSING_DATA_RETRY_SECONDS if attempts < MAX_AI_ATTEMPTS else 0.0,
            increment_attempts=True,
            preserve_statuses=("notified",),
        )
        confirm_list.append({**item, "reason": filter_reason})
        return "missing_data", False

    img_ok, img_reason = inspect_property_images(item, db=db, client=http)
    if not img_ok:
        db.upsert_property(
            prop_id=prop_id,
            prop=item,
            status="rejected_vision",
            reason=img_reason,
            preserve_statuses=("notified",),
        )
        return "rejected_vision", False

    ai_result = analyze_property_text(item, client=http)
    decision = ai_result.get("decision", "pending")
    notes = str(ai_result.get("notes") or "").strip()
    suggested_offer = ai_result.get("suggested_offer")

    if decision == "reject":
        db.upsert_property(
            prop_id=prop_id,
            prop=item,
            status="rejected_ai",
            reason=notes or "descartado por IA",
            increment_attempts=True,
            preserve_statuses=("notified",),
        )
        return "rejected_ai", False

    if decision == "pending":
        attempts = int(item.get("_attempts") or (existing["attempts"] if existing else 0)) + 1
        retry_after = RETRY_COOLDOWN_SECONDS if attempts < MAX_AI_ATTEMPTS else 0.0
        db.upsert_property(
            prop_id=prop_id,
            prop=item,
            status="pending_ai",
            reason=notes or "pendiente de IA",
            retry_after_seconds=retry_after,
            increment_attempts=True,
            preserve_statuses=("notified",),
        )
        if attempts >= MAX_AI_ATTEMPTS:
            confirm_list.append({**item, "reason": notes or "IA agotó reintentos"})
        return "pending_ai", False

    # Candidato aceptado: marcar como 'candidate' hasta confirmar envío Telegram
    enriched = {
        **item,
        "suggested_offer": suggested_offer,
        "ai_notes": notes,
    }
    db.upsert_property(
        prop_id=prop_id,
        prop=enriched,
        status="candidate",
        reason=notes or "aceptado",
        increment_attempts=True,
        preserve_statuses=("notified",),
    )
    candidates.append(enriched)
    return "candidate", True


def main() -> int:
    started = time.monotonic()
    max_fichas = _env_int("MAX_FICHAS", 20)
    max_pendientes = _env_int("MAX_PENDIENTES", 15)
    time_budget = _env_int("TIME_BUDGET_SECONDS", 240)

    db_path = (os.getenv("RADAR_DB_PATH") or "data/estado.db").strip()
    db = RadarDB(db_path)

    fetched = 0
    retried = 0
    rejected = 0
    pending = 0
    alerts = 0
    queued = 0
    truncated = False
    error_msg = ""

    try:
        keys = _parse_keys(os.getenv("REALTY_KEYS"))
        if not keys:
            error_msg = "missing_realty_keys"
            print("RADAR_WARN sin REALTY_KEYS configuradas.", flush=True)
            return 0

        items: list[dict[str, Any]] = []
        try:
            items = fetch_properties(keys=keys, db=db, limit=max_fichas)
        except RuntimeError as exc:
            # Aunque RealtyAPI falle, aún podemos reintentar pendientes y enviar el informe.
            error_msg = f"fetch:{type(exc).__name__}"
            print(f"REALTY_WARN {exc}", file=sys.stderr, flush=True)
        fetched = len(items)
        print(f"RADAR_FETCHED count={fetched}", flush=True)

        candidates: list[dict[str, Any]] = []
        confirm_list: list[dict[str, Any]] = []
        processed_ids: set[str] = set()

        with httpx.Client(timeout=20.0, follow_redirects=True) as http:
            # 1) Procesar novedades traídas de RealtyAPI
            for item in items:
                if (time.monotonic() - started) >= time_budget:
                    truncated = True
                    break
                prop_id = str(item.get("id") or item.get("propertyCode") or "").strip()
                if not prop_id or prop_id in processed_ids:
                    continue
                processed_ids.add(prop_id)

                outcome, _ = _process_item(item, db, http, candidates, confirm_list)
                if outcome.startswith("rejected"):
                    rejected += 1
                elif outcome in ("pending_ai", "missing_data"):
                    pending += 1

            # 2) Reintentar pendientes de IA / datos incompletos
            retry_items = db.get_retryable_properties(
                statuses=("pending_ai", "missing_data"),
                limit=max_pendientes,
                max_attempts=MAX_AI_ATTEMPTS,
            )
            for item in retry_items:
                if (time.monotonic() - started) >= time_budget:
                    truncated = True
                    break
                prop_id = str(item.get("id") or item.get("propertyCode") or "").strip()
                if not prop_id or prop_id in processed_ids:
                    continue
                if int(item.get("_attempts") or 0) >= MAX_AI_ATTEMPTS:
                    continue
                processed_ids.add(prop_id)
                retried += 1

                outcome, _ = _process_item(item, db, http, candidates, confirm_list)
                if outcome.startswith("rejected"):
                    rejected += 1
                elif outcome in ("pending_ai", "missing_data"):
                    pending += 1

        # 3) Fusionar dudosos acumulados (FIFO, TTL 7d) con los de esta ejecución
        def _pid(entry: dict[str, Any]) -> str:
            return str(entry.get("id") or entry.get("propertyCode") or "").strip()

        candidate_ids = {_pid(c) for c in candidates if _pid(c)}
        confirm_by_id: dict[str, dict[str, Any]] = {}
        for item in (*db.get_queued_confirmations(limit=MAX_CONFIRM_IN_REPORT), *confirm_list):
            pid = _pid(item)
            if not pid or pid in candidate_ids or pid in confirm_by_id:
                continue
            confirm_by_id[pid] = item
        confirm_to_send = list(confirm_by_id.values())[:MAX_CONFIRM_IN_REPORT]
        sent_confirm_ids = {_pid(item) for item in confirm_to_send if _pid(item)}

        # 4) Enviar informe único por Telegram solo si hay candidatos buenos
        sent = False
        if candidates:
            districts = {
                str(p.get("district") or "").strip()
                for p in (*candidates, *confirm_to_send)
                if str(p.get("district") or "").strip()
            }
            medians = {d: db.district_median_ppm2(d) for d in districts}
            try:
                sent = send_telegram_report(
                    candidates=candidates,
                    confirm_list=confirm_to_send,
                    district_medians=medians,
                    truncated_by_budget=truncated,
                )
            except Exception as exc:
                sent = False
                tag = f"telegram:{type(exc).__name__}"
                error_msg = f"{error_msg},{tag}" if error_msg else tag
                print(f"TELEGRAM_WARN error={exc}", file=sys.stderr, flush=True)

            if sent:
                for cand in candidates:
                    cid = _pid(cand)
                    if cid:
                        db.upsert_property(
                            prop_id=cid,
                            prop=cand,
                            status="notified",
                            reason="telegram_ok",
                        )
                        alerts += 1
                # También retirar de la cola los que ahora son candidatos notificados
                db.delete_queued_confirmations(sent_confirm_ids | candidate_ids)

        # Los dudosos no enviados quedan guardados para el siguiente informe (o caducan a los 7d)
        to_enqueue = (
            [item for item in confirm_list if _pid(item) not in sent_confirm_ids]
            if sent
            else confirm_list
        )
        queued = db.queue_confirmations(to_enqueue)

        return 0
    except Exception as exc:
        tag = type(exc).__name__
        error_msg = f"{error_msg},{tag}" if error_msg else tag
        print(f"RADAR_ERROR {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        db.close()
        elapsed = round(time.monotonic() - started, 2)
        print(
            f"RADAR_METRICS fetched={fetched} retried={retried} rejected={rejected} "
            f"pending={pending} alerts={alerts} queued={queued} truncated={int(truncated)} "
            f"elapsed_s={elapsed} error={error_msg or 'none'}",
            flush=True,
        )


if __name__ == "__main__":
    sys.exit(main())
