"""Opt-in Chrome for Testing integration with synthetic data and a single live provider."""

import argparse
import base64
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import websocket

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "host"))
import register
from model import KEYS, MODELS


def run(app, browser, scratch, provider):
    appdir = scratch / "host-app"
    profile = scratch / "chrome"
    appdir.mkdir(exist_ok=True)
    for name in ("host", "extension"):
        dest = appdir / name
        shutil.copytree(app / name, dest, dirs_exist_ok=True)
    register.register(
        appdir,
        profile / "NativeMessagingHosts",
        Path(os.environ.get("TRACEQUIET_QA_PYTHON", sys.executable)),
    )
    env = os.environ.copy()
    env.pop(KEYS["typesafe" if provider == "openai" else "openai"], None)
    env["TRACEQUIET_DATA"] = str(scratch / "integration-db")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    p = subprocess.Popen(
        [
            str(browser),
            "--headless=new",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--remote-debugging-port=0",
            "--user-data-dir=" + str(profile),
            "--disable-extensions-except=" + str(appdir / "extension"),
            "--load-extension=" + str(appdir / "extension"),
            "about:blank",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(70):
            try:
                port = (profile / "DevToolsActivePort").read_text().splitlines()[0]
                targets = json.load(
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2)
                )
                sw = next(
                    t
                    for t in targets
                    if t["type"] == "service_worker" and t["url"].endswith("/worker.js")
                )
                break
            except Exception:
                time.sleep(0.25)
        else:
            raise RuntimeError("no extension worker")
        print("SW", sw["url"], flush=True)
        w = Client(sw["webSocketDebuggerUrl"])
        page = Client(next(t for t in targets if t["type"] == "page")["webSocketDebuggerUrl"])
        for _ in range(50):
            if w.js("typeof chrome.runtime?.sendNativeMessage") == "function":
                break
            time.sleep(0.1)
        test(w, page, port, scratch, profile, provider)
    finally:
        p.terminate()
        p.wait(timeout=15)


class Client:
    def __init__(self, url):
        self.ws = websocket.create_connection(url, timeout=75, suppress_origin=True)
        self.i = 0

    def call(self, method, params=None):
        self.i += 1
        self.ws.send(json.dumps({"id": self.i, "method": method, "params": params or {}}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == self.i:
                break
        if "error" in m:
            raise RuntimeError(m["error"])
        return m["result"]

    def js(self, exp):
        r = self.call(
            "Runtime.evaluate", dict(expression=exp, awaitPromise=True, returnByValue=True)
        )
        if "exceptionDetails" in r:
            raise RuntimeError(str(r["exceptionDetails"])[:800])
        return r["result"].get("value")


def until(f, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        val = f()
        if val:
            return val
        time.sleep(0.35)
    raise TimeoutError(str(f))


def test(w, page, port, scratch, profile, provider):
    counts = Counter()

    class Serve(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b'<main><h1>Local QA</h1><p id="widget" aria-busy="true">Loading</p></main>'
            )

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            counts[self.path] += 1
            if self.path.startswith("/shape/"):
                data = json.dumps(
                    {"rows": [{"ticket": "SYNTHETIC_PRIVATE_VALUE", "n": 123}]}
                ).encode()
                if self.path.startswith("/shape/large"):
                    data = json.dumps({"rows": "SYNTHETIC_PRIVATE_VALUE" * 400}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                if not self.path.endswith("chunked"):
                    self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_response(204)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Serve)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    assert w.js(
        """chrome.declarativeNetRequest.testMatchOutcome({url:'https://hm.baidu.com/hm.js?test',type:'script'}).then(x=>x.matchedRules.some(r=>r.rulesetId==='known'))"""
    )
    print("PASS preinstalled tracking rule", flush=True)
    response = w.js('chrome.runtime.sendNativeMessage("local.tracequiet.host",{op:"sync"})')
    assert "error" not in response, response
    db = sqlite3.connect(scratch / "integration-db/history.sqlite3")
    db.execute("INSERT OR REPLACE INTO config VALUES('provider',?)", (provider,))
    db.execute("INSERT OR REPLACE INTO config VALUES('cloud','1')")
    db.execute("INSERT OR REPLACE INTO config VALUES('detailed','1')")
    db.execute("DELETE FROM endpoints")
    db.commit()
    page.call("Page.navigate", {"url": url + "/editor"})
    until(lambda: page.js('document.querySelector("h1")?.textContent') == "Local QA")
    tab = w.js(f'chrome.tabs.query({{url:"{url}/*"}}).then(t=>t[0].id)')
    manifest = w.js("chrome.runtime.getManifest()")
    assert manifest["name"] == "风铃" and manifest["action"]["default_title"] == "风铃"
    registration = profile / "NativeMessagingHosts/local.tracequiet.host.json"
    assert json.loads(registration.read_text())["allowed_origins"] == [
        w.js("chrome.runtime.getURL('')")
    ]
    for icon in set(manifest["icons"].values()) | set(manifest["action"]["default_icon"].values()):
        assert w.js("fetch(chrome.runtime.getURL(" + json.dumps(icon) + ")).then(r=>r.ok)")
    ext = w.js("chrome.runtime.getURL('popup.html')")
    popup_id = w.call("Target.createTarget", {"url": ext, "background": True})["targetId"]

    def findpop():
        targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=3))
        return next((t["webSocketDebuggerUrl"] for t in targets if t["id"] == popup_id), None)

    pop = Client(until(findpop))
    until(lambda: pop.js("typeof chrome.runtime?.sendMessage") == "function")
    until(lambda: pop.js("document.querySelector('#mode')?.textContent") == "保护中")
    # Chrome measures the action document before expanding its initial narrow viewport.
    pop.call(
        "Emulation.setDeviceMetricsOverride",
        {
            "width": 128,
            "height": 600,
            "deviceScaleFactor": 1,
            "mobile": False,
        },
    )
    try:
        layout = pop.js("""(() => {
          const singleLine = [...document.querySelectorAll(
            '.identity strong, #mode, #report span, #page span, #website span'
          )].every(label => {
            const range = document.createRange();
            range.selectNodeContents(label);
            return range.getClientRects().length === 1;
          });
          return {width: document.body.offsetWidth, height: document.body.offsetHeight,
                  siteWidth: document.querySelector('#site').offsetWidth, singleLine};
        })()""")
        assert layout["width"] == 368 and layout["height"] < 600, layout
        assert layout["siteWidth"] > 0 and layout["singleLine"], layout
        print("PASS toolbar popup layout from narrow initial viewport", layout, flush=True)
    finally:
        pop.call("Emulation.clearDeviceMetricsOverride")

    def action(op, **extra):
        r = pop.js(
            "chrome.runtime.sendMessage(" + json.dumps(dict(op=op, tabId=tab, **extra)) + ")"
        )
        assert "error" not in r, r
        return r

    # Reopen the popup during an unrelated background outage; the report area stays page-specific.
    due = int(time.time()) + 180
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO config VALUES(?,?)",
            [("lastError", "决策服务暂时不可用（HTTP 503）"), ("reviewRetryAt", str(due))],
        )
    action("state")
    until(
        lambda: pop.js("document.querySelector('#learning').textContent").startswith("云端学习暂缓")
    )
    assert pop.js("document.querySelector('#note').textContent") == ""
    assert pop.js("document.querySelector('#connection').textContent") == "本地服务已连接"
    assert pop.js("document.querySelector('#mode').textContent") == "保护中"
    alarm = w.js("chrome.alarms.get('retry')")["scheduledTime"]
    assert alarm <= due * 1000
    with db:
        db.execute("UPDATE config SET value=? WHERE key='reviewRetryAt'", (str(due + 60),))
    action("state")
    assert w.js("chrome.alarms.get('retry')")["scheduledTime"] == alarm
    with db:
        db.execute("DELETE FROM config WHERE key IN ('lastError','reviewRetryAt')")
    action("state")
    until(lambda: pop.js("document.querySelector('#learning').textContent") == "自主学习已开启")
    print("PASS background outage, earliest retry alarm and recovery in open popup", flush=True)

    def fetch(path, which):
        body = (
            {
                "event_type": "mousemove",
                "click": True,
                "scroll": 1,
                "coordinates": [1, 2],
                "viewport": 10,
            }
            if which == "track"
            else {"draft": "SYNTHETIC_PRIVATE_VALUE", "document": "testing"}
        )
        exp = (
            "fetch("
            + json.dumps(path)
            + ",{method:'POST',body:"
            + json.dumps(json.dumps(body))
            + "}).then(r=>r.status).catch(()=>0)"
        )
        return page.js(exp)

    def dyn():
        return w.js("chrome.declarativeNetRequest.getDynamicRules()")

    def blocked_by(path):
        return any(
            r["action"]["type"] == "block" and path in r["condition"].get("urlFilter", "")
            for r in dyn()
        )

    print(
        "native",
        w.js('chrome.runtime.sendNativeMessage("local.tracequiet.host",{op:"sync"})')["cloud"],
        flush=True,
    )
    assert (
        page.js("fetch('/shape/fetch',{method:'POST'}).then(r=>r.json()).then(x=>x.rows[0].n)")
        == 123
    )
    assert (
        page.js("""new Promise(resolve => {const x=new XMLHttpRequest();x.open('POST','/shape/xhr');
                      x.responseType='json'; x.onload=()=>resolve(x.response.rows[0].n);x.send()})""")
        == 123
    )
    for suffix in ["large", "large-chunked"]:
        assert (
            page.js(
                f"fetch('/shape/{suffix}',{{method:'POST'}}).then(r=>r.text()).then(s=>s.length)"
            )
            > 4096
        )

    def records():
        return {
            r[0]: (r[1], json.loads(r[2]))
            for r in db.execute("SELECT path,state,flags FROM endpoints WHERE path LIKE '/shape/%'")
        }

    until(lambda: len(records()) == 4, 15)
    for suffix in ["fetch", "xhr"]:
        flags = records()["/shape/" + suffix][1]
        assert any(
            f.startswith("json:") and json.loads(f[5:]) == {"rows": [{"n": "*", "ticket": "*"}]}
            for f in flags
        ), (suffix, flags)
    for suffix in ["large", "large-chunked"]:
        state, flags = records()["/shape/" + suffix]
        assert state == "filtered" and not any(f.startswith("json:") for f in flags), (
            suffix,
            state,
            flags,
        )
    print(
        "PASS real fetch and XHR response values masked, large known and unknown-length JSON filtered",
        flush=True,
    )
    for _ in range(4):
        assert fetch("/telemetry/ui", "track") == 204
        assert fetch("/auto/save", "save") == 204
    until(lambda: blocked_by("/telemetry/ui"), 105)
    assert fetch("/telemetry/ui", "track") == 0 and counts["/telemetry/ui"] == 4
    assert fetch("/telemetry/ui?v=2", "track") == 0 and counts["/telemetry/ui?v=2"] == 0
    assert fetch("/telemetry/ui-subpath", "save") == 204
    assert fetch("/auto/save", "save") == 204 and counts["/auto/save"] == 5
    print(
        "PASS", MODELS[provider], "blocked at network, autosave survived", dict(counts), flush=True
    )
    pop.js("document.querySelector('#page').click()")
    until(lambda: pop.js("document.querySelector('#page span').textContent") == "恢复此页面")
    assert fetch("/telemetry/ui", "track") == 204
    page.call("Page.reload")
    until(lambda: page.js('document.querySelector("h1")?.textContent') == "Local QA")
    assert fetch("/telemetry/ui", "track") == 204
    page.call("Page.navigate", {"url": url + "/orders"})
    until(lambda: page.js("location.pathname") == "/orders")
    until(lambda: fetch("/telemetry/ui", "track") == 0)
    assert action("pause", scope="site")["sitePaused"] and fetch("/telemetry/ui", "track") == 204
    assert not action("pause", scope="site")["sitePaused"] and fetch("/telemetry/ui", "track") == 0
    print("PASS page pause, reload, navigation expiry, site pause and resume", flush=True)
    # A learned block always has a TTL. Without it, a successful trial response can
    # remove the fixture before Chrome has checked the page for recovery.
    from urllib.parse import urlparse

    p = urlparse(url)
    now = int(time.time())
    with db:
        db.execute(
            """INSERT INTO endpoints(site,origin,path,method,type,flags,hits,small,state,reason,changed,valid_until)
          VALUES(?,?, '/widget/status','POST','xmlhttprequest','[]',3,3,'block','fixture',?,?)""",
            (p.hostname, url, now, now + 86400),
        )
    action("state")
    page.call("Page.navigate", {"url": url + "/broken"})
    until(lambda: page.js("location.pathname") == "/broken")
    time.sleep(0.4)

    def widget():
        return page.js(
            "fetch('/widget/status',{method:'POST',body:'{}'}).then(r=>{if(r.ok){document.querySelector('#widget').setAttribute('aria-busy','false');document.querySelector('#widget').textContent='Ready'}return r.status}).catch(()=>0)"
        )

    assert widget() == 0
    diagnosis = action("report")
    print("diagnosis", diagnosis, flush=True)
    assert "已试放行" in diagnosis["note"], diagnosis
    assert widget() == 204
    until(lambda: any(r["priority"] == 90 for r in dyn()), 35)
    assert fetch("/telemetry/ui", "track") == 0
    print(
        "PASS model diagnosis, real retry, DOM recovery, site-scoped correction and unrelated block",
        flush=True,
    )
    until(lambda: db.execute("SELECT 1 FROM events WHERE kind='自动纠正'").fetchone(), 12)
    calls = db.execute(
        "SELECT task,model,result,receipt FROM decision_calls ORDER BY id"
    ).fetchall()
    for task in ("请求分类", "误拦诊断"):
        assert any(row[0] == task and row[1] == MODELS[provider] and row[3] for row in calls), calls
    assert {row[1] for row in calls} == {MODELS[provider]}
    print("PASS API receipts for both decisions", [(r[0], r[1], r[2]) for r in calls], flush=True)
    assert not any("SYNTHETIC_PRIVATE_VALUE" in str(r) for r in db.iterdump())
    print(
        "events",
        db.execute("SELECT kind,sum(qty) FROM events GROUP BY kind").fetchall(),
        flush=True,
    )
    manifest = profile / "NativeMessagingHosts/local.tracequiet.host.json"
    offline = manifest.with_suffix(".disabled")
    manifest.rename(offline)
    try:
        assert fetch("/telemetry/ui", "track") == 0
        assert fetch("/auto/save", "save") == 204
        print("PASS previously installed rules with native host offline", flush=True)
    finally:
        offline.rename(manifest)
    if os.environ.get("TRACEQUIET_QA_SCREENSHOT"):
        pop.call("Page.reload")
        until(
            lambda: pop.js("document.querySelector('#connection')?.textContent") == "本地服务已连接"
        )
        output = Path(os.environ["TRACEQUIET_QA_SCREENSHOT"])
        for theme in ("light", "dark"):
            pop.call(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": "prefers-color-scheme", "value": theme}]},
            )
            until(lambda: pop.js("document.querySelector('.chime').naturalWidth") > 0)
            bounds = pop.js("({width:document.body.offsetWidth,height:document.body.offsetHeight})")
            assert bounds["width"] == 368 and bounds["height"] <= 600
            screenshot = pop.call(
                "Page.captureScreenshot",
                {"format": "png", "clip": {"x": 0, "y": 0, "scale": 1, **bounds}},
            )
            dest = output if theme == "light" else output.with_name(output.stem + "-dark.png")
            dest.write_bytes(base64.b64decode(screenshot["data"]))

    # Keep the model's existing same-recipient scenario independent of this transport fixture.
    def saved_decision():
        return db.execute(
            "SELECT state,flags,hits,valid_until FROM endpoints WHERE path='/auto/save'"
        ).fetchone()

    saved = saved_decision()
    assert saved[0] == "keep" and saved[3] > time.time()
    calls_before = db.execute(
        "SELECT COUNT(*) FROM decision_calls WHERE task='请求分类'"
    ).fetchone()[0]
    assert (
        page.js(
            "fetch('/auto/save',{method:'POST',body:JSON.stringify({additionalField:7})}).then(r=>r.status)"
        )
        == 204
    )
    action("state")
    assert saved_decision() == saved
    assert (
        db.execute("SELECT COUNT(*) FROM decision_calls WHERE task='请求分类'").fetchone()[0]
        == calls_before
    )
    print(
        "PASS cached allow still delivers changed fields without another classification", flush=True
    )
    test_namespaced_form(page, pop, db)
    db.close()
    server.shutdown()


def test_namespaced_form(page, pop, db):
    rpc = "/h5/example.storefront.product.engagement.summary/1.0/"
    status = page.js(
        """fetch(%s, {method:'POST',body:new URLSearchParams({data:JSON.stringify({
        params:{viewSummary:{products:[{productId:'SYNTHETIC_PRIVATE_VALUE'}],
            dwellTime:123, variantId:'SYNTHETIC_PRIVATE_VALUE'}}})})}).then(r=>r.status)"""
        % json.dumps(rpc)
    )
    assert status == 204

    def rpc_flags():
        row = db.execute(
            "SELECT flags FROM endpoints WHERE path=? AND method='POST'", (rpc,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    flags = until(rpc_flags, 15)
    assert {"key:data", "key:dwellTime", "key:products", "key:productId", "key:variantId"} <= set(
        flags
    ), flags
    assert "SYNTHETIC_PRIVATE_VALUE" not in json.dumps(flags)
    assert pop.js("""import('./features.js').then(({safePath}) =>
        safePath('/h5/'+'q'.repeat(38)+'/1.0/') === null &&
        safePath('/h5/a.abcdef0123456789.suffix/1.0/') === null)""")
    print(
        "PASS versioned RPC sampled in Chrome; embedded form JSON preserved names only", flush=True
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--browser", required=True, type=Path, help="Chrome for Testing executable, version 145+"
    )
    parser.add_argument("--provider", choices=tuple(MODELS), default="openai")
    args = parser.parse_args()
    check = ["/bin/sh", str(APP / "host/with-environment.sh"), args.provider, "--check"]
    if subprocess.run(check, check=False).returncode:
        parser.error(f"Set {KEYS[args.provider]} for the live decisions.")
    with tempfile.TemporaryDirectory(prefix="tracequiet-smoke-") as scratch:
        run(APP, args.browser, Path(scratch), args.provider)
