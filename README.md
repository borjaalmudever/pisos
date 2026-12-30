# Idealista Radar (GitHub Actions)

1. Crea los secrets en GitHub (`Settings > Secrets and variables > Actions`):
   - `REALTY_KEYS` (claves separadas por comas)
   - `GEMINI_KEY`, `CLAUDE_KEY`
   - `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `MAIL_TO`
2. Para importar tu `estado.json` de Drive antes de la primera pasada:
   `python -m scripts.importar_estado_json ruta/estado.json ruta/RealtyCache_Pendientes`
3. Lanza el workflow manualmente con `max_fichas: 40` para drenar la cola acumulada.