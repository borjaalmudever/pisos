from __future__ import annotations

import os
import time
from typing import Any

import httpx

from . import db

BASE_URL = (
    os.getenv("REALTY_API_URL", "https://idealista.realtyapi.io").strip()
    or "https://idealista.realtyapi.io"
)


class RealtyPool:
    def __init__(self, keys: list[str], timeout: float = 30.0) -> None:
        self.keys = [k.strip() for k in keys if k and k.strip()][:5]
        self.timeout = timeout
        self.idx = 0
        self.dead: set[str] = set()

    @property
    def alive_count(self) -> int:
        return max(0, len(self.keys) - len(self.dead))

    def get(self, ruta: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.keys:
            raise RuntimeError("No hay claves de RealtyAPI configuradas.")

        url = f"{BASE_URL.rstrip('/')}/{ruta.lstrip('/')}"
        clean_params = {k: v for k, v in params.items() if v is not None}

        with httpx.Client(timeout=self.timeout) as client:
            for pasada in range(2):
                hubo_429 = False
                intentadas = 0

                for offset in range(len(self.keys)):
                    k_idx = (self.idx + offset) % len(self.keys)
                    key = self.keys[k_idx]
                    if key in self.dead:
                        continue

                    intentadas += 1
                    try:
                        resp = client.get(
                            url,
                            params=clean_params,
                            headers={"x-realtyapi-key": key},
                        )
                    except httpx.HTTPError:
                        db.quarantine_key(key, reason="http_error", ttl_seconds=900)
                        continue

                    code = resp.status_code

                    if code == 200:
                        self.idx = (k_idx + 1) % len(self.keys)
                        db.mark_key_ok(key)
                        return resp.json()
                    if code in (401, 402, 403):
                        self.dead.add(key)
                        db.quarantine_key(key, reason=f"http_{code}", ttl_seconds=3600)
                        continue
                    if code == 429:
                        hubo_429 = True
                        db.quarantine_key(key, reason="http_429", ttl_seconds=1800)
                        continue
                    raise RuntimeError(f"RealtyAPI {code}: {resp.text[:180]}")

                if intentadas == 0:
                    break
                if hubo_429 and pasada == 0:
                    self.idx = (self.idx + 1) % len(self.keys)
                    time.sleep(3.0)
                    continue
                break

        motivo = (
            "agotadas o rechazadas"
            if len(self.dead) >= len(self.keys)
            else "limitadas (429)"
        )
        raise RuntimeError(f"Todas las claves RealtyAPI ({len(self.keys)}) {motivo}.")


def buscar_anuncios(obj: Any, out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(obj, dict):
        if obj.get("propertyCode"):
            out.append(obj)
        else:
            for v in obj.values():
                buscar_anuncios(v, out)
    elif isinstance(obj, list):
        for item in obj:
            buscar_anuncios(item, out)
    return out


def es_ficha_valida(ficha: Any) -> bool:
    if not isinstance(ficha, dict):
        return False
    raiz = (
        ficha.get("detail")
        if isinstance(ficha.get("detail"), dict)
        else (ficha.get("data") if isinstance(ficha.get("data"), dict) else ficha)
    )
    if not isinstance(raiz, dict) or not raiz:
        return False
    return bool(
        raiz.get("propertyCode")
        or raiz.get("price")
        or raiz.get("description")
        or len(raiz) >= 3
    )
def _extraer_fotos(raw: dict[str, Any]) -> list[str]:
    fotos: list[str] = []
    multimedia = raw.get("multimedia")
    if isinstance(multimedia, dict):
        images = multimedia.get("images")
        if isinstance(images, list):
            for img in images:
                if isinstance(img, dict) and img.get("url"):
                    fotos.append(str(img["url"]))
    return fotos


def _normalizar_ficha(raw: dict[str, Any], zona: str, distrito: str) -> dict[str, Any]:
    raiz = (
        raw.get("detail")
        if isinstance(raw.get("detail"), dict)
        else (raw.get("data") if isinstance(raw.get("data"), dict) else raw)
    )
    prop_id = str(raiz.get("propertyCode") or raiz.get("id") or "").strip()
    price = raiz.get("price") or (
        raiz.get("priceInfo", {}).get("amount")
        if isinstance(raiz.get("priceInfo"), dict)
        else None
    )
    size = raiz.get("size") or raiz.get("constructedArea")
    address = str(raiz.get("address") or "").strip()
    neighborhood = str(raiz.get("neighborhood") or "").strip()
    url = str(
        raiz.get("url")
        or (f"https://www.idealista.com/inmueble/{prop_id}/" if prop_id else "")
    )
    titulo = (
        raiz.get("suggestedTexts", {}).get("title")
        if isinstance(raiz.get("suggestedTexts"), dict)
        else None
    ) or raiz.get("title") or address or prop_id

    return {
        "id": prop_id,
        "propertyCode": prop_id,
        "title": str(titulo),
        "address": address,
        "district": distrito,
        "zone": zona,
        "neighborhood": neighborhood,
        "price": price,
        "size": size,
        "rooms": raiz.get("rooms"),
        "url": url,
        "photos": _extraer_fotos(raiz),
        "description": str(raiz.get("description") or ""),
        "raw": raiz,
    }


def fetch_properties(
    keys: list[str],
    db: Any,  # mantenido por compatibilidad con src/main.py
    limit: int = 20,
) -> list[dict[str, Any]]:
    _ = db
    if not keys or limit <= 0:
        return []

    loc_arg = (os.getenv("REALTY_LOC_ARGANZUELA") or "").strip()
    loc_lat = (os.getenv("REALTY_LOC_PUERTA_ANGEL") or "").strip()

    zonas: list[tuple[str, str, str, bool]] = []
    if loc_arg:
        zonas.append(("Arganzuela", "arganzuela", loc_arg, False))
    if loc_lat:
        zonas.append(("Latina", "latina", loc_lat, True))
    if not zonas:
        return []

    pool = RealtyPool(keys=keys)
    resultados: list[dict[str, Any]] = []
    vistos: set[str] = set()

    # Ajusta `ruta` / `params` si tu plan de RealtyAPI usa otro path o query.
    ruta = (os.getenv("REALTY_SEARCH_PATH") or "/search").strip()

    for distrito, zona, location_id, filtrar_barrio in zonas:
        if len(resultados) >= limit or pool.alive_count == 0:
            break

        payload = pool.get(
            ruta,
            {
                "locationId": location_id,
                "operation": "sale",
                "propertyType": "homes",
                "numPage": "1",
                "maxItems": str(min(max(limit, 10), 40)),
            },
        )

        anuncios: list[dict[str, Any]] = []
        buscar_anuncios(payload, anuncios)

        for raw in anuncios:
            if not es_ficha_valida(raw):
                continue

            if filtrar_barrio:
                texto = " ".join(
                    str(raw.get(k) or "")
                    for k in ("neighborhood", "address", "title", "description")
                ).lower()
                if "puerta del ángel" not in texto and "puerta del angel" not in texto:
                    continue

            ficha = _normalizar_ficha(raw, zona=zona, distrito=distrito)
            pid = ficha["id"]
            if not pid or pid in vistos:
                continue
            vistos.add(pid)
            resultados.append(ficha)

            if len(resultados) >= limit:
                break

    return resultados
