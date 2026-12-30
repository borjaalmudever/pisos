from __future__ import annotations

import json
import sys
from pathlib import Path

from src.storage import get_conn, guardar_pendiente_ia, upsert_cola, upsert_visto


def main() -> None:
    if len(sys.argv) < 2:
        print("Uso: python -m scripts.importar_estado_json ruta/a/estado.json [carpeta_fichas_json]")
        sys.exit(1)

    estado_path = Path(sys.argv[1])
    fichas_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    data = json.loads(estado_path.read_text(encoding="utf-8"))

    conn = get_conn()
    for v in data.get("vistos", []):
        upsert_visto(conn, str(v["id"]), v.get("precio"))
    for c in data.get("cola", []):
        upsert_cola(conn, str(c["id"]), float(c.get("score") or 0), int(c.get("intentos") or 0))
    for p in data.get("pendientesIA", []):
        pid = str(p["id"] if isinstance(p, dict) else p)
        intentos = int(p.get("intentosIA") or 1) if isinstance(p, dict) else 1
        if fichas_dir and (fichas_dir / f"{pid}.json").exists():
            ficha = json.loads((fichas_dir / f"{pid}.json").read_text(encoding="utf-8"))
            guardar_pendiente_ia(conn, pid, ficha, intentos)

    conn.commit()
    conn.close()
    print("Importación completada en data/estado.db")


if __name__ == "__main__":
    main()
