"""Used by test-offline-install.sh: load the served page, take its auth token,
and call /api/ping with it. Exits non-zero unless the server answers properly."""
import json
import re
import sys
import time
import urllib.request

base = f"http://127.0.0.1:{sys.argv[1]}"
for _ in range(120):
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as response:
            page, server = response.read().decode(), response.headers["Server"]
        break
    except OSError:
        time.sleep(0.5)
else:
    sys.exit("the server never answered")

token = re.search(r'name="scale-guinstall-token" content="([^"]+)"', page)
if not token:
    sys.exit("no auth token in the served page")
request = urllib.request.Request(base + "/api/ping", headers={"X-Scale-Token": token.group(1)})
with urllib.request.urlopen(request, timeout=5) as response:
    if json.load(response) != {"ok": True}:
        sys.exit("unexpected /api/ping response")
# waitress can only have come from the package: the test image has none.
if server != "waitress":
    sys.exit(f"served by {server!r}, expected the vendored waitress")
print("page served and /api/ping answered by the vendored waitress")
