from __future__ import annotations

import os
from typing import Any

import httpx

MAX_TELEGRAM_CHARS = 3900
MAX_TITLE_CHARS = 140
MAX_NOTES_CHARS = 400
MAX_REASON_CHARS = 200


def send_telegram_report(
    candidates: list[dict[str, Any]],
    confirm_list: list[dict[str, Any]],
    district_medians: dict[str, float | None],
    truncated_by_budget: bool = False,
) -> bool:
    """
    Envía el informe a Telegram solo si hay candidatos buenos (los dudosos acompañan al informe).
    """
    # Solo se envía el informe si hay candidatos buenos; los dudosos nunca van solos.
    if not candidates:
        return False

    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return False

    medians_norm = {
        str(k).strip().lower(): v
        for k, v in (district_medians or {}).items()
        if v is not None
    }

    lines: list[str] = ["<b>Radar Idealista — Candidatos</b>", ""]

    for item in candidates:
        title = _esc(str(item.get("title") or "Piso")[:MAX_TITLE_CHARS])
        url = _safe_url(item.get("url"))
        district = str(item.get("district") or "").strip()
        neighborhood = str(item.get("neighborhood") or "").strip()
        zone = f"{district} / {neighborhood}" if district and neighborhood else (district or neighborhood)

        price_num = _to_float(item.get("price"))
        size_num = _to_float(item.get("size"))
        offer_num = _to_float(item.get("suggested_offer"))
        rooms = item.get("rooms")
        floor = item.get("floor")

        header = f'<a href="{_esc(url)}">{title}</a>' if url else f"<b>{title}</b>"
        lines.append(f"• {header}")

        if zone:
            lines.append(f"  Zona: {_esc(zone)}")

        meta_parts: list[str] = []
        ppm2_str = ""
        if price_num and price_num > 0:
            meta_parts.append(f"{int(round(price_num)):,} €".replace(",", "."))
        if size_num and size_num > 0:
            meta_parts.append(f"{size_num:.0f} m²")
        if price_num and size_num and price_num > 0 and size_num > 0:
            ppm2 = price_num / size_num
            meta_parts.append(f"{ppm2:,.0f} €/m²".replace(",", "."))
            med = medians_norm.get(district.lower())
            if med and med > 0:
                diff_pct = ((ppm2 - med) / med) * 100.0
                sign = "+" if diff_pct >= 0 else ""
                ppm2_str = f" (mediana {_esc(district)}: {sign}{diff_pct:.0f}%)"

        if rooms not in (None, ""):
            meta_parts.append(f"{_esc(str(rooms))} hab.")
        if floor not in (None, ""):
            meta_parts.append(f"planta {_esc(str(floor))}")

        if meta_parts:
            lines.append(f"  {' · '.join(meta_parts)}{ppm2_str}")

        faltan = _missing_fields_summary(item)
        if faltan:
            lines.append(f"  ⚠️ Datos incompletos: {_esc(faltan)}")

        if offer_num and price_num and price_num > 0 and offer_num < price_num:
            drop_pct = (1.0 - (offer_num / price_num)) * 100.0
            lines.append(
                f"  Oferta sugerida: {int(round(offer_num)):,} € (-{drop_pct:.1f}%)".replace(",", ".")
            )

        notes = str(item.get("ai_notes") or "").strip()
        if notes:
            lines.append(f"  {_esc(notes[:MAX_NOTES_CHARS])}")
        lines.append("")

    if confirm_list:
        lines.append("<b>Por confirmar / Dudosos</b>")
        for item in confirm_list[:10]:
            title = _esc(str(item.get("title") or item.get("id") or "Ficha")[:MAX_TITLE_CHARS])
            reason = _esc(str(item.get("reason") or "pendiente")[:MAX_REASON_CHARS])
            url = _safe_url(item.get("url"))
            if url:
                lines.append(f'• <a href="{_esc(url)}">{title}</a> — {reason}')
            else:
                lines.append(f"• {title} — {reason}")
        lines.append("")

    if truncated_by_budget:
        lines.append("<i>Corte por presupuesto de tiempo; el resto queda en cola.</i>")

    chunks = _split_message(lines, MAX_TELEGRAM_CHARS)
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"

    with httpx.Client(timeout=15.0) as client:
        for chunk in chunks:
            resp = client.post(
                api_url,
                json={
                    "chat_id": chat_id,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            resp.raise_for_status()
    return True


def _missing_fields_summary(item: dict[str, Any]) -> str:
    missing: list[str] = []
    if item.get("rooms") in (None, ""):
        missing.append("hab.")
    if item.get("floor") in (None, ""):
        missing.append("planta")
    if not str(item.get("description") or "").strip():
        missing.append("descripción")
    photos = item.get("photos")
    if not isinstance(photos, list) or len(photos) == 0:
        missing.append("fotos")
    return ", ".join(missing)


def _split_message(lines: list[str], limit: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for raw_line in lines:
        # Última barrera: ninguna línea puede superar el límite de Telegram por sí sola.
        line = raw_line[:limit]
        add_len = len(line) + (1 if current else 0)
        if current and current_len + add_len > limit:
            chunks.append("\n".join(current).strip())
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += add_len

    if current:
        text = "\n".join(current).strip()
        if text:
            chunks.append(text)
    return chunks


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _safe_url(val: Any) -> str:
    url = str(val or "").strip()
    if url.startswith(("https://", "http://")):
        return url
    return ""


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
