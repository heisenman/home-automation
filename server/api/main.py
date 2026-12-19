"""
Home automation query API — FastAPI / DuckDB backend.

Endpoints:
  GET /devices                       — all devices with last reading
  GET /devices/{device_id}/summary   — daily summary rows (default 7 days)
  GET /devices/{device_id}/readings  — bounded raw readings via DuckDB
  GET /health                        — liveness + last compaction time

Deep-dive queries are bounded (MAX_DEEP_ROWS) and serialized through a single
asyncio lock to prevent query-DoS against the single server (§9).

Usage:
  uvicorn server.api.main:app --host 0.0.0.0 --port 8123 --workers 1
  or:
  python3 -m server.api.main
"""

import asyncio
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import duckdb
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from server.ingest.discovery import DiscoveryCache, start_subscriber  # BLE 'Add sensor' discovery feed
from server.ingest.edge_discovery import EdgeDiscoveryCache  # ADR-0036 standby edge-node intake feed
from server.ingest.edge_discovery import start_subscriber as start_edge_subscriber
from server.ingest.esphome_discovery import EsphomeDiscoveryCache  # unregistered ESPHome appliances (purifiers)
from server.ingest.esphome_discovery import start_subscriber as start_esphome_subscriber

# ── Config ────────────────────────────────────────────────────────────────────

DB_PATH = Path(os.environ.get("HA_DB", "instance/db/hot.db"))
PARQUET_GLOB = Path(os.environ.get("HA_PARQUET_DIR", "instance/db/parquet"))
WEATHER_DB = Path(os.environ.get("HA_WEATHER_DB", "instance/db/weather.db"))
RUNG_DB = Path(os.environ.get("HA_RUNG_DB", "instance/db/rungs.db"))   # ADR-0022 rollup ladder (panel replica)
INSTANCE_DIR = Path(os.environ.get("HA_INSTANCE_DIR", "instance"))     # data-of-record root (#7 replica lane)
WEATHER_TABLE = os.environ.get("HA_WEATHER_TABLE", "weather")
MAX_DEEP_ROWS: int = int(os.environ.get("HA_MAX_DEEP_ROWS", "50000"))
VAPID_PATH = Path(os.environ.get("HA_VAPID", "instance/vapid.json"))   # PWA web-push keys (gitignored)
PUSH_POLL_S: float = float(os.environ.get("HA_PUSH_POLL_S", "60"))

log = logging.getLogger("ha.api")

_vapid_cache: Optional[dict] = None


def _load_vapid() -> Optional[dict]:
    """The VAPID keypair (tools/gen_vapid.py), or None if web-push isn't configured. Cached."""
    global _vapid_cache
    if _vapid_cache is None:
        try:
            _vapid_cache = json.loads(VAPID_PATH.read_text()) if VAPID_PATH.exists() else {}
        except Exception:
            log.warning("could not read VAPID keyfile %s — web-push disabled", VAPID_PATH, exc_info=True)
            _vapid_cache = {}
    return _vapid_cache or None

_deep_query_lock = asyncio.Lock()


# ── Lifespan ──────────────────────────────────────────────────────────────────

# Air-gap-native alert propagation (replaces vendor Web Push, decided 2026-06-25). Web Push is a dead end
# for the air-gapped end state: the browser subscribes against, and the server delivers via, the vendor
# cloud (Google FCM / Mozilla) — unreachable once the network is air-gapped; and the service worker won't
# even register under the self-signed cert without a local CA. So alerts ride the system's OWN bus: MQTT.
# We publish the active alert set RETAINED to home/_alerts (state, for panels/displays that connect any
# time) plus a per-NEW-alert event to home/_alert/new (edge-triggered, for a LAN notifier — e.g. a
# self-hosted ntfy bridge or an MCU panel). All LAN-only, zero cloud. See docs/decisions/air-gap-notify.md.
ALERTS_TOPIC = "home/_alerts"          # retained snapshot of the current alert set
ALERT_EVENT_TOPIC = "home/_alert/new"  # non-retained, one publish per newly-appeared alert


def _alert_mqtt_connect():
    """Best-effort paho client to the local broker for alert propagation. None if paho/broker unavailable
    (the API still serves; alerts just aren't bused until the broker is reachable). loop_start() handles
    reconnection in the background; publish() is thread-safe."""
    try:
        import paho.mqtt.client as mqtt
        from server.util.mqtt_creds import apply_credentials
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        apply_credentials(c)
        c.connect(os.environ.get("HA_BROKER", "localhost"),
                  int(os.environ.get("HA_BROKER_PORT", "1883")), 60)
        c.loop_start()
        return c
    except Exception:
        log.warning("alert MQTT connect failed — alerts not bused this cycle (will retry)", exc_info=True)
        return None


