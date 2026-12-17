#!/usr/bin/env python3
import fcntl
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path
from model import KEYS, MODELS, DecisionFailure
from store import ROOT, TRACK, BUSINESS, open_db, ingest, config, cloud_features, decision_ttl

DIAGNOSTIC = set(
    "widget status init bootstrap state config panel load list details profile health update settings ready api sync".split()
)
ENV_RUNNER = Path(__file__).with_name("with-environment.sh")
LABELS = {
    "analytics": "行为统计",
    "advertising": "广告计量",
    "session_replay": "会话回放",
    "diagnostics": "诊断上报",
    "business": "业务调用",
    "unknown": "用途不明",
}


def version(db):
    return dict(db.execute("SELECT epoch,seq FROM rules_version").fetchone())


ELIGIBLE = """valid_until<=? AND ((state='pending' AND
        ((hits>=3 AND (type='ping' OR small>0)) OR (small>0 AND type IN ('image','ping'))
         OR (hits>=2 AND flags LIKE '%response_upto_4k%'))) OR (state='block' AND refresh_due=1))"""


def pending(db):
    now = int(time.time())
    if int(config(db, "reviewRetryAt", "0")) > now:
        return []
    return db.execute(
        f"SELECT * FROM endpoints WHERE next<=? AND {ELIGIBLE} ORDER BY changed,id LIMIT 12",
        (now, now),
    ).fetchall()


def learning_status(db):
    cloud = config(db, "cloud", "0") == "1"
    issue = config(db, "lastError", "") if cloud else ""
    retry_at = int(config(db, "reviewRetryAt", "0")) if cloud else 0
    now = int(time.time())
    ready = False
    if cloud and retry_at <= now:
        ready = (
            db.execute(
                f"SELECT 1 FROM endpoints WHERE next<=? AND {ELIGIBLE} LIMIT 1", (now, now)
            ).fetchone()
            is not None
        )
        retry_at = (
            db.execute(
                f"SELECT MIN(next) FROM endpoints WHERE next>? AND {ELIGIBLE}", (now, now)
            ).fetchone()[0]
            or 0
        )
    if "InternalServerError" in issue:
        issue = "决策服务暂时不可用（HTTP 5xx）"
    return dict(
        cloud=cloud,
        pending=ready,
        retryAt=retry_at,
        learningIssue=issue if ready or retry_at else "",
    )


def prepare(db, rows, settings):
    # Leave room for the questions within Jev's default context. Extra rows stay
    # eligible for the next review instead of being dropped or partially redacted.
    samples = []
    size = 0
    for row in rows:
        sample = cloud_features(row, db, settings.get("detailed") == "1")
        if settings["provider"] == "typesafe":
            size += len(json.dumps(sample))
            if samples and size > 24 * 1024:
                break
        samples.append(sample)
    return samples


def model_settings(db):
    # Read disclosure level and recipient in one snapshot. Never take them from Chrome.
    settings = dict(
        db.execute(
            "SELECT key,value FROM config WHERE key IN ('provider','providerEpoch','cloud','detailed')"
        )
    )
    if settings.setdefault("provider", "openai") not in MODELS:
        raise DecisionFailure("请在模型设置中选择有效的决策服务")
    return settings


def invoke(task, payload, provider):
    if os.environ.get(KEYS[provider]):
        from model import invoke as run_decision

        return run_decision(task, payload, provider)
    result = subprocess.run(
        [
            "/bin/sh",
            str(ENV_RUNNER),
            provider,
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).with_name("model.py")),
        ],
        input=json.dumps([task, payload, provider]).encode(),
        capture_output=True,
        timeout=60,
        check=False,
    )
    try:
        response = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise ValueError("无法从本机登录环境启动决策服务") from None
    if "shared" in response and "error" in response:
        raise DecisionFailure(
            response["error"], response["request_id"], response["retry_after"], response["shared"]
        )
    if result.returncode or "error" in response:
        raise ValueError(response.get("error", "本地决策调用失败"))
    return response


