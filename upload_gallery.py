"""CLI: compress photos, upload to the rclone remote, and append to gallery.yaml."""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

from gallery_core import (
    GALLERY_YAML,
    PROJECT_ROOT,
    compress_image,
    content_hash,
    list_photos,
    load_gallery,
    rclone_copy,
    resolve_url,
    save_gallery,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compress, dedupe, upload photos to the rclone remote and append to gallery.yaml"
    )
    parser.add_argument("source", type=Path, help="Folder containing photos")
    parser.add_argument("--location", required=True, help="City in English, e.g. 'Kyoto'")
    parser.add_argument("--quality", type=int, default=100)
    parser.add_argument("--max-size", type=int, default=0,
                        help="Max long-edge pixels; 0 = no resize (default)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would happen; don't write yaml or upload")
    parser.add_argument("--skip-upload", action="store_true",
                        help="Compress and write yaml but skip rclone upload")
    args = parser.parse_args()

    if not args.source.is_dir():
        print(f"error: {args.source} is not a directory", file=sys.stderr)
        return 1

    photos = list_photos(args.source)
    if not photos:
        print(f"no photos found in {args.source}")
        return 0

    gallery = load_gallery()
    existing = {e["url"]: e.get("hash", "") for e in gallery}
    new_entries: list[dict] = []
    temp_dir = Path(tempfile.mkdtemp(prefix="gallery_upload_"))

    try:
        for p in photos:
            data, w, h, exif_info = compress_image(p, args.quality, args.max_size)
            h8 = content_hash(data)
            url, action = resolve_url(p.stem, h8, existing)

            if action == "skip":
                print(f"skip    {p.name} -> {url} (same content already uploaded)")
                continue
            label = "rename " if action == "renamed" else "new    "
            size_kb = len(data) // 1024
            cam = exif_info.get("camera") or "?"
            lens = exif_info.get("lens") or "?"
            date = exif_info.get("date") or "?"
            exif_tag = f"[{cam} | {lens} | {date}]"
            if cam == "?" and lens == "?" and date == "?":
                exif_tag = "[NO EXIF]"
            print(f"{label} {p.name} -> {url}  ({w}x{h}, {size_kb}KB)  {exif_tag}")

            entry = {
                "url": url,
                "hash": h8,
                "camera": exif_info.get("camera", ""),
                "lens": exif_info.get("lens", ""),
                "location": args.location,
                "date": exif_info.get("date", ""),
                "width": w,
                "height": h,
            }
            new_entries.append(entry)
            existing[url] = h8
            (temp_dir / url).write_bytes(data)

        if not new_entries:
            print("nothing to upload")
            return 0

        missing_exif = sum(
            1 for e in new_entries
            if not e["camera"] and not e["lens"] and not e["date"]
        )
        summary = f"\n{len(new_entries)} new entries prepared"
        if missing_exif:
            summary += f" ({missing_exif} without EXIF — fill camera/lens/date in yaml manually)"
        print(summary)
        if args.dry_run:
            print("--dry-run: not writing yaml, not uploading")
            return 0

        if not args.skip_upload:
            print("\nuploading via rclone...")
            rclone_copy(temp_dir)

        gallery.extend(new_entries)
        save_gallery(gallery)
        try:
            rel = GALLERY_YAML.relative_to(PROJECT_ROOT)
        except ValueError:
            rel = GALLERY_YAML
        print(f"\nwrote {rel} ({len(gallery)} total entries)")
        return 0

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
