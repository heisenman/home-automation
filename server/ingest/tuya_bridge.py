#!/usr/bin/env python3
"""Tuya LAN dimmer ↔ canonical-topic bridge (ADR-0044) — the ONLY process that talks to the device.

Holds one persistent connection per `tuya_dimmer` in control.yaml (server/control/tuya_lan.py), so a press of the
wall button shows up as it happens, and carries out the commands server/control/tuya_driver.py asks for on
`tuya/<device_id>/set`, answering on `tuya/<device_id>/ack` with what the device read back.

    home/<area>/<device_id>/state    light_on (1/0), brightness_pct (1..100)

Published on every change and after each full status read (--interval), which is a fresh answer from the device each
time. When the device doesn't answer NOTHING is published — a last-known value is never re-sent as current — so
the recording watch (ADR-0040) and the UI's age see the silence. `area` comes from control.yaml, reload-aware
(ADR-0027). Address, id and local key: instance/tuya-devices.yaml (0600); restart after changing them.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import select
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from server.control import actuator_state, tuya_driver as T      # noqa: E402
from server.control.registry import load_control_registry        # noqa: E402
from server.control.tuya_lan import TuyaClient                   # noqa: E402

BROKER_HOST = os.environ.get("HA_BROKER_HOST", "127.0.0.1")
BROKER_PORT = int(os.environ.get("HA_BROKER_PORT", "1883"))
HEARTBEAT_S = 10.0
DEAD_S = 30.0                    # nothing at all from the device for this long → reconnect
CONFIRM_S = 4.0
BACKOFF_S = (2, 5, 10, 30, 60)
log = logging.getLogger("ha.tuya")


class DeviceWorker(threading.Thread):
    """One device, one connection, one thread. Other threads only call submit()."""

    def __init__(self, device_id: str, client, emit, ack, interval: float = 60.0):
        super().__init__(name=f"tuya-{device_id}", daemon=True)
        self.device_id, self.client, self.emit, self.ack, self.interval = device_id, client, emit, ack, interval
        self.dps: dict = {}
        self.online = False
        self._q: queue.Queue = queue.Queue()
        self._wake_r, self._wake_w = socket.socketpair()
        self._wake_r.setblocking(False)
        self._stopping = threading.Event()

    def submit(self, cmd: dict) -> None:
        self._q.put(cmd)
        self._wake_w.send(b"x")

    def stop(self) -> None:
        self._stopping.set()
        self._wake_w.send(b"x")

    def _drain_wake(self) -> None:
        try:
            while self._wake_r.recv(64):
                pass
        except BlockingIOError:
            pass

    def _merge(self, new: dict, always: bool = False) -> None:
        changed = any(self.dps.get(k) != v for k, v in new.items())
        self.dps.update(new)
        if new and (changed or always):
            self.emit(self.device_id, T.metrics_of(self.dps))

    def _refuse_queued(self, reason: str) -> None:
        while True:
            try:
                cmd = self._q.get_nowait()
            except queue.Empty:
                return
            self.ack(self.device_id, {"id": cmd.get("id"), "ok": False, "reason": reason})

    def _execute(self, cmd: dict) -> None:
        trait, value = cmd.get("trait"), cmd.get("value")
        reply = {"id": cmd.get("id"), "ok": False}
        age = time.time() - float(cmd.get("ts") or 0)
        if trait not in T.ARG or value is None:
            reply["reason"] = "bad command"
        elif not -T.STALE_S <= age <= T.STALE_S:
            reply["reason"] = "stale command"
        else:
            want = bool(value) if trait == "switchable" else T.dp_to_level(T.level_to_dp(value))
            seen: dict = {}                               # only what the device says AFTER the command counts
            try:
                self.client.set_dps(T.to_dps(trait, value))
                end, asked = time.monotonic() + CONFIRM_S, False
                while (left := end - time.monotonic()) > 0 and T.from_dps(trait, seen) != want:
                    got = self.client.recv(min(left, 0.5))
                    seen.update(got)
                    self._merge(got)
                    if not got and not asked:             # no push: ask
                        self.client.query()
                        asked = True
            except OSError as e:
                self.ack(self.device_id, {**reply, "reason": f"lost the device: {e}"})
                raise
            now = T.from_dps(trait, seen)
            reply = {**reply, "ok": True, "value": now} if now == want else \
                    {**reply, "reason": f"device reads {now}"}
        self.ack(self.device_id, reply)

    def _session(self) -> None:
        self.client.connect()
        self._merge(self.client.status(), always=True)
        self.online = True
        log.info("%s: connected", self.device_id)
        next_hb = time.monotonic() + HEARTBEAT_S
        next_poll = time.monotonic() + self.interval
        polled = False
        while not self._stopping.is_set():
            now = time.monotonic()
            if now - self.client.last_rx > DEAD_S:
                raise OSError("device went silent")
            if now >= next_hb:
                self.client.heartbeat()
                next_hb = now + HEARTBEAT_S
            if now >= next_poll:
                self.client.query()
                next_poll, polled = now + self.interval, True
            ready, _, _ = select.select([self.client.sock, self._wake_r], [], [],
                                        max(0.05, min(next_hb, next_poll) - now))
            if self.client.sock in ready:
                got = self.client.recv(0.5)
                self._merge(got, always=polled)
                polled = polled and not got
            if self._wake_r in ready:
                self._drain_wake()
                while not self._q.empty():
                    self._execute(self._q.get_nowait())

    def run(self) -> None:
        fails = 0
        while not self._stopping.is_set():
            try:
                self._session()
            except OSError as e:
                if self.online or fails == 0:
                    log.warning("%s: %s (retrying; logged once until it recovers)", self.device_id, e)
                fails = 0 if self.online else fails
            except Exception:
                log.exception("%s: worker error", self.device_id)
            self.online = False
            self.client.close()
            self.dps = {}
            wait_until = time.monotonic() + BACKOFF_S[min(fails, len(BACKOFF_S) - 1)]
            fails += 1
            while not self._stopping.is_set():            # keep answering "offline" while waiting
                self._drain_wake()
                self._refuse_queued("device offline")
                left = wait_until - time.monotonic()
                if left <= 0:
                    break
                select.select([self._wake_r], [], [], left)


def parse_command(topic: str, payload: bytes, retained: bool) -> tuple[str, dict] | None:
    """(device_id, command) from tuya/<device_id>/set, or None. A retained command is never carried out."""
    parts = topic.split("/")
    if retained or len(parts) != 3 or parts[0] != "tuya" or parts[2] != "set":
        return None
    try:
        p = json.loads(payload.decode())
        float(p.get("ts") or 0)
        if p.get("trait") == "ranged":
            p["value"] = int(p["value"])
            if not 1 <= p["value"] <= 100:
                return None
        elif not isinstance(p.get("value"), bool):
            return None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    return parts[1], p


def main() -> None:
    p = argparse.ArgumentParser(description="Tuya LAN dimmer ↔ canonical-topic bridge")
    p.add_argument("--control-registry", default="instance/control.yaml", type=Path)
    p.add_argument("--devices", default="instance/tuya-devices.yaml", type=Path)
    p.add_argument("--broker", default=BROKER_HOST)
    p.add_argument("--broker-port", default=BROKER_PORT, type=int)
    p.add_argument("--interval", default=60.0, type=float, help="full status read every N seconds")
    p.add_argument("--once", action="store_true", help="read each device once, print its metrics, publish nothing")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    a = p.parse_args()
    logging.basicConfig(level=getattr(logging, a.log_level),
                        format="%(asctime)s %(levelname)s %(name)s — %(message)s", stream=sys.stdout)
    conns = T.load_connections(a.devices)
    if a.once:                                            # works before the device is in control.yaml
        for did, c in conns.items():
            cl = TuyaClient(c["host"], c["id"], c["key"], version=c["version"])
            try:
                cl.connect()
                print(did, json.dumps(T.metrics_of(cl.status())))
            except OSError as e:
                print(did, "unreachable:", e)
            finally:
                cl.close()
        return

    from server.util.registry_reload import RegistryReloader
    reg = RegistryReloader(a.control_registry, load_control_registry, logger=log)
    wanted = T.tuya_devices_of(reg.current())
    for d in wanted:
        if d not in conns:
            log.warning("%s is in control.yaml but not in %s: not bridged", d, a.devices)
    wanted = [d for d in wanted if d in conns]
    if not wanted:
        sys.exit(f"nothing to bridge: tuya_dimmer entities in {a.control_registry} with a connection in {a.devices}?")

    import paho.mqtt.client as mqtt
    from server.util.mqtt_creds import apply_credentials
    mq = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    apply_credentials(mq)

    def emit(did, metrics):
        topic, payload = actuator_state.actuator_state(
            device_id=did, device_type="tuya_dimmer", area=actuator_state.resolve_area(reg.current(), did),
            metrics=metrics, transport="wifi-lan", meta={"online": True})
        mq.publish(topic, json.dumps(payload), qos=1, retain=True)

    workers = {d: DeviceWorker(d, TuyaClient(conns[d]["host"], conns[d]["id"], conns[d]["key"],
                                             version=conns[d]["version"]),
                               emit, lambda did, r: mq.publish(f"tuya/{did}/ack", json.dumps(r), qos=1),
                               interval=a.interval) for d in wanted}

    def on_message(c, u, msg):
        parsed = parse_command(msg.topic, msg.payload, msg.retain)
        if parsed and parsed[0] in workers:
            workers[parsed[0]].submit(parsed[1])
    mq.on_connect = lambda c, u, f, rc, props=None: c.subscribe("tuya/+/set", qos=1)
    mq.on_message = on_message
    mq.connect(a.broker, a.broker_port, keepalive=60)
    for w in workers.values():
        w.start()
    log.info("bridging %s", sorted(workers))
    mq.loop_forever()


if __name__ == "__main__":
    main()