def audit(db, task, answer, summary):
    db.execute(
        "INSERT INTO decision_calls(stamp,task,model,receipt,result) VALUES(?,?,?,?,?)",
        (int(time.time()), task, answer["model"], answer["request_id"], summary),
    )
    db.execute(
        "DELETE FROM decision_calls WHERE id <= (SELECT id FROM decision_calls ORDER BY id DESC LIMIT 1 OFFSET 300)"
    )


def dispatch(db, msg, *, expected_provider=None):
    op = msg["op"]
    if op == "selfTest":
        provider = model_settings(db)["provider"]
        if expected_provider is not None and provider != expected_provider:
            raise DecisionFailure("决策服务已切换，请重新验证")
        answer = invoke(
            "classify",
            [
                {
                    "id": 1,
                    "same_host": True,
                    "method": "POST",
                    "type": "ping",
                    "count": 12,
                    "small_response_count": 12,
                    "field_categories": ["mousemove", "viewport", "scroll", "coordinate_pair"],
                    "path_terms": ["telemetry"],
                }
            ],
            provider,
        )
        with db:
            audit(db, "合成样本自测", answer, LABELS[answer["items"][0]["category"]])
        return {"model": answer["model"]}
    if op == "openDesktop":
        app = Path(__file__).resolve().parent.parent / "风铃.app"
        subprocess.run(["/usr/bin/open", str(app)], check=True, timeout=5)
        return {"opened": True}
    if op == "rulesPage":
        rows = db.execute(
            "SELECT id,site,origin,path,method,type FROM endpoints WHERE state='block' AND id>? ORDER BY id LIMIT 240",
            (int(msg.get("after", 0)),),
        )
        return {"rows": [dict(r) for r in rows], "version": version(db)}
    if op in ("ingest", "sync"):
        cached = ingest(db, msg) if op == "ingest" else []
        return {
            "cache": cached,
            "version": version(db),
            **learning_status(db),
        }
    if op == "review":
        settings = model_settings(db)
        if settings.get("cloud") != "1":
            return {"version": version(db), **learning_status(db)}
        provider = settings["provider"]
        lock = open(ROOT / "review.lock", "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return {"busy": True}
        rows = []
        try:
            rows = pending(db)
            if not rows:
                return {"version": version(db), **learning_status(db)}
            samples = prepare(db, rows, settings)
            rows = rows[: len(samples)]
            if model_settings(db) != settings:
                return {"version": version(db), **learning_status(db)}
            answer = invoke("classify", samples, provider)
            results = answer["items"]
            by_id = {d["id"]: d for d in results}
            if len(results) != len(rows) or set(by_id) != {r["id"] for r in rows}:
                raise ValueError("模型返回的样本编号不完整")
            with db:
                # Never hold a SQLite write lock during inference. A provider change
                # must not install an old answer or restore its provider's cooldown.
                db.execute("BEGIN IMMEDIATE")
                if model_settings(db) != settings:
                    return {"version": version(db), **learning_status(db)}
                outcomes = {"block": 0, "keep": 0, "observe": 0}
                cached = []
                now = int(time.time())
                until = now + decision_ttl(db)
                for r in rows:
                    d = by_id[r["id"]]
                    action = d["action"]
                    if action not in {"block", "keep", "observe"}:
                        raise ValueError("未知模型决定")
                    updated = db.execute(
                        """UPDATE endpoints SET state=?,reason=?,reviewed=?,changed=?,valid_until=?,refresh_due=0,next=0
                           WHERE id=? AND state=? AND flags=? AND valid_until=? AND refresh_due=?""",
                        (
                            action,
                            answer["model"] + " · " + LABELS[d["category"]],
                            r["hits"],
                            now,
                            until,
                            r["id"],
                            r["state"],
                            r["flags"],
                            r["valid_until"],
                            r["refresh_due"],
                        ),
                    )
                    outcomes[action] += updated.rowcount
                    if updated.rowcount and action != "block":
                        cached.append(
                            [r[k] for k in ("site", "origin", "path", "method", "type")] + [until]
                        )
                audit(
                    db,
                    "请求分类",
                    answer,
                    f"拦截 {outcomes['block']} · 保留 {outcomes['keep']} · 观察 {outcomes['observe']}",
                )
                db.execute(
                    "DELETE FROM config WHERE key IN ('lastError','reviewRetryAt','reviewFailures')"
                )
            return {"version": version(db), "cache": cached, **learning_status(db)}
        except Exception as exc:
            if isinstance(exc, DecisionFailure):
                issue = exc
            elif isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
                issue = DecisionFailure("连接决策服务超时")
            else:
                message = (
                    str(exc)
                    if type(exc) is ValueError and len(str(exc)) < 60
                    else "本地决策处理失败"
                )
                issue = DecisionFailure(message, shared=False)
            failures = min(6, 1 + int(config(db, "reviewFailures", "0"))) if issue.shared else 1
            delay = max(issue.retry_after, min(3600, 120 * 2 ** (failures - 1)))
            retry_at = int(time.time()) + delay
            with db:
                db.execute("BEGIN IMMEDIATE")
                if model_settings(db) != settings:
                    return {"version": version(db), **learning_status(db)}
                db.executemany(
                    "UPDATE endpoints SET next=? WHERE id=?",
                    [(retry_at, r["id"]) for r in rows],
                )
                db.executemany(
                    "INSERT OR REPLACE INTO config VALUES(?,?)",
                    [
                        ("lastError", str(issue)),
                        ("reviewFailures", str(failures)),
                        ("reviewRetryAt", str(retry_at if issue.shared else 0)),
                    ],
                )
                audit(
                    db,
                    "请求分类延后",
                    {"model": MODELS[provider], "request_id": issue.request_id},
                    str(issue),
                )
            return {"version": version(db), "retry": True, **learning_status(db)}
        finally:
            lock.close()
    if op == "diagnose":
        settings = model_settings(db)
        if settings.get("cloud") != "1":
            raise ValueError("云端学习未开启")
        provider = settings["provider"]

        c = [
            {
                "rule": int(x["rule"]),
                "learned": bool(x["learned"]),
                "count": int(x["count"]),
                "age_seconds": max(0, int(x["age"])),
                "terms": [w for w in x["terms"] if w in TRACK | BUSINESS | DIAGNOSTIC],
            }
            for x in msg["candidates"][:12]
        ]
        dom = {
            k: min(1000, max(0, int(msg["dom"].get(k, 0))))
            for k in ("busy", "alerts", "main", "controls", "visible")
        }
        if not c:
            return {"rules": []}
        answer = invoke("diagnose", {"dom": dom, "candidates": c}, provider)
        chosen = answer["rules"]
        ids = {x["rule"] for x in c}
        rules = [i for i in dict.fromkeys(chosen) if i in ids][:3]
        with db:
            db.execute("BEGIN IMMEDIATE")
            if model_settings(db) != settings:
                raise DecisionFailure("模型设置已更改，请重新诊断")
            audit(
                db,
                "误拦诊断",
                answer,
                "试放行候选 " + ", ".join("#" + str(i) for i in rules)
                if rules
                else "未发现可疑规则",
            )
        return {"rules": rules}
    raise ValueError("未知操作")


def main():
    raw = sys.stdin.buffer.read(4)
    if len(raw) != 4:
        return
    size = struct.unpack("=I", raw)[0]
    if size > 1024 * 1024:
        return
    try:
        db = open_db()
        result = dispatch(db, json.loads(sys.stdin.buffer.read(size)))
    except Exception as exc:
        result = (
            exc.wire()
            if isinstance(exc, DecisionFailure)
            else {
                "error": str(exc)
                if type(exc) is ValueError and len(str(exc)) < 60
                else "本地处理失败：" + type(exc).__name__
            }
        )
    data = json.dumps(result, ensure_ascii=False).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--self-test"]:
        try:
            expected = sys.argv[2] if len(sys.argv) == 3 else None
            print(json.dumps(dispatch(open_db(), {"op": "selfTest"}, expected_provider=expected)))
        except Exception as exc:
            print(
                json.dumps(
                    {
                        "error": str(exc)
                        if isinstance(exc, DecisionFailure)
                        or (type(exc) is ValueError and len(str(exc)) < 60)
                        else type(exc).__name__
                    }
                )
            )
            sys.exit(1)
    else:
        main()
