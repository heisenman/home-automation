// E1004 photo converter — pure ES module, no DOM. One implementation for the PWA (browser) and the bench CLI
// (tools/e1004_photo/convert.mjs). Design: docs/design/e1004-photo-frame.md.
//
// Input: RGBA pixels of any size. Output: 1200x1600 portrait palette indices (0..5, INKS order) ready for the
// E1004's Spectra 6 panel, plus a preview (indices drawn in the MEASURED ink colours ~ what the glass shows) and a
// 4-bit BMP whose palette is the PURE primaries (the device driver maps those exactly; no work on the device).

export const W = 1200;
export const H = 1600;

// BMP palette order. `pure` = what goes in the file (driver colour_to_index() maps it exactly);
// `measured` = how the ink really looks (dither target + preview). Measured values are a STARTING POINT from
// aitjcize/esp32-photoframe docs/MEASURED_PALETTE.md (photographed, not colorimeter) — tune on our glass.
export const INKS = [
  { name: "black", pure: [0, 0, 0], measured: [2, 2, 2] },
  { name: "white", pure: [255, 255, 255], measured: [179, 182, 171] },
  { name: "yellow", pure: [255, 255, 0], measured: [201, 184, 0] },
  { name: "red", pure: [255, 0, 0], measured: [117, 10, 0] },
  { name: "blue", pure: [0, 0, 255], measured: [0, 47, 107] },
  { name: "green", pure: [0, 255, 0], measured: [33, 69, 40] },
];

export const DEFAULTS = {
  fit: "cover",        // "cover" = crop to fill; "contain" = whole photo, white borders
  saturation: 1.2,
  sCurve: 0.9,         // 0 = none, 1 = full smoothstep contrast
  highlight: 1.7,      // >1 lifts/compresses highlights toward paper white
  midpoint: 0.5,
  palette: null,       // optional override: array of 6 [r,g,b] measured colours
};

// Where the source lands on the 1200x1600 canvas. Returns source crop + destination rect (pixels).
export function placement(sw, sh, fit = "cover") {
  const sAR = sw / sh, dAR = W / H;
  if (fit === "contain") {
    const scale = sAR > dAR ? W / sw : H / sh;
    const dw = Math.round(sw * scale), dh = Math.round(sh * scale);
    return { sx: 0, sy: 0, sw, sh, dx: Math.floor((W - dw) / 2), dy: Math.floor((H - dh) / 2), dw, dh };
  }
  // cover: crop the source to the panel's aspect, centred
  let cw = sw, ch = sh;
  if (sAR > dAR) cw = Math.round(sh * dAR); else ch = Math.round(sw / dAR);
  return { sx: Math.floor((sw - cw) / 2), sy: Math.floor((sh - ch) / 2), sw: cw, sh: ch, dx: 0, dy: 0, dw: W, dh: H };
}

// Resample a source crop into a W x H float RGB canvas (white background). Area-average when shrinking,
// bilinear when enlarging. (The browser may pre-scale with canvas drawImage and pass exactly W x H.)
export function resample(src, p) {
  const out = new Float32Array(W * H * 3).fill(255);
  const { data, width } = src;
  const fx = p.sw / p.dw, fy = p.sh / p.dh;
  for (let y = 0; y < p.dh; y++) {
    for (let x = 0; x < p.dw; x++) {
      let r = 0, g = 0, b = 0;
      if (fx > 1 || fy > 1) {                       // shrinking: average the covered source box
        const x0 = p.sx + Math.floor(x * fx), x1 = Math.max(x0 + 1, p.sx + Math.floor((x + 1) * fx));
        const y0 = p.sy + Math.floor(y * fy), y1 = Math.max(y0 + 1, p.sy + Math.floor((y + 1) * fy));
        let n = 0;
        for (let yy = y0; yy < y1; yy++) for (let xx = x0; xx < x1; xx++) {
          const i = (yy * width + xx) * 4; r += data[i]; g += data[i + 1]; b += data[i + 2]; n++;
        }
        r /= n; g /= n; b /= n;
      } else {                                      // enlarging: bilinear
        const sx = Math.min(p.sx + (x + 0.5) * fx - 0.5, p.sx + p.sw - 1), sy = Math.min(p.sy + (y + 0.5) * fy - 0.5, p.sy + p.sh - 1);
        const x0 = Math.max(p.sx, Math.floor(sx)), y0 = Math.max(p.sy, Math.floor(sy));
        const x1 = Math.min(x0 + 1, p.sx + p.sw - 1), y1 = Math.min(y0 + 1, p.sy + p.sh - 1);
        const ax = Math.max(0, sx - x0), ay = Math.max(0, sy - y0);
        for (let c = 0; c < 3; c++) {
          const v00 = data[(y0 * width + x0) * 4 + c], v10 = data[(y0 * width + x1) * 4 + c];
          const v01 = data[(y1 * width + x0) * 4 + c], v11 = data[(y1 * width + x1) * 4 + c];
          const v = (v00 * (1 - ax) + v10 * ax) * (1 - ay) + (v01 * (1 - ax) + v11 * ax) * ay;
          if (c === 0) r = v; else if (c === 1) g = v; else b = v;
        }
      }
      const o = ((p.dy + y) * W + (p.dx + x)) * 3;
      out[o] = r; out[o + 1] = g; out[o + 2] = b;
    }
  }
  return out;
}

