"""Generate the Chrome native host registration for one installation."""

import argparse
import base64
import hashlib
import json
import os
import shlex
import sys
from pathlib import Path


def register(app, manifests, python):
    spec = json.loads((app / "extension/manifest.json").read_text())
    digest = hashlib.sha256(base64.b64decode(spec["key"])).hexdigest()[:32]
    eid = "".join(chr(97 + int(c, 16)) for c in digest)
    launcher = app / "native-launch"
    command = (
        "exec "
        + shlex.quote(str(python))
        + " -B "
        + shlex.quote(str(app / "host/native.py"))
        + ' "$@"\n'
    )
    launcher.write_text("#!/bin/sh\n" + command)
    launcher.chmod(0o700)
    manifests.mkdir(parents=True, exist_ok=True)
    target = manifests / "local.tracequiet.host.json"
    tmp = target.with_suffix(".new")
    tmp.write_text(
        json.dumps(
            {
                "name": "local.tracequiet.host",
                "description": "风铃本地学习服务",
                "path": str(launcher),
                "type": "stdio",
                "allowed_origins": ["chrome-extension://" + eid + "/"],
            },
            indent=2,
        )
    )
    os.replace(tmp, target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("app", type=Path)
    parser.add_argument("manifests", type=Path)
    args = parser.parse_args()
    print(register(args.app.resolve(), args.manifests.resolve(), Path(sys.executable)))
