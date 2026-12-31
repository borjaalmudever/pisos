# Idealista Radar (GitHub Actions + Telegram)

Pipeline automatizado en Python para vigilar inmuebles en venta en Madrid (Arganzuela y Puerta del Ángel), filtrarlos con criterios estrictos, evaluarlos con IA (Gemini/Claude) y enviar un informe único por Telegram.

## Configuración en GitHub Actions

Ve a `Settings > Secrets and variables > Actions` y define:

### Secrets obligatorios / recomendados
- `REALTY_KEYS`: claves de RealtyAPI separadas por comas (o saltos de línea).
- `TELEGRAM_BOT_TOKEN`: token del bot de Telegram.
- `TELEGRAM_CHAT_ID`: ID del chat o canal de destino.
- `GEMINI_KEY` (opcional): clave de Google Gemini para análisis textual.
- `CLAUDE_KEY` (opcional): clave de Anthropic Claude como respaldo.

### Variables (o secrets) de configuración
- `REALTY_API_URL` (opcional, por defecto `https://idealista.realtyapi.io`)
- `REALTY_API_HOST` (opcional, se envía en `x-realtyapi-host` si está definida)
- `REALTY_SEARCH_PATH` (opcional, por defecto `/search/bylocation`)
- `REALTY_LOC_ARGANZUELA`: `locationId` de Arganzuela.
- `REALTY_LOC_PUERTA_ANGEL`: `locationId` de Puerta del Ángel / Latina.
- `GEMINI_BASE_URL`, `GEMINI_MODEL` (opcional, por defecto `gemini-2.5-flash`)
- `CLAUDE_API_URL`, `CLAUDE_MODEL` (opcional, por defecto `claude-3-5-haiku-latest`)

## Persistencia de estado

El estado se guarda en SQLite (`data/estado.db`) dentro de la rama huérfana `state-db` con tres tablas principales:
- `properties`: historial, estado (`notified`, `rejected_hard`, `pending_ai`, `missing_data`, etc.) y datos normalizados.
- `keys_state`: cuarentena y cooldowns de claves RealtyAPI tras errores `401/402/403/429`.
- `vision_cache`: caché de veredictos visuales por URL o SHA-256 de imagen.

## Migración desde un `estado.json` antiguo

```bash
python -m scripts.importar_estado_json ruta/a/estado.json [carpeta_fichas_json]
```

## Ejecución local y tests

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m src.main
```
