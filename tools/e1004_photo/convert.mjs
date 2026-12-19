#!/usr/bin/env node
// Bench CLI for the E1004 photo converter — runs the SAME module the PWA uses (server/web/photo_convert.js).
// Input is binary PPM (P6) so node needs no image libraries; decode a JPEG first with any tool, e.g.
//   venv/bin/python3 -c "from PIL import Image,ImageOps;ImageOps.exif_transpose(Image.open('in.jpg')).convert('RGB').save('in.ppm')"
// Usage: node tools/e1004_photo/convert.mjs in.ppm out.bmp [--preview out_preview.ppm] [--fit contain]
//        [--saturation 1.2] [--scurve 0.9] [--highlight 1.7]
// Design: docs/design/e1004-photo-frame.md.
import { readFileSync, writeFileSync } from "node:fs";
import { convert, encodeBmp4, preview, W, H } from "../../server/web/photo_convert.js";

const args = process.argv.slice(2);
const flag = (n) => { const i = args.indexOf(n); return i >= 0 ? args.splice(i, 2)[1] : undefined; };
const prev = flag("--preview"), fit = flag("--fit"), sat = flag("--saturation"), sc = flag("--scurve"), hl = flag("--highlight");
const [inp, out] = args;
if (!inp || !out) { console.error("usage: convert.mjs in.ppm out.bmp [--preview p.ppm] [--fit cover|contain]"); process.exit(2); }

function readPpm(path) {
  const b = readFileSync(path);
  let pos = 0; const tok = [];
  while (tok.length < 4) {
    while (/\s/.test(String.fromCharCode(b[pos]))) pos++;
    if (b[pos] === 0x23) { while (b[pos] !== 0x0a) pos++; continue; }
    let s = ""; while (!/\s/.test(String.fromCharCode(b[pos]))) s += String.fromCharCode(b[pos++]);
    tok.push(s);
  }
  pos++;
  if (tok[0] !== "P6" || tok[3] !== "255") throw new Error("need binary PPM P6, maxval 255");
  const width = +tok[1], height = +tok[2], data = new Uint8ClampedArray(width * height * 4);
  for (let i = 0; i < width * height; i++) { data[i * 4] = b[pos + i * 3]; data[i * 4 + 1] = b[pos + i * 3 + 1]; data[i * 4 + 2] = b[pos + i * 3 + 2]; data[i * 4 + 3] = 255; }
  return { data, width, height };
}

const opts = {};
if (fit) opts.fit = fit;
if (sat) opts.saturation = +sat;
if (sc) opts.sCurve = +sc;
if (hl) opts.highlight = +hl;
const t0 = Date.now();
const idx = convert(readPpm(inp), opts);
writeFileSync(out, encodeBmp4(idx));
if (prev) {
  const px = preview(idx), hdr = Buffer.from(`P6\n${W} ${H}\n255\n`), body = Buffer.alloc(W * H * 3);
  for (let i = 0; i < W * H; i++) { body[i * 3] = px[i * 4]; body[i * 3 + 1] = px[i * 4 + 1]; body[i * 3 + 2] = px[i * 4 + 2]; }
  writeFileSync(prev, Buffer.concat([hdr, body]));
}
const hist = new Array(6).fill(0); for (const k of idx) hist[k]++;
console.log(`${out}: ${W}x${H}, ${Date.now() - t0} ms, ink share % ` + hist.map((n) => (100 * n / idx.length).toFixed(1)).join(" "));
