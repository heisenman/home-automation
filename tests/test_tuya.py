"""Tuya LAN dimmer (ADR-0044): the 3.3 client against a fake device on a real socket, the bridge's worker (one
connection, readback, silence when offline), the transport, and what the PWA is given."""
import json
import socket
import threading
import time

import pytest

from server.api import viewmodel as V
from server.control import bootstrap, functions
from server.control import tuya_driver as T
from server.control import tuya_lan as L
from server.control.issuer import DeviceCtl
from server.ingest import tuya_bridge as B

KEY = "0123456789abcdef"
TRAITS = {"switchable": {"label": "Light", "now_metric": "light_on"},
          "ranged": {"min": 1, "max": 100, "unit": "%", "label": "Brightness", "now_metric": "brightness_pct",
                     "presets": [10, 25, 50, 75, 100], "slider": True}}
REG = {"light_x": DeviceCtl("light_x", "server", "h_office", TRAITS, device_type="tuya_dimmer")}


class FakeDimmer:
    """Speaks the device side of 3.3 on localhost."""

    def __init__(self, key=KEY, unvalid=False, deaf=False, silent_set=False):
        self.key, self.unvalid, self.deaf, self.silent_set = key.encode(), unvalid, deaf, silent_set
        self.dps = {"1": True, "2": 483, "3": 20, "5": 1000}
        self.conns, self.live, self.sets, self.cmds = 0, [], [], []
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns += 1
            self.live.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _reply(self, c, seq, cmd, text, header=False):
        body = (L.VERSION_HEADER if header else b"") + L.encrypt(self.key, text.encode())
        c.sendall(L.pack(seq, cmd, b"\0\0\0\0" + body))

    def push(self, dps):
        self.dps.update(dps)
        for c in self.live:
            body = L.VERSION_HEADER + L.encrypt(self.key, json.dumps({"dps": dps}).encode())
            c.sendall(L.pack(0, L.CMD_STATUS, body))

    def _serve(self, c):
        buf = b""
        while True:
            try:
                data = c.recv(4096)
            except OSError:
                return
            if not data:
                return
            frames, buf = L.unpack(buf + data)
            for seq, cmd, body in frames:
                self.cmds.append(cmd)
                if cmd == L.CMD_HEARTBEAT:
                    c.sendall(L.pack(seq, cmd, b"\0\0\0\0"))
                elif cmd == L.CMD_QUERY and self.unvalid:
                    self._reply(c, seq, cmd, "json obj data unvalid")
                elif cmd in (L.CMD_QUERY, L.CMD_CONTROL_NEW):
                    self._reply(c, seq, cmd, json.dumps({"dps": self.dps}))
                elif cmd == L.CMD_CONTROL:
                    assert body.startswith(b"3.3")
                    new = json.loads(L.decrypt(self.key, body[15:]))["dps"]
                    self.sets.append(new)
                    c.sendall(L.pack(seq, cmd, b"\0\0\0\0"))
                    if not self.deaf:
                        self.dps.update(new)
                        if not self.silent_set:
                            self.push(new)

    def kill(self):
        self.srv.close()
        self.drop()

    def drop(self):
        for c in self.live:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()
        self.live = []


def _client(dev, key=KEY):
    return L.TuyaClient("127.0.0.1", "devid", key, port=dev.port, timeout=1.0)


def _until(fn, s=3.0):
    end = time.monotonic() + s
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.01)
    return False


def _worker(dev):
    states, acks = [], []
    w = B.DeviceWorker("light_x", _client(dev), lambda d, m: states.append(m), lambda d, a: acks.append(a))
    w.start()
    assert _until(lambda: w.online)
    return w, states, acks


def _cmd(trait, value, ts=None, cid="c1"):
    return {"id": cid, "ts": time.time() if ts is None else ts, "trait": trait, "value": value}


# ── wire format ──
def test_frames_survive_splits_noise_and_corruption():
    f = L.pack(7, L.CMD_STATUS, b"hello")
    frames, rest = L.unpack(b"junk" + f[:9])
    assert frames == [] and L.unpack(rest + f[9:])[0] == [(7, L.CMD_STATUS, b"hello")]
    bad = f[:-9] + b"\xff" + f[-8:]
    assert L.unpack(bad + f)[0] == [(7, L.CMD_STATUS, b"hello")]


def test_only_protocol_33_and_a_full_key_are_accepted():
    with pytest.raises(ValueError):
        L.TuyaClient("h", "d", KEY, version="3.4")
    with pytest.raises(ValueError):
        L.TuyaClient("h", "d", "short")


