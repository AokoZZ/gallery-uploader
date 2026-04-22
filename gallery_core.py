"""Shared helpers for the gallery upload pipeline (CLI + GUI).

Configuration is read from environment variables (a .env file in the project
root is auto-loaded if present):

  RCLONE_REMOTE     rclone target, e.g. ``r2:my-bucket`` (required)
  RCLONE_BASE_URL   public URL prefix, e.g. ``https://cdn.example.com`` (required)
  GALLERY_YAML      path to gallery.yaml (optional, default: ./gallery.yaml)
"""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
from pathlib import Path

import yaml
from PIL import Image, ImageOps

try:
    LANCZOS = Image.Resampling.LANCZOS
except AttributeError:
    LANCZOS = Image.LANCZOS


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


PROJECT_ROOT = Path(__file__).resolve().parent
_load_dotenv(PROJECT_ROOT / ".env")


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(
            f"error: environment variable {name} is not set. "
            f"Copy .env.example to .env and fill it in, or export it in your shell."
        )
    return value


RCLONE_REMOTE = _require_env("RCLONE_REMOTE")
RCLONE_BASE_URL = _require_env("RCLONE_BASE_URL").rstrip("/")
GALLERY_YAML = Path(os.environ.get("GALLERY_YAML") or (PROJECT_ROOT / "gallery.yaml")).expanduser()

SUPPORTED_EXT = {".jpg", ".jpeg", ".png"}

EXIF_MODEL = 0x0110
EXIF_IFD_POINTER = 0x8769
EXIF_LENS_MODEL = 0xA434
EXIF_DATETIME_ORIGINAL = 0x9003


def load_gallery() -> list[dict]:
    if not GALLERY_YAML.exists():
        return []
    with GALLERY_YAML.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or []


def save_gallery(entries: list[dict]) -> None:
    GALLERY_YAML.parent.mkdir(parents=True, exist_ok=True)
    with GALLERY_YAML.open("w", encoding="utf-8") as f:
        yaml.safe_dump(entries, f, allow_unicode=True, sort_keys=False, indent=2)


def read_exif(img: Image.Image) -> dict:
    info: dict = {}
    exif = img.getexif()
    if not exif:
        return info
    model = exif.get(EXIF_MODEL)
    if model:
        info["camera"] = str(model).strip()
    exif_ifd = exif.get_ifd(EXIF_IFD_POINTER)
    lens = exif_ifd.get(EXIF_LENS_MODEL)
    if lens:
        info["lens"] = str(lens).strip()
    dt = exif_ifd.get(EXIF_DATETIME_ORIGINAL)
    if dt:
        dt_str = str(dt).strip()
        if len(dt_str) >= 10:
            info["date"] = dt_str[:10].replace(":", "-")
    return info


def compress_image(src: Path, quality: int, max_size: int) -> tuple[bytes, int, int, dict]:
    with Image.open(src) as img:
        rotated = ImageOps.exif_transpose(img)

    exif_info = read_exif(rotated)
    exif_obj = rotated.getexif()
    exif_bytes = exif_obj.tobytes() if exif_obj else b""

    if rotated.mode not in ("RGB", "L"):
        rotated = rotated.convert("RGB")

    w, h = rotated.size
    if max_size and max(w, h) > max_size:
        ratio = max_size / max(w, h)
        rotated = rotated.resize((int(w * ratio), int(h * ratio)), LANCZOS)

    buf = io.BytesIO()
    save_kwargs: dict = {
        "format": "JPEG",
        "quality": quality,
        "optimize": True,
        "progressive": True,
    }
    if exif_bytes:
        save_kwargs["exif"] = exif_bytes
    rotated.save(buf, **save_kwargs)
    return buf.getvalue(), rotated.size[0], rotated.size[1], exif_info


def make_thumbnail(src: Path, max_size: int = 400) -> bytes:
    """Small JPEG preview for the GUI."""
    with Image.open(src) as img:
        rotated = ImageOps.exif_transpose(img)
    if rotated.mode not in ("RGB", "L"):
        rotated = rotated.convert("RGB")
    rotated.thumbnail((max_size, max_size), LANCZOS)
    buf = io.BytesIO()
    rotated.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def peek_photo(src: Path) -> dict:
    """EXIF + dimensions for the GUI preview (no compression)."""
    with Image.open(src) as img:
        rotated = ImageOps.exif_transpose(img)
        w, h = rotated.size
        exif_info = read_exif(rotated)
    return {"width": w, "height": h, **exif_info}


def resolve_url(stem: str, content_hash: str, existing: dict[str, str]) -> tuple[str, str]:
    candidate = f"{stem}.jpg"
    if candidate not in existing:
        return candidate, "new"
    if existing[candidate] == content_hash:
        return candidate, "skip"
    return f"{stem}_{content_hash[:4]}.jpg", "renamed"


def resolve_raw_name(stem: str, ext: str, content_hash: str, existing: set[str]) -> tuple[str, str]:
    """Raw-upload filename resolver: always uploads (no skip), hash-suffixes on collision."""
    candidate = f"{stem}{ext}"
    if candidate not in existing:
        return candidate, "new"
    return f"{stem}_{content_hash[:4]}{ext}", "renamed"


def build_url(filename: str, remote_subpath: str = "") -> str:
    sub = remote_subpath.strip("/")
    if sub:
        return f"{RCLONE_BASE_URL}/{sub}/{filename}"
    return f"{RCLONE_BASE_URL}/{filename}"


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:8]


def list_photos(folder: Path) -> list[Path]:
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXT
    )


def _remote_target(remote_subpath: str = "") -> str:
    sub = remote_subpath.strip("/")
    return f"{RCLONE_REMOTE}/{sub}" if sub else RCLONE_REMOTE


def rclone_copy(local_dir: Path, remote_subpath: str = "") -> None:
    cmd = [
        "rclone", "copy", str(local_dir), f"{_remote_target(remote_subpath)}/",
        "--s3-no-check-bucket", "--progress",
    ]
    subprocess.run(cmd, check=True)


def rclone_list(remote_subpath: str = "") -> set[str]:
    """Return filenames (basenames) currently present at the given remote subpath."""
    try:
        result = subprocess.run(
            ["rclone", "lsf", _remote_target(remote_subpath)],
            capture_output=True, text=True, check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return set()
    return {line.strip() for line in result.stdout.splitlines() if line.strip() and not line.endswith("/")}
