"""Load the page, take its token, call /api/ping. Used by the prototype matrix."""
import json
import re
import sys
import time
import urllib.request

base = "http://127.0.0.1:5099"
for _ in range(120):
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as r:
            page, server = r.read().decode(), r.headers["Server"]
        break
    except OSError:
        time.sleep(0.5)
else:
    sys.exit("server never answered")
token = re.search(r'name="scale-guinstall-token" content="([^"]+)"', page).group(1)
req = urllib.request.Request(base + "/api/ping", headers={"X-Scale-Token": token})
with urllib.request.urlopen(req, timeout=5) as r:
    assert json.load(r) == {"ok": True}
print(f"SERVER OK: page served and /api/ping answered (Server: {server})")
