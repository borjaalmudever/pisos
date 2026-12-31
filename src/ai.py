from __future__ import annotations

import json
import os
import sys
from typing import Any

import httpx

from .db import RadarDB, image_cache_key


def _call_gemini(
    client: httpx.Client,
    api_key: str,
    prompt: str,
) -> dict[str, Any] | None:
    base_url = (
        os.getenv("GEMINI_BASE_URL") or "https://generativelanguage.googleapis.com/v1beta"
    ).rstrip("/")
    model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    resp = client.post(
        f"{base_url}/models/{model}:generateContent",
        headers={"x-goog-api-key": api_key},
        json={"contents": [{"parts": [{"text": prompt}]}]},
    )
    resp.raise_for_status()
    text = (
        resp.json()
        .get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [{}])[0]
        .get("text", "")
    )
    return _parse_ai_json(text)


def _call_claude(
    client: httpx.Client,
    api_key: str,
    prompt: str,
) -> dict[str, Any] | None:
    api_url = (os.getenv("CLAUDE_API_URL") or "https://api.anthropic.com/v1/messages").strip()
    model = (os.getenv("CLAUDE_MODEL") or "claude-3-5-haiku-latest").strip()
    resp = client.post(
        api_url,
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": model,
            "max_tokens": 250,
            "messages": [{"role": "user", "content": prompt}],
        },
    )
    resp.raise_for_status()
    blocks = resp.json().get("content", [])
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    return _parse_ai_json(text)


def analyze_property_text(
    prop: dict[str, Any],
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """
    Evaluación textual con Gemini/Claude si están configurados.
    - Si hay claves configuradas y todos los proveedores fallan, devuelve 'pending' (fail-closed).
    - Si no hay ninguna clave configurada, devuelve heurística preliminar marcada como tal.
    Devuelve: {"decision": "accept"|"reject"|"pending", "suggested_offer": int|None, "notes": str}
    """
    gemini_key = (os.getenv("GEMINI_KEY") or "").strip()
    claude_key = (os.getenv("CLAUDE_KEY") or "").strip()

    if not gemini_key and not claude_key:
        price = prop.get("price")
        suggested = int(round(float(price) * 0.94)) if price else None
        return {
            "decision": "accept",
            "suggested_offer": suggested,
            "notes": "Evaluación heurística (sin clave IA)",
        }

    prompt_fields = (
        "id",
        "title",
        "address",
        "district",
        "neighborhood",
        "price",
        "size",
        "rooms",
        "floor",
        "hasLift",
        "hasParkingSpace",
        "daysSinceListing",
        "energyRating",
        "statusText",
        "housingType",
        "description",
    )
    # Excluir fotos y metadatos internos para no gastar el límite de caracteres en URLs.
    prompt_data = {k: prop[k] for k in prompt_fields if prop.get(k) not in (None, "")}
    prompt = (
        "Evalúa este piso en Madrid para compra residencial (sin reforma integral, "
        "sin okupas/nuda propiedad, buen encaje). Responde JSON estricto con "
        '{"decision":"accept|reject","suggested_offer":int,"notes":"breve"}. '
        f"Datos: {json.dumps(prompt_data, ensure_ascii=False)[:3500]}"
    )

    owns_client = client is None
    http = client or httpx.Client(timeout=20.0)
    errors: list[str] = []
    try:
        if gemini_key:
            try:
                parsed = _call_gemini(http, gemini_key, prompt)
                if parsed:
                    return parsed
                errors.append("gemini:invalid_json")
            except Exception as exc:
                errors.append(f"gemini:{type(exc).__name__}")
                print(f"AI_WARN provider=gemini error={exc}", file=sys.stderr, flush=True)

        if claude_key:
            try:
                parsed = _call_claude(http, claude_key, prompt)
                if parsed:
                    return parsed
                errors.append("claude:invalid_json")
            except Exception as exc:
                errors.append(f"claude:{type(exc).__name__}")
                print(f"AI_WARN provider=claude error={exc}", file=sys.stderr, flush=True)
    finally:
        if owns_client:
            http.close()

    detail = ", ".join(errors) if errors else "sin respuesta válida"
    return {
        "decision": "pending",
        "suggested_offer": None,
        "notes": f"IA no disponible ({detail}); pendiente de reintento",
    }


def inspect_property_images(
    prop: dict[str, Any],
    db: RadarDB,
    max_images: int = 3,
    client: httpx.Client | None = None,
) -> tuple[bool, str]:
    """
    Consulta la caché visual en SQLite (vision_cache) para las fotos del anuncio.
    No marca como 'pass' permanente imágenes que no han sido analizadas por un modelo de visión.
    Devuelve (ok_para_seguir, motivo).
    """
    urls = prop.get("photos") or prop.get("images") or []
    if not isinstance(urls, list) or not urls:
        return True, "sin fotos"

    selected = [str(u).strip() for u in urls[:max_images] if str(u).strip()]
    if not selected:
        return True, "sin fotos"

    owns_client = client is None
    http = client
    # Sin veredictos por hash en caché, descargar las imágenes no aporta información.
    hash_cache_active = db.has_hash_vision_cache()
    try:
        for url in selected:
            # Comprobar primero por URL normalizada sin descargar
            cached_url = db.get_vision_cache(image_cache_key(url))
            if cached_url is not None and cached_url[0] == "reject":
                return False, cached_url[1] or "render/IA en caché"

            if not hash_cache_active:
                continue

            if http is None:
                http = httpx.Client(timeout=12.0, follow_redirects=True)
            raw_bytes: bytes | None = None
            try:
                resp = http.get(url)
                if resp.status_code == 200 and resp.content:
                    raw_bytes = resp.content
            except Exception:
                raw_bytes = None

            if raw_bytes:
                cached_hash = db.get_vision_cache(image_cache_key(url, raw_bytes))
                if cached_hash is not None and cached_hash[0] == "reject":
                    return False, cached_hash[1] or "render/IA en caché"
    finally:
        if owns_client and http is not None:
            http.close()

    return True, "sin proveedor de visión activo"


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