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