async def _alert_loop():
    """Every PUSH_POLL_S, on the VIP holder only, publish the active alert set to MQTT (retained snapshot +
    per-new-alert events) so air-gap-native LAN consumers get system events with no cloud dependency. The
    legacy Web-Push tickle is kept as a DEPRECATED no-op (0 subscriptions; dies at air-gap) — see header."""
    import json as _json
    import time
    from server.api import webpush
    from server.control import control_store as store
    vip = os.environ.get("HA_VIP", "")
    client = _alert_mqtt_connect()
    last_keys: set = set()
    while True:
        await asyncio.sleep(PUSH_POLL_S)
        try:
            if vip:                                  # only the dictator propagates (one-writer invariant)
                from server.cluster.state import vip_held
                if not vip_held(vip):
                    last_keys = set()
                    continue
            if client is None:                       # retry the broker connection
                client = _alert_mqtt_connect()
            now = time.time()
            alerts = await asyncio.to_thread(_build_current_alerts, now)
            keyed = {webpush.alert_key(a): a for a in alerts}
            new = [k for k in keyed if k not in last_keys]

            # (1) AIR-GAP-NATIVE: retained snapshot + edge events on MQTT
            if client is not None:
                client.publish(ALERTS_TOPIC, _json.dumps({"schema": 1, "ts": now, "alerts": alerts}),
                               qos=0, retain=True)
                for k in new:
                    client.publish(ALERT_EVENT_TOPIC, _json.dumps({"schema": 1, "ts": now, "alert": keyed[k]}),
                                   qos=0, retain=False)
            if new:
                log.info("alerts: %d active, %d new -> MQTT %s", len(alerts), len(new), ALERTS_TOPIC)

            # (2) DEPRECATED legacy Web Push (vendor cloud; incompatible with the air gap). No-op unless a
            # VAPID key + live subscriptions exist; retained only until the PWA notifier is fully retired.
            v = _load_vapid()
            if v and new:
                cc = _control_conn()
                subs = store.all_push_subs(cc) if cc is not None else []
                if cc is not None:
                    cc.close()
                for s in subs:
                    status = await asyncio.to_thread(webpush.send_tickle, s["endpoint"], v)
                    if status in (404, 410):
                        c2 = _control_conn()
                        if c2 is not None:
                            store.remove_push_sub(c2, s["endpoint"])
                            c2.close()

            last_keys = set(keyed)
        except Exception:
            log.exception("alert loop iteration failed (continuing)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("API starting — db=%s parquet=%s", DB_PATH, PARQUET_GLOB)
    # The background alert loop (MQTT alert propagation; legacy web-push no-op) must run in EXACTLY ONE
    # instance. Two uvicorns share the app+DBs (HTTP:8123 + HTTPS:8443); the gated one sets
    # HA_API_BACKGROUND=0 so only one drives the loop. It also VIP-gates internally (dictator only).
    push_task = None
    if os.environ.get("HA_API_BACKGROUND", "1") != "0":
        push_task = asyncio.create_task(_alert_loop())
    else:
        log.info("HA_API_BACKGROUND=0 — background loops disabled in this instance")
    # Discovery subscriber runs in EVERY instance (read-only, not gated): whichever uvicorn serves a
    # GET /api/v1/discover must have a populated cache. Best-effort — None if the broker is unreachable.
    disc_client = start_subscriber(DISCOVERY_CACHE,
                                   broker=os.environ.get("HA_BROKER", "localhost"),
                                   port=int(os.environ.get("HA_BROKER_PORT", "1883")))
    # ADR-0036: same deal for the edge-NODE intake feed (home/edge/+/{hello,status}) — read-only, every instance.
    edge_disc_client = start_edge_subscriber(EDGE_DISCOVERY_CACHE,
                                             broker=os.environ.get("HA_BROKER", "localhost"),
                                             port=int(os.environ.get("HA_BROKER_PORT", "1883")))
    esphome_disc_client = start_esphome_subscriber(ESPHOME_DISCOVERY_CACHE,
                                                   broker=os.environ.get("HA_BROKER", "localhost"),
                                                   port=int(os.environ.get("HA_BROKER_PORT", "1883")))
    # Cluster/service alerts for the PWA banner — also every instance, read-only (see cluster_alerts.py).
    from server.api.cluster_alerts import start_cluster_alert_subscriber
    clu_client = start_cluster_alert_subscriber(CLUSTER_ALERT_CACHE,
                                                broker=os.environ.get("HA_BROKER", "localhost"),
                                                port=int(os.environ.get("HA_BROKER_PORT", "1883")))
    try:
        yield
    finally:
        if push_task is not None:
            push_task.cancel()
        for _c in (disc_client, edge_disc_client, esphome_disc_client, clu_client):
            if _c is not None:
                _c.loop_stop()
                _c.disconnect()
        log.info("API shutdown")


app = FastAPI(title="Home Automation API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],   # POST for the control router (/devices/{id}/command)
    allow_headers=["*"],
)


# ── Control plane (mounted only when configured) ─────────────────────────────────
# The read/dashboard endpoints above stay open on the LAN (read-only). The control router is mounted
# ONLY when the master passphrase is present (→ admin bearer + confirm token derivable) AND degrades
# gracefully otherwise, so a box without control config still serves reads. Admin auth = SHA-derived
# bearer; sensitive actions need the separate confirm token (ADR-0010/0011, go-live 2026-06-21).
CONTROL_REGISTRY = Path(os.environ.get("HA_CONTROL_REGISTRY", "instance/control.yaml"))
NODE_SECRETS_LUT = Path(os.environ.get("HA_NODE_SECRETS", "instance/node_secrets.enc"))
CONTROL_POLICY = Path(os.environ.get("HA_CONTROL_POLICY", "instance/control_policy.yaml"))
CONTROL_SECRETS = Path(os.environ.get("HA_CONTROL_SECRETS", "instance/control_secrets.yaml"))
MIDEA_DEVICE_ENV = Path(os.environ.get("HA_MIDEA_DEVICE_ENV", "instance/midea-device.env"))
CONTROL_DB = Path(os.environ.get("HA_CONTROL_DB", "instance/db/control.db"))
AUTH_KEY_PATH = Path(os.environ.get("HA_AUTH_KEY", "instance/auth_key"))   # R9 JWT signing key (gitignored, 0600)
DEVICES_REGISTRY = Path(os.environ.get("HA_DEVICES", "instance/devices.yaml"))   # sensor registry (add-device flow)
AREAS_YAML = Path(os.environ.get("HA_AREAS", "instance/areas.yaml"))             # ADR-0026 canonical area registry
HOUSE_GEOMETRY = Path(os.environ.get("HA_HOUSE_GEOMETRY", "instance/house-geometry.json"))  # room polygons (render source)
DEVICE_PLACEMENT = Path(os.environ.get("HA_DEVICE_PLACEMENT", "instance/device-placement.yaml"))  # per-device in-room (x,y)
WEB_DIR = Path(__file__).resolve().parents[1] / "web"   # server/web — the no-build PWA

# Rolling cache of unregistered BLE candidates for the PWA "Add sensor" flow (GET /api/v1/discover).
# Fed by a best-effort MQTT subscriber started per-instance in the lifespan (read-only, not VIP-gated:
# both uvicorns serve requests, so each keeps its own cache). See server/ingest/discovery.py.
DISCOVERY_CACHE = DiscoveryCache()

# ADR-0036: rolling cache of online-but-unassigned edge NODES (standby hardware) surfaced in the same
# "Add device" flow. Fed by a best-effort subscriber to home/edge/+/{hello,status} (see edge_discovery.py).
EDGE_DISCOVERY_CACHE = EdgeDiscoveryCache()
# Same list, ESPHome half: unregistered ESPHome appliances classified by what they publish (a fan + PM2.5 =
# air purifier), adopted via POST /api/v1/esphome-nodes/{name}/intake. See esphome_discovery.py.
ESPHOME_DISCOVERY_CACHE = EsphomeDiscoveryCache()

# Cluster/service-health alerts (service_missing / node_down) for the PWA banner, fed from retained cluster
# topics by a per-instance subscriber (read-only, not VIP-gated). See server/api/cluster_alerts.py.
from server.api.cluster_alerts import ClusterAlertCache
CLUSTER_ALERT_CACHE = ClusterAlertCache()


def _make_auth_router(legacy_ok, signing_key):
    """R9 (ADR-0017) auth endpoints: exchange a valid credential for a short-lived HS256 JWT, and refresh.
    `legacy_ok(cred) -> bool` validates the SHA-derived API token (== the legacy bearer; the master never
    crosses the wire — the client sends its hash). Mounted only with the control plane (master present)."""
    from fastapi import APIRouter, Body, Header, HTTPException
    from server.api import auth_tokens as auth

    router = APIRouter(tags=["auth"])

    @router.post("/auth/login")
    async def login(body: dict = Body(default={}), authorization: str | None = Header(default=None)):
        # credential = the SHA-derived API token, from the Authorization bearer OR body {token|password}
        cred = authorization or (body or {}).get("token") or (body or {}).get("password")
        if not cred or not legacy_ok(cred):
            raise HTTPException(status_code=401, detail="invalid credential")
        tok = auth.mint_token("admin", signing_key)        # legacy credential == admin
        return {"token": tok, "role": "admin", "exp": auth.verify_token(tok, signing_key)["exp"]}

    @router.post("/auth/refresh")
    async def refresh(authorization: str | None = Header(default=None)):
        role = auth.bearer_role(authorization, signing_key)
        if not role:
            raise HTTPException(status_code=401, detail="invalid or expired token")
        tok = auth.mint_token(role, signing_key)           # same role, fresh expiry
        return {"token": tok, "role": role, "exp": auth.verify_token(tok, signing_key)["exp"]}

    return router


def _mount_control(app: FastAPI) -> None:
    # EVERYTHING (incl. the control-package imports, which pull in cryptography) is guarded: a missing
    # optional dep or any config error must DISABLE control, never crash the read API at import time.
    try:
        # ADR-0015 decision #9: the control plane mounts ONLY on the dictator (the VIP holder). A warm
        # standby serves reads but never control, preserving the one-controller invariant even though it
        # holds .master_pass for fast promotion. notify.sh restarts ha-api on a VRRP state change so this
        # re-evaluates on promote/demote. Backward-compatible: with HA_VIP unset (single box, no failover)
        # the old master-pass gate alone applies.
        vip = os.environ.get("HA_VIP", "")
        if vip:
            try:
                from server.cluster.state import vip_held
                if not vip_held(vip):
                    log.info("control plane NOT mounted — this node does not hold VIP %s "
                             "(warm standby: read-only until promoted)", vip)
                    return
            except Exception:
                log.warning("VIP-held check failed; falling back to master-pass gate", exc_info=True)
        from server.control.secret_store import (available_master, load_lut, make_api_token_verifier,
                                                 make_confirm_verifier)
        master = available_master()
        if not master:
            log.info("control plane NOT mounted — no master passphrase (set HA_MASTER_PASSPHRASE or "
                     "instance/.master_pass to enable /devices command API)")
            return
        import yaml
        from server.control.bootstrap import build_issuer
        from server.control.registry import check_secrets_present
        from server.api.control import (make_battery_router, make_device_meta_router,
                                         make_override_router, make_registry_router, make_router)

        broker = os.environ.get("HA_BROKER", "localhost")
        port = int(os.environ.get("HA_BROKER_PORT", "1883"))
        # shared construction (server/control/bootstrap) — one source of truth for the issuer wiring,
        # used identically by the controller, so the security plumbing can't drift between them.
        issuer, registry, _drivers = build_issuer(
            master, control_registry=CONTROL_REGISTRY, node_secrets_lut=NODE_SECRETS_LUT,
            control_policy=CONTROL_POLICY, control_secrets=CONTROL_SECRETS,
            midea_device_env=MIDEA_DEVICE_ENV, broker=broker, port=port)
        # R9 (ADR-0017) dual-verify: accept a valid HS256 JWT OR the legacy SHA bearer (= admin) during the
        # transition. The routers stay admin-gated (back-compat, safe) but now an admin JWT also satisfies
        # them; /auth/login mints one. Per-route operator/viewer gating is a follow-up (needs the route
        # matrix + a decision on gating the currently-open reads). Signing key is separate from the master.
        from server.api import auth_tokens as auth
        legacy_ok = make_api_token_verifier(master)
        signing_key = auth.load_or_create_key(AUTH_KEY_PATH)

        # R9 role gates (ADR-0017 hierarchy viewer<operator<admin). ADMIN: config/registry/override
        # mutations. OPERATOR: may only *request* device commands (the server still authorises via policy
        # and signs) — the scoped role a wall panel holds (ADR-0019), so a compromised panel can operate
        # devices but cannot change config, calibrate, override, or enroll nodes. Admin ⊇ operator.
        def _gate(need):
            return lambda authz: auth.role_allows(auth.resolve_role(authz, signing_key, legacy_ok), need)
        api_authz = _gate("admin")
        command_authz = _gate("operator")

        app.include_router(_make_auth_router(legacy_ok, signing_key))
        app.include_router(make_router(issuer, make_confirm_verifier(master), command_authz,
                                       admin_authz=api_authz, broker=broker, port=port, control_db=CONTROL_DB))
        # the manual-override + control-state router (writes control.db, read by the controller each tick)
        app.include_router(make_override_router(api_authz, CONTROL_DB, device_ids=set(registry)))
        app.include_router(make_device_meta_router(api_authz, CONTROL_DB, placement_path=DEVICE_PLACEMENT,
                                                   devices_path=DEVICES_REGISTRY, db_path=DB_PATH))   # R8 friendly-name/room/hide + placement + history check/recover
        app.include_router(make_registry_router(api_authz, DEVICES_REGISTRY, CONTROL_REGISTRY,
                                                 NODE_SECRETS_LUT, master,
                                                 discovery_cache=DISCOVERY_CACHE,
                                                 edge_discovery_cache=EDGE_DISCOVERY_CACHE,
                                                 esphome_discovery_cache=ESPHOME_DISCOVERY_CACHE,
                                                 control_db=CONTROL_DB,
                                                 broker=broker, port=port))  # add-device: BLE discover + standby-node intake (ADR-0036) + claim/enroll
        app.include_router(make_battery_router(master, NODE_SECRETS_LUT, broker=broker, port=port))  # on-demand SwitchBot battery refresh
        # E1004 photo frame: admin-gated PASS-THROUGH to the panel (never stores a photo — design/e1004-photo-frame.md)
        from server.api.e1004_photos import make_e1004_photos_router
        app.include_router(make_e1004_photos_router(api_authz, INSTANCE_DIR / "e1004_photo_token"))
        app.state.control_registry = registry      # device_id -> DeviceCtl (traits for manual-control UI)
        # live-reload control.yaml so an actuator RELOCATE (area edit) is reflected in /rooms + /displays
        # without an ha-api restart (the read-side sibling of the controller + ingest reloads). Only the
        # display registry is refreshed; the command-plane routers keep their mount-time registry (a new
        # device still needs a restart to be commandable).
        from server.control.registry import load_control_registry
        from server.util.registry_reload import RegistryReloader
        app.state.control_registry_reloader = RegistryReloader(CONTROL_REGISTRY, load_control_registry)
        missing = check_secrets_present(registry, issuer.secrets)
        log.info("control plane MOUNTED — %d device(s), %d controllable; broker %s:%s%s",
                 len(registry), len(issuer.secrets), broker, port,
                 f"; NO secret for {missing}" if missing else "")
    except Exception:
        log.exception("control plane mount FAILED — read API stays up, control disabled")


_mount_control(app)


def _mount_cluster(app: FastAPI) -> None:
    # Failover cluster bus HTTP RPC (failover/README.md). Fully guarded: a failure here must never take
    # down the read API. /cluster/status is open; demote/claim need the admin bearer (built from master).
    try:
        from server.api.cluster import make_cluster_router
        api_authz = None
        try:
            from server.control.secret_store import available_master, make_api_token_verifier
            master = available_master()
            if master:
                api_authz = make_api_token_verifier(master)
        except Exception:
            log.exception("cluster: could not derive admin authz — /cluster/demote,claim disabled")
        app.include_router(make_cluster_router(api_authz))
        log.info("cluster bus MOUNTED — /cluster/status (open)%s",
                 " + /cluster/demote,claim (authed)" if api_authz else " only (no master → no authed RPC)")
    except Exception:
        log.exception("cluster bus mount FAILED — read API stays up")


_mount_cluster(app)

# ── Web app (PWA) — self-contained, no build step (server/web). Mounted at /app; "/" serves it. ──
if WEB_DIR.exists():
    app.mount("/app", StaticFiles(directory=str(WEB_DIR), html=True), name="webapp")


@app.middleware("http")
async def _no_cache_shell(request, call_next):
    # The app shell must always revalidate so a code push is never masked by a stale HTTP cache. The SW is
    # network-first too; together a deploy is visible on the next load. API/data responses are untouched.
    resp = await call_next(request)
    p = request.url.path
    if p == "/" or p.startswith("/app"):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


# ── DB helpers ────────────────────────────────────────────────────────────────

def _hot_conn() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise HTTPException(status_code=503, detail="Hot database not yet initialised")
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _parquet_glob() -> str:
    return str(PARQUET_GLOB / "year=*" / "month=*" / "*.parquet")


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/", include_in_schema=False)
def root():
    # The PWA is the front door. Fall back to the frozen inline dashboard if the web bundle is absent.
    index = WEB_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    return HTMLResponse(_DASHBOARD_HTML)


@app.get("/legacy", response_class=HTMLResponse, include_in_schema=False)
def legacy_dashboard():
    # Frozen 2026-06-22 when the PWA (server/web) became the primary UI. Kept as a zero-dependency
    # fallback / sanity page; no longer developed. See ADR-0013.
    return _DASHBOARD_HTML


_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Home Sensors</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:system-ui,sans-serif;background:#0f1117;color:#e2e8f0;padding:1.25rem}
header{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:1.25rem}
h1{font-size:1.1rem;font-weight:600;color:#94a3b8;letter-spacing:.03em}
#ts{font-size:.72rem;color:#475569}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:.875rem}
.card{background:#1a1f2e;border-radius:12px;padding:1rem;border:1px solid #252d3d;transition:border-color .2s}
.card:hover{border-color:#3b4a6b}
.card.stale{border-color:#3d2b1f;opacity:.65}
.area{font-size:.7rem;font-weight:700;color:#64748b;text-transform:uppercase;letter-spacing:.07em;margin-bottom:.2rem}
.did{font-size:.65rem;color:#374151;margin-bottom:.7rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.temp{font-size:2.4rem;font-weight:700;line-height:1;color:#f1f5f9;margin-bottom:.5rem}
.temp sup{font-size:1rem;color:#64748b;font-weight:400}
.metrics{display:flex;flex-wrap:wrap;gap:.6rem .9rem;margin-bottom:.7rem}
.m{font-size:.85rem}
.ml{font-size:.6rem;color:#4b5563;margin-bottom:.1rem}
.bat-ok{color:#4ade80}.bat-warn{color:#facc15}.bat-low{color:#f87171}.bat-raw{color:#6b7280}
.foot{display:flex;justify-content:space-between;font-size:.65rem;color:#374151;padding-top:.6rem;border-top:1px solid #1e2433}
.stale-pill{background:#3d1f1f;color:#f87171;border-radius:4px;padding:.1rem .35rem;font-size:.6rem}
.no-data{color:#374151;font-size:2rem;margin-bottom:.5rem}
.card{cursor:pointer}
/* detail view */
#detail{display:none}
#detail.show{display:block}
#grid.hide{display:none}
.back{background:#1a1f2e;border:1px solid #252d3d;color:#94a3b8;border-radius:8px;padding:.4rem .8rem;font-size:.8rem;cursor:pointer}
.back:hover{border-color:#3b4a6b}
.dtitle{font-size:1.4rem;font-weight:700;color:#f1f5f9;margin:.2rem 0}
.dsub{font-size:.72rem;color:#475569;margin-bottom:1rem}
.ranges{display:flex;gap:.4rem;margin-bottom:1rem}
.rbtn{background:#1a1f2e;border:1px solid #252d3d;color:#94a3b8;border-radius:8px;padding:.35rem .8rem;font-size:.78rem;cursor:pointer}
.rbtn.active{background:#1e3a5f;border-color:#3b82f6;color:#dbeafe}
.chart-box{background:#1a1f2e;border:1px solid #252d3d;border-radius:12px;padding:1rem 1rem .5rem;margin-bottom:1rem}
.chart-title{font-size:.78rem;font-weight:600;color:#94a3b8;margin-bottom:.5rem;display:flex;justify-content:space-between}
.chart-cur{color:#e2e8f0}
svg .axis{stroke:#2a3344;stroke-width:1}
svg .grid-l{stroke:#1e2433;stroke-width:1}
svg .lbl{fill:#475569;font-size:10px}
svg .band{opacity:.18}
.loading{color:#475569;padding:1.5rem;font-size:.85rem}
/* graphs workspace */
#graphs{display:none}
#graphs.show{display:block}
header .right{display:flex;align-items:center;gap:.6rem}
.navbtn{background:#1a1f2e;border:1px solid #252d3d;color:#94a3b8;border-radius:8px;padding:.35rem .8rem;font-size:.78rem;cursor:pointer}
.navbtn:hover{border-color:#3b4a6b}
.gcard{background:#141925;border:1px solid #252d3d;border-radius:12px;padding:1rem;margin-bottom:1.25rem}
.ghead{display:flex;justify-content:space-between;align-items:center;gap:.5rem;margin-bottom:.6rem}
.gtitle{font-size:1rem;font-weight:600;color:#e2e8f0;background:transparent;border:none;outline:none;border-bottom:1px dashed #2a3344}
.gtitle:focus{border-bottom-color:#3b82f6}
.legend{display:flex;flex-wrap:wrap;gap:.5rem;margin:.5rem 0}
.chip{display:flex;align-items:center;gap:.35rem;background:#1a1f2e;border:1px solid #252d3d;border-radius:20px;padding:.2rem .6rem;font-size:.72rem;color:#cbd5e1}
.chip .sw{width:10px;height:10px;border-radius:50%}
.chip .x{cursor:pointer;color:#64748b}
.chip .x:hover{color:#f87171}
.addrow{display:flex;flex-wrap:wrap;gap:.4rem;align-items:center;margin:.5rem 0}
.sel{background:#1a1f2e;border:1px solid #252d3d;color:#e2e8f0;border-radius:8px;padding:.3rem .45rem;font-size:.75rem}
.del{color:#64748b;cursor:pointer;font-size:.72rem}
.del:hover{color:#f87171}
</style>
</head>
<body>
<header>
  <h1 id="hdr">Home Sensors</h1>
  <div class="right"><span id="ts"></span><button class="navbtn" id="navbtn" onclick="toggleView()">📊 Graphs</button></div>
</header>
<div class="grid" id="grid"><div style="color:#475569;padding:2rem">Loading…</div></div>
<div id="detail"></div>
<div id="graphs"></div>
<script>
const REFRESH=30000;
const toF=c=>(c*9/5+32).toFixed(1);
const fToScale=c=>c*9/5+32;
let DEVICES=[], CURRENT=null, RANGE=86400;  // RANGE = span in seconds (default 24h)
const RAW_MAX_S=7*86400;  // span <= this -> full raw points; beyond -> daily min/avg/max

function ago(ts){
  if(!ts)return'—';
  const s=(Date.now()-new Date(ts).getTime())/1000;
  if(s<60)return Math.round(s)+'s ago';
  if(s<3600)return Math.round(s/60)+'m ago';
  return Math.round(s/3600)+'h ago';
}
function batClass(v){
  if(v===null||v===undefined)return'';
  if(v>100)return'bat-raw';
  if(v>50)return'bat-ok';
  if(v>20)return'bat-warn';
  return'bat-low';
}
function getM(rs,name){const r=rs&&rs.find(r=>r.metric===name);return r?r.value:null}
function lastTs(rs){if(!rs||!rs.length)return null;return rs.reduce((a,b)=>a.ts>b.ts?a:b).ts}
function titleCase(s){return s.replace(/_/g,' ').replace(/\\b\\w/g,c=>c.toUpperCase())}

function card(dev,last){
  const rs=last?last.readings:[];
  const tc=getM(rs,'temperature_c');
  const hum=getM(rs,'humidity_pct');
  const bat=getM(rs,'battery_pct');
  const rad=getM(rs,'radon_bqm3');
  const pres=getM(rs,'pressure_hpa');
  const ts=lastTs(rs)||dev.last_ts;
  const ageS=ts?(Date.now()-new Date(ts).getTime())/1000:Infinity;
  const stale=ageS>300;
  const area=titleCase(dev.area);
  const batLabel=bat!==null&&bat!==undefined?(bat>100?bat+'%*':bat+'%'):'';

  return`<div class="card${stale?' stale':''}" onclick="openDetail('${dev.device_id}')">
    <div class="area">${area}</div>
    <div class="did">${dev.device_id}</div>
    ${tc!==null
      ?`<div class="temp">${toF(tc)}<sup>°F</sup></div>`
      :`<div class="no-data">—</div>`}
    <div class="metrics">
      ${rad!==null?`<div class="m"><div class="ml">RADON</div>${Math.round(rad)}<span style="font-size:.55em"> Bq/m³</span></div>`:''}
      ${hum!==null?`<div class="m"><div class="ml">RH</div>${Math.round(hum)}%</div>`:''}
      ${pres!==null?`<div class="m"><div class="ml">PRES</div>${Math.round(pres)}<span style="font-size:.55em"> hPa</span></div>`:''}
      ${bat!==null?`<div class="m"><div class="ml">BAT</div><span class="${batClass(bat)}">${batLabel}</span></div>`:''}
      ${dev.last_rssi?`<div class="m"><div class="ml">RSSI</div>${dev.last_rssi}</div>`:''}
    </div>
    <div class="foot">
      <span>${ago(ts)}</span>
      ${stale?'<span class="stale-pill">stale</span>':''}
    </div>
  </div>`;
}

async function refresh(){
  if(CURRENT)return;  // pause grid refresh while in detail view
  if(document.getElementById('graphs').classList.contains('show'))return;  // …or graphs view
  try{
    // hide unregistered/stray devices (e.g. a neighbour's SwitchBot, or a rotating-MAC unit) — they
    // publish to the /raw discovery topic, not the grid. Registered devices have a real area/device_id.
    const devs=(await(await fetch('/devices')).json())
                 .filter(d=>d.area!=='unknown'&&!String(d.device_id).startsWith('unknown_'));
    DEVICES=devs;
    devs.sort((a,b)=>a.area.localeCompare(b.area));
    const lasts=await Promise.all(devs.map(async d=>{
      try{const r=await fetch('/devices/'+d.device_id+'/last');return r.ok?r.json():null}
      catch{return null}
    }));
    document.getElementById('grid').innerHTML=devs.map((d,i)=>card(d,lasts[i])).join('');
    document.getElementById('ts').textContent='updated '+new Date().toLocaleTimeString();
  }catch(e){console.error(e)}
}

// ── Deep-dive detail view ─────────────────────────────────────────────────
function openDetail(id){
  CURRENT=id; RANGE=86400;
  document.getElementById('grid').classList.add('hide');
  document.getElementById('detail').classList.add('show');
  document.getElementById('ts').textContent='';
  renderDetail();
}
function closeDetail(){
  CURRENT=null;
  document.getElementById('detail').classList.remove('show');
  document.getElementById('detail').innerHTML='';
  document.getElementById('grid').classList.remove('hide');
  document.getElementById('hdr').textContent='Home Sensors';
  refresh();
}
function setRange(s){RANGE=s; renderDetail();}
function applyCustomRange(){
  const n=parseFloat(document.getElementById('cr-n').value);
  const u=document.getElementById('cr-u').value;
  if(!(n>0)) return;
  RANGE=Math.round(n*({min:60,hour:3600,day:86400}[u]));
  renderDetail();
}
function fmtSpan(s){
  if(s<3600) return (s%60?(s/60).toFixed(1):s/60)+'m';
  if(s<86400) return (s%3600?(s/3600).toFixed(1):s/3600)+'h';
  return (s%86400?(s/86400).toFixed(1):s/86400)+'d';
}

function renderDetail(){
  const dev=DEVICES.find(d=>d.device_id===CURRENT)||{device_id:CURRENT,area:''};
  document.getElementById('hdr').textContent=titleCase(dev.area||CURRENT);
  const presets=[[3600,'1h'],[21600,'6h'],[86400,'24h'],[259200,'3d'],[604800,'7d'],[2592000,'30d'],[7776000,'90d']];
  const inp="background:#1a1f2e;border:1px solid #252d3d;color:#e2e8f0;border-radius:8px;padding:.35rem .5rem;font-size:.78rem";
  document.getElementById('detail').innerHTML=`
    <button class="back" onclick="closeDetail()">← all sensors</button>
    <div class="dtitle">${titleCase(dev.area||CURRENT)}</div>
    <div class="dsub">${CURRENT}</div>
    <div class="ranges">${presets.map(([s,l])=>
      `<button class="rbtn${RANGE===s?' active':''}" onclick="setRange(${s})">${l}</button>`).join('')}</div>
    <div class="ranges" style="margin-top:-.4rem">
      <span style="font-size:.75rem;color:#64748b;align-self:center">custom:</span>
      <input id="cr-n" type="number" min="1" step="1" placeholder="#" style="width:5rem;${inp}"
        onkeydown="if(event.key==='Enter')applyCustomRange()">
      <select id="cr-u" style="${inp}">
        <option value="min">minutes</option><option value="hour">hours</option><option value="day" selected>days</option>
      </select>
      <button class="rbtn" onclick="applyCustomRange()">Apply</button>
      <span style="font-size:.72rem;color:#475569;align-self:center">showing ${fmtSpan(RANGE)}</span>
    </div>
    <div id="charts"><div class="loading">Loading…</div></div>`;
  loadCharts();
}

// metric → (unit, color); convert temps to the °F scale, leave others raw. Charts render in this order
// for whichever metrics the device actually has (so an Aranet shows radon/pressure, not just temp/hum).
const MUNIT={temperature_c:'°F',humidity_pct:'%',pressure_hpa:'hPa',radon_bqm3:'Bq/m³',co2_ppm:'ppm',dew_point_c:'°F'};
const MCOL={temperature_c:'#fb923c',humidity_pct:'#38bdf8',pressure_hpa:'#a78bfa',radon_bqm3:'#4ade80',co2_ppm:'#facc15',dew_point_c:'#f472b6'};
const MORDER=['radon_bqm3','temperature_c','humidity_pct','pressure_hpa','co2_ppm','dew_point_c'];
const mConv=(m,v)=>(m==='temperature_c'||m==='dew_point_c')?fToScale(v):v;
const mLabel=m=>titleCase(MLABEL[m]||m.replace(/_/g,' '));

async function loadCharts(){
  const id=CURRENT, span=RANGE;
  const box=document.getElementById('charts');
  const end=new Date(), start=new Date(Date.now()-span*1000);
  try{
    if(span<=RAW_MAX_S){
      // Full-resolution raw points (hot SQLite + Parquet) — all of the device's metrics
      const url=`/devices/${id}/readings?start=${start.toISOString().slice(0,19)}Z`
               +`&end=${end.toISOString().slice(0,19)}Z&limit=50000`;
      const data=await(await fetch(url)).json();
      if(CURRENT!==id)return;
      const rs=data.readings||[];
      const present=new Set(rs.map(r=>r.metric).filter(m=>MUNIT[m]));
      const mets=MORDER.filter(m=>present.has(m));
      box.innerHTML='';
      for(const m of mets){
        const pts=rs.filter(r=>r.metric===m).map(r=>({t:+new Date(r.ts),v:mConv(m,r.value)}));
        const note=`${pts.length} raw pts · ${fmtSpan(span)}`+(data.truncated?' · capped 50k':'');
        box.appendChild(chartCard(`${mLabel(m)} (${MUNIT[m]}) — ${note}`,[{pts,color:MCOL[m]||'#fb923c',dots:true}],MUNIT[m]));
      }
      if(!mets.length)box.innerHTML='<div class="loading">No data in this range.</div>';
    }else{
      // Daily summary (min/avg/max band) for long spans — all of the device's metrics
      const days=Math.ceil(span/86400);
      const data=await(await fetch(`/devices/${id}/summary?days=${days}`)).json();
      if(CURRENT!==id)return;
      const sm=(data.summary||[]).filter(s=>!s.live);
      const present=new Set(sm.map(s=>s.metric).filter(m=>MUNIT[m]));
      const mets=MORDER.filter(m=>present.has(m));
      box.innerHTML='';
      for(const m of mets){
        const pts=sm.filter(s=>s.metric===m).map(s=>({t:+new Date(s.date),lo:mConv(m,s.min_val),hi:mConv(m,s.max_val),v:mConv(m,s.mean_val)}));
        box.appendChild(chartCard(`${mLabel(m)} (${MUNIT[m]}) — daily min/avg/max · ${days}d`,[{pts,color:MCOL[m]||'#fb923c',band:true}],MUNIT[m]));
      }
      if(!mets.length)box.innerHTML='<div class="loading">No summary data yet for this range.</div>';
    }
  }catch(e){
    if(CURRENT===id)box.innerHTML='<div class="loading">Error loading history: '+e.message+'</div>';
  }
}

// ── Self-contained SVG line/band chart (no external libs, offline-first) ──
function chartCard(title,series,unit,spanSec){
  spanSec=spanSec||RANGE;
  const W=920,H=210,P={l:42,r:14,t:14,b:24};
  const all=series.flatMap(s=>s.pts);
  const card=document.createElement('div');
  card.className='chart-box';
  if(!all.length){
    card.innerHTML=`<div class="chart-title"><span>${title}</span></div>
      <div class="loading" style="padding:.5rem">No data.</div>`;
    return card;
  }
  const tMin=Math.min(...all.map(p=>p.t)), tMax=Math.max(...all.map(p=>p.t));
  let vMin=Math.min(...all.map(p=>p.lo!=null?p.lo:p.v));
  let vMax=Math.max(...all.map(p=>p.hi!=null?p.hi:p.v));
  const pad=(vMax-vMin)*0.1||1; vMin-=pad; vMax+=pad;
  const sx=t=>P.l+(tMax===tMin?0:(t-tMin)/(tMax-tMin))*(W-P.l-P.r);
  const sy=v=>P.t+(1-(v-vMin)/(vMax-vMin))*(H-P.t-P.b);
  const cur=series[0].pts.length?series[0].pts[series[0].pts.length-1].v:null;

  // y gridlines (4)
  let grid='',labels='';
  for(let i=0;i<=4;i++){
    const v=vMin+(vMax-vMin)*i/4, y=sy(v);
    grid+=`<line class="grid-l" x1="${P.l}" y1="${y.toFixed(1)}" x2="${W-P.r}" y2="${y.toFixed(1)}"/>`;
    labels+=`<text class="lbl" x="${P.l-6}" y="${(y+3).toFixed(1)}" text-anchor="end">${v.toFixed(0)}</text>`;
  }
  // x labels (start, mid, end)
  const fmt=t=>{const d=new Date(t);return spanSec<=172800
    ?d.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})
    :(d.getMonth()+1)+'/'+d.getDate();};
  let xlab='';
  [tMin,(tMin+tMax)/2,tMax].forEach((t,i)=>{
    xlab+=`<text class="lbl" x="${sx(t).toFixed(1)}" y="${H-6}" text-anchor="${i===0?'start':i===2?'end':'middle'}">${fmt(t)}</text>`;
  });

  let paths='';
  for(const s of series){
    if(s.band&&s.pts.some(p=>p.lo!=null)){
      const up=s.pts.map(p=>`${sx(p.t).toFixed(1)},${sy(p.hi).toFixed(1)}`).join(' ');
      const dn=s.pts.slice().reverse().map(p=>`${sx(p.t).toFixed(1)},${sy(p.lo).toFixed(1)}`).join(' ');
      paths+=`<polygon class="band" points="${up} ${dn}" fill="${s.color}"/>`;
    }
    const line=s.pts.map((p,i)=>`${i?'L':'M'}${sx(p.t).toFixed(1)} ${sy(p.v).toFixed(1)}`).join(' ');
    paths+=`<path d="${line}" fill="none" stroke="${s.color}" stroke-width="1.6"/>`;
    // full-point markers for raw mode when not too dense to read
    if(s.dots && s.pts.length<=800)
      for(const p of s.pts) paths+=`<circle cx="${sx(p.t).toFixed(1)}" cy="${sy(p.v).toFixed(1)}" r="1.7" fill="${s.color}"/>`;
  }

  card.innerHTML=`<div class="chart-title"><span>${title}</span>
      <span class="chart-cur">${cur!=null?cur.toFixed(1)+' '+unit:''}</span></div>
    <svg viewBox="0 0 ${W} ${H}" width="100%" preserveAspectRatio="xMidYMid meet">
      ${grid}
      <line class="axis" x1="${P.l}" y1="${P.t}" x2="${P.l}" y2="${H-P.b}"/>
      <line class="axis" x1="${P.l}" y1="${H-P.b}" x2="${W-P.r}" y2="${H-P.b}"/>
      ${paths}${labels}${xlab}
    </svg>`;
  return card;
}

// ── Composable graphs workspace ───────────────────────────────────────────
const PALETTE=['#fb923c','#38bdf8','#4ade80','#f472b6','#a78bfa','#facc15','#fb7185','#2dd4bf'];
const MLABEL={temperature_c:'temp',humidity_pct:'humidity',dew_point_c:'dew pt',pressure_hpa:'pressure',pressure_msl_hpa:'pressure msl',radon_bqm3:'radon (Bq/m³)',battery_pct:'battery',co2_ppm:'CO₂'};
let GRAPHS=loadGraphs(), WX_METRICS=[];

function loadGraphs(){try{return JSON.parse(localStorage.getItem('ha_graphs')||'[]')}catch{return[]}}
function saveGraphs(){localStorage.setItem('ha_graphs',JSON.stringify(GRAPHS))}
function gid(){return 'g'+Math.random().toString(36).slice(2,8)}
function graphsActive(){return document.getElementById('graphs').classList.contains('show')}

function toggleView(){
  if(graphsActive()){
    document.getElementById('graphs').classList.remove('show');
    document.getElementById('grid').classList.remove('hide');
    document.getElementById('hdr').textContent='Home Sensors';
    document.getElementById('navbtn').textContent='📊 Graphs';
    refresh();
  }else{
    CURRENT=null;
    document.getElementById('detail').classList.remove('show');
    document.getElementById('detail').innerHTML='';
    document.getElementById('grid').classList.add('hide');
    document.getElementById('graphs').classList.add('show');
    document.getElementById('hdr').textContent='Graphs';
    document.getElementById('navbtn').textContent='← Sensors';
    renderGraphs();
  }
}

async function ensureMeta(){
  if(!DEVICES.length){try{DEVICES=await(await fetch('/devices')).json();}catch{}}
  if(!WX_METRICS.length){try{const m=await(await fetch('/weather/meta')).json();if(m.available)WX_METRICS=m.metrics;}catch{}}
}
function metricsFor(src){
  if(src==='weather')return WX_METRICS.length?WX_METRICS:['temperature_c','humidity_pct','pressure_hpa'];
  const d=DEVICES.find(x=>x.device_id===src);   // offer the device's REAL metrics (radon, pressure, …)
  return (d&&d.metrics&&d.metrics.length)?d.metrics:['temperature_c','humidity_pct','dew_point_c'];
}

function addGraph(){GRAPHS.push({id:gid(),title:'New graph',range:86400,series:[]});saveGraphs();renderGraphs();}
function removeGraph(id){GRAPHS=GRAPHS.filter(g=>g.id!==id);saveGraphs();renderGraphs();}
function setGraphTitle(id,t){const g=GRAPHS.find(x=>x.id===id);if(g){g.title=t;saveGraphs();}}
function setGraphRange(id,s){const g=GRAPHS.find(x=>x.id===id);if(g){g.range=s;saveGraphs();renderGraphs();}}
function removeSeries(id,i){const g=GRAPHS.find(x=>x.id===id);if(g){g.series.splice(i,1);saveGraphs();renderGraphs();}}
function onSrcChange(id){const src=document.getElementById('src-'+id).value;
  document.getElementById('met-'+id).innerHTML=src?metricsFor(src).map(m=>`<option value="${m}">${MLABEL[m]||m}</option>`).join(''):'';}
function addSeriesFrom(id){const src=document.getElementById('src-'+id).value,met=document.getElementById('met-'+id).value;
  if(!src||!met)return;const g=GRAPHS.find(x=>x.id===id);
  g.series.push({source:src,metric:met,color:PALETTE[g.series.length%PALETTE.length]});saveGraphs();renderGraphs();}

function srcOptions(){return `<option value="">+ series…</option>`+
  DEVICES.map(d=>`<option value="${d.device_id}">${titleCase(d.area)} · ${d.device_id}</option>`).join('')+
  `<option value="weather">Weather (home)</option>`;}
function presets(g){return [[3600,'1h'],[21600,'6h'],[86400,'24h'],[604800,'7d'],[2592000,'30d'],[7776000,'90d']]
  .map(([s,l])=>`<button class="rbtn${g.range===s?' active':''}" onclick="setGraphRange('${g.id}',${s})">${l}</button>`).join('');}
function graphCardHTML(g){
  const chips=g.series.map((s,i)=>{const lbl=(s.source==='weather'?'weather':s.source)+' '+(MLABEL[s.metric]||s.metric);
    return `<span class="chip"><span class="sw" style="background:${s.color}"></span>${lbl}<span class="x" onclick="removeSeries('${g.id}',${i})">✕</span></span>`;}).join('');
  return `<div class="gcard">
    <div class="ghead"><input class="gtitle" value="${(g.title||'').replace(/"/g,'&quot;')}" onchange="setGraphTitle('${g.id}',this.value)">
      <span class="del" onclick="removeGraph('${g.id}')">remove ✕</span></div>
    <div class="ranges">${presets(g)}</div>
    <div class="legend">${chips||'<span style="color:#475569;font-size:.75rem">no series yet</span>'}</div>
    <div class="addrow">
      <select class="sel" id="src-${g.id}" onchange="onSrcChange('${g.id}')">${srcOptions()}</select>
      <select class="sel" id="met-${g.id}"></select>
      <button class="rbtn" onclick="addSeriesFrom('${g.id}')">add</button></div>
    <div id="chart-${g.id}"><div class="loading">${g.series.length?'Loading…':'Add a series to plot.'}</div></div>
  </div>`;
}
async function renderGraphs(){
  await ensureMeta();
  const box=document.getElementById('graphs');
  box.innerHTML=(GRAPHS.map(graphCardHTML).join('')||'<div class="loading">No graphs yet.</div>')
    +`<button class="navbtn" onclick="addGraph()">+ Add graph</button>`;
  GRAPHS.forEach(loadGraphData);
}

function dewpoint(tC,rh){const a=17.625,b=243.04,al=Math.log(Math.max(rh,1)/100)+a*tC/(b+tC);return (b*al)/(a-al);}
async function fetchSeries(source,metric,sISO,eISO){
  const toV=(m,v)=>m==='temperature_c'||m==='dew_point_c'?fToScale(v):v;
  if(source==='weather'){
    const d=await(await fetch(`/weather/readings?metric=${metric}&start=${sISO}&end=${eISO}&limit=50000`)).json();
    return (d.readings||[]).map(r=>({t:+new Date(r.ts),v:toV(metric,r.value)}));
  }
  if(metric==='dew_point_c'){
    const [td,hd]=await Promise.all([
      fetch(`/devices/${source}/readings?metric=temperature_c&start=${sISO}&end=${eISO}&limit=50000`).then(r=>r.json()),
      fetch(`/devices/${source}/readings?metric=humidity_pct&start=${sISO}&end=${eISO}&limit=50000`).then(r=>r.json())]);
    const hm=new Map((hd.readings||[]).map(r=>[r.ts,r.value])),pts=[];
    for(const r of (td.readings||[])){const h=hm.get(r.ts);if(h!=null)pts.push({t:+new Date(r.ts),v:fToScale(dewpoint(r.value,h))});}
    return pts;
  }
  const d=await(await fetch(`/devices/${source}/readings?metric=${metric}&start=${sISO}&end=${eISO}&limit=50000`)).json();
  return (d.readings||[]).map(r=>({t:+new Date(r.ts),v:toV(metric,r.value)}));
}
async function loadGraphData(g){
  const el=document.getElementById('chart-'+g.id);
  if(!el)return;
  if(!g.series.length){el.innerHTML='<div class="loading">Add a series to plot.</div>';return;}
  const end=new Date(),start=new Date(Date.now()-g.range*1000);
  const sISO=start.toISOString().slice(0,19)+'Z',eISO=end.toISOString().slice(0,19)+'Z';
  try{
    const series=await Promise.all(g.series.map(async s=>({pts:await fetchSeries(s.source,s.metric,sISO,eISO),color:s.color})));
    const has=series.some(s=>s.pts.length);
    el.innerHTML='';
    if(!has){el.innerHTML='<div class="loading">No data in this range.</div>';return;}
    el.appendChild(chartCard('',series.filter(s=>s.pts.length),'',g.range));
  }catch(e){el.innerHTML='<div class="loading">Error: '+(e.message||e)+'</div>';}
}

document.addEventListener('keydown',e=>{if(e.key==='Escape'&&CURRENT)closeDetail()});
refresh();
setInterval(refresh,REFRESH);
</script>
</body>
</html>"""


@app.get("/health")
def health():
    try:
        conn = _hot_conn()
        row = conn.execute(
            "SELECT COUNT(*) as rows, MAX(ts) as latest FROM readings"
        ).fetchone()
        conn.close()
        return {
            "status": "ok",
            "hot_rows": row["rows"],
            "latest_reading": row["latest"],
        }
    except Exception as exc:
        return JSONResponse(status_code=503, content={"status": "error", "detail": str(exc)})


def _control_conn() -> Optional[sqlite3.Connection]:
    """Open control.db read-only-ish (None if it doesn't exist yet — controller never started)."""
    if not CONTROL_DB.exists():
        return None
    from server.control import control_store as store
    conn = sqlite3.connect(str(CONTROL_DB))
    store.ensure_schema(conn)
    return conn


def _device_meta() -> dict:
    """User overlay {device_id: {name, room, hidden}} from control.db (R8); {} if unavailable."""
    cc = _control_conn()
    if cc is None:
        return {}
    from server.control import control_store as store
    try:
        return store.all_device_meta(cc)
    finally:
        cc.close()


def _device_calibration(device_id: str) -> dict:
    """Display offsets {metric: offset} for one device from control.db; {} if unavailable."""
    cc = _control_conn()
    if cc is None:
        return {}
    from server.control import control_store as store
    try:
        return store.all_calibration(cc).get(device_id, {})
    finally:
        cc.close()


@app.get("/api/v1/sensors", include_in_schema=True)
def sensor_list():
    """All trusted sensors with latest values per metric (one call for the dashboard). Read-only."""
    import time

    from server.api.viewmodel import build_sensor_list, ui_metric_catalog
    from server.control import control_store as store
    hc = _hot_conn() if DB_PATH.exists() else None
    cc = _control_conn()
    try:
        meta = store.all_device_meta(cc) if cc is not None else {}
        calib = store.all_calibration(cc) if cc is not None else {}
        sensors = build_sensor_list(hc, time.time(), meta=meta, calib=calib)
    finally:
        if hc is not None:
            hc.close()
        if cc is not None:
            cc.close()
    # `metrics` = shared UI spec catalog (ADR-0019): both the PWA and the D1001 panel render
    # from it. Additive/top-level — existing clients read `.sensors` and ignore the extra key.
    return {"sensors": sensors, "metrics": ui_metric_catalog()}


@app.get("/api/v1/panel/tiles", include_in_schema=True)
def panel_tiles(page: int = 0, per: int = 6):
    """One BOUNDED page of tiles for a memory-constrained panel (ADR-0029). Same per-sensor shape as
    /api/v1/sensors, sliced to the requested page — the panel fetches only what it shows, so its HTTP
    response buffer stays small + fixed regardless of fleet size. Read-only."""
    import time

    from server.api.viewmodel import build_sensor_list, paginate_panel_tiles
    from server.control import control_store as store
    hc = _hot_conn() if DB_PATH.exists() else None
    cc = _control_conn()
    try:
        meta = store.all_device_meta(cc) if cc is not None else {}
        calib = store.all_calibration(cc) if cc is not None else {}
        sensors = build_sensor_list(hc, time.time(), meta=meta, calib=calib)
    finally:
        if hc is not None:
            hc.close()
        if cc is not None:
            cc.close()
    return paginate_panel_tiles(sensors, page, per)


@app.get("/api/v1/panel/rooms", include_in_schema=True)
def panel_rooms():
    """One row per ROOM for the E1001 landscape dashboard: fixed climate columns (temp/humidity/dewpoint)
    + air-quality band + a free-form `notable` tail (radon, pressure, …). Reuses the same live sensor list
    as /panel/tiles, then rolls it up per room (resolve_room_climate/resolve_room_air_quality). Small,
    bounded (one row per room, no pagination needed at house scale). Read-only."""
    import time

    from server.api.viewmodel import build_panel_rooms, build_sensor_list
    from server.control import control_store as store
    hc = _hot_conn() if DB_PATH.exists() else None
    cc = _control_conn()
    try:
        meta = store.all_device_meta(cc) if cc is not None else {}
        calib = store.all_calibration(cc) if cc is not None else {}
        sensors = build_sensor_list(hc, time.time(), meta=meta, calib=calib)
    finally:
        if hc is not None:
            hc.close()
        if cc is not None:
            cc.close()
    return build_panel_rooms(sensors)


@app.get("/api/v1/panel/sensors", include_in_schema=True)
def panel_sensors():
    """One row per SENSOR for the D1001 "Sensors" list: the /panel/rooms columns (temp/humidity/dewpoint, air
    band, notable tail) per device, grouped by room in areas.yaml order. Hiding rows is the panel's own
    per-unit choice, not stored here. Read-only."""
    import time

    from server.api.viewmodel import build_panel_sensors, build_sensor_list
    from server.control import control_store as store
    hc = _hot_conn() if DB_PATH.exists() else None
    cc = _control_conn()
    try:
        meta = store.all_device_meta(cc) if cc is not None else {}
        calib = store.all_calibration(cc) if cc is not None else {}
        sensors = build_sensor_list(hc, time.time(), meta=meta, calib=calib)
    finally:
        if hc is not None:
            hc.close()
        if cc is not None:
            cc.close()
    return build_panel_sensors(sensors, _load_yaml_section(AREAS_YAML, "areas"))


def _load_yaml_section(path: Path, section: str) -> dict:
    """Read `section:` out of a small instance YAML; {} on any absence/parse error (never fatal)."""
    if not path.exists():
        return {}
    try:
        import yaml
        return (yaml.safe_load(path.read_text()) or {}).get(section, {}) or {}
    except Exception:
        log.warning("could not parse %s", path, exc_info=True)
        return {}


def _control_registry():
    """The current control registry (device_id -> DeviceCtl), live-reloaded from control.yaml so an
    actuator relocate (area edit) shows up in /rooms + /displays without an ha-api restart. Falls back to
    the mount-time snapshot (or None if the control plane isn't mounted, e.g. a warm standby)."""
    r = getattr(app.state, "control_registry_reloader", None)
    if r is not None:
        app.state.control_registry = r.current()      # refresh the snapshot other readers may use
    return getattr(app.state, "control_registry", None)


@app.get("/api/v1/rooms", include_in_schema=True)
def rooms_list():
    """Canonical room graph (ADR-0026 Phase 3 UI) — the house→room→device nav source for the D1001 panel
    and the PWA. Supersedes the bare `/areas` string list: every canonical area (incl. empty ones) with
    level/zone/type/order + geometry + its devices grouped + counts, plus `unlocated` = any device whose
    room isn't a canonical area (should be empty). Read-only; joins areas.yaml + house-geometry.json +
    device-placement.yaml + the live sensor list."""
    import time

    from server.api.viewmodel import (actuator_map_state, build_actuator_list, build_display, build_rooms,
                                       build_sensor_list)
    from server.control import control_store as store
    areas = _load_yaml_section(AREAS_YAML, "areas")
    placement = _load_yaml_section(DEVICE_PLACEMENT, "placements")
    geometry = {}
    if HOUSE_GEOMETRY.exists():
        try:
            geometry = json.loads(HOUSE_GEOMETRY.read_text())
        except Exception:
            log.warning("could not parse %s", HOUSE_GEOMETRY, exc_info=True)
    hc = _hot_conn() if DB_PATH.exists() else None
    cc = _control_conn()
    ctl_reg = _control_registry() or {}
    try:
        meta = store.all_device_meta(cc) if cc is not None else {}
        calib = store.all_calibration(cc) if cc is not None else {}
        sensors = build_sensor_list(hc, time.time(), meta=meta, calib=calib)
        # actuators whose only telemetry is non-authoritative (e.g. the Midea dehumidifier) never appear
        # via the authoritative sensor path — add them from the control registry so no controllable device
        # silently vanishes; unresolved locations surface in build_rooms `unlocated` (the red flag).
        present = {s["device_id"] for s in sensors}
        sensors = sensors + build_actuator_list(hc, ctl_reg, present, meta=meta, now=time.time())
        # actuator state {running, status} for the spatial map (map arc 2 / D1001 v91) — sourced from
        # build_display so the map, room-zoom, and PWA agree; status = short family-agnostic action detail.
        now = time.time()
        for e in sensors:
            if e["device_id"] in ctl_reg and cc is not None:
                vm = build_display(cc, hc, e["device_id"], now, registry=ctl_reg, meta=meta)
                if vm is not None:
                    e["state"] = actuator_map_state(vm)
    finally:
        if hc is not None:
            hc.close()
        if cc is not None:
            cc.close()
    ctl = set(ctl_reg)
    out = build_rooms(sensors, areas, geometry=geometry, placement=placement, controllable_ids=ctl)
    out["outdoor"] = _weather_latest()   # latest weather-lane snapshot, shown beside attic/crawlspace
    return out


def _build_current_alerts(now: float) -> list[dict]:
    """The active alert list (shared by the /alerts endpoint and the web-push loop). Read-only."""
    from server.api.viewmodel import build_alerts, build_display, build_sensor_list
    from server.control import control_store as store
    hc = _hot_conn() if DB_PATH.exists() else None
    cc = _control_conn()
    try:
        meta = store.all_device_meta(cc) if cc is not None else {}
        sensors = build_sensor_list(hc, now, meta=meta) if hc is not None else []
        displays = []
        if cc is not None:
            reg = _control_registry()
            # + manual-only actuators: the thermostat's comfort warning lives on one (ADR-0043)
            ids = set(store.all_policies(cc)) | {d for d, c in (reg or {}).items() if getattr(c, "manual", False)}
            displays = [vm for did in sorted(ids)
                        if (vm := build_display(cc, hc, did, now, registry=reg, meta=meta)) is not None]
        alerts = build_alerts(sensors, displays, now)
        # merge in cluster/service-health alerts (service_missing / node_down) for the banner + MQTT snapshot
        alerts += CLUSTER_ALERT_CACHE.to_alerts(now)
        rank = {"critical": 0, "warning": 1, "info": 2}
        alerts.sort(key=lambda a: (rank.get(a.get("severity"), 3), a.get("device_id", "")))
        return alerts
    finally:
        if hc is not None:
            hc.close()
        if cc is not None:
            cc.close()


@app.get("/api/v1/house", include_in_schema=True)
def house_state():
    """The active whole-house scene (Home/Away/Sleep) + the canonical scene list. Read-only/open (like
    the device-meta read) so the dashboard can render the scene selector without a bearer; SETTING the
    scene is admin-gated (POST /control/house/scene)."""
    from server.control import control_store as store
    from server.control.automation import HOUSE_SCENES
    cc = _control_conn()
    if cc is None:
        return {"scene": "Home", "set_ts": None, "scenes": list(HOUSE_SCENES)}
    try:
        import time as _time
        from server.api.control import NIGHT_MODE_DEFAULT
        from server.control.automation import HOUSE_TZ_DEFAULT, house_tod, valid_tz
        tz = store.get_setting(cc, "timezone")
        tz = tz if valid_tz(tz) else HOUSE_TZ_DEFAULT
        tod = house_tod(_time.time(), tz)                 # what the controller thinks the time is — a sanity check
        from server.control import study_rotation
        try:
            study = study_rotation.view(cc, store, _time.time())
        except Exception:
            study = None
        return {**store.get_scene_full(cc), "scenes": list(HOUSE_SCENES),
                "night_mode": store.get_setting(cc, "night_mode") or NIGHT_MODE_DEFAULT,
                "timezone": tz, "house_time": f"{tod // 60:02d}:{tod % 60:02d}", "study": study}
    finally:
        cc.close()


@app.get("/api/v1/law", include_in_schema=True)
def law_state():
    """The unified control law (docs/design/unified-control-law.md): the user's bands, cost basis and per-device
    enrolment, the latest shadow decision with its reasons and the actuator model table, and 24 h of agreement
    with the rules. Read-only/open like /house; changing it is admin-gated (PUT /control/house/law)."""
    import time as _time
    from server.control import control_store as store
    from server.control.law import shadow as law_shadow
    cc = _control_conn()
    if cc is None:
        return {"last": None, "stale": True}
    try:
        return law_shadow.view(cc, store, _time.time())
    finally:
        cc.close()


@app.get("/api/v1/alerts", include_in_schema=True)
def alerts():
    """Active alerts (low battery / unreachable / tank-full / override-expiring). Read-only; the single
    source of alert rules for the web app, MCU panels, and web-push."""
    import time
    return {"alerts": _build_current_alerts(time.time())}


# ── Web Push (PWA) — payload-less tickle; see server/api/webpush.py ──────────────
@app.get("/api/v1/push/vapid-public-key", include_in_schema=True)
def push_vapid_key():
    v = _load_vapid()
    if not v:
        raise HTTPException(status_code=503, detail="web-push not configured (no VAPID keyfile)")
    return {"key": v["public"]}


@app.post("/api/v1/push/subscribe", include_in_schema=True)
async def push_subscribe(request: Request):
    """Store a browser PushSubscription (idempotent on endpoint). Body = the JSON from pushManager.subscribe()."""
    sub = await request.json()
    endpoint = (sub or {}).get("endpoint")
    if not endpoint:
        raise HTTPException(status_code=400, detail="missing endpoint")
    keys = sub.get("keys") or {}
    cc = _control_conn()
    if cc is None:
        raise HTTPException(status_code=503, detail="control db unavailable")
    try:
        from server.control import control_store as store
        store.add_push_sub(cc, endpoint, keys.get("p256dh", ""), keys.get("auth", ""))
    finally:
        cc.close()
    return {"ok": True}


@app.post("/api/v1/push/unsubscribe", include_in_schema=True)
async def push_unsubscribe(request: Request):
    body = await request.json()
    endpoint = (body or {}).get("endpoint")
    if not endpoint:
        raise HTTPException(status_code=400, detail="missing endpoint")
    cc = _control_conn()
    if cc is None:
        raise HTTPException(status_code=503, detail="control db unavailable")
    try:
        from server.control import control_store as store
        store.remove_push_sub(cc, endpoint)
    finally:
        cc.close()
    return {"ok": True}


@app.get("/api/v1/displays", include_in_schema=True)
def display_list():
    """All controllable devices as render-ready view-models (one call for the dashboard). Read-only."""
    import time

    from server.api.viewmodel import build_display
    from server.control import control_store as store
    cc = _control_conn()
    if cc is None:
        return {"devices": []}
    hc = _hot_conn() if DB_PATH.exists() else None
    reg = _control_registry()
    dm = store.all_device_meta(cc)
    now = time.time()
    try:
        # policy-bearing devices + manual-only registry actuators (no policy by design — e.g. the ERV)
        ids = sorted(set(store.all_policies(cc)) | {d for d, c in (reg or {}).items()
                                                    if getattr(c, "manual", False)})
        out = [vm for did in ids
               if (vm := build_display(cc, hc, did, now, registry=reg, meta=dm)) is not None]
    finally:
        cc.close()
        if hc is not None:
            hc.close()
    return {"devices": out}


@app.get("/api/v1/display/{device_id}", include_in_schema=True)
def display_viewmodel(device_id: str):
    """Render-ready snapshot for a constrained display (ADR-0013 BFF). Read-only, unauthenticated like
    the rest of the dashboard — composes control.db (policy/override/decision) + hot.db (the sensor
    driving the loop + the device's own non-authoritative read) into one flat object + a health word."""
    import time

    from server.api.viewmodel import build_display
    cc = _control_conn()
    if cc is None:
        raise HTTPException(status_code=503, detail="control state not available")
    hc = _hot_conn() if DB_PATH.exists() else None
    reg = _control_registry()
    try:
        from server.control import control_store as store
        vm = build_display(cc, hc, device_id, time.time(), registry=reg, meta=store.all_device_meta(cc))
    finally:
        cc.close()
        if hc is not None:
            hc.close()
    if vm is None:
        raise HTTPException(status_code=404, detail=f"no controllable device {device_id!r}")
    return vm


@app.get("/api/v1/rung/manifest.json", include_in_schema=True)
def rung_manifest():
    """ADR-0022 replica sync: per-rung {latest_bucket_start, rows} + the file's sha256/size, so the panel
    ha_replica can tell if it's behind without pulling the whole DB. Mirrors the parquet manifest pattern.
    `epoch` (rollup.bump_epoch) changes whenever OLD buckets were rewritten — the forward-only `since` sync
    can't carry that, so a replica whose local epoch differs re-seeds from full.db. null = never bumped."""
    from server.storage import rollup
    if not RUNG_DB.exists():
        raise HTTPException(status_code=404, detail="rungs.db not built yet")
    import hashlib
    data = RUNG_DB.read_bytes()
    conn = sqlite3.connect(str(RUNG_DB))
    try:
        rungs = {}
        for (res,) in conn.execute("SELECT DISTINCT res FROM rung"):
            n, hi = conn.execute("SELECT COUNT(*), MAX(bucket_start) FROM rung WHERE res=?", (res,)).fetchone()
            rungs[res] = {"rows": n, "latest_bucket_start": hi}
        epoch = rollup.get_epoch(conn)
    finally:
        conn.close()
    return {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data),
            "updated_ts": datetime.fromtimestamp(RUNG_DB.stat().st_mtime, timezone.utc)
                          .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "epoch": epoch, "rungs": rungs}


_RUNG_SNAPSHOT_MAX_AGE_S = 600
_rung_snapshot_lock = threading.Lock()


def _rung_snapshot() -> Path:
    """A CONSISTENT copy of rungs.db for full.db. Streaming the live file broke every seed once it reached
    ~124 MB: a panel pulls at ~0.4 MB/s (5+ min) and ha-rollup writes every 5 min, so the file outgrew the
    declared Content-Length mid-stream ("Response content longer than Content-Length", 2026-10-07) — and
    a pull that did finish could be a torn copy of a live sqlite file. The snapshot (sqlite backup API: one
    read transaction) is reused for up to 10 min, but re-cut at once if the live epoch moved, else a panel
    would re-seed from a pre-bump copy and loop."""
    from server.storage import rollup
    snap = RUNG_DB.with_name("rungs.snapshot.db")
    with _rung_snapshot_lock:
        live = sqlite3.connect(f"file:{RUNG_DB}?mode=ro", uri=True)
        try:
            live_epoch = rollup.get_epoch(live)
            stale = True
            if snap.exists() and time.time() - snap.stat().st_mtime < _RUNG_SNAPSHOT_MAX_AGE_S:
                sc = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
                try:
                    stale = rollup.get_epoch(sc) != live_epoch
                finally:
                    sc.close()
            if stale:
                tmp = snap.with_suffix(".tmp")
                tmp.unlink(missing_ok=True)
                dst = sqlite3.connect(str(tmp))
                try:
                    live.backup(dst)
                finally:
                    dst.close()
                os.replace(tmp, snap)       # an in-flight download keeps its open fd on the old inode
        finally:
            live.close()
    return snap


@app.get("/api/v1/rung/full.db", include_in_schema=True)
def rung_full_db():
    """ADR-0022 seed pull: the whole compact rung sqlite. The panel copies it to SD and queries locally
    (offline, instant charts). Served from a consistent snapshot (_rung_snapshot), opened BEFORE the
    length is taken so a concurrent re-cut can't change what this response streams."""
    if not RUNG_DB.exists():
        raise HTTPException(status_code=404, detail="rungs.db not built yet")
    f = open(_rung_snapshot(), "rb")
    size = os.fstat(f.fileno()).st_size

    def gen():
        with f:
            while chunk := f.read(1 << 20):
                yield chunk
    return StreamingResponse(gen(), media_type="application/octet-stream",
                             headers={"Content-Length": str(size),
                                      "Content-Disposition": 'attachment; filename="rungs.db"'})


_RUNG_COLS = ["device_id", "metric", "bucket_start", "vmin", "vmax", "vmean", "vcount", "vlast"]


@app.get("/api/v1/rung/since", include_in_schema=True)
def rung_since(res: str = Query(..., description="rung name: 1min|1hour|1day|1week"),
               after: int = Query(default=0, ge=0, description="last bucket_start the client holds (inclusive HWM)"),
               limit: int = Query(default=100_000, ge=1, le=1_000_000)):
    """ADR-0022 incremental replica sync: stream this rung's rows with bucket_start >= `after` as NDJSON
    (one JSON object per line) so the panel pulls only what changed since its high-water-mark instead of
    re-fetching full.db. `after` is INCLUSIVE so the boundary bucket — which recompute-and-replace keeps
    updating until it closes — is always re-sent; the consumer upserts by (res,device_id,metric,bucket_start)."""
    if res not in ("1min", "1hour", "1day", "1week"):
        raise HTTPException(status_code=400, detail=f"bad res {res!r}")
    if not RUNG_DB.exists():
        raise HTTPException(status_code=404, detail="rungs.db not built yet")

    def gen():
        # Starlette runs each next() of a sync generator on a threadpool worker — not always the same one — and a
        # client that disconnects mid-stream closes the generator from yet another (ha-2: ~190 ProgrammingErrors a
        # day at the close). The connection is only ever used by one step at a time, so cross-thread use is safe.
        conn = sqlite3.connect(str(RUNG_DB), check_same_thread=False)
        try:
            q = (f"SELECT {','.join(_RUNG_COLS)} FROM rung WHERE res=? AND bucket_start>=? "
                 f"ORDER BY bucket_start LIMIT ?")
            for row in conn.execute(q, (res, after, limit)):
                yield json.dumps({"res": res, **dict(zip(_RUNG_COLS, row))}, separators=(",", ":")) + "\n"
        finally:
            conn.close()

    return StreamingResponse(gen(), media_type="application/x-ndjson")


# ── #7 instance-replica lane (deepen recovery — docs/design/instance-replica-lane.md) ───────────────────
# The panel's ha_replica files-lane mirrors the dictator's data-of-record to SD as a cold, provenance-tagged
# warm-standby backup: house-state config + parquet cold-history + a hot.db snapshot. Whole-file-by-sha256.
# GATED on source-of-record (VIP holder) so a demoted standby can never poison the panel's good backup.

# House-state config the panel may back up — an EXPLICIT ALLOWLIST, not a glob, so a NEW secret file can never
# leak onto the panel's (physically-accessible) SD. control_secrets.yaml / node_secrets.enc / *.env / the
# master pass are deliberately EXCLUDED: a restore that needs credentials pulls them from the controlled box,
# not the panel. (Security decision — revisit only if encrypted-secret replication is explicitly wanted.)
REPLICA_CONFIG_ALLOW = ("control.yaml", "control_policy.yaml", "areas.yaml", "devices.yaml",
                        # ADR-0026 room-graph render sources for the D1001 house-map / PWA (house-geo-backup-sync).
                        # Inert house geometry (room polygons + per-device coords), no secrets → safe on the panel SD.
                        "house-geometry.json", "device-placement.yaml")
# Cap the manifest to the newest N parquet day-files: the panel's manifest buffer is 8 KB (ha_replica.c), and
# day-files accumulate 1/day. Newest = most valuable; older are omitted from the backup set (logged, not silent).
REPLICA_PARQUET_MAX = int(os.environ.get("HA_REPLICA_PARQUET_MAX", "30"))
_replica_sha_cache: dict = {}   # (path, mtime_ns, size) -> sha256; parquet is immutable once sealed, so cache hits


def _file_sha256(p: Path) -> str:
    """Chunked sha256 (hot.db can be tens of MB — don't slurp). Cached by (path, mtime, size) so an unchanged
    parquet day-file isn't re-hashed every manifest; hot.db's mtime moves each call so it always recomputes."""
    import hashlib
    st = p.stat()
    key = (str(p), st.st_mtime_ns, st.st_size)
    hit = _replica_sha_cache.get(key)
    if hit:
        return hit
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    d = h.hexdigest()
    _replica_sha_cache[key] = d
    return d


def _replica_source_tag() -> str:
    """Provenance a restore records: which box/role authored these bytes (e.g. 'primary@g11')."""
    import socket
    from server.cluster.state import read_cluster_env
    role = read_cluster_env().get("ROLE", "primary")
    return f"{role}@{socket.gethostname()}"


def _replica_is_source_of_record() -> bool:
    """ADR-0016/0018 gate: only the current source-of-record (the VIP-holding dictator, the failover/reconcile
    winner) serves a trustworthy backup. A standby returns False and the panel keeps its last good copy."""
    from server.cluster.state import read_cluster_env, vip_held
    return vip_held(read_cluster_env().get("VIP", "192.168.0.200"))


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@app.get("/api/v1/replica/manifest.json", include_in_schema=True)
def replica_manifest():
    """Instance-replica lane (#7): the backup set the panel diffs against — house-state config + newest parquet
    + a hot.db snapshot, each by sha256. `is_source_of_record` tells the panel whether it may overwrite its
    copy (only the VIP-holding dictator is trustworthy). Mirrors the /rung/manifest.json shape."""
    arts = []
    for name in REPLICA_CONFIG_ALLOW:                       # config — allowlist only, never secrets
        p = INSTANCE_DIR / name
        if p.is_file():
            st = p.stat()
            arts.append({"kind": "config", "name": name, "sha256": _file_sha256(p),
                         "size": st.st_size, "mtime": _iso(st.st_mtime)})
    if PARQUET_GLOB.exists():                               # parquet — newest N (immutable once sealed)
        pqs = sorted(PARQUET_GLOB.rglob("*.parquet"), key=lambda q: q.stat().st_mtime, reverse=True)
        if len(pqs) > REPLICA_PARQUET_MAX:
            log.info("replica manifest: %d parquet files present, offering newest %d (older omitted from backup)",
                     len(pqs), REPLICA_PARQUET_MAX)
        for p in pqs[:REPLICA_PARQUET_MAX]:
            st = p.stat()
            arts.append({"kind": "parquet", "name": p.relative_to(PARQUET_GLOB).as_posix(),
                         "sha256": _file_sha256(p), "size": st.st_size, "mtime": _iso(st.st_mtime)})
    if DB_PATH.is_file():                                   # hot.db — sha of the live file; served as a snapshot
        st = DB_PATH.stat()
        arts.append({"kind": "hotdb", "name": "hot.db", "sha256": _file_sha256(DB_PATH),
                     "size": st.st_size, "mtime": _iso(st.st_mtime)})
    return {"source_tag": _replica_source_tag(),
            "is_source_of_record": _replica_is_source_of_record(),
            "generated_ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "artifacts": arts}


@app.get("/api/v1/replica/file", include_in_schema=True)
def replica_file(kind: str = Query(..., description="config|parquet|hotdb"),
                 name: str = Query(..., description="artifact name from the manifest")):
    """Serve one replica artifact, path-validated. config is allowlist-only (never secrets/arbitrary files);
    parquet is resolved strictly under the parquet dir (no traversal); hot.db is a CONSISTENT snapshot
    (sqlite backup API), not the live-mutating file."""
    if kind == "config":
        if name not in REPLICA_CONFIG_ALLOW:               # allowlist is the whole security boundary here
            raise HTTPException(status_code=404, detail="unknown config artifact")
        p = INSTANCE_DIR / name
        if not p.is_file():
            raise HTTPException(status_code=404, detail="not found")
        return FileResponse(str(p), media_type="application/octet-stream", filename=name)
    if kind == "parquet":
        base = PARQUET_GLOB.resolve()
        p = (base / name).resolve()
        if base not in p.parents or not p.name.endswith(".parquet") or not p.is_file():
            raise HTTPException(status_code=404, detail="not found")   # traversal / non-parquet / missing
        return FileResponse(str(p), media_type="application/octet-stream", filename=p.name)
    if kind == "hotdb":
        if name != "hot.db" or not DB_PATH.is_file():
            raise HTTPException(status_code=404, detail="not found")
        return _hotdb_snapshot_response()
    raise HTTPException(status_code=400, detail=f"bad kind {kind!r}")


def _hotdb_snapshot_response():
    """A consistent hot.db copy via SQLite's backup API (reads under the DB's lock — no torn snapshot of the
    always-changing live file). Streamed as a temp file, deleted after the response is sent."""
    import tempfile

    from starlette.background import BackgroundTask
    fd, tmp = tempfile.mkstemp(prefix="hotdb-replica-", suffix=".db")
    os.close(fd)
    try:
        src = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        dst = sqlite3.connect(tmp)
        with dst:
            src.backup(dst)
        dst.close()
        src.close()
    except Exception as exc:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise HTTPException(status_code=500, detail=f"hot.db snapshot failed: {exc}")
    return FileResponse(tmp, media_type="application/octet-stream", filename="hot.db",
                        background=BackgroundTask(os.remove, tmp))


@app.get("/devices")
def list_devices():
    """All known devices with their last reading timestamp and last RSSI."""
    conn = _hot_conn()
    try:
        rows = conn.execute(
            """SELECT d.device_id, d.device_type, d.area, d.last_ts, d.last_rssi,
                      GROUP_CONCAT(DISTINCT r.metric) as metrics
               FROM device_last_seen d
               LEFT JOIN readings r ON r.device_id = d.device_id
               GROUP BY d.device_id"""
        ).fetchall()
        result = []
        for row in rows:
            result.append({
                "device_id": row["device_id"],
                "device_type": row["device_type"],
                "area": row["area"],
                "last_ts": row["last_ts"],
                "last_rssi": row["last_rssi"],
                "metrics": row["metrics"].split(",") if row["metrics"] else [],
            })
        return result
    finally:
        conn.close()


@app.get("/devices/{device_id}/last")
def device_last(device_id: str):
    """Most recent value for every metric of a device."""
    conn = _hot_conn()
    try:
        rows = conn.execute(
            """SELECT metric, value, unit, ts
               FROM readings
               WHERE device_id = ?
               GROUP BY metric
               HAVING ts = MAX(ts)""",
            (device_id,),
        ).fetchall()
        if not rows:
            raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found")
        return {
            "device_id": device_id,
            "readings": [dict(r) for r in rows],
        }
    finally:
        conn.close()


@app.get("/devices/{device_id}/summary")
def device_summary(
    device_id: str,
    days: int = Query(default=7, ge=1, le=365),
):
    """
    Daily summary rows from the summaries table (precomputed by compactor).
    Falls back to live aggregation over hot SQLite for 'today' data not yet compacted.
    """
    conn = _hot_conn()
    try:
        # Ensure summaries table exists (may not if compactor hasn't run yet)
        conn.execute(
            """CREATE TABLE IF NOT EXISTS summaries (
               date TEXT NOT NULL, device_id TEXT NOT NULL, metric TEXT NOT NULL,
               min_val REAL, max_val REAL, mean_val REAL, median_val REAL,
               count INTEGER, last_val REAL, last_ts TEXT,
               PRIMARY KEY (date, device_id, metric))"""
        )
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = conn.execute(
            """SELECT date, metric, min_val, max_val, mean_val, median_val, count, last_val, last_ts
               FROM summaries WHERE device_id = ? AND date >= ? ORDER BY date, metric""",
            (device_id, since),
        ).fetchall()

        # Supplement with live hot-tier aggregation for today (compactor runs overnight)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        live_rows = conn.execute(
            """SELECT metric,
                      MIN(value) as min_val, MAX(value) as max_val,
                      AVG(value) as mean_val, COUNT(*) as count,
                      MAX(ts) as last_ts
               FROM readings
               WHERE device_id = ? AND ts >= ?
               GROUP BY metric""",
            (device_id, f"{today}T00:00:00Z"),
        ).fetchall()

        result = [dict(r) for r in rows]
        if live_rows:
            for r in live_rows:
                result.append({
                    "date": today,
                    "metric": r["metric"],
                    "min_val": r["min_val"],
                    "max_val": r["max_val"],
                    "mean_val": r["mean_val"],
                    "median_val": None,  # not computed live
                    "count": r["count"],
                    "last_val": None,
                    "last_ts": r["last_ts"],
                    "live": True,
                })

        if not result:
            raise HTTPException(status_code=404, detail=f"No data for '{device_id}'")
        return {"device_id": device_id, "days": days, "summary": result}
    finally:
        conn.close()


@app.get("/devices/{device_id}/readings")
async def device_readings(
    device_id: str,
    start: Optional[str] = Query(default=None, description="ISO 8601 UTC, e.g. 2026-06-01T00:00:00Z"),
    end: Optional[str] = Query(default=None, description="ISO 8601 UTC, e.g. 2026-06-19T23:59:59Z"),
    hours: Optional[float] = Query(default=None, gt=0, le=8760,
                                   description="server-computed window: last N hours (clockless clients)"),
    metric: Optional[str] = Query(default=None),
    limit: int = Query(default=10000, ge=1, le=MAX_DEEP_ROWS),
    res: Optional[str] = Query(default=None,
                               description="resolution: omit/'raw'=exact points; 'auto'=server picks a rung "
                                           "by span; or force '1min'|'1hour'|'1day'|'1week' (ADR-0022 rung)"),
):
    """
    Raw readings over a time range. Hot tier via sqlite3; Parquet archive via DuckDB's
    native reader (no sqlite_scan extension → works offline, no network/extension dir).
    Bounded by MAX_DEEP_ROWS and serialised to prevent concurrent heavy queries.

    `hours` (or omitting start/end) makes the SERVER compute the window from its own clock —
    for clockless clients like the D1001 panel (air-gapped, no NTP). Default window = 72h.

    `res` opts into the ADR-0022 rung ladder: 'auto' lets the server pick a rung by span (so a
    year-long chart returns ~365 daily points, not 10M raw), or force a specific rung. Omitting `res`
    (the default) keeps the exact raw behaviour untouched — existing clients are unaffected.
    """
    if hours is not None or not start or not end:
        h = hours if hours is not None else 72.0
        now = datetime.now(timezone.utc)
        end = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        start = (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if res and res != "raw":                     # rung path: server-selected or forced aggregate resolution
        rung_res = _resolve_rung_res(res, start, end)
        if rung_res != "raw":
            out = await asyncio.to_thread(_rung_query, device_id, start, end, metric, rung_res, limit)
            # None ⇒ rungs.db absent. Empty under res=auto ⇒ the window predates that rung's retention (e.g. a
            # 2-day span from months ago selects 1min, but 1min is pruned to 7d) — fall through to raw/parquet.
            # A FORCED rung is returned as-is (caller asked for exactly it), even if empty.
            if out is not None and (out["rows"] > 0 or res != "auto"):
                return out
    if metric == "dewpoint_c":                  # derived metric: compute from paired temp + RH
        return await _dewpoint_readings(device_id, start, end, limit)
    async with _deep_query_lock:
        res = await asyncio.to_thread(_deep_query, device_id, start, end, metric, limit)
    # display calibration: add the per-metric offset so graphs match the (corrected) live readouts.
    offs = _device_calibration(device_id)
    if offs:
        for r in res.get("readings", []):
            o = offs.get(r.get("metric"))
            if o:
                r["value"] = r["value"] + o
    return res


async def _dewpoint_readings(device_id: str, start: str, end: str, limit: int) -> dict:
    """Dew-point series, computed from this device's temperature_c + humidity_pct rows paired by ts
    (SwitchBot meters publish both in one packet → same ts). Calibration offsets applied first."""
    from server.api.viewmodel import dewpoint_c
    offs = _device_calibration(device_id)
    to, ho = offs.get("temperature_c", 0), offs.get("humidity_pct", 0)
    async with _deep_query_lock:
        t = await asyncio.to_thread(_deep_query, device_id, start, end, "temperature_c", limit)
        h = await asyncio.to_thread(_deep_query, device_id, start, end, "humidity_pct", limit)
    hmap = {r["ts"]: r["value"] + ho for r in h.get("readings", [])}
    rows = []
    for r in t.get("readings", []):
        hv = hmap.get(r["ts"])
        if hv is None:
            continue
        dp = dewpoint_c(r["value"] + to, hv)
        if dp is not None:
            rows.append({"ts": r["ts"], "device_id": device_id, "metric": "dewpoint_c", "value": dp,
                         "unit": "degC", "area": r.get("area"), "transport": r.get("transport")})
    return {"device_id": device_id, "metric": "dewpoint_c", "rows": len(rows), "readings": rows}


def _resolve_rung_res(res: str, start: str, end: str) -> str:
    """Map the `res` param to a concrete rung. 'auto' → span-selected (shared rollup.select_resolution so the
    panel replica agrees); an explicit rung passes through; anything else falls back to raw."""
    from server.storage.rollup import epoch_of, select_resolution
    if res == "auto":
        try:
            return select_resolution(max(0, epoch_of(end) - epoch_of(start)))
        except (ValueError, TypeError):
            return "raw"
    return res if res in ("1min", "1hour", "1day", "1week") else "raw"


def _rung_query(device_id: str, start: str, end: str, metric: Optional[str], res: str, limit: int):
    """Serve a device's readings from the ADR-0022 rung ladder at resolution `res`. Returns aggregate points
    (value=mean, plus min/max/count for a band) so a long-span chart stays legible and cheap. Returns None if
    rungs.db isn't built (caller falls back to the raw tier). Calibration offsets applied to value/min/max."""
    from server.storage.rollup import epoch_of, iso_of
    if not RUNG_DB.exists():
        return None
    lo, hi = epoch_of(start), epoch_of(end)
    conn = sqlite3.connect(str(RUNG_DB))
    try:
        q = ("SELECT metric, bucket_start, vmin, vmax, vmean, vcount FROM rung "
             "WHERE res=? AND device_id=? AND bucket_start>=? AND bucket_start<=?")
        params: list = [res, device_id, lo, hi]
        if metric:
            q += " AND metric=?"
            params.append(metric)
        q += " ORDER BY bucket_start"
        raw = conn.execute(q, params).fetchall()
    finally:
        conn.close()
    offs = _device_calibration(device_id)
    rows = []
    for m, b, vmin, vmax, vmean, vcount in raw:
        o = offs.get(m, 0) if offs else 0
        rows.append({"ts": iso_of(b), "device_id": device_id, "metric": m,
                     "value": (vmean + o) if vmean is not None else None,
                     "min": (vmin + o) if vmin is not None else None,
                     "max": (vmax + o) if vmax is not None else None,
                     "count": vcount, "resolution": res})
    n = len(rows)
    truncated = n > limit
    if truncated:                                # decimate evenly (keep first & last), same as the raw path
        idx = sorted({round(i * (n - 1) / (limit - 1)) for i in range(limit)})
        rows = [rows[i] for i in idx]
    return {"device_id": device_id, "start": start, "end": end, "metric": metric, "resolution": res,
            "rows": len(rows), "truncated": truncated, "readings": rows}


_COLS = ["ts", "device_id", "metric", "value", "unit", "area", "transport"]


def _deep_query(
    device_id: str,
    start: str,
    end: str,
    metric: Optional[str],
    limit: int,
) -> dict:
    import glob as _glob

    rows: list[dict] = []

    # ── Hot tier (today's live data) via plain sqlite3 — no DuckDB extension ──
    # hot_keys lets the hot tier WIN on any (ts, metric) collision with parquet. Re-imports (e.g. a
    # timezone-corrected CSV) land in hot for already-compacted dates; without this the API returned
    # both the stale parquet row AND the corrected hot row at the same timestamp → a duplicate
    # "band" on the graph. Hot = most-recent write = authoritative.
    hot_keys: set = set()
    if DB_PATH.exists():
        conn = sqlite3.connect(str(DB_PATH))
        try:
            q = f"SELECT {','.join(_COLS)} FROM readings WHERE device_id=? AND ts>=? AND ts<=?"
            params: list = [device_id, start, end]
            if metric:
                q += " AND metric=?"
                params.append(metric)
            for r in conn.execute(q, params).fetchall():
                d = dict(zip(_COLS, r))
                rows.append(d)
                hot_keys.add((d["ts"], d["metric"]))
        finally:
            conn.close()

    # ── Cold tier (Parquet archive) via DuckDB native read_parquet ──
    pattern = _parquet_glob()
    if _glob.glob(pattern):
        try:
            duck = duckdb.connect()
            # Keep DuckDB's scratch under a writable dir (service home is read-only)
            duck.execute(f"SET home_directory='{PARQUET_GLOB}'")
            q = (
                f"SELECT {','.join(_COLS)} FROM read_parquet(?, hive_partitioning=true, "
                f"union_by_name=true) WHERE device_id=? AND ts>=? AND ts<=?"
            )
            params = [pattern, device_id, start, end]
            if metric:
                q += " AND metric=?"
                params.append(metric)
            for r in duck.execute(q, params).fetchall():
                d = dict(zip(_COLS, r))
                if (d["ts"], d["metric"]) in hot_keys:
                    continue                       # hot wins — drop the stale parquet duplicate
                rows.append(d)
            duck.close()
        except Exception as exc:
            log.error("DuckDB parquet query failed: %s", exc)
            raise HTTPException(status_code=500, detail=f"Query error: {exc}")

    rows.sort(key=lambda r: r["ts"])
    n = len(rows)
    truncated = n > limit
    if truncated:
        # Decimate evenly across the WHOLE range (keep first & last) rather than
        # slicing off the tail — otherwise dense long-range series lose their most
        # recent data and render only partway across the time axis.
        idx = sorted({round(i * (n - 1) / (limit - 1)) for i in range(limit)})
        rows = [rows[i] for i in idx]

    return {
        "device_id": device_id,
        "start": start,
        "end": end,
        "metric": metric,
        "rows": len(rows),
        "truncated": truncated,
        "readings": rows,
    }


@app.get("/areas")
def list_areas():
    """Distinct areas from device_last_seen."""
    conn = _hot_conn()
    try:
        rows = conn.execute(
            "SELECT DISTINCT area FROM device_last_seen ORDER BY area"
        ).fetchall()
        return [r["area"] for r in rows]
    finally:
        conn.close()


# ── Weather lane (separate weather.db) ──────────────────────────────────────────

def _weather_conn() -> Optional[sqlite3.Connection]:
    if not WEATHER_DB.exists():
        return None
    conn = sqlite3.connect(str(WEATHER_DB), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _weather_latest() -> Optional[dict]:
    """Latest weather-lane snapshot + its age, or None (no DB / empty / unreadable). Never raises — the
    rooms payload it rides on must not fail because the weather lane is missing."""
    from datetime import datetime, timezone

    from server.weather.store import latest_reading
    conn = _weather_conn()
    if conn is None:
        return None
    try:
        now = datetime.now(timezone.utc)
        snap = latest_reading(conn, WEATHER_TABLE, now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        if snap is None:
            return None
        try:
            t = datetime.fromisoformat(snap["ts"].replace("Z", "+00:00"))
            snap["age_s"] = max(0, int((now - t).total_seconds()))
        except ValueError:
            snap["age_s"] = None
        return snap
    except sqlite3.Error:
        log.warning("weather latest read failed", exc_info=True)
        return None
    finally:
        conn.close()


@app.get("/weather/latest")
def weather_latest():
    """Most recent recorded weather snapshot (all metrics at the newest ts ≤ now) + age_s."""
    snap = _weather_latest()
    return {"available": snap is not None, **(snap or {})}


@app.get("/weather/meta")
def weather_meta():
    """Locations + metrics available in the weather lane (for the dashboard series picker)."""
    conn = _weather_conn()
    if conn is None:
        return {"available": False, "locations": [], "metrics": []}
    try:
        locs = [r[0] for r in conn.execute(
            f"SELECT DISTINCT location FROM {WEATHER_TABLE} ORDER BY location")]
        mets = [r[0] for r in conn.execute(
            f"SELECT DISTINCT metric FROM {WEATHER_TABLE} ORDER BY metric")]
        return {"available": True, "locations": locs, "metrics": mets}
    finally:
        conn.close()


@app.get("/weather/readings")
def weather_readings(
    metric: str = Query(..., description="e.g. temperature_c, humidity_pct, pressure_hpa"),
    start: str = Query(..., description="ISO 8601 UTC"),
    end: str = Query(..., description="ISO 8601 UTC"),
    location: Optional[str] = Query(default=None),
    limit: int = Query(default=20000, ge=1, le=MAX_DEEP_ROWS),
):
    """Weather time-series for a metric/range — for graphing alongside sensor data."""
    conn = _weather_conn()
    if conn is None:
        return {"metric": metric, "rows": 0, "readings": []}
    try:
        q = (f"SELECT ts, value, unit, location FROM {WEATHER_TABLE} "
             "WHERE metric=? AND ts>=? AND ts<=?")
        params: list = [metric, start, end]
        if location:
            q += " AND location=?"
            params.append(location)
        q += " ORDER BY ts LIMIT ?"
        params.append(limit)
        rows = [dict(r) for r in conn.execute(q, params).fetchall()]
        return {"metric": metric, "rows": len(rows), "readings": rows}
    finally:
        conn.close()


# ── Dev runner ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s — %(message)s")
    uvicorn.run("server.api.main:app", host="0.0.0.0", port=8123, reload=False)
