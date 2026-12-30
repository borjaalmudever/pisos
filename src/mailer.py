from __future__ import annotations

import html
import os
import smtplib
from email.message import EmailMessage
from typing import Any


def _esc(val: Any) -> str:
    if isinstance(val, list):
        txt = "; ".join(str(x) for x in val)
    elif val is None:
        txt = "no consta"
    else:
        txt = str(val)
    return html.escape(txt)


def _tarjeta(p: dict[str, Any]) -> str:
    def li(label: str, key: str) -> str:
        return f"<li><b>{label}:</b> {_esc(p.get(key))}</li>"

    parking = p.get("parking")
    pk_txt = "sí" if parking is True else ("no" if parking is False else "no consta")
    modelo = f" · modelo: {_esc(p.get('_modelo'))}" if p.get("_modelo") else ""

    return (
        "<hr>"
        f"<h3><a href=\"{_esc(p.get('url'))}\">{_esc(p.get('titulo'))}</a> "
        f"({_esc(p.get('puntuacion'))}/100)</h3>"
        f"<p>{_esc(p.get('precio'))} € · {_esc(p.get('m2'))} m² · "
        f"{_esc(p.get('habitaciones'))} hab. · planta {_esc(p.get('planta'))} · "
        f"parking: {pk_txt}{modelo}</p>"
        f"<p>{_esc(p.get('resumen'))}</p>"
        "<ul>"
        + li("Precio", "valoracionPrecio")
        + li("€/m²", "precioM2")
        + li("Estado y reforma", "estadoYReforma")
        + li("Gastos", "gastos")
        + li("Puntos fuertes", "puntosFuertes")
        + li("Riesgos", "riesgos")
        + li("Preguntar", "preguntasVendedor")
        + li("Oferta orientativa", "ofertaSugerida")
        + "</ul>"
    )


def enviar_informe(
    resumen_html: str,
    aptos: list[dict[str, Any]],
    dudosos: list[dict[str, Any]],
    errores: list[str],
) -> None:
    host = os.environ.get("SMTP_HOST", "").strip()
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    to_addr = os.environ.get("MAIL_TO", "").strip()

    if not all([host, user, password, to_addr]):
        print("SMTP no configurado; se omite envío de correo.")
        return

    body = resumen_html
    body += "".join(_tarjeta(p) for p in aptos) if aptos else "<p>Hoy no hay pisos nuevos que cumplan todo.</p>"
    if dudosos:
        body += "<h3>Por confirmar</h3>" + "".join(_tarjeta(p) for p in dudosos[:20])
    if errores:
        body += "<h3>Incidencias</h3><p>" + "<br>".join(_esc(e) for e in errores) + "</p>"

    msg = EmailMessage()
    msg["Subject"] = f"Informe de pisos: {len(aptos)} aptos"
    msg["From"] = user
    msg["To"] = to_addr
    msg.set_content("Informe HTML de pisos.")
    msg.add_alternative(body, subtype="html")

    with smtplib.SMTP(host, port, timeout=30) as smtp:
        smtp.starttls()
        smtp.login(user, password)
        smtp.send_message(msg)
