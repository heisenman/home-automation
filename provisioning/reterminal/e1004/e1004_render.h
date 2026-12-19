// E1004 render helpers (included via esphome: includes:). Pure drawing math — no globals, no I/O.
#pragma once
#include <algorithm>
#include <cmath>
#include <string>
#include <vector>
#include "esphome/components/display/display.h"

namespace e1004 {

using esphome::Color;
using esphome::display::Display;

// Scaled view of house-unit coordinates onto the screen.
struct MapXf {
  float s = 1, ox = 0, oy = 0;
  int x(int hx) const { return (int) std::lround(ox + hx * s); }
  int y(int hy) const { return (int) std::lround(oy + hy * s); }
};

// Fit every polygon's bbox into the (x0,y0,w,h) box, preserving aspect, centred horizontally, top-aligned.
inline MapXf fit_polys(const std::vector<std::vector<int>> &polys, int x0, int y0, int w, int h) {
  int minx = 1 << 30, miny = 1 << 30, maxx = -(1 << 30), maxy = -(1 << 30);
  for (auto &p : polys)
    for (size_t i = 0; i + 1 < p.size(); i += 2) {
      minx = std::min(minx, p[i]); maxx = std::max(maxx, p[i]);
      miny = std::min(miny, p[i + 1]); maxy = std::max(maxy, p[i + 1]);
    }
  MapXf t;
  if (maxx <= minx || maxy <= miny) return t;
  t.s = std::min((float) w / (maxx - minx), (float) h / (maxy - miny));
  t.ox = x0 + (w - (maxx - minx) * t.s) / 2.0f - minx * t.s;
  t.oy = y0 - miny * t.s;
  return t;
}

// Screen-space bbox of one polygon.
inline void poly_bbox(const std::vector<int> &p, const MapXf &t, int &x1, int &y1, int &x2, int &y2) {
  x1 = y1 = 1 << 30; x2 = y2 = -(1 << 30);
  for (size_t i = 0; i + 1 < p.size(); i += 2) {
    int sx = t.x(p[i]), sy = t.y(p[i + 1]);
    x1 = std::min(x1, sx); x2 = std::max(x2, sx); y1 = std::min(y1, sy); y2 = std::max(y2, sy);
  }
}

// Even-odd scanline fill of a simple polygon (screen space). Exact for the rectilinear rooms we have; correct for
// any simple polygon. Samples each row at its centre (y + 0.5) so shared edges between rooms don't double-paint.
inline void fill_poly(Display &it, const std::vector<int> &p, const MapXf &t, Color c) {
  size_t n = p.size() / 2;
  if (n < 3) return;
  int x1, y1, x2, y2;
  poly_bbox(p, t, x1, y1, x2, y2);
  std::vector<float> xs;
  for (int y = y1; y < y2; y++) {
    float yc = y + 0.5f;
    xs.clear();
    for (size_t i = 0; i < n; i++) {
      float ax = t.ox + p[2 * i] * t.s, ay = t.oy + p[2 * i + 1] * t.s;
      size_t j = (i + 1) % n;
      float bx = t.ox + p[2 * j] * t.s, by = t.oy + p[2 * j + 1] * t.s;
      if ((ay <= yc && by > yc) || (by <= yc && ay > yc)) xs.push_back(ax + (yc - ay) * (bx - ax) / (by - ay));
    }
    std::sort(xs.begin(), xs.end());
    for (size_t k = 0; k + 1 < xs.size(); k += 2) {
      int a = (int) std::lround(xs[k]), b = (int) std::lround(xs[k + 1]);
      if (b > a) it.horizontal_line(a, y, b - a, c);
    }
  }
}

// Polygon outline, `thick` px (inset so neighbours' outlines overlap rather than double).
inline void outline_poly(Display &it, const std::vector<int> &p, const MapXf &t, Color c, int thick = 2) {
  size_t n = p.size() / 2;
  for (size_t i = 0; i < n; i++) {
    size_t j = (i + 1) % n;
    int ax = t.x(p[2 * i]), ay = t.y(p[2 * i + 1]), bx = t.x(p[2 * j]), by = t.y(p[2 * j + 1]);
    for (int d = 0; d < thick; d++) {
      if (ay == by) it.line(ax, ay + d, bx, by + d, c);
      else if (ax == bx) it.line(ax + d, ay, bx + d, by, c);
      else it.line(ax, ay, bx, by, c);
    }
  }
}

// Does `s` fit in (w x h) with `font`? Uses the display's own text metrics.
inline bool text_fits(Display &it, esphome::display::BaseFont *font, const std::string &s, int w, int h) {
  int bx, by, bw, bh;
  it.get_text_bounds(0, 0, s.c_str(), font, esphome::display::TextAlign::TOP_LEFT, &bx, &by, &bw, &bh);
  return bw <= w && bh <= h;
}

inline std::string fmt_rh(float h) {  // whole %, the precision the map shows
  if (std::isnan(h)) return "";
  char b[8];
  snprintf(b, sizeof(b), "%d%%", (int) std::lround(h));
  return b;
}

// A vertical stack of centred text lines (used for a room's name / temp / RH).
struct Line {
  esphome::display::BaseFont *font;
  std::string text;
};
inline int line_h(Display &it, const Line &l, int *w = nullptr) {
  int bx, by, bw, bh;
  it.get_text_bounds(0, 0, l.text.c_str(), l.font, esphome::display::TextAlign::TOP_LEFT, &bx, &by, &bw, &bh);
  if (w) *w = bw;
  return bh;
}
inline bool stack_fits(Display &it, const std::vector<Line> &ls, int w, int h) {
  int tot = 0;
  for (auto &l : ls) {
    int lw, lh = line_h(it, l, &lw);
    if (lw > w) return false;
    tot += lh;
  }
  return tot + 4 * ((int) ls.size() - 1) <= h;
}
inline void draw_stack(Display &it, const std::vector<Line> &ls, int cx, int cy, Color c) {
  int tot = 0;
  for (auto &l : ls) tot += line_h(it, l);
  tot += 4 * ((int) ls.size() - 1);
  int y = cy - tot / 2;
  for (auto &l : ls) {
    it.print(cx, y, l.font, c, esphome::display::TextAlign::TOP_CENTER, l.text.c_str());
    y += line_h(it, l) + 4;
  }
}

inline std::string fmt_f(float c) {  // whole °F, the precision the map shows (and the change-signature uses)
  if (std::isnan(c)) return "";
  char b[16];
  snprintf(b, sizeof(b), "%d\xC2\xB0", (int) std::lround(c * 9.0f / 5.0f + 32.0f));
  return b;
}

}  // namespace e1004
