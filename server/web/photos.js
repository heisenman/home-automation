// E1004 photo frame — PWA page (docs/design/e1004-photo-frame.md, phase 2).
// Intake: pick a photo -> the browser converts it BOTH ways (crop to fill / fit with borders) and shows how each
// will look on the glass -> you choose -> upload. The BFF only relays to the panel; the SD card is the library.
// Card: thumbnails of what's on the panel, with "Show now" and "Delete".
import { html, useState, useEffect, useRef } from "/app/vendor/preact-htm.standalone.module.js";
import { W, H, placement, convertSized, preview, encodeBmp4, thumbRGBA, THUMB_W, THUMB_H } from "/app/photo_convert.js";

const API = "/api/v1/e1004/photos";
const UPLOAD_TIMEOUT_MS = 90000;   // the panel writes the card only while its display is idle (~31 s refresh)

async function call(getToken, method, path, { body, raw = false, timeoutMs = 75000 } = {}) {
  const ctl = new AbortController(), t = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const headers = { Authorization: "Bearer " + getToken() };
    if (body) headers["Content-Type"] = "application/octet-stream";
    const r = await fetch(path, { method, headers, body, cache: "no-store", signal: ctl.signal });
    if (raw && r.ok) return new Uint8Array(await r.arrayBuffer());
    let data = {};
    try { data = await r.json(); } catch (e) { /* empty or non-JSON */ }
    if (!r.ok) throw new Error(data.detail || data.error || `HTTP ${r.status}`);
    return data;
  } catch (e) {
    if (e.name === "AbortError") throw new Error("timed out (is the panel online?)");
    throw e;
  } finally {
    clearTimeout(t);
  }
}

// default photo name from the file name: letters, digits, _ and - only, at most 40
const cleanName = (f) => (f.replace(/\.[^.]*$/, "").replace(/[^A-Za-z0-9_-]+/g, "_").replace(/^_+|_+$/g, "") || "photo").slice(0, 40);
const nameOk = (n) => /^[A-Za-z0-9_-]{1,40}$/.test(n);

// Draw RGBA of size w x h into a canvas element (used for previews + thumbnails).
function paint(canvas, rgba, w, h) {
  if (!canvas) return;
  canvas.width = w; canvas.height = h;
  canvas.getContext("2d").putImageData(new ImageData(rgba, w, h), 0, 0);
}

// Place + scale the photo onto a white W x H canvas the way `fit` says, then return its RGBA.
function placed(bitmap, fit) {
  const c = document.createElement("canvas");
  c.width = W; c.height = H;
  const g = c.getContext("2d", { willReadFrequently: true });
  g.fillStyle = "#fff"; g.fillRect(0, 0, W, H);
  g.imageSmoothingEnabled = true; g.imageSmoothingQuality = "high";
  const p = placement(bitmap.width, bitmap.height, fit);
  g.drawImage(bitmap, p.sx, p.sy, p.sw, p.sh, p.dx, p.dy, p.dw, p.dh);
  return g.getImageData(0, 0, W, H).data;
}

const nextFrame = () => new Promise((r) => setTimeout(r, 30));   // let the "Converting…" text paint first

// The panel serves one request at a time with few sockets: fetch thumbnails strictly one after another.
let thumbQueue = Promise.resolve();
const queued = (fn) => { const p = thumbQueue.then(fn, fn); thumbQueue = p.catch(() => {}); return p; };

function Thumb({ getToken, name, current, onShow, onDelete, busy }) {
  const ref = useRef(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    let live = true;
    queued(() => live ? call(getToken, "GET", `${API}/thumb?name=${encodeURIComponent(name)}`, { raw: true }) : null)
      .then((b) => { if (live && b) paint(ref.current, thumbRGBA(b), THUMB_W, THUMB_H); })
      .catch((e) => live && setErr(e.message));
    return () => { live = false; };
  }, [name]);
  return html`
    <div class="photo-tile ${current ? "current" : ""}">
      ${err ? html`<div class="photo-thumb note">${err}</div>` : html`<canvas class="photo-thumb" ref=${ref}></canvas>`}
      <div class="photo-name mono-id" title=${name}>${name}${current ? " · on panel" : ""}</div>
      <div class="photo-actions">
        <button class="btn sm" disabled=${busy} onClick=${() => onShow(name)}>Show now</button>
        <button class="btn sm ghost" disabled=${busy} onClick=${() => onDelete(name)}>Delete</button>
      </div>
    </div>`;
}

