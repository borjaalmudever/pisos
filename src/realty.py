from __future__ import annotations

import os
import sys
import time
from typing import Any

import httpx

from .db import RadarDB

DEFAULT_BASE_URL = "https://idealista.realtyapi.io"


class RealtyPool:
    def __init__(
        self,
        keys: list[str],
        db: RadarDB | None = None,
        base_url: str | None = None,
        host: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        deduped: list[str] = []
        seen: set[str] = set()
        for k in keys:
            kk = (k or "").strip()
            if kk and kk not in seen:
                seen.add(kk)
                deduped.append(kk)
        self.keys = deduped
        self.db = db
        self.base_url = (base_url or os.getenv("REALTY_API_URL") or DEFAULT_BASE_URL).strip().rstrip("/")
        self.host = (host if host is not None else os.getenv("REALTY_API_HOST", "")).strip()
        self.timeout = timeout
        self.idx = 0
        self.dead: set[str] = set()
        self.client = httpx.Client(timeout=self.timeout)

    @property
    def alive_count(self) -> int:
        return max(0, len(self.keys) - len(self.dead))

    def close(self) -> None:
        self.client.close()

    def _quarantine(self, key: str, reason: str, cooldown_seconds: float) -> None:
        if self.db is not None:
            self.db.quarantine_key(key, reason=reason, cooldown_seconds=cooldown_seconds)

    def _mark_ok(self, key: str) -> None:
        if self.db is not None:
            self.db.mark_key_ok(key)

    def _headers(self, key: str) -> dict[str, str]:
        headers = {"x-realtyapi-key": key}
        if self.host:
            headers["x-realtyapi-host"] = self.host
        return headers

    def get(self, ruta: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.keys:
            raise RuntimeError("No hay claves de RealtyAPI configuradas.")

        url = f"{self.base_url}/{ruta.lstrip('/')}"
        clean_params = {k: v for k, v in params.items() if v is not None}

        for pasada in range(2):
            hubo_429 = False
            intentadas = 0

            for offset in range(len(self.keys)):
                k_idx = (self.idx + offset) % len(self.keys)
                key = self.keys[k_idx]
                if key in self.dead:
                    continue
                if self.db is not None and not self.db.is_key_available(key):
                    continue

                intentadas += 1
                try:
                    resp = self.client.get(
                        url,
                        params=clean_params,
                        headers=self._headers(key),
                    )
                except httpx.HTTPError:
                    self._quarantine(key, reason="http_error", cooldown_seconds=900.0)
                    continue

                code = resp.status_code

                if code == 200:
                    self.idx = (k_idx + 1) % len(self.keys)
                    self._mark_ok(key)
                    data = resp.json()
                    return data if isinstance(data, dict) else {"items": data}
                if code in (401, 402, 403):
                    self.dead.add(key)
                    self._quarantine(key, reason=f"http_{code}", cooldown_seconds=3600.0)
                    continue
                if code == 429:
                    hubo_429 = True
                    self._quarantine(key, reason="http_429", cooldown_seconds=1800.0)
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
            else "limitadas o en cuarentena (429)"
        )
        raise RuntimeError(f"Todas las claves RealtyAPI ({len(self.keys)}) {motivo}.")


def buscar_anuncios(obj: Any, out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recorrido iterativo en el mismo orden que la recursión, sin descender en fichas ya halladas."""
    stack: list[Any] = [obj]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get("propertyCode"):
                out.append(node)
                continue
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))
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


def _safe_dict(raw: dict[str, Any], key: str) -> dict[str, Any]:
    val = raw.get(key)
    return val if isinstance(val, dict) else {}


def _extract_bool(raiz: dict[str, Any], *candidates: Any) -> bool | None:
    for val in candidates:
        if isinstance(val, bool):
            return val
    return None


def _normalizar_ficha(raw: dict[str, Any], zona: str) -> dict[str, Any]:
    raiz = (
        raw.get("detail")
        if isinstance(raw.get("detail"), dict)
        else (raw.get("data") if isinstance(raw.get("data"), dict) else raw)
    )
    price_info = _safe_dict(raiz, "priceInfo")
    suggested = _safe_dict(raiz, "suggestedTexts")
    features = _safe_dict(raiz, "features")
    parking = _safe_dict(raiz, "parkingSpace")
    energy_cert = _safe_dict(raiz, "energyCertification")

    prop_id = str(raiz.get("propertyCode") or raiz.get("id") or "").strip()
    price = raiz.get("price") if raiz.get("price") is not None else price_info.get("amount")
    size = raiz.get("size") if raiz.get("size") is not None else raiz.get("constructedArea")
    address = str(raiz.get("address") or "").strip()
    neighborhood = str(raiz.get("neighborhood") or "").strip()
    url = str(
        raiz.get("url")
        or (f"https://www.idealista.com/inmueble/{prop_id}/" if prop_id else "")
    )

    photos: list[str] = []
    multimedia = _safe_dict(raiz, "multimedia")
    images = multimedia.get("images")
    if isinstance(images, list):
        for img in images:
            if isinstance(img, dict) and img.get("url"):
                photos.append(str(img["url"]))

    title = suggested.get("title") or raiz.get("title") or address or prop_id
    has_lift = _extract_bool(raiz, raiz.get("hasLift"), features.get("hasLift"), features.get("lift"))
    has_parking = _extract_bool(
        raiz,
        raiz.get("hasParkingSpace"),
        parking.get("hasParkingSpace"),
        parking.get("includedInPrice"),
    )
    energy_rating = str(
        raiz.get("energyRating")
        or energy_cert.get("energyRating")
        or energy_cert.get("rating")
        or ""
    ).strip().upper() or None
    days_since_listing = (
        raiz.get("daysSinceListing")
        if raiz.get("daysSinceListing") is not None
        else raiz.get("daysSinceUpdate")
    )

    return {
        "id": prop_id,
        "propertyCode": prop_id,
        "operation": str(raiz.get("operation") or "sale").strip().lower(),
        "title": str(title),
        "address": address,
        "district": zona,
        "neighborhood": neighborhood,
        "price": price,
        "size": size,
        "rooms": raiz.get("rooms"),
        "floor": raiz.get("floor"),
        "hasLift": has_lift,
        "hasParkingSpace": has_parking,
        "daysSinceListing": days_since_listing,
        "energyRating": energy_rating,
        "statusText": str(raiz.get("statusText") or raiz.get("status") or ""),
        "housingType": str(raiz.get("housingType") or raiz.get("propertyType") or ""),
        "latitude": raiz.get("latitude"),
        "longitude": raiz.get("longitude"),
        "url": url,
        "photos": photos,
        "description": str(raiz.get("description") or ""),
    }


def fetch_properties(
    keys: list[str],
    db: RadarDB | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    base_url = (os.getenv("REALTY_API_URL") or DEFAULT_BASE_URL).strip()
    api_host = (os.getenv("REALTY_API_HOST") or "").strip()
    loc_arganzuela = (os.getenv("REALTY_LOC_ARGANZUELA") or "").strip()
    loc_puerta_angel = (os.getenv("REALTY_LOC_PUERTA_ANGEL") or "").strip()
    ruta = (os.getenv("REALTY_SEARCH_PATH") or "/search/bylocation").strip()

    zonas: list[tuple[str, str, bool]] = []
    if loc_arganzuela:
        zonas.append(("Arganzuela", loc_arganzuela, False))
    if loc_puerta_angel:
        zonas.append(("Latina", loc_puerta_angel, True))

    if not zonas or not keys or limit <= 0:
        return []

    pool = RealtyPool(keys=keys, db=db, base_url=base_url, host=api_host)
    resultados: list[dict[str, Any]] = []
    vistos: set[str] = set()
    zonas_ok = 0
    last_error: RuntimeError | None = None

    try:
        for zona, location_id, filtrar_barrio in zonas:
            if len(resultados) >= limit or pool.alive_count == 0:
                break

            try:
                resp = pool.get(
                    ruta,
                    {
                        "location": "Madrid",
                        "locationId": location_id,
                        "country": "es",
                        "searchType": "For_Sale",
                        "propertyType": "homes",
                        "page": 1,
                        "resultCount": min(max(limit - len(resultados), 1), 50),
                    },
                )
                zonas_ok += 1
            except RuntimeError as exc:
                last_error = exc
                print(f"REALTY_WARN zone={zona} error={exc}", file=sys.stderr, flush=True)
                continue

            elementos: list[dict[str, Any]] = []
            buscar_anuncios(resp, elementos)

            for raw in elementos:
                if not es_ficha_valida(raw):
                    continue

                ficha = _normalizar_ficha(raw, zona)
                if filtrar_barrio:
                    texto_barrio = " ".join(
                        str(ficha.get(k) or "")
                        for k in ("neighborhood", "address", "title", "description")
                    ).lower()
                    if "puerta del ángel" not in texto_barrio and "puerta del angel" not in texto_barrio:
                        continue

                pid = ficha["id"]
                if not pid or pid in vistos:
                    continue
                vistos.add(pid)
                resultados.append(ficha)

                if len(resultados) >= limit:
                    break
    finally:
        pool.close()

    if zonas_ok == 0 and last_error is not None:
        raise last_error

    return resultados
