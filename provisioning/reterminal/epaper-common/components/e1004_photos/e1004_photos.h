// e1004_photos — see __init__.py and docs/design/e1004-photo-frame.md.
#pragma once
#include <functional>
#include <string>
#include <vector>

#include "esphome/core/component.h"
#include "esphome/core/helpers.h"
#include "esphome/components/display/display.h"
#include "esphome/components/web_server_base/web_server_base.h"

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

namespace esphome::e1004_photos {

static constexpr int PHOTO_W = 1200, PHOTO_H = 1600;
static constexpr size_t PHOTO_BYTES = 960078;   // 14 + 40 + 6*4 + 600*1600: the converter's exact output
// Thumbnail for the PWA card list: every 4th pixel of every 4th row, 300x400 ink indices packed 2 per byte
// (high nibble first, top row first). The PWA renders it in the measured ink colours and scales it down.
static constexpr int THUMB_W = PHOTO_W / 4, THUMB_H = PHOTO_H / 4;
static constexpr size_t THUMB_BYTES = THUMB_W * THUMB_H / 2;

class E1004Photos : public Component, public AsyncWebHandler {
 public:
  explicit E1004Photos(web_server_base::WebServerBase *base) : base_(base) {}

  void set_token(const char *t) { token_ = t; }
  void set_pins(int cs, int pwr, int det, int host) { cs_ = cs; pwr_ = pwr; det_ = det; host_ = host; }
  void set_directory(const char *d) { dir_ = d; }
  void set_busy(std::function<bool()> f) { busy_ = std::move(f); }

  float get_setup_priority() const override { return setup_priority::AFTER_WIFI; }
  void setup() override;
  void loop() override;
  void dump_config() override;

  // ── for YAML lambdas (main loop only) ──
  bool mounted() const { return mounted_; }
  size_t count();
  std::string current();              // "" if none
  void next();
  void prev();
  // Select a photo by name (restored at boot); remembered if the card is not mounted yet, applied at the next scan.
  void select(const std::string &name);
  // No HTTP request in the last 5 s and no card job pending: safe to deep-sleep.
  bool idle() const { return this->job_ == Job::NONE && millis() - this->last_http_ms_ > 5000; }
  // A POST /photos/show request (httpd side) selected a photo; the YAML polls this to switch to the photo page.
  bool take_show_request() { bool r = this->show_req_; this->show_req_ = false; return r; }
  // Draw the current photo full-screen. Returns false (and draws nothing) if there is none / it can't be read.
  bool draw_current(display::Display &it);

  // ── AsyncWebHandler (httpd task) ──
  bool canHandle(AsyncWebServerRequest *request) const override;
  void handleRequest(AsyncWebServerRequest *request) override;
  void handleBody(AsyncWebServerRequest *request, uint8_t *data, size_t len, size_t index, size_t total) override;
  bool isRequestHandlerTrivial() const override { return false; }

 protected:
  enum class Job { NONE, WRITE, DELETE, THUMB };
  bool authorized_(AsyncWebServerRequest *request) const;
  static bool valid_name_(const std::string &n);
  bool run_job_(Job job, const std::string &name, uint32_t timeout_ms);   // httpd side: queue + wait
  void do_job_();                                                          // loop side
  void rescan_();
  bool make_thumb_(const std::string &path);
  bool try_mount_();

  web_server_base::WebServerBase *base_;
  std::string token_, dir_;
  int cs_{14}, pwr_{16}, det_{15}, host_{1};
  std::function<bool()> busy_;

  bool mounted_{false};
  uint32_t next_mount_ms_{5000};
  uint32_t free_mb_{0};

  Mutex lock_;                         // guards names_, cur_, job_* (shared with the httpd task)
  std::vector<std::string> names_;     // sorted *.bmp basenames (without extension)
  size_t cur_{0};
  volatile bool show_req_{false};
  std::string preferred_;
  volatile uint32_t last_http_ms_{0};

  // one job at a time (httpd is single-threaded)
  volatile Job job_{Job::NONE};        // set by httpd, cleared by loop()
  std::string job_name_;
  bool job_ok_{false};
  size_t thumb_len_{0};                // THUMB result length in up_buf_
  std::string job_err_;
  SemaphoreHandle_t job_done_{nullptr};

  // upload in progress (httpd task only)
  uint8_t *up_buf_{nullptr};
  size_t up_len_{0};
  int up_status_{0};                   // 0 = ok so far, else the HTTP error to send
  const char *up_err_{""};
};

}  // namespace esphome::e1004_photos
