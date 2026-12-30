from __future__ import annotations

import html
import os
import re
from typing import Any
from urllib.parse import urlparse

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


def _url_segura(raw: Any) -> str | None:
    if not raw:
        return None
    u = str(raw).strip()
    parsed = urlparse(u)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return html.escape(u, quote=True)
    return None


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return None
    limpio = re.sub(r"€|m²|m2", "", s, flags=re.I).strip().replace(" ", "")
    if re.match(r"^\d{1,3}(\.\d{3})+(,\d+)?$", limpio):
        norm = limpio.replace(".", "").replace(",", ".")
    else:
        norm = limpio.replace(",", ".")
    try:
        return float(norm)
    except ValueError:
        return None


def _fmt_num(val: Any, decimales: int = 0) -> str:
    n = _to_float(val)
    if n is None:
        return "?"
    if decimales == 0 and n.is_integer():
        return f"{int(n):,}".replace(",", ".")
    fmt = f"{n:,.{decimales}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return fmt.replace(",0", "")


def _fmt_planta(val: Any) -> str:
    n = _to_float(val)
    if n is None:
        return "pl. ?"
    if n == 0:
        return "bajo"
    if n < 0:
        return f"sót. {int(n)}" if n.is_integer() else f"sót. {n}"
    return f"{int(n)}ª pl." if n.is_integer() else f"pl. {n}"


def _badge_score(score: Any) -> str:
    s = _to_float(score)
    if s is None:
        return "▫️"
    if s >= 85:
        return "🟢"
    if s >= 75:
        return "🟡"
    return "🟠"


def _fmt_oferta(precio_raw: Any, oferta_raw: Any) -> str:
    oferta_num = _to_float(oferta_raw)
    if oferta_num is None:
        return _esc(oferta_raw)
    oferta_txt = f"{_fmt_num(oferta_num)} €"
    precio_num = _to_float(precio_raw)
    if precio_num and precio_num > 0 and 0 < oferta_num < precio_num:
        pct = ((precio_num - oferta_num) / precio_num) * 100.0
        if pct >= 1.0:
            return f"{oferta_txt} (-{pct:.1f}%)"
    return oferta_txt


def _es_posible_duplicado(actual: dict[str, Any], previos: list[dict[str, Any]]) -> bool:
    p_act = _to_float(actual.get("precio"))
    m_act = _to_float(actual.get("m2"))
    pl_act = _to_float(actual.get("planta"))
    if not p_act or not m_act:
        return False
    for prev in previos:
        p_prev = _to_float(prev.get("precio"))
        m_prev = _to_float(prev.get("m2"))
        pl_prev = _to_float(prev.get("planta"))
        if not p_prev or not m_prev:
            continue
        misma_planta = pl_act is None or pl_prev is None or pl_act == pl_prev
        if (
            abs(p_act - p_prev) / max(p_act, p_prev) <= 0.05
            and abs(m_act - m_prev) / max(m_act, m_prev) <= 0.08
            and misma_planta
        ):
            return True
    return False


def _recortar(texto: Any, max_chars: int = 220) -> str:
    if texto is None:
        return ""
    limpio = re.sub(r"\s+", " ", str(texto)).strip()
    if len(limpio) <= max_chars:
        return limpio
    return limpio[: max_chars - 1].rstrip() + "…"


def _ubicacion_corta(p: dict[str, Any]) -> str:
    partes = [
        str(p.get(k) or "").strip()
        for k in ("barrio", "distrito")
        if str(p.get(k) or "").strip()
    ]
    unicos: list[str] = []
    for part in partes:
        if part.lower() not in {x.lower() for x in unicos}:
            unicos.append(part)
    return ", ".join(unicos) if unicos else "Madrid"


