from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

from src.ai import analyze_property_text, inspect_property_images
from src.db import RadarDB, approx_group_key, image_cache_key, parse_floor
from src.filters import hard_filter
from src import main as radar_main
from src.main import _process_item
from src.realty import RealtyPool, _normalizar_ficha, buscar_anuncios, fetch_properties
from src.telegram_notifier import _split_message, send_telegram_report


def _valid_prop(**overrides):
    base = {
        "id": "12345",
        "propertyCode": "12345",
        "operation": "sale",
        "title": "Luminoso piso en Arganzuela",
        "district": "Arganzuela",
        "neighborhood": "Delicias",
        "price": 380_000,
        "size": 95,
        "rooms": 3,
        "floor": "3º",
        "hasLift": True,
        "hasParkingSpace": True,
        "daysSinceListing": 2,
        "energyRating": "C",
        "description": "Piso exterior listo para entrar a vivir, no está ocupado.",
        "photos": ["https://example.com/p1.jpg"],
        "latitude": 40.40,
        "longitude": -3.69,
    }
    base.update(overrides)
    return base


class TestDBHelpers(unittest.TestCase):
    def test_parse_floor_variants(self):
        self.assertEqual(parse_floor(3), 3)
        self.assertEqual(parse_floor("3º"), 3)
        self.assertEqual(parse_floor("2ª exterior"), 2)
        self.assertEqual(parse_floor("bj"), 0)
        self.assertEqual(parse_floor("Bajo"), 0)
        self.assertEqual(parse_floor("entresuelo"), 0)
        self.assertEqual(parse_floor("sótano"), -1)
        self.assertIsNone(parse_floor(None))
        self.assertIsNone(parse_floor("desconocida"))

    def test_approx_group_key_uses_parsed_floor(self):
        p1 = _valid_prop(floor="2º", size=92)
        p2 = _valid_prop(floor=2, size=91)
        self.assertEqual(approx_group_key(p1), approx_group_key(p2))

    def test_upsert_preserves_notified_and_strips_raw(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            try:
                prop = _valid_prop(raw={"huge": "payload"})
                db.upsert_property("12345", prop, status="notified", reason="telegram_ok")
                row = db.get_property("12345")
                self.assertEqual(row["status"], "notified")
                self.assertNotIn("raw", json.loads(row["payload_json"]))

                result_status = db.upsert_property(
                    "12345",
                    prop,
                    status="seen",
                    reason="fetched",
                    preserve_statuses=("notified",),
                )
                self.assertEqual(result_status, "notified")
                self.assertEqual(db.get_property("12345")["status"], "notified")
            finally:
                db.close()


class TestFilters(unittest.TestCase):
    def test_valid_property_passes_even_with_negated_occupied(self):
        self.assertEqual(hard_filter(_valid_prop()), ("pass", ""))
        self.assertEqual(
            hard_filter(_valid_prop(description="Vivienda desocupada y recién pintada")),
            ("pass", ""),
        )
        self.assertEqual(
            hard_filter(_valid_prop(description="Inmueble sin ocupar")),
            ("pass", ""),
        )

    def test_rejects_occupied_and_bad_floor(self):
        status, reason = hard_filter(_valid_prop(description="Piso ocupado ilegalmente"))
        self.assertEqual(status, "rejected_hard")
        self.assertIn("ocupado", reason)

        status, _ = hard_filter(_valid_prop(floor="bj"))
        self.assertEqual(status, "rejected_hard")

    def test_rejects_above_400k_without_parking(self):
        status, reason = hard_filter(_valid_prop(price=450_000, hasParkingSpace=False))
        self.assertEqual(status, "rejected_hard")
        self.assertIn("garaje", reason)

    def test_missing_energy_returns_missing_data(self):
        status, reason = hard_filter(_valid_prop(energyRating=""))
        self.assertEqual(status, "missing_data")
        self.assertIn("CEE", reason)

    def test_energy_e_or_better_accepted(self):
        for rating in ("A", "B", "C", "D", "E", "e"):
            self.assertEqual(hard_filter(_valid_prop(energyRating=rating)), ("pass", ""))
        for rating in ("F", "G"):
            status, reason = hard_filter(_valid_prop(energyRating=rating))
            self.assertEqual(status, "rejected_hard")
            self.assertIn(f"CEE {rating}", reason)


class TestRealty(unittest.TestCase):
    def test_normalizar_ficha_unwraps_detail_and_extracts_filter_fields(self):
        raw = {
            "detail": {
                "propertyCode": "999",
                "operation": "sale",
                "priceInfo": {"amount": 420_000},
                "constructedArea": 100,
                "rooms": 3,
                "floor": "4º",
                "features": {"hasLift": True},
                "parkingSpace": {"hasParkingSpace": True},
                "energyCertification": {"energyRating": "b"},
                "daysSinceUpdate": 3,
                "neighborhood": "Puerta del Ángel",
                "multimedia": {"images": [{"url": "https://example.com/1.jpg"}]},
            }
        }
        norm = _normalizar_ficha(raw, "Latina")
        self.assertEqual(norm["id"], "999")
        self.assertEqual(norm["price"], 420_000)
        self.assertEqual(norm["size"], 100)
        self.assertTrue(norm["hasLift"])
        self.assertTrue(norm["hasParkingSpace"])
        self.assertEqual(norm["energyRating"], "B")
        self.assertEqual(norm["daysSinceListing"], 3)
        self.assertEqual(norm["photos"], ["https://example.com/1.jpg"])
        self.assertNotIn("raw", norm)

    def test_pool_sends_host_header(self):
        pool = RealtyPool(keys=["k1"], base_url="https://api.test", host="idealista.test")
        try:
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {"items": []}
            with patch.object(pool.client, "get", return_value=mock_resp) as mock_get:
                pool.get("/search/bylocation", {"location": "Madrid"})
                _, kwargs = mock_get.call_args
                self.assertEqual(kwargs["headers"]["x-realtyapi-key"], "k1")
                self.assertEqual(kwargs["headers"]["x-realtyapi-host"], "idealista.test")
        finally:
            pool.close()

    def test_fetch_properties_filters_puerta_angel_after_unwrap(self):
        wrapped_payload = {
            "items": [
                {
                    "detail": {
                        "propertyCode": "777",
                        "neighborhood": "Puerta del Ángel",
                        "price": 350_000,
                        "size": 88,
                    }
                },
                {
                    "detail": {
                        "propertyCode": "888",
                        "neighborhood": "Aluche",
                        "price": 320_000,
                        "size": 90,
                    }
                },
            ]
        }
        env = {
            "REALTY_LOC_ARGANZUELA": "",
            "REALTY_LOC_PUERTA_ANGEL": "loc-latina",
        }
        with patch.dict(os.environ, env, clear=False):
            with patch.object(RealtyPool, "get", return_value=wrapped_payload):
                items = fetch_properties(keys=["k1"], limit=10)
        self.assertEqual([i["id"] for i in items], ["777"])


class TestAIAndPipeline(unittest.TestCase):
    def test_ai_without_keys_returns_heuristic_note(self):
        with patch.dict(os.environ, {"GEMINI_KEY": "", "CLAUDE_KEY": ""}, clear=False):
            res = analyze_property_text(_valid_prop(price=400_000))
        self.assertEqual(res["decision"], "accept")
        self.assertEqual(res["suggested_offer"], 376_000)
        self.assertIn("heurística", res["notes"].lower())

    def test_ai_with_key_fails_closed_to_pending(self):
        mock_client = MagicMock(spec=httpx.Client)
        mock_client.post.side_effect = httpx.ConnectError("down")
        with patch.dict(os.environ, {"GEMINI_KEY": "bad-key", "CLAUDE_KEY": ""}, clear=False):
            res = analyze_property_text(_valid_prop(), client=mock_client)
        self.assertEqual(res["decision"], "pending")
        self.assertIsNone(res["suggested_offer"])

    def test_inspect_property_images_reads_photos_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            try:
                url = "https://example.com/render.jpg"
                db.set_vision_cache(image_cache_key(url), "reject", "render IA")
                ok, reason = inspect_property_images({"photos": [url]}, db=db)
                self.assertFalse(ok)
                self.assertEqual(reason, "render IA")
            finally:
                db.close()

    def test_process_item_does_not_downgrade_notified(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            try:
                prop = _valid_prop()
                db.upsert_property("12345", prop, status="notified", reason="telegram_ok")
                candidates, confirm = [], []
                outcome, _ = _process_item(prop, db, MagicMock(spec=httpx.Client), candidates, confirm)
                self.assertEqual(outcome, "already_notified")
                self.assertEqual(db.get_property("12345")["status"], "notified")
                self.assertEqual(candidates, [])
            finally:
                db.close()


class TestDBOptimizations(unittest.TestCase):
    def test_get_retryable_properties_skips_exhausted_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            try:
                for pid, attempts in (("e1", 5), ("e2", 6), ("ok1", 2)):
                    db.upsert_property(
                        prop_id=pid,
                        prop=_valid_prop(id=pid),
                        status="pending_ai",
                        reason="test",
                    )
                    db.conn.execute(
                        "UPDATE properties SET attempts = ? WHERE prop_id = ?", (attempts, pid)
                    )
                db.conn.commit()
                rows = db.get_retryable_properties(
                    statuses=("pending_ai", "missing_data"), limit=5, max_attempts=5
                )
                self.assertEqual([r["id"] for r in rows], ["ok1"])
            finally:
                db.close()

    def test_district_median_ppm2_odd_even_and_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            try:
                for pid, price in (("1", 100_000), ("2", 200_000), ("3", 300_000)):
                    db.upsert_property(
                        prop_id=pid,
                        prop=_valid_prop(id=pid, district="Arganzuela", price=price, size=100),
                        status="notified",
                    )
                self.assertEqual(db.district_median_ppm2("arganzuela"), 2000.0)
                self.assertEqual(db.district_median_ppm2("Arganzuela"), 2000.0)
                self.assertIsNone(db.district_median_ppm2("Latina"))

                db.upsert_property(
                    prop_id="4",
                    prop=_valid_prop(id="4", district="Arganzuela", price=400_000, size=100),
                    status="notified",
                )
                self.assertEqual(db.district_median_ppm2("Arganzuela"), 2500.0)
            finally:
                db.close()

    def test_has_hash_vision_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            try:
                self.assertFalse(db.has_hash_vision_cache())
                db.set_vision_cache(image_cache_key("https://example.com/a.jpg"), "reject", "url")
                self.assertFalse(db.has_hash_vision_cache())
                db.set_vision_cache(
                    image_cache_key("https://example.com/a.jpg", b"img"), "reject", "hash"
                )
                self.assertTrue(db.has_hash_vision_cache())
            finally:
                db.close()


class TestReportQueue(unittest.TestCase):
    def test_queue_fifo_dedup_and_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            try:
                db.queue_confirmations(
                    [
                        {"id": "a", "title": "A", "reason": "r1"},
                        {"id": "b", "title": "B", "reason": "r2"},
                        {"id": "a", "title": "A2", "reason": "r1b"},
                    ]
                )
                rows = db.get_queued_confirmations(limit=10)
                self.assertEqual([r["id"] for r in rows], ["a", "b"])
                self.assertEqual(rows[0]["title"], "A2")
                self.assertEqual(db.count_queued_confirmations(), 2)
                db.delete_queued_confirmations(["a"])
                self.assertEqual([r["id"] for r in db.get_queued_confirmations(10)], ["b"])
            finally:
                db.close()

    def test_queue_purges_expired_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            try:
                db.queue_confirmations([{"id": "old", "reason": "r"}])
                db.conn.execute("UPDATE report_queue SET queued_at = queued_at - 8 * 86400")
                db.conn.commit()
                self.assertEqual(db.get_queued_confirmations(10), [])
                self.assertEqual(db.count_queued_confirmations(), 0)

                db.queue_confirmations([{"id": "new", "reason": "r"}])
                db.conn.execute("UPDATE report_queue SET queued_at = queued_at - 8 * 86400")
                db.conn.commit()
                self.assertEqual(db.queue_confirmations([]), 0)
                self.assertEqual(db.count_queued_confirmations(), 0)
            finally:
                db.close()


class TestPipelineOptimizations(unittest.TestCase):
    def test_inspect_property_images_skips_download_without_hash_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            http = MagicMock(spec=httpx.Client)
            try:
                ok, _ = inspect_property_images(
                    {"photos": ["https://example.com/a.jpg"]}, db=db, client=http
                )
                self.assertTrue(ok)
                http.get.assert_not_called()
            finally:
                db.close()

    def test_inspect_property_images_downloads_when_hash_cache_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = RadarDB(str(Path(tmp) / "test.db"))
            url = "https://example.com/a.jpg"
            raw = b"image-bytes"
            db.set_vision_cache(image_cache_key(url, raw), "reject", "render IA")
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.content = raw
            http = MagicMock(spec=httpx.Client)
            http.get.return_value = mock_resp
            try:
                ok, reason = inspect_property_images({"photos": [url]}, db=db, client=http)
                self.assertFalse(ok)
                self.assertEqual(reason, "render IA")
                http.get.assert_called_once_with(url)
            finally:
                db.close()

    def test_ai_prompt_excludes_photos(self):
        captured: dict[str, str] = {}

        def fake_call(client, api_key, prompt):
            captured["prompt"] = prompt
            return {"decision": "accept", "suggested_offer": 360_000, "notes": "ok"}

        prop = _valid_prop(photos=["https://example.com/" + "x" * 500 + ".jpg"])
        with patch.dict(os.environ, {"GEMINI_KEY": "k", "CLAUDE_KEY": ""}, clear=False):
            with patch("src.ai._call_gemini", side_effect=fake_call):
                res = analyze_property_text(prop, client=MagicMock(spec=httpx.Client))
        self.assertEqual(res["decision"], "accept")
        self.assertNotIn("https://example.com/", captured["prompt"])
        self.assertIn("Luminoso piso", captured["prompt"])

    def test_buscar_anuncios_preserves_order_and_prunes(self):
        payload = {
            "items": [
                {"propertyCode": "1", "detail": {"propertyCode": "inner"}},
                {"other": {"propertyCode": "2"}},
            ]
        }
        out = buscar_anuncios(payload, [])
        self.assertEqual([a["propertyCode"] for a in out], ["1", "2"])

    def test_split_message_caps_single_long_line(self):
        chunks = _split_message(["x" * 9000], 100)
        self.assertEqual(chunks, ["x" * 100])

    def test_telegram_report_caps_long_fields(self):
        item = _valid_prop(title="T" * 600, ai_notes="N" * 2000)
        mock_client = MagicMock()
        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = mock_client
        with patch.dict(
            os.environ,
            {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"},
            clear=False,
        ):
            with patch("src.telegram_notifier.httpx.Client", return_value=mock_ctx):
                sent = send_telegram_report([item], [], {})
        self.assertTrue(sent)
        text = mock_client.post.call_args.kwargs["json"]["text"]
        self.assertLessEqual(max(len(line) for line in text.splitlines()), 3900)
        self.assertNotIn("T" * 141, text)

    def test_telegram_report_does_not_send_without_candidates(self):
        mock_ctx = MagicMock()
        with patch.dict(
            os.environ,
            {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"},
            clear=False,
        ):
            with patch("src.telegram_notifier.httpx.Client", return_value=mock_ctx):
                sent = send_telegram_report(
                    [], [{"id": "1", "title": "Dudoso", "reason": "sin CEE"}], {}
                )
        self.assertFalse(sent)
        mock_ctx.__enter__.return_value.post.assert_not_called()

    def test_main_queues_dudosos_until_candidate_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "test.db")
            dudoso = _valid_prop(id="999", title="Dudoso 999", energyRating="")
            candidate = _valid_prop(id="888", title="Candidato 888", energyRating="E")
            env = {
                "RADAR_DB_PATH": db_path,
                "REALTY_KEYS": "k1",
                "GEMINI_KEY": "",
                "CLAUDE_KEY": "",
                "TELEGRAM_BOT_TOKEN": "t",
                "TELEGRAM_CHAT_ID": "c",
                "MAX_FICHAS": "10",
                "MAX_PENDIENTES": "10",
                "TIME_BUDGET_SECONDS": "60",
            }
            mock_resp = MagicMock()
            mock_client = MagicMock()
            mock_client.__enter__.return_value.post.return_value = mock_resp

            with patch.dict(os.environ, env, clear=False):
                with patch("src.main.fetch_properties", return_value=[dudoso]):
                    with patch("src.telegram_notifier.httpx.Client", return_value=mock_client):
                        self.assertEqual(radar_main.main(), 0)
                mock_client.__enter__.return_value.post.assert_not_called()
                db = RadarDB(db_path)
                try:
                    self.assertEqual([r["id"] for r in db.get_queued_confirmations(10)], ["999"])
                finally:
                    db.close()

                with patch("src.main.fetch_properties", return_value=[candidate]):
                    with patch("src.telegram_notifier.httpx.Client", return_value=mock_client):
                        self.assertEqual(radar_main.main(), 0)
                text = mock_client.__enter__.return_value.post.call_args.kwargs["json"]["text"]
                self.assertIn("Por confirmar / Dudosos", text)
                self.assertIn("Dudoso 999", text)
                self.assertIn("Candidato 888", text)
                db = RadarDB(db_path)
                try:
                    self.assertEqual(db.get_queued_confirmations(10), [])
                    self.assertEqual(db.get_property("888")["status"], "notified")
                finally:
                    db.close()

    def test_main_removes_queued_dudoso_promoted_to_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "test.db")
            db = RadarDB(db_path)
            try:
                db.queue_confirmations(
                    [{"id": "777", "title": "Promocionado 777", "reason": "sin CEE"}]
                )
            finally:
                db.close()

            candidate = _valid_prop(id="777", title="Promocionado 777", energyRating="E")
            env = {
                "RADAR_DB_PATH": db_path,
                "REALTY_KEYS": "k1",
                "GEMINI_KEY": "",
                "CLAUDE_KEY": "",
                "TELEGRAM_BOT_TOKEN": "t",
                "TELEGRAM_CHAT_ID": "c",
                "MAX_FICHAS": "10",
                "MAX_PENDIENTES": "10",
                "TIME_BUDGET_SECONDS": "60",
            }
            mock_client = MagicMock()
            mock_client.__enter__.return_value.post.return_value = MagicMock()
            with patch.dict(os.environ, env, clear=False):
                with patch("src.main.fetch_properties", return_value=[candidate]):
                    with patch("src.telegram_notifier.httpx.Client", return_value=mock_client):
                        self.assertEqual(radar_main.main(), 0)
            text = mock_client.__enter__.return_value.post.call_args.kwargs["json"]["text"]
            self.assertIn("Promocionado 777", text)
            self.assertNotIn("Por confirmar / Dudosos", text)
            db = RadarDB(db_path)
            try:
                self.assertEqual(db.get_queued_confirmations(10), [])
                self.assertEqual(db.get_property("777")["status"], "notified")
            finally:
                db.close()

    def test_main_drops_expired_dudosos(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "test.db")
            db = RadarDB(db_path)
            try:
                db.queue_confirmations([{"id": "old", "title": "Obsoleto 111", "reason": "r"}])
                db.conn.execute("UPDATE report_queue SET queued_at = queued_at - 8 * 86400")
                db.conn.commit()
            finally:
                db.close()

            candidate = _valid_prop(id="222", title="Candidato 222")
            env = {
                "RADAR_DB_PATH": db_path,
                "REALTY_KEYS": "k1",
                "GEMINI_KEY": "",
                "CLAUDE_KEY": "",
                "TELEGRAM_BOT_TOKEN": "t",
                "TELEGRAM_CHAT_ID": "c",
                "MAX_FICHAS": "10",
                "MAX_PENDIENTES": "10",
                "TIME_BUDGET_SECONDS": "60",
            }
            mock_client = MagicMock()
            mock_client.__enter__.return_value.post.return_value = MagicMock()
            with patch.dict(os.environ, env, clear=False):
                with patch("src.main.fetch_properties", return_value=[candidate]):
                    with patch("src.telegram_notifier.httpx.Client", return_value=mock_client):
                        self.assertEqual(radar_main.main(), 0)
            text = mock_client.__enter__.return_value.post.call_args.kwargs["json"]["text"]
            self.assertIn("Candidato 222", text)
            self.assertNotIn("Obsoleto 111", text)
            db = RadarDB(db_path)
            try:
                self.assertEqual(db.get_queued_confirmations(10), [])
            finally:
                db.close()

    def test_main_continues_retries_when_fetch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "test.db")
            db = RadarDB(db_path)
            try:
                db.upsert_property(
                    prop_id="12345",
                    prop=_valid_prop(),
                    status="pending_ai",
                    reason="test",
                    increment_attempts=True,
                )
            finally:
                db.close()

            env = {
                "RADAR_DB_PATH": db_path,
                "REALTY_KEYS": "k1",
                "GEMINI_KEY": "",
                "CLAUDE_KEY": "",
                "TELEGRAM_BOT_TOKEN": "t",
                "TELEGRAM_CHAT_ID": "c",
                "MAX_FICHAS": "5",
                "MAX_PENDIENTES": "5",
                "TIME_BUDGET_SECONDS": "60",
            }
            mock_resp = MagicMock()
            mock_client = MagicMock()
            mock_client.__enter__.return_value.post.return_value = mock_resp
            with patch.dict(os.environ, env, clear=False):
                with patch(
                    "src.main.fetch_properties", side_effect=RuntimeError("all keys quarantined")
                ):
                    with patch("src.telegram_notifier.httpx.Client", return_value=mock_client):
                        rc = radar_main.main()
            self.assertEqual(rc, 0)
            db2 = RadarDB(db_path)
            try:
                self.assertEqual(db2.get_property("12345")["status"], "notified")
            finally:
                db2.close()


if __name__ == "__main__":
    unittest.main()
