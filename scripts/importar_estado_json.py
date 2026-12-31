from __future__ import annotations

import json
import sys
from pathlib import Path

from src.db import RadarDB


def main() -> None:
    if len(sys.argv) < 2:
        print("Uso: python -m scripts.importar_estado_json ruta/a/estado.json [carpeta_fichas_json]")
        sys.exit(1)

    estado_path = Path(sys.argv[1])
    fichas_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    data = json.loads(estado_path.read_text(encoding="utf-8"))

    db = RadarDB()
    vistos_n = 0
    cola_n = 0
    pendientes_n = 0

    try:
        for v in data.get("vistos", []):
            pid = str(v["id"] if isinstance(v, dict) else v).strip()
            if not pid:
                continue
            price = v.get("precio") if isinstance(v, dict) else None
            db.upsert_property(
                prop_id=pid,
                prop={"id": pid, "price": price},
                status="notified",
                reason="importado_estado_json",
            )
            vistos_n += 1

        for c in data.get("cola", []):
            pid = str(c["id"] if isinstance(c, dict) else c).strip()
            if not pid:
                continue
            db.upsert_property(
                prop_id=pid,
                prop={"id": pid},
                status="pending_ai",
                reason="importado_cola",
                preserve_statuses=("notified",),
            )
            cola_n += 1

        for p in data.get("pendientesIA", []):
            pid = str(p["id"] if isinstance(p, dict) else p).strip()
            if not pid:
                continue
            ficha = {"id": pid}
            if fichas_dir and (fichas_dir / f"{pid}.json").exists():
                loaded = json.loads((fichas_dir / f"{pid}.json").read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    ficha = {**loaded, "id": pid}
            db.upsert_property(
                prop_id=pid,
                prop=ficha,
                status="pending_ai",
                reason="importado_pendiente_ia",
                preserve_statuses=("notified",),
            )
            pendientes_n += 1
    finally:
        db.close()

    print(
        f"Importación completada en data/estado.db "
        f"(vistos={vistos_n}, cola={cola_n}, pendientes_ia={pendientes_n})"
    )


if __name__ == "__main__":
    main()
