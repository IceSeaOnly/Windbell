"""Local endpoint evidence. Build the model input at the local privacy boundary."""

import ipaddress
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(
    os.environ.get("TRACEQUIET_DATA", Path.home() / "Library/Application Support/TraceQuiet")
)
TRACK = set(
    "event events event_type event_name click scroll pointer mousemove viewport replay snapshot screen impression analytics telemetry metrics beacon track collect log logs batch pageview duration timestamp coordinates client_x client_y session_id dom mutations error stack performance exposure page_view touch tap impression visibility duration_ms trace spans beacon_id pointermove interaction x y offset_x offset_y".split()
)
BUSINESS = set(
    "cart order orders checkout payment invoice password token auth login save draft document content message messages quantity product_id amount csrf graphql operation operationname method mutation address email permission upload file balance stock account".split()
)
TYPES = {"xmlhttprequest", "ping", "image", "other"}
DOMAIN = re.compile(r"^[a-z0-9.-]{1,253}$")
PATH = re.compile(r"^/(?:[A-Za-z0-9_./~-]{0,150})$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS endpoints(
 id INTEGER PRIMARY KEY AUTOINCREMENT, site TEXT, origin TEXT, path TEXT, method TEXT, type TEXT,
 flags TEXT NOT NULL, hits INTEGER NOT NULL, small INTEGER NOT NULL, state TEXT NOT NULL,
 reason TEXT NOT NULL DEFAULT '', next INTEGER NOT NULL DEFAULT 0, reviewed INTEGER NOT NULL DEFAULT 0, changed INTEGER NOT NULL,
 UNIQUE(site,origin,path,method,type));
CREATE INDEX IF NOT EXISTS pending ON endpoints(state,next);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,stamp INTEGER,site TEXT,path TEXT,
 target TEXT,method TEXT,rule INTEGER,kind TEXT,qty INTEGER);
CREATE TABLE IF NOT EXISTS decision_calls(id INTEGER PRIMARY KEY,stamp INTEGER,task TEXT,model TEXT,receipt TEXT,result TEXT);
CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY,stamp INTEGER);
CREATE INDEX IF NOT EXISTS receipt_age ON receipts(stamp);
CREATE TABLE IF NOT EXISTS rules_version(epoch TEXT PRIMARY KEY,seq INTEGER NOT NULL);
INSERT INTO rules_version SELECT lower(hex(randomblob(12))),0 WHERE NOT EXISTS(SELECT 1 FROM rules_version);
CREATE TRIGGER IF NOT EXISTS new_block AFTER INSERT ON endpoints WHEN NEW.state='block'
BEGIN UPDATE rules_version SET seq=seq+1; END;
CREATE TRIGGER IF NOT EXISTS change_block AFTER UPDATE OF state ON endpoints WHEN
(OLD.state='block')!=(NEW.state='block') BEGIN UPDATE rules_version SET seq=seq+1; END;
CREATE TRIGGER IF NOT EXISTS drop_block AFTER DELETE ON endpoints WHEN OLD.state='block'
BEGIN UPDATE rules_version SET seq=seq+1; END;
"""


def open_db():
    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(ROOT / "history.sqlite3", timeout=5)
    db.row_factory = sqlite3.Row
    schema = db.execute("PRAGMA user_version").fetchone()[0]
    if schema < 4:
        with db:
            if schema < 2:
                for attempt in range(4):
                    try:
                        db.execute("PRAGMA journal_mode=WAL")
                        break
                    except sqlite3.OperationalError as error:
                        if "locked" not in str(error) or attempt == 3:
                            raise
                        time.sleep(0.05 * (1 + attempt))
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            else:
                db.execute("BEGIN IMMEDIATE")
            schema = db.execute("PRAGMA user_version").fetchone()[0]
            if schema < 3:
                db.execute("""UPDATE endpoints SET state='pending',next=0,reason=''
                              WHERE state='observe' OR (state='keep' AND reviewed=0)
                              OR (state='keep' AND reason='检测到业务或多用途字段')""")
            if schema < 4:
                migrate_cache(db, int(time.time()))
    return db


def decision_ttl(db):
    try:
        days = int(config(db, "ttlDays", "15"))
    except ValueError:
        days = 15
    return max(1, min(365, days)) * 86400


def migrate_cache(db, now):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(endpoints)")}
    if "valid_until" not in columns:
        db.execute("ALTER TABLE endpoints ADD COLUMN valid_until INTEGER NOT NULL DEFAULT 0")
        db.execute("ALTER TABLE endpoints ADD COLUMN refresh_due INTEGER NOT NULL DEFAULT 0")
    # Older releases only tracked last activity, not the decision timestamp.
    db.execute(
        """UPDATE endpoints SET valid_until=? WHERE valid_until=0 AND
                  state IN ('block','keep','observe','filtered')""",
        (now + decision_ttl(db),),
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS due_blocks ON endpoints(next) WHERE state='block' AND refresh_due=1"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS activity(bucket INTEGER PRIMARY KEY,
                  hits INTEGER NOT NULL, learned INTEGER NOT NULL)""")
    db.execute(
        """INSERT OR IGNORE INTO activity SELECT stamp/300*300, SUM(qty),
                  SUM(CASE WHEN rule>=10000 AND rule<100000000 THEN qty ELSE 0 END)
                  FROM events WHERE kind='拦截' AND stamp>=? GROUP BY stamp/300""",
        (now - 8 * 86400,),
    )
    db.execute(
        """INSERT OR IGNORE INTO config SELECT 'activityStart',CAST(COALESCE(MIN(bucket),?) AS TEXT)
                  FROM activity""",
        (now,),
    )
    db.execute("""CREATE TRIGGER IF NOT EXISTS aggregate_blocks AFTER INSERT ON events WHEN NEW.kind='拦截'
                  BEGIN INSERT INTO activity VALUES(NEW.stamp/300*300, NEW.qty,
                       CASE WHEN NEW.rule>=10000 AND NEW.rule<100000000 THEN NEW.qty ELSE 0 END)
                  ON CONFLICT(bucket) DO UPDATE SET hits=hits+excluded.hits,learned=learned+excluded.learned;
                  END""")
    db.execute("PRAGMA user_version=4")


