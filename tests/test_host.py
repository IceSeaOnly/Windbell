import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import store
import native


class HostTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for module in (store, native):
            change = patch.object(module, "ROOT", root)
            change.start()
            self.addCleanup(change.stop)
        self.db = store.open_db()
        self.addCleanup(self.db.close)
        self.sample = dict(
            site="editor.example",
            origin="https://collector.example",
            path="/v2/p",
            method="POST",
            type="ping",
            flags=["click", "viewport"],
            count=5,
            small=5,
        )

    def ingest(self, batch=None, **overrides):
        return native.dispatch(
            self.db,
            dict(op="ingest", batch=batch or str(uuid.uuid4()), samples=[self.sample | overrides]),
        )

    def test_duplicate_retry(self):
        self.ingest("stable")
        self.ingest("stable")
        self.assertEqual(self.row()["hits"], 5)
        self.assertFalse(self.ingest()["pending"])  # cloud opt-in is off

    def row(self):
        return self.db.execute("SELECT * FROM endpoints").fetchone()

    def test_mixed_endpoint_withdrawal(self):
        self.ingest()
        with self.db:
            self.db.execute("UPDATE endpoints SET state='block'")
        old = native.version(self.db)
        result = self.ingest(flags=["draft"])
        self.assertEqual(self.row()["state"], "pending")
        self.assertGreater(result["version"]["seq"], old["seq"])
        self.assertEqual(native.dispatch(self.db, {"op": "rulesPage"})["rows"], [])
        self.ingest()
        self.assertEqual(self.row()["state"], "pending")

    def test_only_model_assigns_purpose_even_for_keyword_like_routes(self):
        self.ingest(path="/api/v1/batch", flags=["click", "viewport"])
        self.assertEqual(self.row()["state"], "pending")
        with self.db:
            self.db.execute("INSERT INTO config VALUES('cloud','1')")
        for action, category in [
            ("observe", "unknown"),
            ("block", "analytics"),
            ("keep", "business"),
        ]:
            with self.db:
                self.db.execute("UPDATE endpoints SET state='pending',valid_until=0")
            answer = dict(
                model="gpt-6-luna",
                request_id="test",
                items=[dict(id=self.row()["id"], action=action, category=category)],
            )
            with patch.object(native, "invoke", return_value=answer):
                native.dispatch(self.db, {"op": "review"})
            self.assertEqual(self.row()["state"], action)

    def test_cloud_data_minimization(self):
        self.ingest(flags=["click", "name@example.invalid", "private secret string"])
        text = json.dumps(store.cloud_features(self.row()))
        for private in ("example", "https", "private", "secret", "/v2/p"):
            self.assertNotIn(private, text)
        self.assertIn("click", text)

    def test_redaction_and_consent(self):
        self.ingest(
            path="/users/alice",
            keys=["pageKey", "alice@example.org"],
            shapes=[
                {"ack": "private message", "items": [{"num": 123, "ok": True}], "email@local": 1}
            ],
        )
        private = store.cloud_features(self.row(), self.db, False)
        detailed = store.cloud_features(self.row(), self.db, True)
        self.assertEqual(detailed["route"], "/users/{id}")
        self.assertEqual(detailed["request_field_names"], ["pageKey"])
        self.assertEqual(detailed["recipient_host"], "collector.example")
        self.assertEqual(
            detailed["response_json_shapes"], [{"ack": "*", "items": [{"num": "*", "ok": "*"}]}]
        )
        self.assertNotIn("recipient_host", private)
        for value in ["alice", "private message", "email@local", "123"]:
            self.assertNotIn(value, json.dumps(detailed))

    def test_upgrade_requeues_old_local_decision_once(self):
        self.ingest()
        with self.db:
            self.db.execute("UPDATE endpoints SET state='keep',reason='检测到业务或多用途字段'")
            self.db.execute("PRAGMA user_version=2")
        with store.open_db() as upgraded:
            self.assertEqual(
                upgraded.execute("SELECT state,hits FROM endpoints").fetchone()[:], ("pending", 5)
            )
            upgraded.execute("UPDATE endpoints SET state='observe'")
        with store.open_db() as reopened:
            self.assertEqual(
                reopened.execute("SELECT state FROM endpoints").fetchone()[0], "observe"
            )

    def test_large_response_is_filtered_without_model(self):
        self.ingest(large=True, small=0)
        self.ingest()
        self.assertEqual(self.row()["state"], "filtered")
        self.assertEqual(native.pending(self.db), [])

    def test_model_failure_does_not_block(self):
        self.ingest()
        with self.db:
            self.db.execute("INSERT INTO config VALUES('cloud','1')")
        with patch.object(native, "prepare", side_effect=TimeoutError):
            result = native.dispatch(self.db, {"op": "review"})
        self.assertTrue(result["retry"])
        self.assertEqual(self.row()["state"], "pending")
        self.assertEqual(native.pending(self.db), [])

    def test_classification_outage_survives_restart_new_traffic_and_recovers(self):
        with self.db:
            self.db.execute("INSERT INTO config VALUES('cloud','1')")
        failed = native.DecisionFailure("决策服务暂时不可用（HTTP 503）", "req_synthetic", 180)
        start = 1800000000
        with (
            patch("time.time", return_value=start),
            patch.object(native, "invoke", side_effect=failed),
        ):
            self.ingest()
            first = native.dispatch(self.db, {"op": "review"})
            self.assertEqual(first["retryAt"], start + 180)
            self.assertEqual(first["learningIssue"], str(failed))
            self.assertFalse(first["pending"])
        with store.open_db() as reopened, patch("time.time", return_value=start + 100):
            self.assertEqual(native.dispatch(reopened, {"op": "sync"})["retryAt"], first["retryAt"])
            self.assertFalse(self.ingest(keys=["newField"])["pending"])
            self.assertFalse(self.ingest(path="/another")["pending"])
            with patch.object(native, "invoke") as model:
                native.dispatch(reopened, {"op": "review"})
                model.assert_not_called()
        with (
            patch("time.time", return_value=start + 180),
            patch.object(native, "invoke", side_effect=failed),
        ):
            again = native.dispatch(self.db, {"op": "review"})
            self.assertEqual(again["retryAt"], start + 180 + 240)
        self.assertEqual(
            self.db.execute("SELECT receipt FROM decision_calls").fetchall()[0][0], "req_synthetic"
        )
        ids = [r[0] for r in self.db.execute("SELECT id FROM endpoints")]
        answer = dict(
            model="test",
            request_id="req_recovered",
            items=[dict(id=i, action="keep", category="business") for i in ids],
        )
        with (
            patch("time.time", return_value=again["retryAt"]),
            patch.object(native, "invoke", return_value=answer),
        ):
            restored = native.dispatch(self.db, {"op": "review"})
            self.assertFalse(restored["learningIssue"])
            self.assertEqual(restored["retryAt"], 0)
            self.assertEqual(len(restored["cache"]), 2)
            self.assertFalse(self.ingest()["pending"])

    def decide(self, action, category):
        self.db.execute("INSERT OR REPLACE INTO config VALUES('cloud','1')")
        self.db.commit()
        answer = dict(
            model="test",
            request_id="test",
            items=[dict(id=self.row()["id"], action=action, category=category)],
        )
        with patch.object(native, "invoke", return_value=answer) as called:
            result = native.dispatch(self.db, {"op": "review"})
        self.assertNotIn("error", result)
        called.assert_called_once()

    def test_fifteen_days_without_repeat_review_or_sliding_expiry(self):
        start = 1800000000
        for action, category in [
            ("block", "analytics"),
            ("keep", "business"),
            ("observe", "unknown"),
        ]:
            with self.subTest(action=action):
                with self.db:
                    self.db.execute("DELETE FROM endpoints")
                with patch("time.time", return_value=start):
                    self.ingest()
                    self.decide(action, category)
                until = self.row()["valid_until"]
                self.assertEqual(until, start + 15 * 86400)
                with (
                    patch("time.time", return_value=until - 1),
                    patch.object(native, "invoke", side_effect=AssertionError),
                ):
                    result = self.ingest(keys=["different"], count=85, small=85)
                    native.dispatch(self.db, {"op": "review"})
                    self.assertFalse(result["pending"])
                    self.assertEqual(self.row()["state"], action)
                    self.assertEqual(self.row()["valid_until"], until)
                    self.assertEqual(self.row()["hits"], 5)
                if action != "block":
                    with patch("time.time", return_value=until):
                        self.assertTrue(self.ingest()["pending"])
                        self.decide("keep", "business")
                        self.assertEqual(self.row()["valid_until"], until + 15 * 86400)

    def test_filtered_expiry_starts_with_new_evidence(self):
        now = 1800000000
        with self.db:
            self.db.execute("INSERT INTO config VALUES('ttlDays','2')")
        with patch("time.time", return_value=now):
            self.ingest(large=True, small=0)
        until = self.row()["valid_until"]
        self.assertEqual(until, now + 2 * 86400)
        with patch("time.time", return_value=until - 1):
            self.ingest()
            self.assertEqual(self.row()["state"], "filtered")
        with patch("time.time", return_value=until):
            self.ingest()
            self.assertEqual(self.row()["state"], "pending")
            self.assertNotIn("large_response", self.row()["flags"])
            self.assertEqual(self.row()["small"], 5)

    def test_expired_block_is_reviewed_on_hit_while_remaining_active(self):
        self.ingest()
        self.decide("block", "analytics")
        until = self.row()["valid_until"]
        rule = 10000 + 2 * self.row()["id"] + 1
        hit = dict(
            stamp=until,
            site="editor.example",
            path="/",
            target="collector.example/v2/p",
            method="POST",
            rule=rule,
            kind="拦截",
            count=7,
        )
        with patch("time.time", return_value=until):
            self.assertFalse(native.pending(self.db))
            batch = dict(op="ingest", batch="real-hit", events=[hit])
            native.dispatch(self.db, batch)
            native.dispatch(self.db, batch)
            self.assertTrue(native.pending(self.db))
            self.assertTrue(native.dispatch(self.db, {"op": "rulesPage"})["rows"])
            with patch.object(native, "invoke", side_effect=TimeoutError):
                self.assertTrue(native.dispatch(self.db, {"op": "review"})["retry"])
            self.assertEqual(self.row()["state"], "block")
            self.assertEqual(
                self.db.execute("SELECT hits,learned FROM activity").fetchone()[:], (7, 7)
            )
        with patch("time.time", return_value=until + 121):
            self.decide("keep", "business")
            self.assertFalse(native.dispatch(self.db, {"op": "rulesPage"})["rows"])

    def test_migration_seeds_cache_and_aggregates_only_available_block_events_once(self):
        self.ingest()
        now = int(store.time.time())
        with self.db:
            self.db.execute("UPDATE endpoints SET state='keep',reviewed=hits")
            for rule, kind, qty in [(1, "拦截", 4), (10009, "拦截", 2), (10009, "自动纠正", 1)]:
                self.db.execute(
                    "INSERT INTO events(stamp,rule,kind,qty) VALUES(?,?,?,?)",
                    (now, rule, kind, qty),
                )
            self.db.execute("DELETE FROM activity")
            self.db.execute("PRAGMA user_version=3")
        with patch("time.time", return_value=now), store.open_db() as upgraded:
            self.assertEqual(
                upgraded.execute("SELECT valid_until FROM endpoints").fetchone()[0],
                now + 15 * 86400,
            )
            self.assertEqual(
                upgraded.execute("SELECT SUM(hits),SUM(learned) FROM activity").fetchone()[:],
                (6, 2),
            )
        with store.open_db() as reopened:
            self.assertEqual(reopened.execute("SELECT SUM(hits) FROM activity").fetchone()[0], 6)

    def test_bounded_event_history(self):
        hit = dict(
            stamp=1,
            site="site",
            path="/",
            target="metrics.test/p",
            method="GET",
            rule=1,
            kind="拦截",
        )
        for _ in range(5):
            native.dispatch(
                self.db, {"op": "ingest", "batch": str(uuid.uuid4()), "events": [hit] * 500}
            )
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2000)

    def test_changed_unknown_evidence_reopens(self):
        self.ingest()
        with self.db:
            self.db.execute("UPDATE endpoints SET state='observe',reviewed=hits")
        self.ingest(flags=["replay"])
        self.assertEqual(self.row()["state"], "pending")


if __name__ == "__main__":
    unittest.main()
