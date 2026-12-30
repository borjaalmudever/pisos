from __future__ import annotations

import os
import re
import time
from typing import Any

import httpx

from src.db import RadarDB


def _as_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip()
    if not text:
        return None
    cleaned = re.sub(r"[^\d,.-]", "", text)
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _as_int(val: Any) -> int | None:
    num = _as_float(val)
    return int(round(num)) if num is not None else None


def _as_bool(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    if val is None:
        return None
    text = str(val).strip().lower()
    if text in {"true", "1", "yes", "si", "sí", "ok"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    return None


def _normalize_floor(raw: dict[str, Any]) -> int | str | None:
    val = raw.get("floor") if "floor" in raw else raw.get("floorNumber")
    if val is None:
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return int(val)

    text = str(val).strip().lower()
    if not text:
        return None
    if text in {"bj", "bajo", "low", "ground"}:
        return 0
    if any(k in text for k in ("sótano", "sotano", "semisótano", "semisotano", "basement")):
        return -1
    if text in {"en", "entresuelo", "entrepiso"}:
        return 1

    match = re.search(r"-?\d+", text)
    if match:
        return int(match.group(0))
    return text


def _normalize_energy(raw: dict[str, Any]) -> str | None:
    candidates = [
        raw.get("energyRating"),
        raw.get("energyCertificate"),
        raw.get("energy_rating"),
    ]
    nested = raw.get("energyCertification") or raw.get("energyConsumption")
    if isinstance(nested, dict):
        candidates.extend([nested.get("rating"), nested.get("type"), nested.get("value")])

    for c in candidates:
        if not c:
            continue
        text = str(c).strip().upper()
        match = re.search(r"\b([A-G])\b", text)
        if match:
            return match.group(1)
    return None


def _extract_parking(raw: dict[str, Any]) -> bool | None:
    for key in ("hasParkingSpace", "parkingSpace", "hasParking", "garage"):
        if key in raw:
            val = raw[key]
            if isinstance(val, dict):
                if "hasParkingSpace" in val:
                    return _as_bool(val["hasParkingSpace"])
                if "isParkingSpaceIncludedInPrice" in val:
                    return _as_bool(val["isParkingSpaceIncludedInPrice"])
            parsed = _as_bool(val)
            if parsed is not None:
                return parsed
    return None


def _extract_images(raw: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    containers = [
        raw.get("images"),
        raw.get("photos"),
        raw.get("multimedia"),
    ]
    for container in containers:
        items = container
        if isinstance(container, dict):
            items = container.get("images") or container.get("items") or []
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, str):
                url = item.strip()
            elif isinstance(item, dict):
                url = str(
                    item.get("url")
                    or item.get("src")
                    or item.get("original")
                    or item.get("thumbnail")
                    or ""
                ).strip()
            else:
                url = ""
            if url and url not in urls:
                urls.append(url)
    return urls


def normalize_listing(raw: dict[str, Any], zone_label: str) -> dict[str, Any]:
    prop_id = str(
        raw.get("id")
        or raw.get("propertyCode")
        or raw.get("code")
        or raw.get("adId")
        or ""
    ).strip()

    operation = str(raw.get("operation") or "sale").strip().lower()
    if operation in {"venta", "buy"}:
        operation = "sale"

    price_info = raw.get("priceInfo") if isinstance(raw.get("priceInfo"), dict) else {}
    price = _as_int(
        raw.get("price")
        if raw.get("price") is not None
        else raw.get("priceAmount") if raw.get("priceAmount") is not None else price_info.get("amount")
    )
    size = _as_float(
        raw.get("size")
        if raw.get("size") is not None
        else raw.get("constructedArea") or raw.get("area") or raw.get("m2")
    )
    rooms = _as_int(raw.get("rooms") if raw.get("rooms") is not None else raw.get("bedrooms"))

    floor = _normalize_floor(raw)
    has_lift = _as_bool(
        raw.get("hasLift") if "hasLift" in raw else raw.get("lift") or raw.get("elevator")
    )
    has_parking = _extract_parking(raw)
    energy_rating = _normalize_energy(raw)

    days = _as_float(
        raw.get("daysSinceListing")
        if raw.get("daysSinceListing") is not None
        else raw.get("daysOnMarket") or raw.get("updatedDays")
    )

    lat = _as_float(raw.get("latitude") if "latitude" in raw else raw.get("lat"))
    lon = _as_float(
        raw.get("longitude") if "longitude" in raw else raw.get("lng") or raw.get("lon")
    )
    coords = raw.get("coordinates") or raw.get("location")
    if isinstance(coords, dict):
        if lat is None:
            lat = _as_float(coords.get("latitude") or coords.get("lat"))
        if lon is None:
            lon = _as_float(coords.get("longitude") or coords.get("lng") or coords.get("lon"))

    district = str(
        raw.get("neighborhood")
        or raw.get("district")
        or zone_label
        or "Madrid"
    ).strip()

    suggested_texts = raw.get("suggestedTexts") if isinstance(raw.get("suggestedTexts"), dict) else {}
    title = str(
        raw.get("title")
        or suggested_texts.get("title")
        or f"Piso en {district}"
    ).strip()

    url = str(raw.get("url") or raw.get("link") or raw.get("detailUrl") or "").strip()
    description = str(
        raw.get("description") or raw.get("summary") or raw.get("comment") or ""
    ).strip()

    return {
        "id": prop_id,
        "propertyCode": prop_id,
        "operation": operation,
        "housingType": str(raw.get("propertyType") or raw.get("typology") or "flat").strip(),
        "title": title,
        "description": description,
        "statusText": str(raw.get("status") or raw.get("statusText") or "").strip(),
        "url": url,
        "district": district,
        "neighborhood": district,
        "zone_label": zone_label,
        "latitude": lat,
        "longitude": lon,
        "price": price,
        "size": size,
        "rooms": rooms,
        "floor": floor,
        "hasLift": has_lift,
        "hasParkingSpace": has_parking,
        "energyRating": energy_rating,
        "daysSinceListing": days,
        "images": _extract_images(raw),
    }


def build_search_queries(
    max_fichas: int = 20,
    max_price: int = 620_000,
    min_size: int = 75,
    max_days: int = 14,
) -> list[dict[str, Any]]:
    locations: list[tuple[str, str]] = []

    arganzuela_id = (os.getenv("REALTY_LOC_ARGANZUELA") or "").strip()
    puerta_angel_id = (os.getenv("REALTY_LOC_PUERTA_ANGEL") or "").strip()

    if arganzuela_id:
        locations.append(("Arganzuela", arganzuela_id))
    if puerta_angel_id:
        locations.append(("Puerta del Ángel", puerta_angel_id))

    fallback_id = (os.getenv("REALTY_LOCATION_ID") or "").strip()
    if not locations and fallback_id:
        locations.append(("Madrid", fallback_id))

    since_bucket = "W" if max_days <= 7 else "M"
    per_zone_limit = max(1, (max_fichas + max(1, len(locations)) - 1) // max(1, len(locations)))

    queries: list[dict[str, Any]] = []
    for zone_name, loc_id in locations:
        queries.append(
            {
                "zone_label": zone_name,
                "params": {
                    "operation": "sale",
                    "propertyType": "homes",
                    "locationId": loc_id,
                    "maxPrice": max_price,
                    "minSize": min_size,
                    "bedrooms": "2,3,4",
                    "elevator": "true",
                    "sinceDate": since_bucket,
                    "order": "mostrecent",
                    "maxItems": per_zone_limit,
                },
            }
        )
    return queries


def _extract_raw_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("items", "elementList", "results", "data"):
            val = payload.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    return []


def fetch_properties(
    keys: list[str],
    db: RadarDB | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    endpoint = (os.getenv("REALTY_API_URL") or "").strip()
    if not endpoint or not keys:
        return []

    usable_keys = [k for k in keys if (db is None or db.is_key_available(k))]
    if not usable_keys:
        return []

    queries = build_search_queries(max_fichas=limit)
    if not queries:
        return []

    key_host = (os.getenv("REALTY_API_HOST") or "").strip()
    key_header = (os.getenv("REALTY_KEY_HEADER") or "X-RapidAPI-Key").strip()

    normalized_all: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    key_idx = 0
    last_error: str | None = None

    with httpx.Client(timeout=25.0) as client:
        for query in queries:
            zone_label = str(query["zone_label"])
            params = dict(query["params"])
            zone_fetched = False

            while key_idx < len(usable_keys):
                key = usable_keys[key_idx]
                headers = {key_header: key}
                if key_host:
                    headers["X-RapidAPI-Host"] = key_host

                try:
                    resp = client.get(endpoint, headers=headers, params=params)

                    if resp.status_code == 200:
                        if db is not None:
                            db.mark_key_ok(key)
                        for raw in _extract_raw_items(resp.json()):
                            item = normalize_listing(raw, zone_label)
                            item_id = item.get("id") or ""
                            if item_id and item_id in seen_ids:
                                continue
                            if item_id:
                                seen_ids.add(item_id)
                            normalized_all.append(item)
                            if len(normalized_all) >= limit:
                                return normalized_all
                        zone_fetched = True
                        break

                    if resp.status_code in (401, 403):
                        last_error = f"HTTP {resp.status_code}"
                        if db is not None:
                            db.quarantine_key(key, reason=last_error, cooldown_seconds=86400.0)
                        key_idx += 1
                        continue

                    if resp.status_code == 429:
                        last_error = "HTTP 429 rate limit/quota"
                        if db is not None:
                            db.quarantine_key(key, reason=last_error, cooldown_seconds=21600.0)
                        key_idx += 1
                        continue

                    if resp.status_code >= 500:
                        last_error = f"HTTP {resp.status_code} server error"
                        if db is not None:
                            db.quarantine_key(key, reason=last_error, cooldown_seconds=1800.0)
                        key_idx += 1
                        continue

                    last_error = f"HTTP {resp.status_code}"
                    break

                except httpx.TimeoutException:
                    last_error = "timeout"
                    if db is not None:
                        db.quarantine_key(key, reason=last_error, cooldown_seconds=900.0)
                    key_idx += 1
                except Exception as exc:
                    last_error = f"error: {type(exc).__name__}"
                    if db is not None:
                        db.quarantine_key(key, reason=last_error, cooldown_seconds=900.0)
                    key_idx += 1

            if not zone_fetched and key_idx >= len(usable_keys):
                break

    if not normalized_all and last_error:
        print(f"REALTY_WARN all_keys_failed last_error={last_error} ts={int(time.time())}")
    return normalized_all[:limit]
