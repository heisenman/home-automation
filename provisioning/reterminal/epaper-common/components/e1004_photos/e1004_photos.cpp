// e1004_photos — see __init__.py and docs/design/e1004-photo-frame.md.
//
// Threading: HTTP handlers run in the httpd task; they NEVER touch the card. A write/delete is queued as a job and
// executed by loop() (main task) only while busy_() is false — the ePaper shares the SPI bus and drives its own
// chip-selects during a transfer, so card traffic then would corrupt the frame. The httpd side waits for the result.
// The upload body is buffered in PSRAM first (network only), so a slow client never holds up the display.
#include "e1004_photos.h"

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <cerrno>
#include <dirent.h>
#include <sys/stat.h>
#include <unistd.h>

#include "esphome/core/application.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"
#include "esp_heap_caps.h"
#include "esp_vfs_fat.h"
#include "driver/gpio.h"
#include "ha_sdcard.h"

namespace esphome::e1004_photos {

static const char *const TAG = "e1004_photos";

static std::string url_of(AsyncWebServerRequest *req) {
  static char buf[AsyncWebServerRequest::URL_BUF_SIZE];   // httpd is single-threaded
  StringRef r = req->url_to(buf);
  return std::string(r.c_str(), r.size());
}

void E1004Photos::setup() {
  this->job_done_ = xSemaphoreCreateBinary();
  if (this->det_ >= 0) {
    gpio_config_t g = {};
    g.pin_bit_mask = 1ULL << this->det_;
    g.mode = GPIO_MODE_INPUT;
    gpio_config(&g);                                   // external 1M pull-up (schematic sheet 7)
  }
  this->base_->init();
  this->base_->add_handler(this);
  // Mount BEFORE the boot draw (power.yaml on_boot -100; the display is idle here), or a panel that boots on the photo
  // page paints "no SD card" and then blocks the mount for the whole refresh (seen 2026-12-21). loop() retries.
  if (!this->try_mount_()) {
    this->next_mount_ms_ = millis() + 5000;
    ESP_LOGW(TAG, "SD mount failed at boot; retrying");
  }
}

void E1004Photos::dump_config() {
  ESP_LOGCONFIG(TAG, "E1004 photos: dir %s, SD CS%d PWR%d DET%d on SPI host %d, %s", this->dir_.c_str(), this->cs_,
                this->pwr_, this->det_, this->host_, this->mounted_ ? "mounted" : "not mounted");
}

bool E1004Photos::try_mount_() {
  if (this->det_ >= 0)
    ESP_LOGI(TAG, "card-detect GPIO%d level=%d", this->det_, gpio_get_level((gpio_num_t) this->det_));
  ha_sdcard_cfg_t c = {};
  c.mount_point = "/sdcard";
  c.pwr_en_gpio = this->pwr_;
  c.ldo_chan_id = -1;
  c.max_freq_khz = 20000;
  c.format_if_mount_failed = false;                    // never wipe a card that has photos on it
  c.bus = HA_SDCARD_BUS_SPI;
  c.spi_host = this->host_;
  c.spi_cs_gpio = this->cs_;
  if (ha_sdcard_mount(&c) != ESP_OK) return false;
  if (mkdir(this->dir_.c_str(), 0775) != 0 && errno != EEXIST)
    ESP_LOGW(TAG, "mkdir %s: %s", this->dir_.c_str(), strerror(errno));
  this->mounted_ = true;
  this->rescan_();
  return true;
}

void E1004Photos::rescan_() {
  std::vector<std::string> names;
  DIR *d = opendir(this->dir_.c_str());
  if (d != nullptr) {
    while (struct dirent *e = readdir(d)) {
      std::string n = e->d_name;
      if (n.size() > 4 && strcasecmp(n.c_str() + n.size() - 4, ".bmp") == 0) names.push_back(n.substr(0, n.size() - 4));
    }
    closedir(d);
  }
  std::sort(names.begin(), names.end());
  uint64_t total = 0, freeb = 0;
  if (esp_vfs_fat_info("/sdcard", &total, &freeb) == ESP_OK) this->free_mb_ = (uint32_t) (freeb >> 20);
  LockGuard g(this->lock_);
  std::string was = this->cur_ < this->names_.size() ? this->names_[this->cur_] : this->preferred_;
  this->names_ = std::move(names);
  auto it = std::find(this->names_.begin(), this->names_.end(), was);
  this->cur_ = it != this->names_.end() ? (size_t) (it - this->names_.begin()) : 0;
  ESP_LOGI(TAG, "%u photo(s) on card, %u MB free", (unsigned) this->names_.size(), (unsigned) this->free_mb_);
}

void E1004Photos::loop() {
  const uint32_t now = millis();
  if (!this->mounted_ && now >= this->next_mount_ms_ && !this->busy_()) {
    if (!this->try_mount_()) {
      // no/unreadable card: every 5 s during the first minute (the first photo draw waits for it), then each minute
      this->next_mount_ms_ = now + (now < 60000 ? 5000 : 60000);
      ESP_LOGW(TAG, "SD mount failed; will retry");
    }
  }
  if (this->job_ != Job::NONE && !this->busy_()) this->do_job_();
}

void E1004Photos::do_job_() {
  std::string path = this->dir_ + "/" + this->job_name_ + ".bmp";
  this->job_ok_ = false;
  this->job_err_.clear();
  if (!this->mounted_) {
    this->job_err_ = "no SD card";
  } else if (this->job_ == Job::WRITE) {
    std::string tmp = this->dir_ + "/" + this->job_name_ + ".tmp";
    FILE *f = fopen(tmp.c_str(), "wb");
    size_t w = f ? fwrite(this->up_buf_, 1, this->up_len_, f) : 0;
    bool ok = f != nullptr && w == this->up_len_ && fclose(f) == 0;
    if (ok) {
      unlink(path.c_str());                            // FAT rename won't replace
      ok = rename(tmp.c_str(), path.c_str()) == 0;
    } else {
      if (f) fclose(f);
      unlink(tmp.c_str());
    }
    this->job_ok_ = ok;
    if (!ok) this->job_err_ = std::string("SD write failed: ") + strerror(errno);
  } else if (this->job_ == Job::DELETE) {
    this->job_ok_ = unlink(path.c_str()) == 0;
    if (!this->job_ok_) this->job_err_ = "not found";
  } else if (this->job_ == Job::THUMB) {
    this->job_ok_ = this->make_thumb_(path);
    if (!this->job_ok_) this->job_err_ = "not found or unreadable";
  }
  if (this->job_ok_ && this->job_ != Job::THUMB) this->rescan_();
  ESP_LOGI(TAG, "%s %s: %s", this->job_ == Job::WRITE ? "write" : this->job_ == Job::DELETE ? "delete" : "thumb",
           this->job_name_.c_str(),
           this->job_ok_ ? "ok" : this->job_err_.c_str());
  this->job_ = Job::NONE;
  xSemaphoreGive(this->job_done_);
}

bool E1004Photos::run_job_(Job job, const std::string &name, uint32_t timeout_ms) {
  xSemaphoreTake(this->job_done_, 0);                  // clear a stale give
  this->job_name_ = name;
  this->job_ = job;                                    // loop() picks it up when the display is idle
  if (xSemaphoreTake(this->job_done_, pdMS_TO_TICKS(timeout_ms)) != pdTRUE) {
    this->job_ = Job::NONE;                            // (a late completion is harmless: it re-gives the sem)
    this->job_err_ = "timed out waiting for the display to go idle";
    return false;
  }
  return this->job_ok_;
}

// Loop side (card access): fill up_buf_ with the THUMB_W x THUMB_H packed indices of `path`.
bool E1004Photos::make_thumb_(const std::string &path) {
  if (this->up_buf_ == nullptr) this->up_buf_ = (uint8_t *) heap_caps_malloc(PHOTO_BYTES, MALLOC_CAP_SPIRAM);
  if (this->up_buf_ == nullptr) return false;
  FILE *f = fopen(path.c_str(), "rb");
  if (f == nullptr) return false;
  uint8_t hdr[54];
  int32_t w = 0, h = 0; uint16_t bpp = 0; uint32_t off = 0;
  bool ok = fread(hdr, 1, sizeof(hdr), f) == sizeof(hdr);
  if (ok) { memcpy(&off, hdr + 10, 4); memcpy(&w, hdr + 18, 4); memcpy(&h, hdr + 22, 4); memcpy(&bpp, hdr + 28, 2); }
  ok = ok && w == PHOTO_W && h == PHOTO_H && bpp == 4;
  static uint8_t row[PHOTO_W / 2];
  const uint32_t t0 = millis();
  memset(this->up_buf_, 0, THUMB_BYTES);
  for (int ty = THUMB_H - 1; ty >= 0 && ok; ty--) {   // file rows are bottom-up: walk them FORWARD (FAT seeks
    const int y = ty * 4, r = PHOTO_H - 1 - y;          // backwards re-walk the cluster chain: ~9 s vs fast)
    ok = fseek(f, off + (long) r * (PHOTO_W / 2), SEEK_SET) == 0 && fread(row, 1, sizeof(row), f) == sizeof(row);
    for (int tx = 0; tx < THUMB_W && ok; tx++) {
      const int x = tx * 4;
      const uint8_t k = (x & 1) ? (row[x / 2] & 0x0F) : (row[x / 2] >> 4);
      const size_t i = (size_t) ty * THUMB_W + tx;
      this->up_buf_[i / 2] |= (i & 1) ? k : (uint8_t) (k << 4);
    }
  }
  fclose(f);
  ESP_LOGD(TAG, "thumb %s: %u ms", path.c_str(), (unsigned) (millis() - t0));
  this->thumb_len_ = ok ? THUMB_BYTES : 0;
  return ok;
}

bool E1004Photos::valid_name_(const std::string &n) {
  if (n.empty() || n.size() > 40) return false;
  return std::all_of(n.begin(), n.end(), [](char c) { return isalnum((unsigned char) c) || c == '_' || c == '-'; });
}

bool E1004Photos::authorized_(AsyncWebServerRequest *request) const {
  auto h = request->get_header("Authorization");
  if (!h.has_value()) return false;
  const std::string want = "Bearer " + this->token_;
  const std::string &got = h.value();
  if (got.size() != want.size()) return false;
  unsigned diff = 0;                                   // constant-time compare
  for (size_t i = 0; i < want.size(); i++) diff |= (unsigned) (got[i] ^ want[i]);
  return diff == 0;
}

bool E1004Photos::canHandle(AsyncWebServerRequest *request) const {
  std::string u = url_of(request);
  return u == "/photos" || u.rfind("/photos/", 0) == 0;
}

void E1004Photos::handleBody(AsyncWebServerRequest *request, uint8_t *data, size_t len, size_t index, size_t total) {
  this->last_http_ms_ = millis();
  if (index == 0) {                                    // first chunk: decide once, then just drain on error
    this->up_len_ = 0;
    this->up_status_ = 0;
    if (this->up_buf_ == nullptr) this->up_buf_ = (uint8_t *) heap_caps_malloc(PHOTO_BYTES, MALLOC_CAP_SPIRAM);
    if (url_of(request) != "/photos/upload") { this->up_status_ = 404; this->up_err_ = "not found"; }
    else if (!this->authorized_(request)) { this->up_status_ = 401; this->up_err_ = "unauthorized"; }
    else if (total != PHOTO_BYTES) { this->up_status_ = 422; this->up_err_ = "expected a 1200x1600 4-bit BMP (960078 bytes)"; }
    else if (this->up_buf_ == nullptr) { this->up_status_ = 503; this->up_err_ = "no PSRAM buffer"; }
  }
  if (this->up_status_ != 0) return;
  if (this->up_len_ + len > PHOTO_BYTES) { this->up_status_ = 422; this->up_err_ = "too large"; return; }
  memcpy(this->up_buf_ + this->up_len_, data, len);
  this->up_len_ += len;
}

// ESPHome web_server_idf only knows 200 204 400 401 403 404 409 422 503 (anything else goes out as 500).
static void send_json(AsyncWebServerRequest *request, int code, const std::string &body) {
  request->send(request->beginResponse(code, "application/json", body));
}

void E1004Photos::handleRequest(AsyncWebServerRequest *request) {
  this->last_http_ms_ = millis();
  const std::string u = url_of(request);
  if (request->method() == HTTP_GET && u == "/photos") {
    if (!this->authorized_(request)) return send_json(request, 401, "{\"error\":\"unauthorized\"}");
    std::string j = std::string("{\"mounted\":") + (this->mounted_ ? "true" : "false") +
                    ",\"free_mb\":" + std::to_string(this->free_mb_) + ",\"photos\":[";
    LockGuard g(this->lock_);
    for (size_t i = 0; i < this->names_.size(); i++) j += (i ? ",\"" : "\"") + this->names_[i] + "\"";
    j += "],\"current\":\"" + (this->cur_ < this->names_.size() ? this->names_[this->cur_] : std::string()) + "\"}";
    return send_json(request, 200, j);
  }
  if (request->method() == HTTP_GET && u == "/photos/thumb") {
    if (!this->authorized_(request)) return send_json(request, 401, "{\"error\":\"unauthorized\"}");
    std::string name = request->arg("name");
    if (!valid_name_(name)) return send_json(request, 400, "{\"error\":\"name\"}");
    if (!this->run_job_(Job::THUMB, name, 60000))
      return send_json(request, 404, "{\"error\":\"" + this->job_err_ + "\"}");
    return request->send(request->beginResponse(200, "application/octet-stream", this->up_buf_, this->thumb_len_));
  }
  if (request->method() != HTTP_POST) return send_json(request, 400, "{\"error\":\"method\"}");

  if (u == "/photos/upload") {
    std::string name = request->arg("name");
    if (this->up_status_ == 0 && this->up_len_ != PHOTO_BYTES) { this->up_status_ = 400; this->up_err_ = "short body"; }
    if (this->up_status_ == 0 && !valid_name_(name)) { this->up_status_ = 400; this->up_err_ = "name: 1-40 of A-Z a-z 0-9 _ -"; }
    if (this->up_status_ == 0) {                       // header sanity: what the converter writes, nothing else
      const uint8_t *b = this->up_buf_;
      int32_t w, h; uint16_t bpp; uint32_t off;
      memcpy(&w, b + 18, 4); memcpy(&h, b + 22, 4); memcpy(&bpp, b + 28, 2); memcpy(&off, b + 10, 4);
      if (b[0] != 'B' || b[1] != 'M' || w != PHOTO_W || h != PHOTO_H || bpp != 4 || off + PHOTO_W / 2 * PHOTO_H > PHOTO_BYTES) {
        this->up_status_ = 422; this->up_err_ = "not a 1200x1600 4-bit BMP";
      }
    }
    if (this->up_status_ != 0)
      return send_json(request, this->up_status_, std::string("{\"error\":\"") + this->up_err_ + "\"}");
    bool ok = this->run_job_(Job::WRITE, name, 60000);
    return send_json(request, ok ? 200 : 503, ok ? "{\"ok\":true}" : "{\"error\":\"" + this->job_err_ + "\"}");
  }
  if (u == "/photos/show") {
    if (!this->authorized_(request)) return send_json(request, 401, "{\"error\":\"unauthorized\"}");
    std::string name = request->arg("name");
    LockGuard g(this->lock_);
    auto it = std::find(this->names_.begin(), this->names_.end(), name);
    if (it == this->names_.end()) return send_json(request, 404, "{\"error\":\"not found\"}");
    this->cur_ = (size_t) (it - this->names_.begin());
    this->show_req_ = true;                            // picked up by the YAML within a few seconds
    return send_json(request, 200, "{\"ok\":true}");
  }
  if (u == "/photos/delete") {
    if (!this->authorized_(request)) return send_json(request, 401, "{\"error\":\"unauthorized\"}");
    std::string name = request->arg("name");
    if (!valid_name_(name)) return send_json(request, 400, "{\"error\":\"name\"}");
    bool ok = this->run_job_(Job::DELETE, name, 60000);
    return send_json(request, ok ? 200 : 404, ok ? "{\"ok\":true}" : "{\"error\":\"" + this->job_err_ + "\"}");
  }
  send_json(request, 404, "{\"error\":\"not found\"}");
}

size_t E1004Photos::count() {
  LockGuard g(this->lock_);
  return this->names_.size();
}
std::string E1004Photos::current() {
  LockGuard g(this->lock_);
  return this->cur_ < this->names_.size() ? this->names_[this->cur_] : "";
}
void E1004Photos::next() {
  LockGuard g(this->lock_);
  if (!this->names_.empty()) this->cur_ = (this->cur_ + 1) % this->names_.size();
}
void E1004Photos::select(const std::string &name) {
  LockGuard g(this->lock_);
  this->preferred_ = name;
  auto it = std::find(this->names_.begin(), this->names_.end(), name);
  if (it != this->names_.end()) this->cur_ = (size_t) (it - this->names_.begin());
}
void E1004Photos::prev() {
  LockGuard g(this->lock_);
  if (!this->names_.empty()) this->cur_ = (this->cur_ + this->names_.size() - 1) % this->names_.size();
}

bool E1004Photos::draw_current(display::Display &it) {
  if (!this->mounted_) return false;
  std::string name = this->current();
  if (name.empty()) return false;
  std::string path = this->dir_ + "/" + name + ".bmp";
  FILE *f = fopen(path.c_str(), "rb");
  if (f == nullptr) { ESP_LOGW(TAG, "open %s failed", path.c_str()); return false; }
  uint8_t hdr[54 + 64];
  bool ok = fread(hdr, 1, sizeof(hdr), f) == sizeof(hdr);
  int32_t w = 0, h = 0; uint16_t bpp = 0; uint32_t off = 0, ncol = 0;
  if (ok) { memcpy(&off, hdr + 10, 4); memcpy(&w, hdr + 18, 4); memcpy(&h, hdr + 22, 4); memcpy(&bpp, hdr + 28, 2); memcpy(&ncol, hdr + 46, 4); }
  if (!ok || w != PHOTO_W || h != PHOTO_H || bpp != 4 || ncol == 0 || ncol > 16) { fclose(f); ESP_LOGW(TAG, "%s: bad header", path.c_str()); return false; }
  Color pal[16];
  for (uint32_t k = 0; k < 16; k++) {                 // BMP palette is B,G,R,0 — the converter writes the pure inks
    const uint8_t *p = hdr + 54 + 4 * std::min<uint32_t>(k, ncol - 1);
    pal[k] = Color(p[2], p[1], p[0]);
  }
  static uint8_t row[PHOTO_W / 2];
  const uint32_t t0 = millis();
  fseek(f, off, SEEK_SET);
  for (int r = 0; r < PHOTO_H && ok; r++) {
    ok = fread(row, 1, sizeof(row), f) == sizeof(row);
    const int y = PHOTO_H - 1 - r;                     // bottom-up rows
    for (int x = 0; x < PHOTO_W && ok; x += 2) {
      it.draw_pixel_at(x, y, pal[row[x / 2] >> 4]);
      it.draw_pixel_at(x + 1, y, pal[row[x / 2] & 0x0F]);
    }
    if ((r & 63) == 63) App.feed_wdt();
  }
  fclose(f);
  ESP_LOGI(TAG, "drew %s in %u ms%s", name.c_str(), (unsigned) (millis() - t0), ok ? "" : " (short read)");
  return ok;
}

}  // namespace esphome::e1004_photos
