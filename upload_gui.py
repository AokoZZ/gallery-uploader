"""Flask GUI for the gallery upload pipeline.

Run:  python upload_gui.py
Opens http://127.0.0.1:5173 in your browser.

Two modes:
  - Gallery: compress + upload + append to gallery.yaml (for curated photos).
  - Raw upload: upload originals (or JPEG-compressed) to the rclone remote under
    an optional subpath. NO yaml write. Use for chat screenshots, receipts,
    blog-inline images.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import threading
import webbrowser
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, render_template_string, request

from gallery_core import (
    GALLERY_YAML,
    PROJECT_ROOT,
    RCLONE_BASE_URL,
    RCLONE_REMOTE,
    build_url,
    compress_image,
    content_hash,
    list_photos,
    load_gallery,
    make_thumbnail,
    peek_photo,
    rclone_copy,
    rclone_list,
    resolve_raw_name,
    resolve_url,
    save_gallery,
)

PORT = 5173

app = Flask(__name__)

# Single-session in-memory state.
state: dict[str, Any] = {
    "mode": "gallery",          # "gallery" | "raw"
    "folder": None,
    "location": "",             # gallery mode
    "subpath": "",              # raw mode
    "photos": [],
    "existing_urls": {},        # gallery: url -> hash (from gallery.yaml)
    "existing_remote": [],      # raw: filenames currently present at remote subpath
    "upload": {
        "running": False,
        "done": False,
        "error": None,
        "progress": 0,
        "total": 0,
        "log": [],
        "summary": "",
        "urls": [],             # raw mode: [{filename, name, url}]
    },
}
state_lock = threading.Lock()


def log(msg: str) -> None:
    print(msg, flush=True)
    state["upload"]["log"].append(msg)


def _reset_upload() -> None:
    state["upload"] = {
        "running": False, "done": False, "error": None,
        "progress": 0, "total": 0, "log": [], "summary": "", "urls": [],
    }


INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Gallery Uploader</title>
<style>
  :root { color-scheme: light dark; }
  body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
         max-width: 1100px; margin: 24px auto; padding: 0 16px; }
  h1 { margin: 0 0 16px; font-size: 20px; }
  h3 { margin: 16px 0 8px; font-size: 14px; }
  fieldset { border: 1px solid #ccc3; border-radius: 6px; padding: 12px 16px; margin-bottom: 16px; }
  legend { padding: 0 6px; font-weight: 600; }
  label { display: inline-block; margin-right: 12px; font-size: 13px; }
  input[type=text], input[type=number] {
    padding: 4px 8px; border: 1px solid #8886; border-radius: 4px; font: inherit;
    background: transparent; color: inherit;
  }
  input.path { width: 420px; }
  input.subpath { width: 280px; }
  button { padding: 6px 14px; border: 1px solid #8886; border-radius: 4px; cursor: pointer;
           background: #8882; color: inherit; font: inherit; }
  button.primary { background: #2a6df4; color: #fff; border-color: #2a6df4; }
  button.small { padding: 2px 8px; font-size: 12px; }
  button:disabled { opacity: .5; cursor: not-allowed; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 12px; }
  .card { border: 1px solid #8884; border-radius: 6px; padding: 8px; display: flex; flex-direction: column; }
  .card.skip { opacity: .4; }
  .card img { width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 4px;
              background: #8881; }
  .card .name { font-size: 12px; margin-top: 6px; word-break: break-all; }
  .card .action { font-size: 11px; padding: 1px 6px; border-radius: 3px; display: inline-block;
                  margin-top: 4px; }
  .action.new { background: #28a74533; color: #28a745; }
  .action.renamed { background: #ffc10733; color: #b38600; }
  .action.skip-dup { background: #6c757d33; color: #6c757d; }
  .card .meta { font-size: 11px; margin-top: 6px; display: grid; gap: 3px; }
  .card .meta input { font-size: 11px; padding: 2px 4px; width: 100%; }
  .card .meta .field { display: grid; grid-template-columns: 48px 1fr; align-items: center; gap: 4px; }
  .card .toggle { margin-top: 6px; font-size: 11px; }
  .card .url-preview { font-size: 10px; margin-top: 6px; word-break: break-all;
                       color: #2a6df4; }
  .card .conflict { color: #b38600; font-size: 10px; margin-top: 3px; }
  .progress-wrap { margin: 8px 0; }
  .progress-bar { height: 8px; background: #8882; border-radius: 4px; overflow: hidden; }
  .progress-bar > div { height: 100%; background: #2a6df4; width: 0; transition: width .2s; }
  pre.log { background: #8881; padding: 8px 12px; border-radius: 4px; max-height: 300px;
            overflow: auto; font-size: 12px; white-space: pre-wrap; margin: 0; }
  .muted { opacity: .7; font-size: 12px; }
  .row { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }
  .url-row { display: flex; align-items: center; gap: 8px; padding: 4px 0;
             border-bottom: 1px dashed #8883; font-size: 12px; }
  .url-row .filename { color: #888; min-width: 120px; flex-shrink: 0; }
  .url-row .url { flex: 1; word-break: break-all; font-family: ui-monospace, monospace; }
  .mode-bar { display: flex; gap: 16px; margin-bottom: 12px; }
</style>
</head>
<body>
<h1>Gallery Uploader</h1>

<fieldset>
  <legend>Mode</legend>
  <div class="mode-bar">
    <label><input type="radio" name="mode" value="gallery" checked> Gallery (compress + write yaml)</label>
    <label><input type="radio" name="mode" value="raw"> Raw upload (image host only, no yaml)</label>
  </div>
</fieldset>

<fieldset>
  <legend>1. Scan</legend>
  <div class="row">
    <label>Folder: <input id="folder" type="text" class="path" placeholder="C:\\path\\to\\photos"></label>
    <label class="for-gallery">Location: <input id="location" type="text" placeholder="Kyoto"></label>
    <label class="for-raw" hidden>Remote subpath:
      <input id="subpath" type="text" class="subpath" placeholder="chats/2026-04 (blank = bucket root)">
    </label>
    <button id="scanBtn" class="primary">Scan</button>
  </div>
  <div id="scanMsg" class="muted" style="margin-top:8px"></div>
</fieldset>

<fieldset id="reviewFs" hidden>
  <legend>2. Review & edit</legend>
  <div class="row" style="margin-bottom:10px">
    <label class="for-raw" hidden>
      <input type="checkbox" id="compressJpeg"> Compress to JPEG
    </label>
    <label>Quality: <input id="quality" type="number" min="1" max="100" value="100" style="width:60px"></label>
    <label>Max long edge (px, 0 = original): <input id="maxSize" type="number" min="0" value="0" style="width:80px"></label>
    <span class="muted" id="reviewCount"></span>
  </div>
  <div id="grid" class="grid"></div>
  <div class="row" style="margin-top:12px">
    <button id="uploadBtn" class="primary">Compress & Upload</button>
    <label class="for-gallery"><input type="checkbox" id="skipUpload"> Skip rclone (write yaml only)</label>
  </div>
</fieldset>

<fieldset id="progFs" hidden>
  <legend>3. Progress</legend>
  <div class="progress-wrap">
    <div class="progress-bar"><div id="progBar"></div></div>
    <div id="progLabel" class="muted"></div>
  </div>
  <pre id="log" class="log"></pre>
  <div id="summary" style="margin-top:8px; font-weight:600"></div>

  <div id="urlsPanel" hidden>
    <h3>Uploaded URLs</h3>
    <div id="urlsList"></div>
    <div class="row" style="margin-top:8px">
      <button id="copyAllUrls" class="small">Copy all URLs</button>
      <button id="copyAllMd" class="small">Copy all as Markdown</button>
      <span id="copyStatus" class="muted"></span>
    </div>
  </div>
</fieldset>

<script>
const $ = (id) => document.getElementById(id);
const BASE_URL = {{ base_url|tojson }};
let mode = 'gallery';
let photos = [];
let subpath = '';
let existingRemote = new Set();

function applyMode() {
  document.querySelectorAll('.for-gallery').forEach(el => { el.hidden = (mode !== 'gallery'); });
  document.querySelectorAll('.for-raw').forEach(el => { el.hidden = (mode !== 'raw'); });
  if (mode === 'raw') {
    $('uploadBtn').textContent = 'Upload to image host';
    if (!$('compressJpeg').dataset.touched) {
      $('quality').value = 90;
    }
  } else {
    $('uploadBtn').textContent = 'Compress & Upload';
  }
}

document.querySelectorAll('input[name=mode]').forEach(r => {
  r.addEventListener('change', () => {
    mode = r.value;
    applyMode();
    $('reviewFs').hidden = true;
    $('progFs').hidden = true;
    photos = [];
  });
});
applyMode();

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || 'GET',
    headers: opts.body ? { 'Content-Type': 'application/json' } : {},
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

function rawPreviewFor(p) {
  const stem = (p.stem || '').trim();
  if (!stem) return { name: '', url: '', conflict: false };
  const ext = $('compressJpeg').checked ? '.jpg' : p.ext;
  const name = stem + ext;
  const url = subpath ? `${BASE_URL}/${subpath}/${name}`
                      : `${BASE_URL}/${name}`;
  return { name, url, conflict: existingRemote.has(name) };
}

function renderGalleryCard(p, i) {
  const card = document.createElement('div');
  card.className = 'card' + (p.skip ? ' skip' : '');
  const actionClass = p.action === 'skip' ? 'skip-dup' : p.action;
  const actionLabel = p.action === 'skip' ? 'duplicate' : p.action;
  card.innerHTML = `
    <img src="/api/thumbnail/${i}" alt="" loading="lazy">
    <div class="name">${p.filename}</div>
    <span class="action ${actionClass}">${actionLabel} → ${p.url}</span>
    <div class="meta">
      <div class="field"><span>Cam</span><input data-f="camera" value="${p.camera || ''}"></div>
      <div class="field"><span>Lens</span><input data-f="lens" value="${p.lens || ''}"></div>
      <div class="field"><span>Date</span><input data-f="date" value="${p.date || ''}" placeholder="YYYY-MM-DD"></div>
    </div>
    <label class="toggle"><input type="checkbox" data-f="skip" ${p.skip ? 'checked' : ''}> Skip this photo</label>
  `;
  card.querySelectorAll('input[data-f]').forEach(inp => {
    inp.addEventListener('change', () => {
      const f = inp.dataset.f;
      if (f === 'skip') {
        photos[i].skip = inp.checked;
        card.classList.toggle('skip', inp.checked);
      } else {
        photos[i][f] = inp.value.trim();
      }
    });
  });
  return card;
}

function renderRawCard(p, i) {
  const card = document.createElement('div');
  card.className = 'card' + (p.skip ? ' skip' : '');
  card.innerHTML = `
    <img src="/api/thumbnail/${i}" alt="" loading="lazy">
    <div class="name">${p.filename}</div>
    <div class="meta">
      <div class="field"><span>Name</span><input data-f="stem" value="${p.stem || ''}"></div>
    </div>
    <div class="url-preview"></div>
    <div class="conflict" hidden></div>
    <label class="toggle"><input type="checkbox" data-f="skip" ${p.skip ? 'checked' : ''}> Skip this photo</label>
  `;
  const urlEl = card.querySelector('.url-preview');
  const conflictEl = card.querySelector('.conflict');
  const refresh = () => {
    const { url, conflict } = rawPreviewFor(photos[i]);
    urlEl.textContent = url;
    conflictEl.hidden = !conflict;
    conflictEl.textContent = conflict
      ? 'name exists on remote — will be auto-suffixed with content hash'
      : '';
  };
  card.querySelectorAll('input[data-f]').forEach(inp => {
    inp.addEventListener('input', () => {
      const f = inp.dataset.f;
      if (f === 'skip') {
        photos[i].skip = inp.checked;
        card.classList.toggle('skip', inp.checked);
      } else {
        photos[i][f] = inp.value;
        refresh();
      }
    });
  });
  refresh();
  card._refresh = refresh;
  return card;
}

function renderGrid() {
  const grid = $('grid');
  grid.innerHTML = '';
  photos.forEach((p, i) => {
    const card = mode === 'gallery' ? renderGalleryCard(p, i) : renderRawCard(p, i);
    grid.appendChild(card);
  });
  const usable = photos.filter(p => !p.skip).length;
  $('reviewCount').textContent = `${photos.length} photos (${usable} will be uploaded)`;
}

$('compressJpeg').addEventListener('change', () => {
  $('compressJpeg').dataset.touched = '1';
  document.querySelectorAll('#grid .card').forEach(c => c._refresh && c._refresh());
});

$('scanBtn').addEventListener('click', async () => {
  const folder = $('folder').value.trim();
  if (!folder) { alert('Folder is required'); return; }
  const body = { mode, folder };
  if (mode === 'gallery') {
    const location = $('location').value.trim();
    if (!location) { alert('Location is required'); return; }
    body.location = location;
  } else {
    body.subpath = $('subpath').value.trim();
  }

  $('scanMsg').textContent = 'scanning...';
  $('scanBtn').disabled = true;
  try {
    const data = await api('/api/scan', { method: 'POST', body });
    if (mode === 'gallery') {
      photos = data.photos.map(p => ({ ...p, skip: p.action === 'skip' }));
    } else {
      subpath = data.subpath || '';
      existingRemote = new Set(data.existing_remote || []);
      photos = data.photos.map(p => ({ ...p, skip: false }));
    }
    renderGrid();
    $('reviewFs').hidden = false;
    $('progFs').hidden = true;
    $('urlsPanel').hidden = true;
    $('scanMsg').textContent = mode === 'raw'
      ? `found ${photos.length} photos; ${existingRemote.size} file(s) already at remote subpath`
      : `found ${photos.length} photos`;
  } catch (e) {
    $('scanMsg').textContent = 'error: ' + e.message;
  } finally {
    $('scanBtn').disabled = false;
  }
});

$('uploadBtn').addEventListener('click', async () => {
  $('uploadBtn').disabled = true;
  $('progFs').hidden = false;
  $('urlsPanel').hidden = true;
  $('log').textContent = '';
  $('summary').textContent = '';
  $('progBar').style.width = '0';
  try {
    const body = {
      mode,
      quality: parseInt($('quality').value, 10),
      max_size: parseInt($('maxSize').value, 10),
    };
    if (mode === 'gallery') {
      body.location = $('location').value.trim();
      body.skip_upload = $('skipUpload').checked;
      body.photos = photos.map(p => ({
        idx: p.idx, skip: !!p.skip,
        camera: p.camera, lens: p.lens, date: p.date,
      }));
    } else {
      body.subpath = $('subpath').value.trim();
      body.compress_to_jpeg = $('compressJpeg').checked;
      body.photos = photos.map(p => ({
        idx: p.idx, skip: !!p.skip, stem: (p.stem || '').trim(),
      }));
    }
    await api('/api/upload', { method: 'POST', body });
    poll();
  } catch (e) {
    $('summary').textContent = 'error: ' + e.message;
    $('uploadBtn').disabled = false;
  }
});

function renderUrls(urls) {
  const panel = $('urlsPanel');
  const list = $('urlsList');
  if (!urls || !urls.length) { panel.hidden = true; return; }
  panel.hidden = false;
  list.innerHTML = '';
  urls.forEach(u => {
    const row = document.createElement('div');
    row.className = 'url-row';
    row.innerHTML = `
      <span class="filename">${u.filename}</span>
      <span class="url">${u.url}</span>
      <button class="small" data-copy="${u.url}">Copy</button>
    `;
    row.querySelector('[data-copy]').addEventListener('click', () => {
      navigator.clipboard.writeText(u.url);
      flashCopy('copied 1 URL');
    });
    list.appendChild(row);
  });
}

function flashCopy(msg) {
  $('copyStatus').textContent = msg;
  clearTimeout(flashCopy._t);
  flashCopy._t = setTimeout(() => { $('copyStatus').textContent = ''; }, 1500);
}

$('copyAllUrls').addEventListener('click', () => {
  const urls = Array.from($('urlsList').querySelectorAll('.url')).map(e => e.textContent);
  navigator.clipboard.writeText(urls.join('\\n'));
  flashCopy(`copied ${urls.length} URL(s)`);
});
$('copyAllMd').addEventListener('click', () => {
  const urls = Array.from($('urlsList').querySelectorAll('.url')).map(e => e.textContent);
  const md = urls.map(u => `![](${u})`).join('\\n');
  navigator.clipboard.writeText(md);
  flashCopy(`copied ${urls.length} image(s) as Markdown`);
});

async function poll() {
  try {
    const s = await api('/api/status');
    const pct = s.total ? Math.round(s.progress * 100 / s.total) : 0;
    $('progBar').style.width = pct + '%';
    $('progLabel').textContent = `${s.progress} / ${s.total}`;
    $('log').textContent = s.log.join('\\n');
    $('log').scrollTop = $('log').scrollHeight;
    if (s.done) {
      $('summary').textContent = s.error ? ('error: ' + s.error) : s.summary;
      if (s.urls && s.urls.length) renderUrls(s.urls);
      $('uploadBtn').disabled = false;
      return;
    }
  } catch (e) {
    $('summary').textContent = 'status error: ' + e.message;
    $('uploadBtn').disabled = false;
    return;
  }
  setTimeout(poll, 500);
}
</script>
</body>
</html>
"""