def config(db, key, default):
    row = db.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def endpoint(db, item, now, ttl):
    site, origin, path, method, kind = (
        item[k] for k in ("site", "origin", "path", "method", "type")
    )
    u = urlsplit(origin)
    if not (
        DOMAIN.fullmatch(site)
        and u.scheme in ("http", "https")
        and u.hostname
        and DOMAIN.fullmatch(u.hostname)
        and origin == f"{u.scheme}://{u.netloc}"
        and not u.username
        and not u.password
        and PATH.fullmatch(path)
        and method in ("GET", "POST", "PUT", "PATCH")
        and kind in TYPES
    ):
        return
    params = (site, origin, path, method, kind)
    old = db.execute(
        "SELECT * FROM endpoints WHERE (site,origin,path,method,type)=(?,?,?,?,?)", params
    ).fetchone()
    if old and old["valid_until"] > now:
        return [*params, old["valid_until"]] if old["state"] != "block" else None
    flags = set(item.get("flags", [])) & (
        TRACK
        | BUSINESS
        | {"opaque", "multiplex", "batched_records", "coordinate_pair", "timed_records"}
    )
    flags.update("key:" + k for k in item.get("keys", [])[:48] if safe_key(k))
    for shape in item.get("shapes", [])[:2]:
        flags.add("json:" + json.dumps(clean_shape(shape), sort_keys=True, separators=(",", ":")))
    if item.get("large"):
        flags.add("large_response")
    flags.update(x for x in item.get("meta", [])[:8] if x in RESPONSE_META)
    count = max(1, min(10000, int(item["count"])))
    small = max(0, min(count, int(item["small"])))
    collecting = old and old["state"] == "pending"
    if collecting:
        flags.update(json.loads(old["flags"]))
        count += old["hits"]
        small += old["small"]
    # Resource and privacy bounds select candidates. Only model output assigns their purpose.
    keys = sorted(f for f in flags if f.startswith("key:"))[:48]
    shapes = sorted(f for f in flags if f.startswith("json:"))[:2]
    flags = {f for f in flags if not f.startswith(("key:", "json:"))} | set(keys + shapes)
    state, reason = "pending", ""
    encoded = json.dumps(sorted(flags))
    if "large_response" in flags:
        encoded = '["large_response"]'
        state, reason = "filtered", "观察到超过 4 KiB 的响应"
    valid_until = now + ttl if state == "filtered" else 0
    refresh = 0
    if old:
        # An expired block stays installed while its next classification is in flight.
        if old["state"] == "block" and old["valid_until"] and state != "filtered":
            state, reason, refresh = "block", old["reason"], 1
            valid_until = old["valid_until"]
        db.execute(
            """UPDATE endpoints SET flags=?,hits=?,small=?,state=?,reason=?,changed=?,
                      valid_until=?,refresh_due=?,next=CASE WHEN flags=? AND state=? THEN next ELSE 0 END
                      WHERE id=?""",
            (
                encoded,
                count,
                small,
                state,
                reason,
                now,
                valid_until,
                refresh,
                encoded,
                state,
                old["id"],
            ),
        )
        return [*params, valid_until] if state == "filtered" else None
    if db.execute("SELECT COUNT(*) FROM endpoints").fetchone()[0] >= 6000:
        evicted = db.execute(
            "DELETE FROM endpoints WHERE id=(SELECT id FROM endpoints WHERE state!='block' AND valid_until<=? ORDER BY (state='filtered') DESC,changed LIMIT 1)",
            (now,),
        )
        if not evicted.rowcount:
            return
    db.execute(
        """INSERT INTO endpoints(site,origin,path,method,type,flags,hits,small,state,reason,changed,valid_until)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (*params, encoded, count, small, state, reason, now, valid_until),
    )
    return [*params, valid_until] if state == "filtered" else None


def ingest(db, msg):
    now = int(time.time())
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            "INSERT OR IGNORE INTO receipts VALUES(?,?)", (msg["batch"], now)
        ).rowcount:
            return []
        ttl = decision_ttl(db)
        cached = []
        for sample in msg.get("samples", [])[:250]:
            hint = endpoint(db, sample, now, ttl)
            if hint:
                cached.append(hint)
        for hit in msg.get("events", [])[:500]:
            db.execute(
                "INSERT INTO events(stamp,site,path,target,method,rule,kind,qty) VALUES(?,?,?,?,?,?,?,?)",
                (
                    int(hit["stamp"]),
                    hit["site"][:253],
                    hit["path"][:160],
                    hit["target"][:350],
                    hit["method"][:8],
                    int(hit["rule"]),
                    hit["kind"][:30],
                    max(1, int(hit.get("count", 1))),
                ),
            )
            rule = int(hit["rule"])
            if hit["kind"] == "拦截" and 10000 <= rule < 100000000:
                db.execute(
                    """UPDATE endpoints SET refresh_due=1 WHERE id=? AND state='block'
                              AND refresh_due=0 AND valid_until>0 AND valid_until<=?""",
                    ((rule - 10000) // 2, min(now, int(hit["stamp"]))),
                )
        db.execute("DELETE FROM activity WHERE bucket<?", (now - 8 * 86400,))
        db.execute(
            "DELETE FROM events WHERE id <= (SELECT id FROM events ORDER BY id DESC LIMIT 1 OFFSET 2000)"
        )
        db.execute("DELETE FROM receipts WHERE stamp < ?", (now - 86400 * 7,))
    return cached


RESPONSE_META = {
    "response_empty",
    "response_json",
    "response_image",
    "response_text",
    "response_other",
    "response_upto_4k",
    "response_size_unknown",
    "body_array",
    "body_object",
}
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,31}", re.ASCII)


def safe_key(value):
    return (
        isinstance(value, str)
        and IDENTIFIER.fullmatch(value) is not None
        and not re.search(r"\d{4}|[a-fA-F\d]{10}", value)
        and value not in {"__proto__", "constructor", "prototype"}
    )


def clean_shape(value, depth=0, budget=None):
    if budget is None:
        budget = [24]
    budget[0] -= 1
    if depth >= 4 or budget[0] <= 0:
        return "*"
    if isinstance(value, dict):
        return {
            k: clean_shape(v, depth + 1, budget)
            for k, v in list(value.items())[:12]
            if budget[0] > 0 and safe_key(k)
        }
    if isinstance(value, list):
        return [clean_shape(value[0], depth + 1, budget)] if value else []
    return "*"


def route_template(path):
    parts = []
    private_segment = False
    for part in path.strip("/").split("/"):
        if not part:
            continue
        atoms = part.split(".")
        normalized = []
        for atom in atoms:
            if private_segment or not safe_key(atom) or len(atom) > 24:
                normalized.append("{id}")
            else:
                normalized.append(re.sub(r"\d+", "#", atom))
        parts.append(".".join(normalized))
        # These collections commonly embed human account or document identifiers.
        private_segment = part.lower() in {
            "user",
            "users",
            "u",
            "member",
            "members",
            "profile",
            "profiles",
            "accounts",
            "customers",
            "documents",
            "files",
            "teams",
            "orgs",
        }
    return "/" + "/".join(parts)


def recipient(origin):
    host = urlsplit(origin).hostname or ""
    try:
        ipaddress.ip_address(host)
        return "{ip}"
    except ValueError:
        if "." not in host or host.endswith((".local", ".localhost", ".internal")):
            return "{local}"
    return ".".join(label if safe_key(label) else "{id}" for label in host.split("."))


def cloud_features(row, db=None, detailed=False):
    flags = json.loads(row["flags"])
    keys = [f[4:] for f in flags if f.startswith("key:")]
    prior = set(flags) & (TRACK | BUSINESS)
    result = {
        "id": row["id"],
        "same_host": urlsplit(row["origin"]).hostname == row["site"],
        "method": row["method"],
        "type": row["type"],
        "count": row["hits"],
        "small_response_count": row["small"],
        "response_and_body_metadata": sorted(set(flags) & RESPONSE_META),
        "field_categories": sorted(prior | (set(keys) & (TRACK | BUSINESS))),
    }
    if detailed:
        result.update(
            recipient_host=recipient(row["origin"]),
            route=route_template(row["path"]),
            request_field_names=keys,
            response_json_shapes=[
                clean_shape(json.loads(f[5:])) for f in flags if f.startswith("json:")
            ],
        )
    if db is not None:
        peers = db.execute(
            """SELECT path,method,type,hits,small FROM endpoints
                              WHERE site=? AND origin=? AND id!=? AND state!='filtered'
                              ORDER BY hits DESC,id LIMIT 5""",
            (row["site"], row["origin"], row["id"]),
        ).fetchall()
        result["same_recipient_examples"] = [
            dict(
                method=p["method"],
                type=p["type"],
                count=p["hits"],
                small_response_count=p["small"],
                **({"route": route_template(p["path"])} if detailed else {}),
            )
            for p in peers
        ]
    return result
