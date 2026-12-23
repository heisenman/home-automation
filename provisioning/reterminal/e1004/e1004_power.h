// E1004 battery-mode helpers (included via esphome: includes:). Pure functions + deep-sleep-retained state; the policy
// itself (when to sleep, how long) lives in e1004_battery.yaml. Design: docs/design/e1004-power.md.
#pragma once
#include <cstdint>
#include <string>
#include "esp_attr.h"
#include "esp_sleep.h"
#include "esp_wifi.h"

namespace e1004 {

// What is on the glass, carried across DEEP SLEEP in RTC slow memory (zeroed on a cold boot / power loss / flash).
// A timer wake whose page would show exactly this skips the boot draw: the ePaper already holds the image.
RTC_DATA_ATTR inline uint32_t rtc_sig_hash = 0;
RTC_DATA_ATTR inline uint32_t rtc_alert_hash = 0;
RTC_DATA_ATTR inline bool rtc_drawn_valid = false;

inline uint32_t fnv1a(const std::string &s) {
  uint32_t h = 2166136261u;
  for (unsigned char c : s) { h ^= c; h *= 16777619u; }
  return h;
}

inline void remember_drawn(const std::string &sig, const std::string &alert) {
  rtc_sig_hash = fnv1a(sig);
  rtc_alert_hash = fnv1a(alert);
  rtc_drawn_valid = true;
}

inline bool glass_already_shows(const std::string &sig, const std::string &alert) {
  return rtc_drawn_valid && rtc_sig_hash == fnv1a(sig) && rtc_alert_hash == fnv1a(alert);
}

// Why we booted. Deep-sleep wakes come from the timer or the keys (ext1 on GPIO3/4/5); anything else is a cold boot.
inline bool woke_from_sleep() {
  uint32_t c = esp_sleep_get_wakeup_causes();
  return (c & (BIT(ESP_SLEEP_WAKEUP_TIMER) | BIT(ESP_SLEEP_WAKEUP_EXT1))) != 0;
}

// Which key woke us: 0/1/2 for GPIO3/4/5, -1 if not a key wake.
inline int wake_key() {
  if (!(esp_sleep_get_wakeup_causes() & BIT(ESP_SLEEP_WAKEUP_EXT1))) return -1;
  uint64_t m = esp_sleep_get_ext1_wakeup_status();
  for (int k = 0; k < 3; k++)
    if (m & (1ULL << (3 + k))) return k;
  return -1;
}

// Seconds from local h:m:s until the next hour:01:00 (one minute past, so a slightly early wake lands inside the hour).
inline uint32_t secs_until_hour(int hour, int h, int m, int s) {
  int now = h * 3600 + m * 60 + s, target = hour * 3600 + 60;
  int d = target - now;
  if (d <= 0) d += 86400;
  return (uint32_t) d;
}

}  // namespace e1004