@app.get("/")
def index() -> str:
    return render_template_string(INDEX_HTML, base_url=RCLONE_BASE_URL)


@app.post("/api/scan")
def api_scan():
    payload = request.get_json(force=True)
    mode = (payload.get("mode") or "gallery").strip()
    folder = Path(payload.get("folder", "")).expanduser()
    if not folder.is_dir():
        return jsonify(error=f"not a directory: {folder}"), 400

    photos = list_photos(folder)
    if not photos:
        return jsonify(error=f"no photos found in {folder}"), 400

    if mode == "gallery":
        location = (payload.get("location") or "").strip()
        if not location:
            return jsonify(error="location is required"), 400

        gallery = load_gallery()
        existing = {e["url"]: e.get("hash", "") for e in gallery}

        out = []
        for i, p in enumerate(photos):
            try:
                meta = peek_photo(p)
            except Exception as e:
                return jsonify(error=f"failed to read {p.name}: {e}"), 500
            quick_hash = hashlib.sha256(p.read_bytes()).hexdigest()[:8]
            url, action = resolve_url(p.stem, quick_hash, existing)
            out.append({
                "idx": i,
                "filename": p.name,
                "url": url,
                "action": action,
                "camera": meta.get("camera", ""),
                "lens": meta.get("lens", ""),
                "date": meta.get("date", ""),
                "width": meta["width"],
                "height": meta["height"],
            })

        with state_lock:
            state["mode"] = "gallery"
            state["folder"] = str(folder)
            state["location"] = location
            state["subpath"] = ""
            state["photos"] = [
                {"idx": i, "path": str(p), "filename": p.name}
                for i, p in enumerate(photos)
            ]
            state["existing_urls"] = existing
            state["existing_remote"] = []
            _reset_upload()

        return jsonify(mode="gallery", photos=out)

    # raw mode
    subpath = (payload.get("subpath") or "").strip().strip("/")
    existing_remote = sorted(rclone_list(subpath))

    out = []
    for i, p in enumerate(photos):
        out.append({
            "idx": i,
            "filename": p.name,
            "stem": p.stem,
            "ext": p.suffix.lower(),
        })

    with state_lock:
        state["mode"] = "raw"
        state["folder"] = str(folder)
        state["location"] = ""
        state["subpath"] = subpath
        state["photos"] = [
            {"idx": i, "path": str(p), "filename": p.name, "ext": p.suffix.lower()}
            for i, p in enumerate(photos)
        ]
        state["existing_urls"] = {}
        state["existing_remote"] = existing_remote
        _reset_upload()

    return jsonify(
        mode="raw",
        photos=out,
        existing_remote=existing_remote,
        base_url=RCLONE_BASE_URL,
        subpath=subpath,
    )