def test_status_including_units_that_refuse_the_plain_query():
    for unvalid in (False, True):
        dev = FakeDimmer(unvalid=unvalid)
        c = _client(dev)
        c.connect()
        assert c.status()["2"] == 483
        c.close(); dev.kill()


def test_wrong_key_says_so_without_showing_it():
    dev = FakeDimmer()
    c = _client(dev, key="fedcba9876543210")
    c.connect()
    try:
        c.status(wait=0.5)
        raise AssertionError("expected TuyaError")
    except L.TuyaError as e:
        assert "fedcba" not in str(e)
    dev.kill()


# ── values ──
def test_level_scaling_round_trips():
    assert all(T.dp_to_level(T.level_to_dp(n)) == n for n in range(1, 101))
    assert T.dp_to_level(483) == 48 and T.metrics_of({"1": False, "2": 10}) == {"light_on": 0.0, "brightness_pct": 1.0}


# ── the bridge worker ──
def test_commands_are_confirmed_by_readback_over_one_connection():
    dev = FakeDimmer()
    w, states, acks = _worker(dev)
    assert states[0] == {"light_on": 1.0, "brightness_pct": 48.0}
    w.submit(_cmd("ranged", 70, cid="a"))
    w.submit(_cmd("switchable", False, cid="b"))
    assert _until(lambda: len(acks) == 2)
    assert acks == [{"id": "a", "ok": True, "value": 70}, {"id": "b", "ok": True, "value": False}]
    assert dev.sets == [{"2": 700}, {"1": False}] and dev.conns == 1
    assert states[-1] == {"light_on": 0.0, "brightness_pct": 70.0}
    w.stop(); dev.kill()


def test_a_unit_that_does_not_push_is_asked():
    dev = FakeDimmer(silent_set=True)
    w, _, acks = _worker(dev)
    w.submit(_cmd("ranged", 25))
    assert _until(lambda: acks) and acks[0]["ok"] and acks[0]["value"] == 25
    w.stop(); dev.kill()


def test_a_value_the_device_did_not_take_is_not_ok(monkeypatch):
    monkeypatch.setattr(B, "CONFIRM_S", 0.8)
    dev = FakeDimmer(deaf=True)
    w, _, acks = _worker(dev)
    w.submit(_cmd("ranged", 25))
    assert _until(lambda: acks) and acks[0]["ok"] is False
    w.stop(); dev.kill()


def test_wall_button_is_published_as_it_happens():
    dev = FakeDimmer()
    w, states, _ = _worker(dev)
    dev.push({"1": False})
    assert _until(lambda: states[-1]["light_on"] == 0.0)
    w.stop(); dev.kill()


def test_offline_publishes_nothing_refuses_commands_and_recovers(monkeypatch):
    monkeypatch.setattr(B, "BACKOFF_S", (0.6,))
    dev = FakeDimmer()
    w, states, acks = _worker(dev)
    n = len(states)
    dev.drop()
    assert _until(lambda: not w.online)
    w.submit(_cmd("switchable", True))
    assert _until(lambda: acks) and acks[0] == {"id": "c1", "ok": False, "reason": "device offline"}
    assert len(states) == n and dev.sets == []
    assert _until(lambda: w.online) and dev.conns == 2 and len(states) == n + 1     # a fresh read, not a replay
    w.stop(); dev.kill()


def test_stale_retained_and_malformed_commands_never_reach_the_light():
    dev = FakeDimmer()
    w, _, acks = _worker(dev)
    w.submit(_cmd("switchable", False, ts=time.time() - 60))
    assert _until(lambda: acks) and acks[0]["reason"] == "stale command" and dev.sets == []
    w.stop(); dev.kill()
    good = json.dumps(_cmd("ranged", 40)).encode()
    assert B.parse_command("tuya/light_x/set", good, False)[0] == "light_x"
    assert B.parse_command("tuya/light_x/set", good, True) is None
    for bad in (b"x", b"[]", b"{}", json.dumps(_cmd("ranged", 0)).encode(), json.dumps(_cmd("ranged", 101)).encode(),
                json.dumps(_cmd("switchable", "on")).encode(), json.dumps(_cmd("ranged", None)).encode()):
        assert B.parse_command("tuya/light_x/set", bad, False) is None


