// E1004 key handling helpers (included via esphome: includes:): instrumentation + the ignore-while-refreshing gate.
// Every raw edge on GPIO3/4/5 is logged with the time since that key's previous edge, so a touch key that emits
// more than one pulse per tap shows up as a burst of short press/release pairs. Every on_click action is logged
// and counted; the footer shows the last one. Read the log on MQTT: mosquitto_sub -h 192.168.1.200 -t e1004-bench/debug
#pragma once
#include <cstdint>
#include <cstdio>
#include <string>
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

namespace e1004 {

// Names by the key's printed symbol (Hugh's bindings 2026-12-19; see e1004.yaml key block).
inline const char *key_name(int k) {
  static const char *n[3] = {"RIGHT-ARROW(K0/GPIO3)", "LEFT-ARROW(K1/GPIO4)", "REFRESH(K2/GPIO5)"};
  return (k >= 0 && k < 3) ? n[k] : "?";
}

struct KeyLog {
  uint32_t last_edge_ms[3] = {0, 0, 0};
  uint32_t down_ms[3] = {0, 0, 0};
  uint32_t edges[3] = {0, 0, 0};
  int clicks = 0;
  std::string last;  // "#N LEFT -> prev page (view 1)" for the footer
};

inline KeyLog &keylog() {
  static KeyLog s;
  return s;
}

// Raw edge (on_press: down=true, on_release: down=false).
inline void key_edge(int k, bool down) {
  if (k < 0 || k > 2) return;
  auto &s = keylog();
  uint32_t now = esphome::millis();
  uint32_t since = s.last_edge_ms[k] ? now - s.last_edge_ms[k] : 0;
  s.last_edge_ms[k] = now;
  s.edges[k]++;
  if (down) {
    s.down_ms[k] = now;
    ESP_LOGI("key", "%s DOWN  t=%u  +%ums since prev edge  (edge #%u)", key_name(k), (unsigned) now,
             (unsigned) since, (unsigned) s.edges[k]);
  } else {
    ESP_LOGI("key", "%s UP    t=%u  held %ums  (edge #%u)", key_name(k), (unsigned) now,
             (unsigned) (now - s.down_ms[k]), (unsigned) s.edges[k]);
  }
}

// A full Spectra 6 refresh measures ~30.3-30.9 s, plus ~4.8 s to read a photo off the card first (35.9 s seen): busy = 40 s.
// Shared with the redraw policy (maybe_redraw) so "busy" means the same thing everywhere.
static const uint32_t REFRESH_BUSY_MS = 40000;

inline bool refresh_in_flight(uint32_t last_draw_ms) {
  return last_draw_ms != 0 && esphome::millis() - last_draw_ms < REFRESH_BUSY_MS;
}

// Key policy (Hugh 2026-12-19): a press while the screen is refreshing is IGNORED, not queued -- a queued press
// showed up ~30 s later as a second redraw that looked like the page "reverting". Returns true to act on the click.
inline bool key_accept(int k, uint32_t last_draw_ms) {
  if (!refresh_in_flight(last_draw_ms)) return true;
  ESP_LOGI("key", "IGNORED %s: refresh in flight (%us in)", key_name(k),
           (unsigned) ((esphome::millis() - last_draw_ms) / 1000));
  return false;
}

// A click was accepted and an action taken.
inline void key_action(int k, const char *action, int view_after) {
  auto &s = keylog();
  s.clicks++;
  char b[96];
  snprintf(b, sizeof(b), "#%d %s -> %s (now page %d)", s.clicks, key_name(k), action, view_after + 1);
  s.last = b;
  ESP_LOGI("key", "CLICK %s  t=%u", b, (unsigned) esphome::millis());
}

}  // namespace e1004