export function PhotosModal({ onClose, getToken }) {
  const [card, setCard] = useState(null);         // { mounted, free_mb, photos[], current }
  const [loadErr, setLoadErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  // intake
  const [file, setFile] = useState(null);
  const [name, setName] = useState("");
  const [conv, setConv] = useState(null);         // { cover: idx, contain: idx } once both are converted
  const [converting, setConverting] = useState(false);
  const [fit, setFit] = useState("cover");
  const [showAfter, setShowAfter] = useState(true);
  const coverRef = useRef(null), containRef = useRef(null);

  const load = () => call(getToken, "GET", API, { timeoutMs: 20000 })
    .then((d) => { setCard(d); setLoadErr(""); }).catch((e) => setLoadErr(e.message));
  useEffect(() => { load(); }, []);

  async function pick(f) {
    setFile(f); setConv(null); setMsg(""); setName(cleanName(f.name)); setFit("cover");
    setConverting(true);
    await nextFrame();
    try {
      // imageOrientation: from-image honours the camera's EXIF rotation
      const bmp = await createImageBitmap(f, { imageOrientation: "from-image" });
      const cover = convertSized(placed(bmp, "cover"));
      await nextFrame();
      const contain = convertSized(placed(bmp, "contain"));
      bmp.close && bmp.close();
      setConv({ cover, contain });
    } catch (e) {
      setMsg(`Couldn't read that image (${e.message}). JPEG/PNG/WebP work in every browser; HEIC only in Safari.`);
      setFile(null);
    } finally {
      setConverting(false);
    }
  }
  // paint previews once their canvases exist
  useEffect(() => {
    if (!conv) return;
    paint(coverRef.current, preview(conv.cover), W, H);
    paint(containRef.current, preview(conv.contain), W, H);
  }, [conv]);

  async function upload() {
    if (!conv || !nameOk(name)) return;
    const exists = card && card.photos && card.photos.includes(name);
    if (exists && !confirm(`"${name}" is already on the panel. Replace it?`)) return;
    setBusy(true); setMsg("Uploading… (the panel saves it once its screen is idle — up to ~40 s)");
    try {
      await call(getToken, "POST", `${API}?name=${encodeURIComponent(name)}`,
        { body: encodeBmp4(fit === "cover" ? conv.cover : conv.contain), timeoutMs: UPLOAD_TIMEOUT_MS });
      if (showAfter) await call(getToken, "POST", `${API}/show?name=${encodeURIComponent(name)}`, { timeoutMs: 20000 });
      setMsg(`Saved "${name}" to the panel${showAfter ? " — it will appear on the screen in about 30 s" : ""}.`);
      setFile(null); setConv(null);
      await load();
    } catch (e) {
      setMsg(`Upload failed: ${e.message}`);
    } finally {
      setBusy(false);
    }
  }

  async function show(n) {
    setBusy(true); setMsg("");
    try {
      await call(getToken, "POST", `${API}/show?name=${encodeURIComponent(n)}`, { timeoutMs: 20000 });
      setMsg(`Showing "${n}" — the screen updates in about 30 s.`); await load();
    } catch (e) { setMsg(`Couldn't show it: ${e.message}`); } finally { setBusy(false); }
  }
  async function del(n) {
    if (!confirm(`Delete "${n}" from the panel's SD card? This can't be undone.`)) return;
    setBusy(true); setMsg("");
    try {
      await call(getToken, "POST", `${API}/delete?name=${encodeURIComponent(n)}`);
      setMsg(`Deleted "${n}".`); await load();
    } catch (e) { setMsg(`Delete failed: ${e.message}`); } finally { setBusy(false); }
  }

  const choice = (key, label, hint, ref) => html`
    <label class="photo-choice ${fit === key ? "sel" : ""}">
      <input type="radio" name="fit" checked=${fit === key} onChange=${() => setFit(key)} />
      <canvas class="photo-preview" ref=${ref}></canvas>
      <span><b>${label}</b> <span class="note">${hint}</span></span>
    </label>`;

  return html`
    <div class="modal-bg" onClick=${onClose}>
      <div class="modal photos-modal" onClick=${(e) => e.stopPropagation()}>
        <h3>Photo frame <span class="note">· reTerminal E1004</span></h3>
        <p class="note">Photos are converted here in your browser and saved on the panel's SD card.
          The home-automation server only passes them through — it keeps no copy.</p>

        <h4 class="scope-hd">Add a photo</h4>
        <input type="file" accept="image/*" disabled=${busy || converting}
          onChange=${(e) => e.target.files[0] && pick(e.target.files[0])} />
        ${converting && html`<p class="note">Converting for the 6-colour screen…</p>`}
        ${conv && html`
          <p class="note">Previews show the panel's real (muted) inks. Pick one:</p>
          <div class="photo-choices">
            ${choice("cover", "Crop to fill", "edges trimmed", coverRef)}
            ${choice("contain", "Fit whole photo", "white borders", containRef)}
          </div>
          <div class="field-block">
            <label>Name on the panel</label>
            <input value=${name} maxlength="40" onInput=${(e) => setName(e.target.value)} />
            ${!nameOk(name) && html`<span class="note">letters, digits, _ and - only (1–40)</span>`}
          </div>
          <label class="switch"><input type="checkbox" checked=${showAfter}
            onChange=${(e) => setShowAfter(e.target.checked)} /> Show it on the panel right away</label>
          <div class="modal-actions">
            <button class="btn ghost" disabled=${busy} onClick=${() => { setFile(null); setConv(null); }}>Cancel</button>
            <button class="btn primary" disabled=${busy || !nameOk(name)} onClick=${upload}>Upload to panel</button>
          </div>`}
        ${msg && html`<p class="note">${msg}</p>`}

        <h4 class="scope-hd">On the panel
          ${card && html`<span class="scope-sub"> · ${card.photos.length} photo(s), ${card.free_mb} MB free</span>`}</h4>
        ${loadErr && html`<p class="note">Couldn't reach the panel: ${loadErr}</p>`}
        ${card && !card.mounted && html`<p class="note">The panel reports no SD card.</p>`}
        ${card && card.mounted && card.photos.length === 0 && html`<p class="note">No photos yet.</p>`}
        <div class="photo-grid">
          ${card && card.photos.map((n) => html`<${Thumb} key=${n} getToken=${getToken} name=${n}
            current=${n === card.current} busy=${busy} onShow=${show} onDelete=${del} />`)}
        </div>
        <div class="modal-actions"><button class="btn" onClick=${onClose}>Close</button></div>
      </div>
    </div>`;
}
