import base64

MODELOS_VISION_GEMINI = [
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
]


def extraer_thumbnails(ficha: dict[str, Any], limite: int = 4) -> list[str]:
    urls: list[str] = []
    vistas: set[str] = set()

    def _recolectar(obj: Any) -> None:
        if len(urls) >= limite:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in {"url", "src", "thumbnail", "imageUrl"} and isinstance(v, str):
                    u = v.strip()
                    if u.startswith(("http://", "https://")) and any(
                        ext in u.lower() for ext in (".jpg", ".jpeg", ".png", ".webp", "img", "photo")
                    ):
                        if u not in vistas:
                            vistas.add(u)
                            urls.append(u)
                            if len(urls) >= limite:
                                return
                else:
                    _recolectar(v)
        elif isinstance(obj, list):
            for item in obj:
                _recolectar(item)
                if len(urls) >= limite:
                    return

    _recolectar(ficha)
    return urls


def _descargar_imagenes(urls: list[str], max_bytes: int = 1_500_000) -> list[tuple[str, bytes]]:
    descargadas: list[tuple[str, bytes]] = []
    with httpx.Client(timeout=12.0, follow_redirects=True) as client:
        for u in urls:
            try:
                resp = client.get(u)
                if resp.status_code != 200:
                    continue
                ctype = (resp.headers.get("content-type") or "").lower()
                if "image" not in ctype and not u.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                    continue
                data = resp.content
                if not data or len(data) > max_bytes:
                    continue
                mime = "image/jpeg"
                if "png" in ctype or u.lower().endswith(".png"):
                    mime = "image/png"
                elif "webp" in ctype or u.lower().endswith(".webp"):
                    mime = "image/webp"
                descargadas.append((mime, data))
            except Exception:
                continue
    return descargadas


def verificar_reforma_y_fotos_ia(
    p: dict[str, Any],
    thumbnails: list[str],
    gemini_key: str,
    claude_key: str,
) -> dict[str, Any]:
    """
    Segundo filtro solo para APTOS:
    - Descarta fotos si parecen generadas por IA / renders.
    - Si el modelo elegido no soporta visión o no hay fotos válidas, omite el paso.
    - Devuelve {"estado": "apto" | "dudoso" | "no", "motivo": str | None}.
    """
    if not thumbnails:
        return {"estado": "apto", "motivo": None}

    imagenes = _descargar_imagenes(thumbnails[:4])
    if not imagenes:
        return {"estado": "apto", "motivo": None}

    gemini_base = _normalizar_url(os.environ.get("GEMINI_BASE_URL"), DEFAULT_GEMINI_BASE)
    claude_url = _normalizar_url(os.environ.get("CLAUDE_API_URL"), DEFAULT_CLAUDE_URL)

    prompt = (
        "Inspecciona estas fotos de un piso en venta en Madrid. "
        "1) Identifica si alguna foto parece generada por IA, render arquitectónico o infografía (ignórala para juzgar el estado real). "
        "2) Con las fotos reales restantes, indica si requiere reforma considerable/integral. "
        "Responde SOLO JSON: {\"fotos_ia\": bool, \"reforma_considerable\": bool, \"motivo\": str}."
    )

    with httpx.Client(timeout=35.0) as client:
        if gemini_key:
            for modelo in MODELOS_VISION_GEMINI:
                parts: list[dict[str, Any]] = [{"text": prompt}]
                for mime, data in imagenes:
                    parts.append(
                        {
                            "inline_data": {
                                "mime_type": mime,
                                "data": base64.b64encode(data).decode("ascii"),
                            }
                        }
                    )
                try:
                    resp = client.post(
                        f"{gemini_base}/models/{modelo}:generateContent",
                        headers={"x-goog-api-key": gemini_key},
                        json={
                            "contents": [{"parts": parts}],
                            "generationConfig": {"responseMimeType": "application/json"},
                        },
                    )
                    if resp.status_code == 200:
                        raw = (
                            resp.json()
                            .get("candidates", [{}])[0]
                            .get("content", {})
                            .get("parts", [{}])[0]
                            .get("text", "")
                        )
                        parsed = json.loads(_extraer_json(raw))
                        if parsed.get("reforma_considerable") is True:
                            return {"estado": "no", "motivo": parsed.get("motivo") or "reforma en fotos"}
                        if parsed.get("fotos_ia") is True:
                            p["riesgos"] = (
                                (p.get("riesgos") or "") + " Posibles fotos generadas por IA (descartadas)."
                            ).strip()
                            return {"estado": "dudoso", "motivo": "fotos IA, verificar estado"}
                        return {"estado": "apto", "motivo": None}
                except Exception:
                    continue

        if claude_key:
            try:
                content: list[dict[str, Any]] = []
                for mime, data in imagenes:
                    content.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": mime,
                                "data": base64.b64encode(data).decode("ascii"),
                            },
                        }
                    )
                content.append({"type": "text", "text": prompt})
                resp = client.post(
                    claude_url,
                    headers={
                        "x-api-key": claude_key,
                        "anthropic-version": "2023-06-01",
                    },
                    json={"model": MODELO_CLAUDE, "max_tokens": 300, "messages": [{"role": "user", "content": content}]},
                )
                if resp.status_code == 200:
                    raw = "\n".join(c.get("text", "") for c in resp.json().get("content", []))
                    parsed = json.loads(_extraer_json(raw))
                    if parsed.get("reforma_considerable") is True:
                        return {"estado": "no", "motivo": parsed.get("motivo") or "reforma en fotos"}
                    if parsed.get("fotos_ia") is True:
                        return {"estado": "dudoso", "motivo": "fotos IA, verificar estado"}
                    return {"estado": "apto", "motivo": None}
            except Exception:
                pass

    # Si el modelo no acepta visión o falla, omitimos este paso sin bloquear el informe
    return {"estado": "apto", "motivo": None}