@app.get("/api/thumbnail/<int:idx>")
def api_thumbnail(idx: int) -> Response:
    with state_lock:
        photos = list(state["photos"])
    if idx < 0 or idx >= len(photos):
        return Response(status=404)
    path = Path(photos[idx]["path"])
    try:
        data = make_thumbnail(path)
    except Exception as e:
        return Response(f"thumbnail error: {e}", status=500)
    return Response(data, mimetype="image/jpeg")


@app.post("/api/upload")
def api_upload():
    payload = request.get_json(force=True)
    with state_lock:
        if state["upload"]["running"]:
            return jsonify(error="upload already running"), 409
        if not state["photos"]:
            return jsonify(error="nothing to upload — scan first"), 400
        mode = state["mode"]

    overrides = {p["idx"]: p for p in payload.get("photos", [])}
    quality = int(payload.get("quality", 100))
    max_size = int(payload.get("max_size", 0))

    with state_lock:
        _reset_upload()
        state["upload"]["running"] = True

    if mode == "gallery":
        location = (payload.get("location") or state.get("location") or "").strip()
        skip_upload = bool(payload.get("skip_upload"))
        t = threading.Thread(
            target=run_upload_gallery,
            args=(overrides, location, quality, max_size, skip_upload),
            daemon=True,
        )
    else:
        subpath = (payload.get("subpath") or state.get("subpath") or "").strip().strip("/")
        compress_to_jpeg = bool(payload.get("compress_to_jpeg"))
        t = threading.Thread(
            target=run_upload_raw,
            args=(overrides, subpath, quality, max_size, compress_to_jpeg),
            daemon=True,
        )

    t.start()
    return jsonify(ok=True)


