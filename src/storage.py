from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

DB_PATH = Path("data/estado.db")


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS vistos (
            id TEXT PRIMARY KEY,
            precio INTEGER,
            actualizado_en TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cola (
            id TEXT PRIMARY KEY,
            score REAL DEFAULT 0,
            intentos INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pendientes_ia (
            id TEXT PRIMARY KEY,
            ficha_json TEXT NOT NULL,
            intentos_ia INTEGER DEFAULT 0
        )
        """
    )
    conn.commit()
    return conn


def get_vistos_map(conn: sqlite3.Connection) -> dict[str, int | None]:
    rows = conn.execute("SELECT id, precio FROM vistos").fetchall()
    return {str(r["id"]): r["precio"] for r in rows}


def upsert_visto(conn: sqlite3.Connection, prop_id: str, precio: int | None) -> None:
    conn.execute(
        """
        INSERT INTO vistos (id, precio, actualizado_en)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(id) DO UPDATE SET
            precio = COALESCE(excluded.precio, vistos.precio),
            actualizado_en = CURRENT_TIMESTAMP
        """,
        (str(prop_id), precio),
    )


def en_cola_o_pendiente(conn: sqlite3.Connection, prop_id: str) -> bool:
    r1 = conn.execute("SELECT 1 FROM cola WHERE id = ?", (str(prop_id),)).fetchone()
    if r1:
        return True
    r2 = conn.execute("SELECT 1 FROM pendientes_ia WHERE id = ?", (str(prop_id),)).fetchone()
    return r2 is not None


def upsert_cola(conn: sqlite3.Connection, prop_id: str, score: float, intentos: int = 0) -> None:
    conn.execute(
        """
        INSERT INTO cola (id, score, intentos)
        VALUES (?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            score = excluded.score,
            intentos = excluded.intentos
        """,
        (str(prop_id), float(score), int(intentos)),
    )


def borrar_cola(conn: sqlite3.Connection, prop_id: str) -> None:
    conn.execute("DELETE FROM cola WHERE id = ?", (str(prop_id),))


def listar_cola(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, score, intentos FROM cola ORDER BY score DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in rows]


def contar_cola(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM cola").fetchone()[0])


def contar_vistos(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM vistos").fetchone()[0])


def guardar_pendiente_ia(conn: sqlite3.Connection, prop_id: str, ficha: dict[str, Any], intentos_ia: int = 1) -> None:
    conn.execute(
        """
        INSERT INTO pendientes_ia (id, ficha_json, intentos_ia)
        VALUES (?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            ficha_json = excluded.ficha_json,
            intentos_ia = excluded.intentos_ia
        """,
        (str(prop_id), json.dumps(ficha, ensure_ascii=False), int(intentos_ia)),
    )


def listar_pendientes_ia(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, ficha_json, intentos_ia FROM pendientes_ia ORDER BY intentos_ia ASC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in rows]


def borrar_pendiente_ia(conn: sqlite3.Connection, prop_id: str) -> None:
    conn.execute("DELETE FROM pendientes_ia WHERE id = ?", (str(prop_id),))


def contar_pendientes_ia(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM pendientes_ia").fetchone()[0])
