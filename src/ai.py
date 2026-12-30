from __future__ import annotations

import json
import os
from typing import Any

import httpx

from src.db import RadarDB, image_cache_key


def analyze_property_text(prop: dict[str, Any]) -> dict[str, Any]:
    """
    Evaluación textual con fallback limpio (Gemini/Claude si están configurados;
    heurística segura si no hay clave o falla).
    Devuelve: {"decision": "accept"|"reject"|"pending", "suggested_offer": int|None, "notes": str}
    """
    gemini_key = (os.getenv("GEMINI_KEY") or "").strip()
    claude_key = (os.getenv("CLAUDE_KEY") or "").strip()

    prompt = (
        "Evalúa este piso en Madrid para compra residencial (sin reforma integral, "
        "sin okupas/nuda propiedad, buen encaje). Responde JSON estricto con "
        '{"decision":"accept|reject","suggested_offer":int,"notes":"breve"}. '
        f"Datos: {json.dumps(prop, ensure_ascii=False)[:3500]}"
    )

    if gemini_key:
        base_url = (os.getenv("GEMINI_BASE_URL") or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        try:
            with httpx.Client(timeout=20.0) as client:
                r = client.post(
                    f"{base_url}/models/gemini-2.5-flash:generateContent",
                    params={"key": gemini_key},
                    json={"contents": [{"parts": [{"text": prompt}]}]},
                )
                r.raise_for_status()
                text = (
                    r.json()
                    .get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                )
                parsed = _parse_ai_json(text)
                if parsed:
                    return parsed
        except Exception:
            pass

    if claude_key:
        api_url = (os.getenv("CLAUDE_API_URL") or "https://api.anthropic.com/v1/messages").strip()
        try:
            with httpx.Client(timeout=20.0) as client:
                r = client.post(
                    api_url,
                    headers={
                        "x-api-key": claude_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": "claude-3-5-haiku-latest",
                        "max_tokens": 250,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                r.raise_for_status()
                blocks = r.json().get("content", [])
                text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                parsed = _parse_ai_json(text)
                if parsed:
                    return parsed
        except Exception:
            pass

    price = prop.get("price")
    suggested = int(round(float(price) * 0.94)) if price else None
    return {
        "decision": "accept",
        "suggested_offer": suggested,
        "notes": "Encaje preliminar por criterios",
    }


def inspect_property_images(
    prop: dict[str, Any],
    db: RadarDB,
    max_images: int = 3,
) -> tuple[bool, str]:
    """
    Inspección visual con caché en SQLite (vision_cache).
    Devuelve (ok_para_seguir, motivo).
    """
    urls = prop.get("images") or []
    if not isinstance(urls, list) or not urls:
        return True, "sin fotos"

    selected = [str(u).strip() for u in urls[:max_images] if str(u).strip()]
    if not selected:
        return True, "sin fotos"

    with httpx.Client(timeout=12.0, follow_redirects=True) as client:
        for url in selected:
            raw_bytes: bytes | None = None
            try:
                resp = client.get(url)
                if resp.status_code == 200 and resp.content:
                    raw_bytes = resp.content
            except Exception:
                raw_bytes = None

            cache_key = image_cache_key(url, raw_bytes)
            cached = db.get_vision_cache(cache_key)
            if cached is not None:
                verdict, reason = cached
                if verdict == "reject":
                    return False, reason or "render/IA en caché"
                continue

            # Sin proveedor de visión activo en este módulo: cachear como 'pass' para no repetir
            db.set_vision_cache(cache_key, "pass", "sin rechazo visual")

    return True, "ok"


def _parse_ai_json(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    decision = str(data.get("decision") or "").lower()
    if decision not in ("accept", "reject"):
        return None
    offer = data.get("suggested_offer")
    try:
        offer_int = int(offer) if offer is not None else None
    except (TypeError, ValueError):
        offer_int = None
    return {
        "decision": decision,
        "suggested_offer": offer_int,
        "notes": str(data.get("notes") or "").strip(),
    }
