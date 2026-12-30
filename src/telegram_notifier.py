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


def _formatear_tarjeta_tg(p: dict[str, Any]) -> str:
    parking = p.get("parking")
    pk_txt = "sí" if parking is True else ("no" if parking is False else "no consta")
    modelo = f" · <i>{_esc(p.get('_modelo'))}</i>" if p.get("_modelo") else ""
    url = _esc(p.get("url") or "")
    titulo = _esc(p.get("titulo") or "Inmueble")
    cabecera = f"<a href=\"{url}\">{titulo}</a>" if url else f"<b>{titulo}</b>"

    lineas = [
        f"• {cabecera} ({_esc(p.get('puntuacion'))}/100){modelo}",
        f"  {_esc(p.get('precio'))} € · {_esc(p.get('m2'))} m² · {_esc(p.get('habitaciones'))} hab · pl. {_esc(p.get('planta'))} · pk: {pk_txt}",
    ]
    if p.get("resumen"):
        lineas.append(f"  {_esc(p.get('resumen'))}")
    if p.get("valoracionPrecio"):
        lineas.append(f"  Precio: {_esc(p.get('valoracionPrecio'))}")
    if p.get("ofertaSugerida"):
        lineas.append(f"  Oferta: {_esc(p.get('ofertaSugerida'))}")
    return "\n".join(lineas)


def _trocear_texto(texto: str, limite: int = 3800) -> list[str]:
    if len(texto) <= limite:
        return [texto]
    partes: list[str] = []
    actual = ""
    for bloque in texto.split("\n\n"):
        candidato = f"{actual}\n\n{bloque}" if actual else bloque
        if len(candidato) <= limite:
            actual = candidato
        else:
            if actual:
                partes.append(actual)
            actual = bloque[:limite]
    if actual:
        partes.append(actual)
    return partes


def enviar_informe_telegram(
    resumen_html: str,
    aptos: list[dict[str, Any]],
    dudosos: list[dict[str, Any]],
    errores: list[str],
) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram no configurado (falta TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID).")
        return

    cabecera = _strip_tags(resumen_html).strip()
    bloques: list[str] = [f"<b>{html.escape(cabecera)}</b>"]

    if aptos:
        bloques.append("\n\n".join(_formatear_tarjeta_tg(p) for p in aptos))
    else:
        bloques.append("Hoy no hay pisos nuevos que cumplan todo.")

    if dudosos:
        bloques.append("<b>Por confirmar</b>\n" + "\n\n".join(_formatear_tarjeta_tg(p) for p in dudosos[:10]))

    if errores:
        err_txt = "\n".join(_esc(e) for e in errores[:10])
        bloques.append(f"<b>Incidencias</b>\n{err_txt}")

    texto_completo = "\n\n".join(bloques)
    mensajes = _trocear_texto(texto_completo)

    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    with httpx.Client(timeout=20.0) as client:
        for msg in mensajes:
            resp = client.post(
                api_url,
                json={
                    "chat_id": chat_id,
                    "text": msg,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Telegram API {resp.status_code}: {resp.text[:200]}")