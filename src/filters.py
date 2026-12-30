from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

PRECIO_MAX = 620_000
M2_MIN = 80
HAB_MIN = 2
DIAS_MAX_PUBLICACION = 14


def norm_text(text: Any) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFD", str(text).lower())
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def to_num_or_none(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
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


def to_bool_or_none(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if v is None:
        return None
    s = str(v).strip().lower()
    if s in {"true", "si", "sí", "1"}:
        return True
    if s in {"false", "no", "0"}:
        return False
    return None


def dentro_de_ultimas_semanas(obj: dict[str, Any], dias_max: int = DIAS_MAX_PUBLICACION) -> bool:
    if not isinstance(obj, dict):
        return True
    fuentes = [x for x in (obj, obj.get("detail"), obj.get("data")) if isinstance(x, dict)]
    campos = (
        "lastUpdate",
        "updatedDate",
        "modificationDate",
        "lastModificationDate",
        "publishedDate",
        "date",
        "creationDate",
    )
    raw = None
    for f in fuentes:
        for c in campos:
            if f.get(c) not in (None, ""):
                raw = f[c]
                break
        if raw is not None:
            break
    if raw is None:
        return True

    ts: float | None = None
    if isinstance(raw, (int, float)):
        ts = float(raw) / 1000.0 if raw >= 1e12 else float(raw)
    else:
        s = str(raw).strip()
        if re.match(r"^\d{10,13}$", s):
            n = float(s)
            ts = n / 1000.0 if n >= 1e12 else n
        else:
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = dt.timestamp()
            except ValueError:
                return True

    if ts is None or ts <= 0:
        return True
    diff_dias = (datetime.now(timezone.utc).timestamp() - ts) / 86400.0
    return diff_dias <= dias_max


def clasificar(p: dict[str, Any]) -> str:
    precio = to_num_or_none(p.get("precio"))
    m2 = to_num_or_none(p.get("m2"))
    hab = to_num_or_none(p.get("habitaciones"))
    planta = to_num_or_none(p.get("planta"))
    ascensor = to_bool_or_none(p.get("ascensor"))
    ocupado = to_bool_or_none(p.get("ocupado"))
    alquilado = to_bool_or_none(p.get("alquilado"))
    nuda = to_bool_or_none(p.get("nudaPropiedad"))

    p["precio"] = int(precio) if precio is not None else None
    p["m2"] = m2
    p["habitaciones"] = hab
    p["planta"] = planta
    p["ascensor"] = ascensor
    p["ocupado"] = ocupado
    p["alquilado"] = alquilado
    p["nudaPropiedad"] = nuda

    zona = norm_text(f"{p.get('distrito', '')} {p.get('barrio', '')}")
    en_zona = bool(re.search(r"arganzuela|imperial|legazpi|puerta del angel", zona))

    if (
        (zona.strip() and not en_zona)
        or ocupado is True
        or alquilado is True
        or nuda is True
        or ascensor is False
        or (planta is not None and planta <= 0)
        or (precio is not None and (precio <= 0 or precio > PRECIO_MAX))
        or (m2 is not None and m2 < M2_MIN)
        or (hab is not None and hab < HAB_MIN)
    ):
        return "no"

    obligatorios = [precio, m2, hab, planta, ascensor, ocupado, alquilado]
    if not en_zona or any(v is None for v in obligatorios):
        return "dudoso"
    return "apto"
