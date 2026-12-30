from __future__ import annotations

from typing import Any

MAX_PRICE = 620_000
MIN_SIZE = 80.0
MIN_ROOMS = 2
MIN_FLOOR = 2
PARKING_REQUIRED_ABOVE = 400_000
MAX_DAYS_SINCE_UPDATE = 14
FORBIDDEN_ENERGY = {"E", "F", "G"}

FORBIDDEN_TEXT_TERMS = (
    "nuda propiedad",
    "okupado",
    "ocupado",
    "alquilado con inquilino",
    "reforma integral",
    "reforma considerable",
    "a reformar por completo",
    "derribo",
)


def hard_filter(prop: dict[str, Any]) -> tuple[str, str]:
    """
    Devuelve:
      ("pass", "")
      ("rejected_hard", motivo)
      ("missing_data", motivo)
    """
    operation = str(prop.get("operation") or "sale").lower()
    if operation != "sale":
        return "rejected_hard", "no es venta"

    price = prop.get("price")
    if price is None:
        return "missing_data", "sin precio"
    try:
        price_val = float(price)
    except (TypeError, ValueError):
        return "missing_data", "precio invalido"
    if price_val > MAX_PRICE:
        return "rejected_hard", f"precio {price_val:.0f} > {MAX_PRICE}"

    size = prop.get("size")
    if size is None:
        return "missing_data", "sin m2"
    try:
        size_val = float(size)
    except (TypeError, ValueError):
        return "missing_data", "m2 invalidos"
    if size_val < MIN_SIZE:
        return "rejected_hard", f"m2 {size_val:.0f} < {MIN_SIZE:.0f}"

    rooms = prop.get("rooms")
    if rooms is None:
        return "missing_data", "sin habitaciones"
    try:
        rooms_int = int(rooms)
    except (TypeError, ValueError):
        return "missing_data", "habitaciones invalidas"
    if rooms_int < MIN_ROOMS:
        return "rejected_hard", f"habitaciones {rooms_int} < {MIN_ROOMS}"

    has_lift = prop.get("hasLift")
    if has_lift is False:
        return "rejected_hard", "sin ascensor"

    floor = prop.get("floor")
    if floor is None:
        return "missing_data", "sin planta"
    try:
        floor_int = int(floor)
    except (TypeError, ValueError):
        floor_str = str(floor).strip().lower()
        if any(k in floor_str for k in ("bajo", "sótano", "sotano", "semisótano", "semisotano", "bj", "en")):
            return "rejected_hard", f"planta no valida ({floor})"
        return "missing_data", f"planta ambigua ({floor})"
    if floor_int < MIN_FLOOR:
        return "rejected_hard", f"planta {floor_int} < {MIN_FLOOR}"

    if price_val > PARKING_REQUIRED_ABOVE:
        has_parking = prop.get("hasParkingSpace")
        if has_parking is False:
            return "rejected_hard", "sin garaje (>400k)"

    days = prop.get("daysSinceListing")
    if days is not None:
        try:
            if float(days) > MAX_DAYS_SINCE_UPDATE:
                return "rejected_hard", f"antiguedad {days}d > {MAX_DAYS_SINCE_UPDATE}d"
        except (TypeError, ValueError):
            pass

    energy = str(prop.get("energyRating") or "").strip().upper()
    if not energy:
        return "missing_data", "sin CEE"
    if energy in FORBIDDEN_ENERGY:
        return "rejected_hard", f"CEE {energy}"

    text = " ".join(
        str(prop.get(k) or "")
        for k in ("title", "description", "statusText", "housingType")
    ).lower()
    for term in FORBIDDEN_TEXT_TERMS:
        if term in text:
            return "rejected_hard", f"texto bloqueado: {term}"

    return "pass", ""
