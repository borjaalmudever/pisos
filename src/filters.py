from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

PRECIO_MAX = 620_000
PRECIO_PARKING_OBLIGATORIO = 400_000
M2_MIN = 80
HAB_MIN = 2
PLANTA_MIN = 2  # Evita bajo (0), sótano (<0) y 1.ª planta (1)
DIAS_MAX_PUBLICACION = 14

_REFORMA_DURO_RE = re.compile(
    r"\b(reforma integral|a reformar por completo|vaciar|demolicion|demolición|"
    r"estructura da[ñn]ada|sin cocina|sin ba[ñn]o|humedades graves|ruina|okupa|ocupado ilegal)\b",
    re.I,
)
_GANCHO_RE = re.compile(
    r"\b(cesion de remate|cesión de remate|subasta|nuda propiedad|alquilado con renta)\b",
    re.I,
)
_PRIMERA_PLANTA_RE = re.compile(
    r"\b(1[ªa]?\s*planta|primera\s+planta|planta\s+1(?:\b|[^\d])|bajo|sotano|sótano)\b",
    re.I,
)
_CEE_MALA_RE = re.compile(
    r"\b(?:certificad[oa]\s+energ[eé]tic[oa]|etiqueta\s+energ[eé]tica|cee|consumo|emisiones)"
    r"[^.\n]{0,35}\b([efg])\b",
    re.I,
)


def norm_text(text: Any) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFD", str(text).lower())
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def es_anuncio_gancho(anuncio: dict[str, Any]) -> bool:
    texto = norm_text(
        " ".join(
            str(anuncio.get(k) or "")
            for k in ("title", "description", "address", "neighborhood", "operation")
        )
    )
    return bool(_GANCHO_RE.search(texto))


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


def _normalizar_cee(val: Any) -> str | None:
    if not val:
        return None
    m = re.search(r"\b([abcdefg])\b", norm_text(val))
    return m.group(1).upper() if m else None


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
    parking = to_bool_or_none(p.get("parking"))
    ocupado = to_bool_or_none(p.get("ocupado"))
    alquilado = to_bool_or_none(p.get("alquilado"))
    nuda = to_bool_or_none(p.get("nudaPropiedad"))
    cee = _normalizar_cee(p.get("certificacionEnergetica"))

    reforma_raw = norm_text(p.get("reformaConsiderable")).strip()
    if reforma_raw not in {"ninguna", "leve", "considerable", "integral"}:
        reforma_raw = ""

    texto_revision = norm_text(
        " ".join(
            str(p.get(k) or "")
            for k in ("titulo", "resumen", "estadoYReforma", "riesgos", "gastos")
        )
    )
    reforma_duro_texto = bool(_REFORMA_DURO_RE.search(texto_revision))

    if cee is None:
        m_cee = _CEE_MALA_RE.search(texto_revision)
        if m_cee:
            cee = m_cee.group(1).upper()

    gastos_txt = norm_text(p.get("gastos"))
    parking_aparte = bool(re.search(r"garaje.*aparte|parking.*aparte|plaza.*aparte", gastos_txt))

    p["precio"] = int(precio) if precio is not None else None
    p["m2"] = m2
    p["habitaciones"] = hab
    p["planta"] = planta
    p["ascensor"] = ascensor
    p["parking"] = False if parking_aparte else parking
    p["ocupado"] = ocupado
    p["alquilado"] = alquilado
    p["nudaPropiedad"] = nuda
    p["reformaConsiderable"] = reforma_raw or None
    p["certificacionEnergetica"] = cee

    zona = norm_text(f"{p.get('distrito', '')} {p.get('barrio', '')}")
    en_zona = bool(re.search(r"arganzuela|imperial|legazpi|puerta del angel", zona))

    exige_parking = precio is not None and precio > PRECIO_PARKING_OBLIGATORIO

    if (
        (zona.strip() and not en_zona)
        or ocupado is True
        or alquilado is True
        or nuda is True
        or ascensor is False
        or cee in {"E", "F", "G"}
        or reforma_raw in {"considerable", "integral"}
        or reforma_duro_texto
        or (exige_parking and p["parking"] is False)
        or (planta is not None and planta < PLANTA_MIN)
        or (precio is not None and (precio <= 0 or precio > PRECIO_MAX))
        or (m2 is not None and m2 < M2_MIN)
        or (hab is not None and hab < HAB_MIN)
    ):
        return "no"

    obligatorios = [precio, m2, hab, planta, ascensor, ocupado, alquilado]
    if not en_zona or any(v is None for v in obligatorios):
        return "dudoso"
    if exige_parking and p["parking"] is None:
        return "dudoso"
    return "apto"
