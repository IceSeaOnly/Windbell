"""Offline contract tests. No installed SDK, credentials or network are required."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

HOST = Path(__file__).resolve().parents[1] / "host"
sys.path.insert(0, str(HOST))
import model
import native
import store

SYNTHETIC_ENV = {model.KEYS["typesafe"]: "demo-ts", model.KEYS["openai"]: "demo-oa"}


def choice(**weights):
    values = dict.fromkeys(model.CATEGORIES, 0.0)
    values.update(weights)
    return {
        "type": "choice",
        "choice": max(values, key=values.get),
        "confidence": 0.75,
        "probabilities": values,
    }


def interpret(rows, answers, task="classify"):
    return model.interpret_jev(
        task,
        rows,
        model.jev_request(task, rows),
        {"model": model.JEV_MODEL, "answers": answers},
        "req_synthetic",
    )


class ProviderTests(unittest.TestCase):
    def test_jev_question_references_and_reordered_answers(self):
        rows = [{"id": 12}, {"id": 18}, {"id": 25}, {"id": 76}]
        body = model.jev_request("classify", rows)
        self.assertEqual(body["model"], "jev-1.16.0")
        self.assertEqual(body["state"]["endpoint_18"], rows[1])
        for key, question in body["questions"].items():
            self.assertIn(key, question["instructions"])
            self.assertEqual(question["type"], "choice")
            self.assertEqual(question["criteria"], model.CATEGORIES)
        answers = {
            "endpoint_76": choice(unknown=1.0),
            "endpoint_25": choice(analytics=0.89, business=0.11),
            "endpoint_18": choice(business=1.0),
            "endpoint_12": choice(analytics=0.50, session_replay=0.40, unknown=0.10),
        }
        items = interpret(rows, answers)["items"]
        self.assertEqual(
            [(item["id"], item["action"]) for item in items],
            [(12, "block"), (18, "keep"), (25, "observe"), (76, "observe")],
        )

    def test_jev_incomplete_or_invalid_decisions_reject_the_whole_batch(self):
        row = [{"id": 1}]
        ok = choice(analytics=1.0)
        for malformed in [
            {},
            {"endpoint_1": ok, "extra": ok},
            {"endpoint_1": None},
            {"endpoint_1": ok | {"type": "noul"}},
            {"endpoint_1": ok | {"choice": "business"}},
            {"endpoint_1": ok | {"confidence": False}},
            {"endpoint_1": ok | {"probabilities": {"analytics": 1}}},
            {"endpoint_1": choice(analytics=0.6, advertising=0.8)},
            {"endpoint_1": choice(analytics=float("nan"))},
            {"endpoint_1": choice(analytics=True)},
            {"endpoint_1": choice(analytics=1, unknown=-1, business=1)},
        ]:
            with self.subTest(malformed=malformed), self.assertRaises(model.DecisionFailure):
                interpret(row, malformed)
        with self.assertRaises(model.DecisionFailure):
            model.interpret_jev(
                "classify",
                row,
                model.jev_request("classify", row),
                {"model": "jev-latest", "answers": {"endpoint_1": ok}},
                "",
            )

    def test_jev_independent_trials_can_all_be_declined(self):
        payload = {"dom": {"busy": 1}, "candidates": [{"rule": i} for i in range(5)]}
        body = model.jev_request("diagnose", payload)
        self.assertEqual(body["questions"]["rule_4"]["type"], "noul")
        self.assertIn("candidates[4]", body["questions"]["rule_4"]["instructions"])
        answers = {
            f"rule_{i}": {"type": "noul", "noul": p}
            for i, p in enumerate([0.59, 0.6, 0.75, 0.95, 0.8])
        }
        self.assertEqual(interpret(payload, answers, "diagnose")["rules"], [3, 4, 2])
        for a in answers.values():
            a["noul"] = 0.3
        self.assertEqual(interpret(payload, answers, "diagnose")["rules"], [])
        for invalid in (None, "1", False, -2, float("inf"), float("nan")):
            answers["rule_2"]["noul"] = invalid
            with self.assertRaises(model.DecisionFailure):
                interpret(payload, answers, "diagnose")

    def test_https_contract_no_redirects_and_sanitized_errors(self):
        fake = MagicMock()
        response = fake.return_value.getresponse.return_value
        response.getheader.side_effect = lambda name, _: {
            "x-typesafe-request-id": "req_example",
            "retry-after": "90",
        }[name]
        response.status = 200
        reply = {"model": model.JEV_MODEL, "answers": {"endpoint_1": choice(business=1)}}
        response.read.return_value = json.dumps(reply).encode()
        with (
            patch.dict(os.environ, SYNTHETIC_ENV, clear=True),
            patch.dict(sys.modules, {"certifi": SimpleNamespace(where=lambda: None)}),
            patch("http.client.HTTPSConnection", fake),
            patch.object(model, "openai_decision") as other,
        ):

            def classify():
                return model.invoke("classify", [{"id": 1}], "typesafe")

            self.assertEqual(classify()["request_id"], "req_example")
            self.assertEqual(fake.call_args.args[0], "api.typesafe.ai")
            sent = fake.return_value.request.call_args
            self.assertEqual(sent.args, ("POST", "/v1/systemone"))
            self.assertEqual(sent.kwargs["headers"]["Authorization"], "Bearer demo-ts")
            self.assertNotIn(b"demo-ts", sent.kwargs["body"])
            self.assertNotIn(b"demo-oa", sent.kwargs["body"])
            for code in [302, 401, 403, 429, 529]:
                response.reset_mock()
                response.status = code
                with self.assertRaises(model.DecisionFailure) as failed:
                    classify()
                self.assertIn(str(code), str(failed.exception))
                self.assertEqual(failed.exception.retry_after, 90)
                self.assertEqual(failed.exception.shared, code != 302)
                response.read.assert_not_called()
                self.assertNotIn("Bearer", json.dumps(failed.exception.wire()))
            response.status = 200
            for raw in [b'{"answers":{},"answers":{}}', b"PRIVATE", b"x" * 65537]:
                response.read.return_value = raw
                with self.assertRaises(model.DecisionFailure) as failed:
                    classify()
                self.assertNotIn("PRIVATE", str(failed.exception))
            fake.return_value.request.side_effect = TimeoutError("PRIVATE")
            with self.assertRaisesRegex(model.DecisionFailure, "超时"):
                classify()
            other.assert_not_called()
            self.assertEqual(fake.return_value.request.call_count, 10)
            self.assertEqual(fake.return_value.close.call_count, 10)

    def test_openai_selected_uses_only_its_sdk_and_key(self):
        client = MagicMock()
        decisions = client.return_value.__enter__.return_value.decisions
        decisions.create.return_value = SimpleNamespace(
            model=model.MODEL,
            _request_id="req_test",
            answers=[SimpleNamespace(name="endpoint_4", type="choice", choice="business")],
        )
        sdk = SimpleNamespace(
            OpenAI=client,
            APIConnectionError=OSError,
            APITimeoutError=TimeoutError,
            APIStatusError=RuntimeError,
        )
        with (
            patch.dict(sys.modules, {"openai": sdk}),
            patch.dict(os.environ, SYNTHETIC_ENV, clear=True),
            patch.object(model, "jev_response") as other,
        ):
            out = model.invoke("classify", [{"id": 4}], "openai")
            self.assertEqual(out["items"][0]["action"], "keep")
            self.assertEqual(client.call_args.kwargs["api_key"], "demo-oa")
            self.assertEqual(client.call_args.kwargs["base_url"], "https://api.openai.com/v1")
            self.assertEqual(decisions.create.call_args.kwargs["model"], "gpt-6-luna")
            other.assert_not_called()

    def test_missing_key_or_unknown_provider_never_falls_back(self):
        with (
            patch.dict(os.environ, SYNTHETIC_ENV, clear=True),
            patch.object(model, "openai_decision") as openai,
            patch.object(model, "jev_response") as jev,
        ):
            del os.environ["TYPESAFE_API_KEY"]
            for provider in ["typesafe", "unknown"]:
                with self.assertRaises(model.DecisionFailure):
                    model.invoke("classify", [{"id": 1}], provider)
            os.environ[model.KEYS["typesafe"]] = "private\nvalue"
            with self.assertRaises(model.DecisionFailure) as error:
                model.invoke("classify", [{"id": 1}], "typesafe")
            self.assertNotIn("private", str(error.exception))
            openai.assert_not_called()
            jev.assert_not_called()

    def test_login_shell_checks_the_selected_key_even_if_other_key_exists(self):
        with tempfile.TemporaryDirectory() as root:
            env = {"HOME": root, "ZDOTDIR": root, "PATH": "/bin:/usr/bin"}
            startup = Path(root, ".zshenv")
            for provider, key in model.KEYS.items():
                other = next(v for v in model.KEYS.values() if v != key)
                args = ["/bin/sh", str(native.ENV_RUNNER), provider, "--check"]
                for available in (False, True):
                    startup.write_text(
                        "echo private\n" + (f"export {key}=example\n" if available else "")
                    )
                    result = subprocess.run(
                        args, env=env | {other: "other"}, capture_output=True, check=False
                    )
                    self.assertEqual(result.returncode == 0, available)
                    self.assertEqual(result.stdout + result.stderr, b"")


class ProviderStateTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        for module in (store, native):
            root = patch.object(module, "ROOT", Path(scratch.name))
            root.start()
            self.addCleanup(root.stop)
        self.db = store.open_db()
        self.addCleanup(self.db.close)
        self.sample = {
            "site": "notes.example",
            "origin": "https://metrics.example",
            "path": "/events",
            "type": "ping",
            "method": "POST",
            "small": 4,
            "count": 4,
            "flags": ["click"],
            "keys": ["event_name"],
            "shapes": [{"event": "PRIVATE"}],
        }

    def configure(self, **settings):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO config VALUES(?,?)", settings.items())

    def ingest(self, samples=None):
        native.dispatch(
            self.db, {"op": "ingest", "batch": "example", "samples": samples or [self.sample]}
        )

    def test_legacy_default_local_only_and_browser_cannot_override_provider(self):
        self.ingest()
        with patch.object(native, "invoke") as run:
            native.dispatch(self.db, {"op": "review", "provider": "typesafe"})
            run.assert_not_called()
            run.return_value = {
                "model": model.MODEL,
                "request_id": "req_test",
                "items": [{"category": "analytics"}],
            }
            native.dispatch(self.db, {"op": "selfTest", "provider": "typesafe"})
            self.assertEqual(run.call_args.args[-1], "openai")
            self.configure(provider="typesafe")
            with self.assertRaises(model.DecisionFailure):
                native.dispatch(self.db, {"op": "selfTest"}, expected_provider="openai")
            self.configure(provider="misspelled", cloud="1")
            with self.assertRaises(model.DecisionFailure):
                native.dispatch(self.db, {"op": "review"})
            run.assert_called_once()

    def test_provider_switch_discards_inflight_results_and_retry_state(self):
        self.ingest()
        for fail in [False, True]:
            self.configure(provider="openai", cloud="1")

            def switch(task, payload, provider, fail=fail):
                self.assertEqual(provider, "openai")
                self.configure(provider="typesafe")
                if fail:
                    raise model.DecisionFailure("synthetic outage")
                return {
                    "model": model.MODEL,
                    "request_id": "",
                    "items": [{"id": 1, "action": "block", "category": "analytics"}],
                }

            with patch.object(native, "invoke", side_effect=switch):
                self.assertTrue(native.dispatch(self.db, {"op": "review"})["pending"])
            row = self.db.execute("SELECT state,next FROM endpoints").fetchone()
            self.assertEqual(tuple(row), ("pending", 0))
            self.assertIsNone(store.config(self.db, "reviewRetryAt", None))

    def test_provider_switch_away_and_back_invalidates_inflight_diagnosis(self):
        self.configure(provider="typesafe", providerEpoch="before", cloud="1")

        def switch(task, payload, provider):
            self.assertEqual((task, provider), ("diagnose", "typesafe"))
            self.assertEqual(payload["candidates"][0]["terms"], ["widget"])
            self.configure(providerEpoch="after")
            return {"model": model.JEV_MODEL, "request_id": "", "rules": [9]}

        candidate = {
            "rule": 9,
            "learned": True,
            "count": 1,
            "age": 0,
            "terms": ["widget", "PRIVATE"],
        }
        with (
            patch.object(native, "invoke", side_effect=switch),
            self.assertRaises(model.DecisionFailure),
        ):
            native.dispatch(self.db, {"op": "diagnose", "dom": {}, "candidates": [candidate]})

    def test_selected_provider_uses_same_redaction_and_valid_cache_after_switch(self):
        self.configure(provider="typesafe", cloud="1")
        self.ingest()
        with (
            patch.dict(os.environ, SYNTHETIC_ENV, clear=True),
            patch.object(model, "jev_response") as request,
        ):
            request.return_value = (
                {"model": model.JEV_MODEL, "answers": {"endpoint_1": choice(analytics=1)}},
                "req_example",
            )
            native.dispatch(self.db, {"op": "review", "provider": "openai"})
            body = json.dumps(request.call_args.args[0])
            for text in ("notes.example", "metrics.example", "PRIVATE", "/events"):
                self.assertNotIn(text, body)
            self.configure(provider="openai")
            native.dispatch(self.db, {"op": "review"})
            request.assert_called_once()
        self.assertEqual(
            self.db.execute("SELECT model FROM decision_calls").fetchone()[0], model.JEV_MODEL
        )
        self.assertEqual(len(native.dispatch(self.db, {"op": "rulesPage"})["rows"]), 1)

    def test_failure_audits_correct_model_and_retries_without_switching(self):
        self.configure(provider="typesafe", cloud="1")
        self.ingest()
        with patch.object(
            native, "invoke", side_effect=model.http_failure(529, "req_test", "300")
        ) as run:
            first = native.dispatch(self.db, {"op": "review"})
            second = native.dispatch(self.db, {"op": "review"})
            run.assert_called_once()
            self.assertEqual(run.call_args.args[-1], "typesafe")
            self.assertFalse(second["pending"])
            self.assertEqual(first["retryAt"], second["retryAt"])
            self.assertIn("529", second["learningIssue"])
        self.assertEqual(
            self.db.execute("SELECT model FROM decision_calls").fetchone()[0], model.JEV_MODEL
        )

    def test_verbose_samples_split_without_dropping_pending_rows(self):
        self.configure(provider="typesafe", cloud="1", detailed="1")
        self.ingest([self.sample | {"path": f"/p{i}"} for i in range(12)])

        def decide(task, rows, provider):
            self.assertLess(len(rows), 12)
            return {
                "model": model.JEV_MODEL,
                "request_id": "",
                "items": [{"id": r["id"], "action": "keep", "category": "business"} for r in rows],
            }

        with (
            patch.object(
                native,
                "cloud_features",
                side_effect=lambda r, *_: {"id": r["id"], "sample": "a" * 3500},
            ),
            patch.object(native, "invoke", side_effect=decide),
        ):
            self.assertTrue(native.dispatch(self.db, {"op": "review"})["pending"])
            self.assertFalse(native.dispatch(self.db, {"op": "review"})["pending"])
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM endpoints WHERE state='keep'").fetchone()[0], 12
        )