def _formatear_tarjeta_tg(
    p: dict[str, Any],
    idx: int,
    es_duplicado: bool = False,
    motivo_duda: str | None = None,
) -> str:
    badge = _badge_score(p.get("puntuacion"))
    url_segura = _url_segura(p.get("url"))
    titulo = _esc(_recortar(p.get("titulo") or "Inmueble", 95))
    cabecera = f'<a href="{url_segura}">{titulo}</a>' if url_segura else f"<b>{titulo}</b>"

    precio_num = _to_float(p.get("precio"))
    m2_num = _to_float(p.get("m2"))
    precio_str = f"<b>{_fmt_num(precio_num)} €</b>" if precio_num is not None else "precio ?"
    m2_str = f"{_fmt_num(m2_num, 1)} m²" if m2_num is not None else "m² ?"
    ubicacion = _esc(_ubicacion_corta(p))

    if motivo_duda is not None:
        return "\n".join(
            [
                f"• {cabecera}",
                f"  💶 {precio_str} · 📐 {m2_str} · 📍 {ubicacion} · <i>{_esc(motivo_duda)}</i>",
            ]
        )

    score_num = _to_float(p.get("puntuacion"))
    score_txt = f" <code>{int(score_num)}/100</code>" if score_num is not None else ""
    dup_tag = " <i>(posible duplicado)</i>" if es_duplicado else ""

    pm2_str = ""
    if precio_num and m2_num and m2_num > 0:
        pm2_str = f" ({_fmt_num(precio_num / m2_num)} €/m²)"

    hab_str = f"{_fmt_num(p.get('habitaciones'))} hab." if p.get("habitaciones") is not None else "hab. ?"
    planta_str = _fmt_planta(p.get("planta"))

    parking = p.get("parking")
    if parking is True:
        pk_str = "🅿️ garaje"
    elif parking is False:
        pk_str = "🚫 sin garaje"
    else:
        pk_str = "🅿️ garaje ?"

    cee = (p.get("certificacionEnergetica") or "").strip().upper()
    cee_str = f" · ⚡ {html.escape(cee)}" if cee in {"A", "B", "C", "D"} else ""

    lineas = [
        f"{badge} {idx}. {cabecera}{score_txt}{dup_tag}",
        f"💶 {precio_str}{pm2_str} · 📐 {m2_str} · 📍 {ubicacion} · 🛏 {hab_str} · 🏢 {planta_str} · {pk_str}{cee_str}",
    ]

    resumen = _recortar(p.get("resumen"), 240)
    if resumen:
        lineas.append(f"📝 {_esc(resumen)}")

    if p.get("valoracionPrecio"):
        lineas.append(f"📊 <b>Precio:</b> {_esc(_recortar(p.get('valoracionPrecio'), 130))}")
    if p.get("estadoYReforma"):
        lineas.append(f"🔨 <b>Estado:</b> {_esc(_recortar(p.get('estadoYReforma'), 130))}")
    if p.get("gastos"):
        lineas.append(f"🧾 <b>Gastos:</b> {_esc(_recortar(p.get('gastos'), 100))}")
    if p.get("ofertaSugerida") is not None:
        lineas.append(f"🎯 <b>Oferta orientativa:</b> {_fmt_oferta(precio_num, p.get('ofertaSugerida'))}")
    if p.get("riesgos"):
        lineas.append(f"⚠️ <b>A tener en cuenta:</b> {_esc(_recortar(p.get('riesgos'), 180))}")

    return "\n".join(lineas)


def _motivo_duda(p: dict[str, Any]) -> str:
    if p.get("_motivo_duda"):
        return str(p["_motivo_duda"])
    precio = _to_float(p.get("precio"))
    if precio and precio > 400_000 and p.get("parking") is None:
        return "confirmar garaje (>400k)"
    faltan = [
        etiqueta
        for campo, etiqueta in (
            ("ascensor", "ascensor"),
            ("planta", "planta"),
            ("ocupado", "disponibilidad"),
            ("m2", "metros"),
        )
        if p.get(campo) is None
    ]
    if faltan:
        return "falta " + ", ".join(faltan[:2])
    return "revisar datos"


def _construir_cabecera(
    resumen_texto: str,
    aptos_count: int,
    dudosos_count: int,
) -> str:
    plano = _strip_tags(resumen_texto)
    m_med = re.search(r"Mediana:\s*([^\n·]+)", plano)
    mediana = m_med.group(1).strip() if m_med else None

    lineas = [
        "🏠 <b>TU RADAR DE PISOS · MADRID</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"✅ <b>{aptos_count}</b> candidatos listos  ·  🤔 <b>{dudosos_count}</b> por confirmar",
    ]
    if mediana:
        lineas.append(f"📏 Referencia de zona: <b>{html.escape(mediana)}</b>")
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

    cabecera = _construir_cabecera(resumen_html, len(aptos), len(dudosos))
    bloques: list[str] = [cabecera]

    if aptos:
        bloques.append("🌟 <b>PISOS RECOMENDADOS</b>")
        vistos_en_informe: list[dict[str, Any]] = []
        for i, p in enumerate(aptos, start=1):
            dup = _es_posible_duplicado(p, vistos_en_informe)
            bloques.append(_formatear_tarjeta_tg(p, idx=i, es_duplicado=dup))
            vistos_en_informe.append(p)
    else:
        bloques.append("📭 <i>Hoy no hay pisos nuevos que encajen con tus criterios.</i>")

    if dudosos:
        bloques.append("🤔 <b>POR CONFIRMAR</b>")
        for i, p in enumerate(dudosos[:12], start=1):
            bloques.append(_formatear_tarjeta_tg(p, idx=i, motivo_duda=_motivo_duda(p)))

    if errores:
        bloques.append(
            f"ℹ️ <i>Nota: {len(errores)} anuncio(s) no se pudieron revisar hoy y quedan pendientes.</i>"
        )

    mensajes = _trocear_bloques(bloques)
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
