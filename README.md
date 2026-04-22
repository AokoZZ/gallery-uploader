# gallery-uploader

A small photo upload pipeline for static sites / blogs that host images on an
object storage bucket (Cloudflare R2, AWS S3, Backblaze B2, etc.) via
[rclone](https://rclone.org/).

It provides two flows:

- **Gallery mode** — compress, dedupe, upload, and append metadata
  (camera, lens, date, dimensions) to a `gallery.yaml` file you can consume
  from your site generator.
- **Raw mode** — upload originals (or JPEG-compressed versions) to an optional
  subpath on the remote, no yaml written. Handy for screenshots, receipts,
  inline blog images.

Both flows are available from a CLI and a local Flask GUI.

## Requirements

- Python 3.10+
- [rclone](https://rclone.org/downloads/) on your `PATH`, with a configured
  remote (`rclone config`) pointing at your bucket

## Install

```bash
git clone https://github.com/<you>/gallery-uploader.git
cd gallery-uploader
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate
pip install -r requirements.txt
```

## Configure

Copy the example env file and fill it in:

```bash
cp .env.example .env
```

```
RCLONE_REMOTE=r2:my-bucket
RCLONE_BASE_URL=https://cdn.example.com
# GALLERY_YAML=./gallery.yaml   # optional
```

- `RCLONE_REMOTE` must match an entry in your `rclone config` (e.g.
  `r2:photos`, `s3:my-bucket`).
- `RCLONE_BASE_URL` is the public URL prefix where the bucket's objects are
  served (custom domain, R2 public bucket, CloudFront, etc.).
- `GALLERY_YAML` is optional; defaults to `./gallery.yaml` next to the scripts.

`.env` is gitignored.

## Usage

### GUI

```bash
python upload_gui.py
```

Opens `http://127.0.0.1:5173`. Pick a mode, point it at a folder, review the
thumbnails / EXIF, and upload.

### CLI (gallery mode)

```bash
python upload_gallery.py /path/to/photos --location "Kyoto"
```

Options:

- `--quality N` — JPEG quality (default 100)
- `--max-size N` — max long-edge pixels (default 0 = no resize)
- `--dry-run` — preview only
- `--skip-upload` — write yaml but don't run rclone

## gallery.yaml schema

Each uploaded photo appends an entry like:

```yaml
- url: mountain.jpg
  hash: a1b2c3d4
  camera: FUJIFILM X-T5
  lens: XF16-55mmF2.8 R LM WR
  location: Kyoto
  date: 2026-03-14
  width: 6240
  height: 4160
```

The public URL is `{RCLONE_BASE_URL}/{url}`. Duplicate content (same filename
+ same content hash) is skipped; name collisions with different content get a
short hash suffix.

## License

MIT — see [LICENSE](LICENSE).
