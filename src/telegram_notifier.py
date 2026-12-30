from __future__ import annotations

import html
import os
import re
from typing import Any

import httpx


def _esc(val: Any) -> str:
    if isinstance(val, list):
        txt = "; ".join(str(x) for x in val)
    elif val is None:
        txt = "no consta"
    else:
        txt = str(val)
    return html.escape(txt)


def _strip_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)


def _fmt_num(val: Any, decimales: int = 0) -> str:
    if val is None or val == "":
        return "?"
    try:
        n = float(val)
    except (TypeError, ValueError):
        return _esc(val)
    if decimales == 0 and n.is_integer():
        return f"{int(n):,}".replace(",", ".")
    fmt = f"{n:,.{decimales}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return fmt


def _fmt_planta(val: Any) -> str:
    if val is None or val == "":
        return "pl. ?"
    try:
        n = float(val)
    except (TypeError, ValueError):
        return f"pl. {_esc(val)}"
    if n == 0:
        return "bajo"
    if n < 0:
        return f"sót. {int(n)}" if n.is_integer() else f"sót. {n}"
    return f"{int(n)}ª pl." if n.is_integer() else f"pl. {n}"


def _badge_score(score: Any) -> str:
    try:
        s = float(score)
    except (TypeError, ValueError):
        return "▫️"
    if s >= 85:
        return "🟢"
    if s >= 75:
        return "🟡"
    return "🟠"


def _formatear_tarjeta_tg(p: dict[str, Any], idx: int | None = None) -> str:
    prefix = f"{idx}. " if idx is not None else ""
    badge = _badge_score(p.get("puntuacion"))
    url = (p.get("url") or "").strip()
    titulo = _esc(p.get("titulo") or "Inmueble")
    cabecera = f'<a href="{html.escape(url)}">{titulo}</a>' if url else f"<b>{titulo}</b>"

    score_txt = f"<code>{_fmt_num(p.get('puntuacion'))}/100</code>" if p.get("puntuacion") is not None else ""
    modelo = f" · <i>{_esc(p.get('_modelo'))}</i>" if p.get("_modelo") else ""

    precio_str = f"<b>{_fmt_num(p.get('precio'))} €</b>" if p.get("precio") is not None else "precio ?"
    m2_str = f"{_fmt_num(p.get('m2'), 1).replace(',0', '')} m²" if p.get("m2") is not None else "m² ?"
    hab_str = f"{_fmt_num(p.get('habitaciones'))} hab." if p.get("habitaciones") is not None else "hab. ?"
    planta_str = _fmt_planta(p.get("planta"))

    parking = p.get("parking")
    if parking is True:
        pk_str = "🅿️ sí"
    elif parking is False:
        pk_str = "🚫 sin pk"
    else:
        pk_str = "🅿️ ?"

    lineas = [
        f"{badge} {prefix}{cabecera} {score_txt}{modelo}",
        f"💶 {precio_str} · 📐 {m2_str} · 🛏 {hab_str} · 🏢 {planta_str} · {pk_str}",
    ]

    resumen = (p.get("resumen") or "").strip()
    if resumen:
        lineas.append(f"📝 {_esc(resumen)}")

    detalles: list[str] = []
    if p.get("valoracionPrecio"):
        detalles.append(f"📊 <b>Precio:</b> {_esc(p.get('valoracionPrecio'))}")
    if p.get("estadoYReforma"):
        detalles.append(f"🔨 <b>Estado:</b> {_esc(p.get('estadoYReforma'))}")
    if p.get("gastos"):
        detalles.append(f"🧾 <b>Gastos:</b> {_esc(p.get('gastos'))}")
    if p.get("ofertaSugerida"):
        detalles.append(f"🎯 <b>Oferta:</b> <code>{_esc(p.get('ofertaSugerida'))}</code>")
    if p.get("riesgos"):
        detalles.append(f"⚠️ <b>Riesgos:</b> {_esc(p.get('riesgos'))}")

    if detalles:
        lineas.extend(detalles)

    return "\n".join(lineas)