// Tone for the panel: saturation, S-curve, highlight lift, then squeeze 0..255 into the panel's real range
// (measured black .. measured white) so the dither targets colours the inks can actually make.
export function tone(rgb, o, pal) {
  const blk = pal[0], wht = pal[1];
  const m = o.midpoint;
  const curve = (v) => {
    const s = v * v * (3 - 2 * v);                  // smoothstep
    let y = v + o.sCurve * (s - v);
    if (y > m && o.highlight !== 1) {
      const t = (y - m) / (1 - m);
      y = m + (1 - m) * (1 - Math.pow(1 - t, o.highlight));
    }
    return Math.min(1, Math.max(0, y));
  };
  for (let i = 0; i < rgb.length; i += 3) {
    let r = rgb[i] / 255, g = rgb[i + 1] / 255, b = rgb[i + 2] / 255;
    const Y = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    r = Y + (r - Y) * o.saturation; g = Y + (g - Y) * o.saturation; b = Y + (b - Y) * o.saturation;
    r = curve(Math.min(1, Math.max(0, r))); g = curve(Math.min(1, Math.max(0, g))); b = curve(Math.min(1, Math.max(0, b)));
    rgb[i] = blk[0] + r * (wht[0] - blk[0]);
    rgb[i + 1] = blk[1] + g * (wht[1] - blk[1]);
    rgb[i + 2] = blk[2] + b * (wht[2] - blk[2]);
  }
  return rgb;
}

// Nearest ink by "redmean" weighted RGB distance (cheap, perceptually decent).
function nearest(r, g, b, pal) {
  let best = 0, bd = Infinity;
  for (let k = 0; k < pal.length; k++) {
    const [pr, pg, pb] = pal[k];
    const rm = (r + pr) / 2, dr = r - pr, dg = g - pg, db = b - pb;
    const d = (2 + rm / 256) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256) * db * db;
    if (d < bd) { bd = d; best = k; }
  }
  return best;
}

// Serpentine Floyd–Steinberg against the measured inks. Returns Uint8Array(W*H) of ink indices.
export function dither(rgb, pal) {
  const idx = new Uint8Array(W * H);
  for (let y = 0; y < H; y++) {
    const ltr = (y & 1) === 0, x0 = ltr ? 0 : W - 1, x1 = ltr ? W : -1, dx = ltr ? 1 : -1;
    for (let x = x0; x !== x1; x += dx) {
      const i = (y * W + x) * 3;
      const r = Math.min(255, Math.max(0, rgb[i])), g = Math.min(255, Math.max(0, rgb[i + 1])), b = Math.min(255, Math.max(0, rgb[i + 2]));
      const k = nearest(r, g, b, pal);
      idx[y * W + x] = k;
      const er = r - pal[k][0], eg = g - pal[k][1], eb = b - pal[k][2];
      const push = (xx, yy, w) => {
        if (xx < 0 || xx >= W || yy >= H) return;
        const j = (yy * W + xx) * 3; rgb[j] += er * w; rgb[j + 1] += eg * w; rgb[j + 2] += eb * w;
      };
      push(x + dx, y, 7 / 16); push(x - dx, y + 1, 3 / 16); push(x, y + 1, 5 / 16); push(x + dx, y + 1, 1 / 16);
    }
  }
  return idx;
}

