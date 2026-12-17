import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Answer

HOST = Path(__file__).resolve().parents[1] / "host"
sys.path.insert(0, str(HOST))
from model import MODEL, interpret, questions_for, status_failure


def reply(*answers):
    return Answer(model=MODEL, answers=answers, _request_id="req_synthetic")


class DecisionTests(unittest.TestCase):
    def test_error_transport_only_includes_safe_status_and_provider_id(self):
        error = Answer(
            status_code=503,
            request_id="req_synthetic",
            response=Answer(headers={"retry-after": "210"}),
            body="PRIVATE",
        )
        wire = status_failure(error).wire()
        self.assertEqual(
            wire,
            dict(
                error="决策服务暂时不可用（HTTP 503）",
                request_id="req_synthetic",
                shared=True,
                retry_after=210,
            ),
        )
        error.request_id = "private value/with spaces"
        error.response.headers["retry-after"] = "invalid"
        self.assertEqual(status_failure(error).request_id, "")
        self.assertEqual(status_failure(error).retry_after, 0)

    def test_question_ids_keep_batch_answers_attached_to_the_correct_endpoint(self):
        payload = [{"id": 2}, {"id": 7}]
        response = reply(
            Answer(name="endpoint_7", type="refusal"),
            Answer(name="endpoint_2", type="choice", choice="business"),
        )
        result = interpret("classify", payload, questions_for("classify", payload), response)
        self.assertEqual(
            [(d["id"], d["action"]) for d in result["items"]], [(2, "keep"), (7, "observe")]
        )
        self.assertEqual(result["request_id"], "req_synthetic")

    def test_duplicate_answers_cannot_install_rules(self):
        payload = [{"id": 2}, {"id": 9}]
        answer = Answer(name="endpoint_2", type="choice", choice="analytics")
        with self.assertRaises(ValueError):
            interpret(
                "classify", payload, questions_for("classify", payload), reply(answer, answer)
            )

    def test_no_cause_means_no_exception(self):
        payload = {"candidates": [{"rule": 25}]}
        response = reply(Answer(name="suspect", type="choice", choice="none"))
        self.assertEqual(
            interpret("diagnose", payload, questions_for("diagnose", payload), response)["rules"],
            [],
        )

    def test_missing_gui_environment_can_use_zsh_without_exposing_the_value(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".zshenv").write_text(
                "export OPENAI_API_KEY=synthetic-only\necho startup-message\n"
            )
            env = {"HOME": directory, "ZDOTDIR": directory, "PATH": "/usr/bin:/bin"}
            script = [
                "/bin/sh",
                str(HOST / "with-environment.sh"),
                "openai",
                "/bin/sh",
                "-c",
                'test "$OPENAI_API_KEY" = synthetic-only && echo ok',
            ]
            result = subprocess.run(script, env=env, capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout, "ok\n")
            self.assertEqual(result.stderr, "")
