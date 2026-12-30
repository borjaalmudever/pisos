import os
from typing import Any


def _normalizar_ficha(raw: dict[str, Any], zona: str) -> dict[str, Any]:
    prop_id = str(raw.get("propertyCode") or raw.get("id") or "").strip()
    price = raw.get("price") or raw.get("priceInfo", {}).get("amount")
    size = raw.get("size") or raw.get("constructedArea")
    rooms = raw.get("rooms")
    address = raw.get("address") or ""
    neighborhood = str(raw.get("neighborhood") or "").strip()
    url = raw.get("url") or (f"https://www.idealista.com/inmueble/{prop_id}/" if prop_id else "")

    photos: list[str] = []
    multimedia = raw.get("multimedia")
    if isinstance(multimedia, dict):
        images = multimedia.get("images")
        if isinstance(images, list):
            for img in images:
                if isinstance(img, dict) and img.get("url"):
                    photos.append(str(img["url"]))

    return {
        "id": prop_id,
        "propertyCode": prop_id,
        "title": raw.get("suggestedTexts", {}).get("title") or raw.get("title") or address or prop_id,
        "address": address,
        "district": zona,
        "neighborhood": neighborhood,
        "price": price,
        "size": size,
        "rooms": rooms,
        "url": url,
        "photos": photos,
        "description": raw.get("description") or "",
        "raw": raw,
    }


def fetch_properties(
    keys: list[str],
    db: Any,
    limit: int = 20,
) -> list[dict[str, Any]]:
    base_url = (os.getenv("REALTY_API_URL") or BASE_URL).strip()
    loc_arganzuela = (os.getenv("REALTY_LOC_ARGANZUELA") or "").strip()
    loc_puerta_angel = (os.getenv("REALTY_LOC_PUERTA_ANGEL") or "").strip()

    zonas: list[tuple[str, str, bool]] = []
    if loc_arganzuela:
        zonas.append(("Arganzuela", loc_arganzuela, False))
    if loc_puerta_angel:
        zonas.append(("Latina", loc_puerta_angel, True))

    if not zonas or not keys:
        return []

    pool = RealtyPool(keys=keys, db=db, base_url=base_url)
    resultados: list[dict[str, Any]] = []
    vistos: set[str] = set()

    try:
        for zona, location_id, filtrar_barrio in zonas:
            if len(resultados) >= limit:
                break

            resp = buscar_anuncios(
                pool=pool,
                location_id=location_id,
                max_items=limit - len(resultados),
            )
            elementos = (
                resp.get("elementList")
                or resp.get("items")
                or resp.get("results")
                or []
            )
            if not isinstance(elementos, list):
                continue

            for raw in elementos:
                if not isinstance(raw, dict):
                    continue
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
    finally:
        close_fn = getattr(pool, "close", None)
        if callable(close_fn):
            close_fn()

    return resultados
