from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any


_FLOOR_INT_RE = re.compile(r"^\s*(-?\d+)\s*(?:º|ª|o|a|planta)?\b", re.IGNORECASE)
REPORT_QUEUE_TTL_SECONDS = 7 * 24 * 3600


def parse_floor(floor_raw: Any) -> int | None:
    """Normaliza valores de planta (int o str como '2º', 'bj', 'en', 'sótano')."""
    if floor_raw is None or isinstance(floor_raw, bool):
        return None
    if isinstance(floor_raw, int):
        return floor_raw
    if isinstance(floor_raw, float):
        return int(floor_raw)

    text = str(floor_raw).strip().lower()
    if not text:
        return None
    if any(k in text for k in ("sótano", "sotano", "semisótano", "semisotano")) or text == "ss":
        return -1
    if any(k in text for k in ("bajo", "entresuelo", "entreplanta", "planta baja")) or text in ("bj", "pb", "en"):
        return 0
    m = _FLOOR_INT_RE.match(text)
    if m:
        return int(m.group(1))
    return None


def key_fingerprint(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


def image_cache_key(url: str, data: bytes | None = None) -> str:
    if data:
        return "sha256:" + hashlib.sha256(data).hexdigest()
    clean_url = url.split("?", 1)[0].strip()
    return "url:" + hashlib.sha256(clean_url.encode("utf-8")).hexdigest()


def approx_group_key(prop: dict[str, Any]) -> str:
    district = str(prop.get("district") or prop.get("neighborhood") or "madrid").strip().lower()
    floor_parsed = parse_floor(prop.get("floor"))
    floor_val = floor_parsed if floor_parsed is not None else -99

    size = prop.get("size")
    try:
        size_bucket = int(round(float(size) / 5.0) * 5) if size is not None else -1
    except (TypeError, ValueError):
        size_bucket = -1

    lat = prop.get("latitude")
    lon = prop.get("longitude")
    try:
        lat_r = f"{float(lat):.3f}" if lat is not None else "na"
        lon_r = f"{float(lon):.3f}" if lon is not None else "na"
        geo_part = f"{lat_r},{lon_r}"
    except (TypeError, ValueError):
        geo_part = district

    return f"{geo_part}|f:{floor_val}|s:{size_bucket}"


class RadarDB:
    def __init__(self, db_path: str = "data/estado.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS properties (
                prop_id TEXT PRIMARY KEY,
                group_key TEXT,
                district TEXT,
                price INTEGER,
                size REAL,
                price_per_m2 REAL,
                floor INTEGER,
                status TEXT NOT NULL,
                reason TEXT,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_retry_at REAL NOT NULL DEFAULT 0,
                payload_json TEXT,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_properties_status_retry
                ON properties(status, next_retry_at);
            CREATE INDEX IF NOT EXISTS idx_properties_group
                ON properties(group_key);
            CREATE INDEX IF NOT EXISTS idx_properties_group_status
                ON properties(group_key, status);
            CREATE INDEX IF NOT EXISTS idx_properties_district_ppm2
                ON properties(district, price_per_m2);
            CREATE INDEX IF NOT EXISTS idx_properties_lower_district_ppm2
                ON properties(LOWER(district), price_per_m2);

            CREATE TABLE IF NOT EXISTS keys_state (
                key_hash TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'ok',
                failures INTEGER NOT NULL DEFAULT 0,
                cooldown_until REAL NOT NULL DEFAULT 0,
                last_error TEXT,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS vision_cache (
                cache_key TEXT PRIMARY KEY,
                verdict TEXT NOT NULL,
                reason TEXT,
                checked_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS report_queue (
                prop_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                queued_at REAL NOT NULL
            );
            """
        )
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.commit()
        finally:
            self.conn.close()

    # --- Propiedades y estados ---

    def get_property(self, prop_id: str) -> sqlite3.Row | None:
        cur = self.conn.execute("SELECT * FROM properties WHERE prop_id = ?", (prop_id,))
        return cur.fetchone()

    def upsert_property(
        self,
        prop_id: str,
        prop: dict[str, Any],
        status: str,
        reason: str = "",
        retry_after_seconds: float = 0.0,
        increment_attempts: bool = False,
        preserve_statuses: tuple[str, ...] = (),
    ) -> str:
        now = time.time()
        existing = self.get_property(prop_id)
        if existing is not None and preserve_statuses and existing["status"] in preserve_statuses:
            return str(existing["status"])

        attempts = (existing["attempts"] if existing else 0) + (1 if increment_attempts else 0)
        next_retry = now + retry_after_seconds if retry_after_seconds > 0 else 0.0

        price = prop.get("price")
        size = prop.get("size")
        ppm2 = None
        try:
            if price and size and float(size) > 0:
                ppm2 = round(float(price) / float(size), 2)
        except (TypeError, ValueError):
            ppm2 = None

        floor_int = parse_floor(prop.get("floor"))

        district = str(prop.get("district") or prop.get("neighborhood") or "desconocido").strip()
        group_key = approx_group_key(prop)
        compact_prop = {k: v for k, v in prop.items() if k not in ("raw", "_attempts")}
        payload_json = json.dumps(compact_prop, ensure_ascii=False)

        with self.conn:
            self.conn.execute(
                """
                INSERT INTO properties (
                    prop_id, group_key, district, price, size, price_per_m2,
                    floor, status, reason, attempts, next_retry_at, payload_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(prop_id) DO UPDATE SET
                    group_key = excluded.group_key,
                    district = excluded.district,
                    price = COALESCE(excluded.price, properties.price),
                    size = COALESCE(excluded.size, properties.size),
                    price_per_m2 = COALESCE(excluded.price_per_m2, properties.price_per_m2),
                    floor = COALESCE(excluded.floor, properties.floor),
                    status = excluded.status,
                    reason = excluded.reason,
                    attempts = excluded.attempts,
                    next_retry_at = excluded.next_retry_at,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    prop_id,
                    group_key,
                    district,
                    price,
                    size,
                    ppm2,
                    floor_int,
                    status,
                    reason,
                    attempts,
                    next_retry,
                    payload_json,
                    now,
                ),
            )
        return status

    def get_retryable_properties(
        self,
        statuses: tuple[str, ...],
        limit: int,
        max_attempts: int | None = None,
    ) -> list[dict[str, Any]]:
        if not statuses or limit <= 0:
            return []
        now = time.time()
        placeholders = ",".join("?" for _ in statuses)
        attempts_clause = "AND attempts < ?" if max_attempts is not None else ""
        params: list[Any] = [*statuses, now]
        if max_attempts is not None:
            params.append(max_attempts)
        params.append(limit)
        sql = f"""
            SELECT prop_id, attempts, payload_json
            FROM properties
            WHERE status IN ({placeholders})
              AND next_retry_at <= ?
              {attempts_clause}
            ORDER BY next_retry_at ASC, updated_at ASC
            LIMIT ?
        """
        rows = self.conn.execute(sql, params).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            try:
                data = json.loads(r["payload_json"] or "{}")
            except json.JSONDecodeError:
                data = {}
            data.setdefault("id", r["prop_id"])
            data["_attempts"] = r["attempts"]
            results.append(data)
        return results

    def is_group_already_notified(self, group_key: str) -> bool:
        if not group_key:
            return False
        row = self.conn.execute(
            "SELECT 1 FROM properties WHERE group_key = ? AND status = 'notified' LIMIT 1",
            (group_key,),
        ).fetchone()
        return row is not None

    def district_median_ppm2(self, district: str) -> float | None:
        if not district:
            return None
        where = """
            WHERE LOWER(district) = LOWER(?)
              AND price_per_m2 IS NOT NULL
              AND price_per_m2 > 500
              AND price_per_m2 < 25000
        """
        name = district.strip()
        count_row = self.conn.execute(
            f"SELECT COUNT(*) AS n FROM properties {where}", (name,)
        ).fetchone()
        n = int(count_row["n"]) if count_row else 0
        if n == 0:
            return None
        offset = (n - 1) // 2
        limit = 2 if n % 2 == 0 else 1
        rows = self.conn.execute(
            f"SELECT price_per_m2 FROM properties {where} "
            "ORDER BY price_per_m2 ASC LIMIT ? OFFSET ?",
            (name, limit, offset),
        ).fetchall()
        vals = [float(r["price_per_m2"]) for r in rows]
        if not vals:
            return None
        return sum(vals) / len(vals)

    # --- Cuarentena / TTL de claves ---

    def is_key_available(self, api_key: str) -> bool:
        kh = key_fingerprint(api_key)
        row = self.conn.execute(
            "SELECT cooldown_until FROM keys_state WHERE key_hash = ?",
            (kh,),
        ).fetchone()
        if not row:
            return True
        return float(row["cooldown_until"]) <= time.time()

    def mark_key_ok(self, api_key: str) -> None:
        kh = key_fingerprint(api_key)
        now = time.time()
        self.conn.execute(
            """
            INSERT INTO keys_state (key_hash, status, failures, cooldown_until, last_error, updated_at)
            VALUES (?, 'ok', 0, 0, NULL, ?)
            ON CONFLICT(key_hash) DO UPDATE SET
                status = 'ok',
                failures = 0,
                cooldown_until = 0,
                last_error = NULL,
                updated_at = excluded.updated_at
            """,
            (kh, now),
        )
        self.conn.commit()

    def quarantine_key(self, api_key: str, reason: str, cooldown_seconds: float = 21600.0) -> None:
        kh = key_fingerprint(api_key)
        now = time.time()
        existing = self.conn.execute(
            "SELECT failures FROM keys_state WHERE key_hash = ?",
            (kh,),
        ).fetchone()
        failures = (existing["failures"] if existing else 0) + 1
        until = now + cooldown_seconds
        self.conn.execute(
            """
            INSERT INTO keys_state (key_hash, status, failures, cooldown_until, last_error, updated_at)
            VALUES (?, 'quarantined', ?, ?, ?, ?)
            ON CONFLICT(key_hash) DO UPDATE SET
                status = 'quarantined',
                failures = excluded.failures,
                cooldown_until = MAX(keys_state.cooldown_until, excluded.cooldown_until),
                last_error = excluded.last_error,
                updated_at = excluded.updated_at
            """,
            (kh, failures, until, reason[:300], now),
        )
        self.conn.commit()

    # --- Caché de visión ---

    def has_hash_vision_cache(self) -> bool:
        """Indica si existe algún veredicto por SHA-256 que justifique descargar fotos."""
        row = self.conn.execute(
            "SELECT 1 FROM vision_cache "
            "WHERE cache_key >= 'sha256:' AND cache_key < 'sha256;' LIMIT 1"
        ).fetchone()
        return row is not None

    def get_vision_cache(self, cache_key: str) -> tuple[str, str] | None:
        row = self.conn.execute(
            "SELECT verdict, reason FROM vision_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        if not row:
            return None
        return str(row["verdict"]), str(row["reason"] or "")

    def set_vision_cache(self, cache_key: str, verdict: str, reason: str = "") -> None:
        now = time.time()
        self.conn.execute(
            """
            INSERT INTO vision_cache (cache_key, verdict, reason, checked_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                verdict = excluded.verdict,
                reason = excluded.reason,
                checked_at = excluded.checked_at
            """,
            (cache_key, verdict, reason[:300], now),
        )
        self.conn.commit()

    # --- Cola de dudosos para el siguiente informe ---

    def queue_confirmations(
        self,
        items: Iterable[dict[str, Any]],
        ttl_seconds: float = REPORT_QUEUE_TTL_SECONDS,
    ) -> int:
        """Guarda dudosos deduplicados por ID, purga caducados y devuelve los vivos."""
        now = time.time()
        cutoff = now - ttl_seconds
        with self.conn:
            self.conn.execute("DELETE FROM report_queue WHERE queued_at < ?", (cutoff,))
            for item in items:
                pid = str(item.get("id") or item.get("propertyCode") or "").strip()
                if not pid:
                    continue
                compact = {k: v for k, v in item.items() if k not in ("raw", "_attempts")}
                self.conn.execute(
                    """
                    INSERT INTO report_queue (prop_id, payload_json, reason, queued_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(prop_id) DO UPDATE SET
                        payload_json = excluded.payload_json,
                        reason = excluded.reason,
                        queued_at = excluded.queued_at
                    """,
                    (
                        pid,
                        json.dumps(compact, ensure_ascii=False),
                        str(item.get("reason") or "")[:300],
                        now,
                    ),
                )
        return self.count_queued_confirmations(ttl_seconds=ttl_seconds)

    def get_queued_confirmations(
        self,
        limit: int,
        ttl_seconds: float = REPORT_QUEUE_TTL_SECONDS,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        cutoff = time.time() - ttl_seconds
        with self.conn:
            self.conn.execute("DELETE FROM report_queue WHERE queued_at < ?", (cutoff,))
            rows = self.conn.execute(
                "SELECT payload_json, reason FROM report_queue "
                "ORDER BY queued_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            try:
                data = json.loads(r["payload_json"] or "{}")
            except json.JSONDecodeError:
                data = {}
            if not data.get("reason"):
                data["reason"] = r["reason"] or "pendiente"
            results.append(data)
        return results

    def delete_queued_confirmations(self, prop_ids: Iterable[str]) -> None:
        ids = [str(pid).strip() for pid in prop_ids if str(pid).strip()]
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        with self.conn:
            self.conn.execute(
                f"DELETE FROM report_queue WHERE prop_id IN ({placeholders})", ids
            )

    def count_queued_confirmations(
        self,
        ttl_seconds: float = REPORT_QUEUE_TTL_SECONDS,
    ) -> int:
        cutoff = time.time() - ttl_seconds
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM report_queue WHERE queued_at >= ?", (cutoff,)
        ).fetchone()
        return int(row["n"]) if row else 0