def _construir_cabecera(
    resumen_html: str,
    aptos_count: int,
    dudosos_count: int,
    errores_count: int,
) -> str:
    plano = _strip_tags(resumen_html)

    def _extraer(patron: str) -> str | None:
        m = re.search(patron, plano)
        return m.group(1).strip() if m else None

    revisados = _extraer(r"Revisados OK:\s*([^·]+)")
    cola = _extraer(r"En cola:\s*([^·]+)")
    pendientes = _extraer(r"Pendientes IA:\s*([^·]+)")
    vistos = _extraer(r"Vistos:\s*([^·]+)")
    claves = _extraer(r"Claves Realty vivas:\s*([^·]+)")
    modelos = _extraer(r"Modelos:\s*([^·]+)")
    mediana = _extraer(r"Mediana:\s*([^\n]+)")

    lineas = [
        "🏠 <b>RADAR IDEALISTA MADRID</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"✅ <b>Aptos:</b> {aptos_count}  ·  🤔 <b>Dudosos:</b> {dudosos_count}  ·  ⚠️ <b>Errores:</b> {errores_count}",
    ]
    if revisados or vistos:
        lineas.append(f"🔎 Revisados: <code>{html.escape(revisados or '?')}</code> · 📚 Vistos: <code>{html.escape(vistos or '?')}</code>")
    if cola or pendientes:
        lineas.append(f"📥 Cola: <code>{html.escape(cola or '?')}</code> · ⏳ Pend. IA: <code>{html.escape(pendientes or '?')}</code>")
    if mediana or claves:
        med_txt = f"📏 Mediana: <code>{html.escape(mediana)}</code>" if mediana else ""
        clv_txt = f"🔑 Realty: <code>{html.escape(claves)}</code>" if claves else ""
        sep = " · " if (med_txt and clv_txt) else ""
        lineas.append(f"{med_txt}{sep}{clv_txt}")
    if modelos and modelos.lower() != "ninguno":
        lineas.append(f"🤖 Modelos: <i>{html.escape(modelos)}</i>")

    return "\n".join(lineas)


def _trocear_bloques(bloques: list[str], limite: int = 3800) -> list[str]:
    partes: list[str] = []
    actual = ""
    for bloque in bloques:
        if len(bloque) > limite:
            if actual:
                partes.append(actual)
                actual = ""
            for i in range(0, len(bloque), limite):
                partes.append(bloque[i : i + limite])
            continue

        candidato = f"{actual}\n\n{bloque}" if actual else bloque
        if len(candidato) <= limite:
            actual = candidato
        else:
            partes.append(actual)
            actual = bloque
    if actual:
        partes.append(actual)
    return partes


def enviar_informe_telegram(
    resumen_html: str,
    aptos: list[dict[str, Any]],
    dudosos: list[dict[str, Any]],
    errores: list[str],
) -> None:
    token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        print("Telegram no configurado (falta TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID).")
        return

    cabecera = _construir_cabecera(resumen_html, len(aptos), len(dudosos), len(errores))
    bloques: list[str] = [cabecera]

    if aptos:
        bloques.append("🌟 <b>CANDIDATOS APTOS</b>")
        for i, p in enumerate(aptos, start=1):
            bloques.append(_formatear_tarjeta_tg(p, idx=i))
    else:
        bloques.append("📭 <i>Hoy no hay pisos nuevos que cumplan todo.</i>")

    if dudosos:
        bloques.append("🤔 <b>POR CONFIRMAR</b>")
        for i, p in enumerate(dudosos[:10], start=1):
            bloques.append(_formatear_tarjeta_tg(p, idx=i))

    if errores:
        err_lineas = [f"• <code>{_esc(e[:180])}</code>" for e in errores[:8]]
        if len(errores) > 8:
            err_lineas.append(f"<i>… y {len(errores) - 8} incidencias más.</i>")
        bloques.append("🚨 <b>INCIDENCIAS</b>\n" + "\n".join(err_lineas))

    mensajes = _trocear_bloques(bloques)
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"

    with httpx.Client(timeout=20.0) as client:
        for idx_msg, msg in enumerate(mensajes):
            resp = client.post(
                api_url,
                json={
                    "chat_id": chat_id,
                    "text": msg,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": idx_msg > 0,
                },
            )
            if resp.status_code != 200:
                # Reintento sin HTML si algún carácter rompe el parser de Telegram
                plano_fallback = _strip_tags(msg)
                resp_fb = client.post(
                    api_url,
                    json={
                        "chat_id": chat_id,
                        "text": plano_fallback,
                        "disable_web_page_preview": True,
                    },
                )
                if resp_fb.status_code != 200:
                    raise RuntimeError(f"Telegram API {resp.status_code}: {resp.text[:200]}")