# ── transport + routing ──
class FakeMqtt:
    """A broker with a bridge on it: `answer(cmd) -> ack | None`."""
    class CallbackAPIVersion:
        VERSION2 = 2

    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def Client(self, *_):
        outer = self

        class C:
            def username_pw_set(self, *a): pass
            def connect(self, *a): pass
            def loop_start(self): self.on_connect(self, None, None, 0)
            def loop_stop(self): pass
            def disconnect(self): pass
            def subscribe(self, topic, qos=0): self.on_subscribe(self, None, 1, [1])

            def publish(self, topic, body, qos=0, retain=False):
                outer.sent.append((topic, json.loads(body), retain))
                a = outer.answer(json.loads(body))
                if a is not None:
                    self.on_message(self, None, type("M", (), {"payload": json.dumps(a).encode()})())
        return C()


def _send(answer, trait="ranged", action="set", args=None, dev="light_x"):
    t = T.TuyaTransport(["light_x"], confirm_s=0.05)
    t._mqtt = FakeMqtt(answer)
    r = t.send_and_wait(node="server", device_id=dev, area="h_office", timeout=0.05,
                        cmd={"id": "c9", "trait": trait, "action": action, "args": args or {"level": 40}})
    return r, t._mqtt.sent


def test_transport_reports_the_readback_or_no_ack():
    r, sent = _send(lambda c: {"id": c["id"], "ok": True, "value": 40})
    assert r["status"] == "ok" and r["reported_state"] == {"level": 40}
    assert sent[0][0] == "tuya/light_x/set" and sent[0][2] is False and sent[0][1]["value"] == 40
    assert _send(lambda c: None)[0] is None
    assert _send(lambda c: {"id": c["id"], "ok": False, "reason": "device offline"})[0] is None
    assert _send(lambda c: {"id": "someone-else", "ok": True, "value": 40})[0] is None
    r, sent = _send(lambda c: None, trait="switchable", action="cycle", args={"off_s": 5})
    assert r["status"] == "rejected" and sent == []


def test_bootstrap_routes_by_type(tmp_path):
    (tmp_path / "control.yaml").write_text(json.dumps({"version": 1, "devices": {"light_x": {
        "node": "server", "area": "h_office", "device_type": "tuya_dimmer", "function": "illuminate",
        "manual": True, "traits": TRAITS}}}))
    (tmp_path / "s.yaml").write_text("light_x: testsecret\n")
    issuer, reg, _ = bootstrap.build_issuer("m", control_registry=tmp_path / "control.yaml",
                                            node_secrets_lut=tmp_path / "none", control_policy=tmp_path / "none",
                                            control_secrets=tmp_path / "s.yaml", midea_device_env=tmp_path / "none")
    assert T.tuya_devices_of(reg) == ["light_x"]
    assert isinstance(issuer.transport.overrides["light_x"], T.TuyaTransport)
    assert functions.validate("light_x", "illuminate", list(TRAITS)) is None


def test_connections_file_skips_incomplete_entries(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text("devices:\n  a: {host: h, id: i, key: k}\n  b: {host: h}\n")
    assert list(T.load_connections(p)) == ["a"] and T.load_connections(tmp_path / "none") == {}


# ── what the PWA gets ──
def test_controls_and_state_for_a_dimmer():
    cs = {c["kind"]: c for c in V.build_controls(TRAITS, manual=True)}
    r = cs["ranged"]
    assert [o["label"] for o in r["options"]] == ["10%", "25%", "50%", "75%", "100%"]
    assert r["now_key"] == "level" and r["slider"] == {"min": 1, "max": 100} and r["unit"] == "%"
    now = lambda on, pct: V.trait_now_values(lambda m: ({"light_on": on, "brightness_pct": pct}[m], "t"), TRAITS)  # noqa: E731
    on, off = now(1.0, 48.0), now(0.0, 48.0)
    assert V.manual_state_label(TRAITS, on) == "On · 48%" and V.manual_state_label(TRAITS, off) == "Off"
    assert V.actuator_map_state({"actuator": on, "traits": TRAITS}) == {"running": True, "status": "48%"}
    assert V.actuator_map_state({"actuator": off, "traits": TRAITS}) == {"running": False, "status": ""}


def test_a_purifier_is_unchanged():
    r = next(c for c in V.build_controls({"ranged": {"min": 1, "max": 3}}) if c["kind"] == "ranged")
    assert r["now_key"] == "fan_speed" and [o["value"] for o in r["options"]] == [1, 2, 3]
    assert "slider" not in r and "unit" not in r


if __name__ == "__main__":
    from tests._harness import run_module
    run_module(globals())
