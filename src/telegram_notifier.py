from __future__ import annotations

import os
from typing import Any

import httpx


def send_telegram_report(
    candidates: list[dict[str, Any]],
    confirm_list: list[dict[str, Any]],
    district_medians: dict[str, float | None],
    truncated_by_budget: bool = False,
) -> bool:
    """
    Envía el informe a Telegram solo si hay candidatos o pendientes por confirmar.
    """
    if not candidates and not confirm_list:
        return False

    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return False

    lines: list[str] = ["<b>Radar Idealista — Candidatos</b>", ""]

    for item in candidates:
        title = _esc(str(item.get("title") or "Piso"))
        url = str(item.get("url") or "").strip()
        price = item.get("price")
        size = item.get("size")
        district = str(item.get("district") or "").strip()
        offer = item.get("suggested_offer")

        header = f'<a href="{_esc(url)}">{title}</a>' if url else f"<b>{title}</b>"
        ppm2_str = ""
        meta_parts: list[str] = []
        if price:
            meta_parts.append(f"{int(float(price)):,} €".replace(",", "."))
        if size:
            meta_parts.append(f"{float(size):.0f} m²")
        if price and size and float(size) > 0:
            ppm2 = float(price) / float(size)
            meta_parts.append(f"{ppm2:,.0f} €/m²".replace(",", "."))
            med = district_medians.get(district.lower())
            if med and med > 0:
                diff_pct = ((ppm2 - med) / med) * 100.0
                sign = "+" if diff_pct >= 0 else ""
                ppm2_str = f" (mediana {_esc(district)}: {sign}{diff_pct:.0f}%)"

        lines.append(f"• {header}")
        if meta_parts:
            lines.append(f"  {' · '.join(meta_parts)}{ppm2_str}")
        if offer and price and float(price) > 0:
            drop_pct = (1.0 - (float(offer) / float(price))) * 100.0
            lines.append(
                f"  Oferta sugerida: {int(offer):,} € (-{drop_pct:.1f}%)".replace(",", ".")
            )
        notes = str(item.get("ai_notes") or "").strip()
        if notes:
            lines.append(f"  {_esc(notes)}")
        lines.append("")

    if confirm_list:
        lines.append("<b>Por confirmar</b>")
        for item in confirm_list[:10]:
            title = _esc(str(item.get("title") or item.get("id") or "Ficha"))
            reason = _esc(str(item.get("reason") or "pendiente"))
            url = str(item.get("url") or "").strip()
            if url:
                lines.append(f'• <a href="{_esc(url)}">{title}</a> — {reason}')
            else:
                lines.append(f"• {title} — {reason}")
        lines.append("")

    if truncated_by_budget:
        lines.append("<i>Corte por presupuesto de tiempo; el resto queda en cola.</i>")

    message = "\n".join(lines).strip()
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"

    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            api_url,
            json={
                "chat_id": chat_id,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )
        resp.raise_for_status()
    return True


def _esc(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