def run_upload_gallery(overrides, location, quality, max_size, skip_upload):
    up = state["upload"]
    temp_dir = Path(tempfile.mkdtemp(prefix="gallery_gui_"))
    try:
        existing = dict(state["existing_urls"])
        photos = list(state["photos"])
        to_process = [p for p in photos if not overrides.get(p["idx"], {}).get("skip")]
        up["total"] = len(to_process)
        log(f"processing {len(to_process)} photos (quality={quality}, max_size={max_size})")

        new_entries: list[dict] = []
        for p in to_process:
            src = Path(p["path"])
            override = overrides.get(p["idx"], {})
            try:
                data, w, h, exif = compress_image(src, quality, max_size)
            except Exception as e:
                log(f"fail    {src.name}: {e}")
                up["progress"] += 1
                continue
            h8 = content_hash(data)
            url, action = resolve_url(src.stem, h8, existing)
            if action == "skip":
                log(f"skip    {src.name} -> {url} (duplicate)")
                up["progress"] += 1
                continue

            cam = (override.get("camera") or exif.get("camera", "")).strip()
            lens = (override.get("lens") or exif.get("lens", "")).strip()
            date = (override.get("date") or exif.get("date", "")).strip()
            size_kb = len(data) // 1024
            log(f"{action:<7} {src.name} -> {url} ({w}x{h}, {size_kb}KB)")

            new_entries.append({
                "url": url, "hash": h8,
                "camera": cam, "lens": lens, "location": location, "date": date,
                "width": w, "height": h,
            })
            existing[url] = h8
            (temp_dir / url).write_bytes(data)
            up["progress"] += 1

        if not new_entries:
            up["summary"] = "nothing new to upload"
            return

        if not skip_upload:
            log("")
            log("uploading to R2...")
            rclone_copy(temp_dir)
            log("rclone done")

        gallery = load_gallery()
        gallery.extend(new_entries)
        save_gallery(gallery)
        try:
            rel = GALLERY_YAML.relative_to(PROJECT_ROOT)
        except ValueError:
            rel = GALLERY_YAML
        up["summary"] = f"wrote {rel} ({len(gallery)} total, {len(new_entries)} new)"
        log(up["summary"])
    except Exception as e:
        up["error"] = str(e)
        log(f"ERROR: {e}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        up["running"] = False
        up["done"] = True


def run_upload_raw(overrides, subpath, quality, max_size, compress_to_jpeg):
    up = state["upload"]
    temp_dir = Path(tempfile.mkdtemp(prefix="raw_upload_"))
    try:
        used = set(state["existing_remote"])
        photos = list(state["photos"])
        to_process = [p for p in photos if not overrides.get(p["idx"], {}).get("skip")]
        up["total"] = len(to_process)
        target = subpath or "<bucket root>"
        mode_tag = "compressed-JPEG" if compress_to_jpeg else "originals"
        log(f"raw upload to {RCLONE_REMOTE}/{target}/ ({mode_tag}, {len(to_process)} file(s))")

        uploads: list[dict] = []
        for p in to_process:
            src = Path(p["path"])
            override = overrides.get(p["idx"], {})
            stem = (override.get("stem") or src.stem).strip() or src.stem

            try:
                if compress_to_jpeg:
                    data, _w, _h, _exif = compress_image(src, quality, max_size)
                    ext = ".jpg"
                else:
                    data = src.read_bytes()
                    ext = src.suffix.lower()
            except Exception as e:
                log(f"fail    {src.name}: {e}")
                up["progress"] += 1
                continue

            h8 = content_hash(data)
            name, action = resolve_raw_name(stem, ext, h8, used)
            size_kb = len(data) // 1024
            url = build_url(name, subpath)
            log(f"{action:<7} {src.name} -> {name} ({size_kb}KB)")
            (temp_dir / name).write_bytes(data)
            used.add(name)
            uploads.append({"filename": src.name, "name": name, "url": url})
            up["progress"] += 1

        if not uploads:
            up["summary"] = "nothing uploaded"
            return

        log("")
        log(f"uploading {len(uploads)} file(s) to R2...")
        rclone_copy(temp_dir, subpath)
        log("rclone done")

        up["urls"] = uploads
        up["summary"] = f"uploaded {len(uploads)} file(s) to {RCLONE_REMOTE}/{target}/"
        log(up["summary"])
    except Exception as e:
        up["error"] = str(e)
        log(f"ERROR: {e}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        up["running"] = False
        up["done"] = True


@app.get("/api/status")
def api_status():
    up = state["upload"]
    return jsonify(
        running=up["running"], done=up["done"], error=up["error"],
        progress=up["progress"], total=up["total"],
        log=up["log"], summary=up["summary"],
        urls=up.get("urls", []),
    )


def main() -> None:
    url = f"http://127.0.0.1:{PORT}"
    print(f"serving {url}")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=PORT, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
