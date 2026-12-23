#!/usr/bin/env python3
"""Fetch Tuya local keys via the Smart Life app's User Code + QR login (no Tuya developer project needed).

Run by a person, in a terminal:  ~/tuya-venv/bin/python tools/tuya_key_fetch.py [USER_CODE] [--web HOST:PORT]
--web shows the QR on a temporary page (renewed until linked, 15 min max) instead of in the terminal.
(the venv holds tuya-device-sharing-sdk + qrcode; keep them out of the shared repo venv).
Uses the public client id of Home Assistant's own Tuya integration. Keys go to instance/tuya_devices.json
(0600, git-ignored) and are never printed.
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import qrcode
import qrcode.image.svg
from tuya_sharing import LoginControl, Manager

CLIENT_ID, SCHEMA = "HA_3y9q4ak7g4ephrvke", "haauthorize"
OUT = Path(__file__).resolve().parent.parent / "instance" / "tuya_devices.json"
WAIT_S = 170


PAGE = {"body": "<h2>Preparing...</h2>"}


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        b = ("<!doctype html><meta charset=utf-8><meta name=color-scheme content='only light'>"
             "<meta http-equiv=refresh content=5><title>Tuya link</title>"
             "<body style='background:#fff;color:#000;font:20px sans-serif;text-align:center'>"
             + PAGE["body"]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def attempt(login, code, web):
    """One QR, waited on until confirmed or stale. Returns the login info, None if stale."""
    r = login.qr_code(CLIENT_ID, SCHEMA, code)
    if not r.get("success"):
        raise SystemExit(f"Tuya refused the User Code: {r.get('code')} {r.get('msg')}")
    token = r["result"]["qrcode"]
    qr = qrcode.QRCode(border=4, box_size=16)
    qr.add_data("tuyaSmart--qrLogin?token=" + token)
    if web:
        svg = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage).to_string(encoding="unicode")
        PAGE["body"] = ("<h2>Smart Life: Me &gt; scan icon, then Confirm</h2>"
                        "<style>svg{width:min(75vh,90vw);height:auto}</style>" + svg)
    else:
        qr.print_ascii(tty=sys.stdout.isatty())
        print(f"Scan with Smart Life: Me > scan icon, then tap Confirm. Waiting up to {WAIT_S} s...")
    end = time.time() + WAIT_S
    while time.time() < end:
        ok, info = login.login_result(token, CLIENT_ID, code)
        if ok:
            return info
        time.sleep(2)
    return None


def main() -> int:
    args = sys.argv[1:]
    web = None
    if "--web" in args:
        i = args.index("--web")
        web = args[i + 1]
        del args[i:i + 2]
    code = (args[0] if args else
            input("User Code (Smart Life: Me > gear > Account and Security > User Code): ")).strip()
    if web:
        host, port = web.rsplit(":", 1)
        threading.Thread(target=ThreadingHTTPServer((host, int(port)), Page).serve_forever, daemon=True).start()
    login, info = LoginControl(), None
    for _ in range(5 if web else 1):
        info = attempt(login, code, web)
        if info:
            break
    if not info:
        print("Timed out. Run it again for a fresh code.")
        return 1
    PAGE["body"] = "<h2>Linked. You can close this page.</h2>"
    print("Linked. Fetching devices...")
    tok = {k: info[k] for k in ("t", "uid", "expire_time", "access_token", "refresh_token")}
    m = Manager(CLIENT_ID, code, info["terminal_id"], info["endpoint"], tok)
    m.update_device_cache()
    devs = [{"id": d.id, "name": d.name, "local_key": d.local_key, "category": d.category,
             "product_id": d.product_id, "product_name": d.product_name,
             "functions": {k: v.values for k, v in d.function.items()},
             "status_range": {k: v.values for k, v in d.status_range.items()},
             "local_strategy": getattr(d, "local_strategy", None)} for d in m.device_map.values()]
    fd = os.open(OUT, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(devs, f, indent=1, default=str)
    for d in devs:
        print(f"  {d['name']} ({d['product_name']}): key {'saved' if d['local_key'] else 'MISSING'}")
    print(f"{len(devs)} device(s) saved to {OUT}")
    if web:
        time.sleep(8)  # let the page show "Linked"
    return 0


if __name__ == "__main__":
    sys.exit(main())
