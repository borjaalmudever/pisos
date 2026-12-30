from __future__ import annotations

import os
from typing import Any

from .realty import BASE_URL, RealtyPool, buscar_anuncios, es_ficha_valida


def _safe_dict(raw: dict[str, Any], key: str) -> dict[str, Any]:
    val = raw.get(key)
    return val if isinstance(val, dict) else {}


def _normalizar_ficha(raw: dict[str, Any], zona: str) -> dict[str, Any]:
    price_info = _safe_dict(raw, "priceInfo")
    suggested = _safe_dict(raw, "suggestedTexts")

    prop_id = str(raw.get("propertyCode") or raw.get("id") or "").strip()
    price = raw.get("price") if raw.get("price") is not None else price_info.get("amount")
    size = raw.get("size") if raw.get("size") is not None else raw.get("constructedArea")
    rooms = raw.get("rooms")
    address = str(raw.get("address") or "").strip()
    neighborhood = str(raw.get("neighborhood") or "").strip()
    url = str(
        raw.get("url")
        or (f"https://www.idealista.com/inmueble/{prop_id}/" if prop_id else "")
    )

    photos: list[str] = []
    multimedia = _safe_dict(raw, "multimedia")
    images = multimedia.get("images")
    if isinstance(images, list):
        for img in images:
            if isinstance(img, dict) and img.get("url"):
                photos.append(str(img["url"]))

    title = suggested.get("title") or raw.get("title") or address or prop_id

    return {
        "id": prop_id,
        "propertyCode": prop_id,
        "title": str(title),
        "address": address,
        "district": zona,
        "neighborhood": neighborhood,
        "price": price,
        "size": size,
        "rooms": rooms,
        "url": url,
        "photos": photos,
        "description": str(raw.get("description") or ""),
        "raw": raw,
    }


def fetch_properties(
    keys: list[str],
    db: Any = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    _ = db
    base_url = (os.getenv("REALTY_API_URL") or BASE_URL).strip()
    loc_arganzuela = (os.getenv("REALTY_LOC_ARGANZUELA") or "").strip()
    loc_puerta_angel = (os.getenv("REALTY_LOC_PUERTA_ANGEL") or "").strip()

    zonas: list[tuple[str, str, bool]] = []
    if loc_arganzuela:
        zonas.append(("Arganzuela", loc_arganzuela, False))
    if loc_puerta_angel:
        zonas.append(("Latina", loc_puerta_angel, True))

    if not zonas or not keys or limit <= 0:
        return []

    ruta = (os.getenv("REALTY_SEARCH_PATH") or "/search").strip()
    pool = RealtyPool(keys=keys)
    resultados: list[dict[str, Any]] = []
    vistos: set[str] = set()

    for zona, location_id, filtrar_barrio in zonas:
        if len(resultados) >= limit or pool.alive_count == 0:
            break

        resp = pool.get(
            ruta,
            {
                "locationId": location_id,
                "operation": "sale",
                "propertyType": "homes",
                "numPage": "1",
                "maxItems": str(min(max(limit - len(resultados), 10), 40)),
                "baseUrl": base_url,  # solo si tu backend lo ignora; mejor fijar BASE_URL en realty.py
            },
        )

        elementos: list[dict[str, Any]] = []
        buscar_anuncios(resp, elementos)

        for raw in elementos:
            if not es_ficha_valida(raw):
                continue

            if filtrar_barrio:
                texto_barrio = " ".join(
                    str(raw.get(k) or "")
                    for k in ("neighborhood", "address", "title", "description")
                ).lower()
                if "puerta del ángel" not in texto_barrio and "puerta del angel" not in texto_barrio:
                    continue

            ficha = _normalizar_ficha(raw, zona)
            pid = ficha["id"]
            if not pid or pid in vistos:
                continue
            vistos.add(pid)
            resultados.append(ficha)

            if len(resultados) >= limit:
                break

    return resultados