// Full pipeline. src = { data: RGBA bytes, width, height }.
export function convert(src, opts = {}) {
  const o = { ...DEFAULTS, ...opts };
  const pal = o.palette || INKS.map((k) => k.measured);
  const rgb = resample(src, placement(src.width, src.height, o.fit));
  tone(rgb, o, pal);
  return dither(rgb, pal);
}

// Same, for RGBA that is ALREADY W x H (the browser places + scales with canvas drawImage, using placement()).
export function convertSized(rgba, opts = {}) {
  const o = { ...DEFAULTS, ...opts };
  const pal = o.palette || INKS.map((k) => k.measured);
  const rgb = new Float32Array(W * H * 3);
  for (let i = 0, j = 0; i < W * H; i++, j += 4) { rgb[i * 3] = rgba[j]; rgb[i * 3 + 1] = rgba[j + 1]; rgb[i * 3 + 2] = rgba[j + 2]; }
  tone(rgb, o, pal);
  return dither(rgb, pal);
}

// Panel thumbnail (GET .../thumb): 300x400 indices, 2 per byte, high nibble first -> RGBA in the measured inks.
export const THUMB_W = W / 4, THUMB_H = H / 4;
export function thumbRGBA(bytes, pal = INKS.map((k) => k.measured)) {
  const out = new Uint8ClampedArray(THUMB_W * THUMB_H * 4);
  for (let i = 0; i < THUMB_W * THUMB_H; i++) {
    const b = bytes[i >> 1], c = pal[(i & 1) ? (b & 15) : (b >> 4)] || [255, 0, 255];
    out[i * 4] = c[0]; out[i * 4 + 1] = c[1]; out[i * 4 + 2] = c[2]; out[i * 4 + 3] = 255;
  }
  return out;
}

// Indices -> RGBA in the measured inks (approximates the glass).
export function preview(idx, pal = INKS.map((k) => k.measured)) {
  const out = new Uint8ClampedArray(W * H * 4);
  for (let i = 0; i < idx.length; i++) {
    const c = pal[idx[i]]; out[i * 4] = c[0]; out[i * 4 + 1] = c[1]; out[i * 4 + 2] = c[2]; out[i * 4 + 3] = 255;
  }
  return out;
}

// Indices -> 4-bit indexed BMP (bottom-up rows, 6-entry palette of PURE primaries). 960 078 bytes.
export function encodeBmp4(idx) {
  const rowBytes = W / 2;                            // 600, already a multiple of 4
  const palBytes = INKS.length * 4, off = 14 + 40 + palBytes, size = off + rowBytes * H;
  const buf = new Uint8Array(size), dv = new DataView(buf.buffer);
  buf[0] = 0x42; buf[1] = 0x4d;                      // "BM"
  dv.setUint32(2, size, true); dv.setUint32(10, off, true);
  dv.setUint32(14, 40, true); dv.setInt32(18, W, true); dv.setInt32(22, H, true);
  dv.setUint16(26, 1, true); dv.setUint16(28, 4, true); dv.setUint32(30, 0, true);
  dv.setUint32(34, rowBytes * H, true); dv.setInt32(38, 2835, true); dv.setInt32(42, 2835, true);
  dv.setUint32(46, INKS.length, true); dv.setUint32(50, INKS.length, true);
  INKS.forEach((k, n) => { const p = 54 + n * 4; buf[p] = k.pure[2]; buf[p + 1] = k.pure[1]; buf[p + 2] = k.pure[0]; });
  for (let y = 0; y < H; y++) {
    const row = off + (H - 1 - y) * rowBytes;
    for (let x = 0; x < W; x += 2) buf[row + x / 2] = (idx[y * W + x] << 4) | idx[y * W + x + 1];
  }
  return buf;
}
