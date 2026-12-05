"""Organize AI Trader screenshots into YYYY-MM/YYYY-MM-DD and archive past months as lossless WebP + ZIP.

Usage:
    python scripts/organize_screenshots.py
    python scripts/organize_screenshots.py --dry-run
    python scripts/organize_screenshots.py --webp-to-png screenshots/ai_trader/2026-11.zip
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image

TZ_BANGKOK = ZoneInfo("Asia/Bangkok")
DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MONTH_DIR_RE = re.compile(r"^\d{4}-\d{2}$")
DEFAULT_TARGETS = ("ai_trader", "btc_ai_trader")


def move_flat_day_folders(trader_dir: Path, dry_run: bool = False) -> int:
    """Move flat YYYY-MM-DD folders into YYYY-MM/YYYY-MM-DD."""
    moved = 0
    if not trader_dir.exists():
        return moved

    for entry in sorted(trader_dir.iterdir()):
        if not entry.is_dir() or not DATE_DIR_RE.match(entry.name):
            continue
        month_name = entry.name[:7]
        dest_dir = trader_dir / month_name / entry.name
        print(f"[MOVE] {entry} -> {dest_dir}")
        if dry_run:
            moved += 1
            continue

        dest_dir.parent.mkdir(parents=True, exist_ok=True)
        if not dest_dir.exists():
            shutil.move(str(entry), str(dest_dir))
        else:
            for item in entry.iterdir():
                target = dest_dir / item.name
                if not target.exists():
                    shutil.move(str(item), str(target))
            try:
                entry.rmdir()
            except OSError:
                pass
        moved += 1
    return moved


def convert_png_to_lossless_webp(month_dir: Path, dry_run: bool = False) -> tuple[int, int, int]:
    """Convert all .png files in month_dir to lossless .webp. Returns (count, bytes_before, bytes_after)."""
    converted = 0
    bytes_before = 0
    bytes_after = 0

    for png_path in sorted(month_dir.rglob("*.png")):
        webp_path = png_path.with_suffix(".webp")
        orig_size = png_path.stat().st_size
        bytes_before += orig_size

        if dry_run:
            converted += 1
            continue

        with Image.open(png_path) as img:
            img.save(webp_path, format="WEBP", lossless=True, method=4)

        with Image.open(webp_path) as check_img:
            check_img.verify()

        new_size = webp_path.stat().st_size
        bytes_after += new_size

        # Update companion JSON if present
        json_path = png_path.with_suffix(".json")
        if json_path.exists():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                changed = False
                for key in ("image_path", "image_url", "path"):
                    val = data.get(key)
                    if isinstance(val, str) and val.endswith(".png"):
                        data[key] = val[:-4] + ".webp"
                        changed = True
                if changed:
                    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass

        png_path.unlink()
        converted += 1

    return converted, bytes_before, bytes_after


def archive_month_to_zip(month_dir: Path, dry_run: bool = False) -> Path | None:
    """Pack a past-month folder into <YYYY-MM>.zip and remove the unpacked folder after verification."""
    zip_path = month_dir.parent / f"{month_dir.name}.zip"
    tmp_zip = month_dir.parent / f"{month_dir.name}.zip.tmp"
    files = [p for p in sorted(month_dir.rglob("*")) if p.is_file()]
    if not files:
        return None

    print(f"[ARCHIVE] {month_dir} ({len(files)} files) -> {zip_path}")
    if dry_run:
        return zip_path

    if zip_path.exists():
        # Merge existing zip entries with new files if zip already exists
        with zipfile.ZipFile(zip_path, "r") as existing_zf, zipfile.ZipFile(
            tmp_zip, "w", compression=zipfile.ZIP_DEFLATED
        ) as new_zf:
            seen = set()
            for p in files:
                arcname = p.relative_to(month_dir).as_posix()
                new_zf.write(p, arcname=arcname)
                seen.add(arcname)
            for info in existing_zf.infolist():
                if info.filename not in seen:
                    new_zf.writestr(info, existing_zf.read(info.filename))
    else:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as new_zf:
            for p in files:
                arcname = p.relative_to(month_dir).as_posix()
                new_zf.write(p, arcname=arcname)

    with zipfile.ZipFile(tmp_zip, "r") as verify_zf:
        bad_file = verify_zf.testzip()
        if bad_file is not None:
            tmp_zip.unlink(missing_ok=True)
            raise RuntimeError(f"ZIP integrity check failed on {bad_file} in {tmp_zip}")

    shutil.move(str(tmp_zip), str(zip_path))
    shutil.rmtree(month_dir)
    return zip_path


def restore_webp_to_png(target: Path, out_dir: Path | None = None) -> int:
    """Convert .webp file(s) from a file, directory, or .zip archive back to lossless .png."""
    restored = 0
    if target.is_file() and target.suffix.lower() == ".zip":
        dest = out_dir or target.with_suffix("")
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                out_file = dest / info.filename
                out_file.parent.mkdir(parents=True, exist_ok=True)
                if info.filename.lower().endswith(".webp"):
                    with zf.open(info) as f, Image.open(f) as img:
                        png_out = out_file.with_suffix(".png")
                        img.save(png_out, format="PNG")
                        restored += 1
                else:
                    with zf.open(info) as src, open(out_file, "wb") as dst:
                        shutil.copyfileobj(src, dst)
        print(f"[RESTORE] Extracted & converted {restored} WebP images from {target} -> {dest}")
        return restored

    webp_list = [target] if target.is_file() else sorted(target.rglob("*.webp"))
    for wp in webp_list:
        png_out = (out_dir / wp.name if out_dir else wp).with_suffix(".png")
        png_out.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(wp) as img:
            img.save(png_out, format="PNG")
            restored += 1
    print(f"[RESTORE] Converted {restored} WebP images -> PNG")
    return restored


def main() -> None:
    parser = argparse.ArgumentParser(description="Organize & archive AI Trader screenshots.")
    parser.add_argument("--base-dir", default="screenshots", help="Base screenshots directory (default: screenshots)")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying files")
    parser.add_argument("--no-zip", action="store_true", help="Organize folders and convert past months to WebP without zipping")
    parser.add_argument("--webp-to-png", type=str, default="", help="Restore .webp file, folder, or .zip archive back to .png")
    args = parser.parse_args()

    if args.webp_to_png:
        restore_webp_to_png(Path(args.webp_to_png))
        return

    base_dir = Path(args.base_dir)
    current_month = datetime.now(TZ_BANGKOK).strftime("%Y-%m")

    for sub in DEFAULT_TARGETS:
        trader_dir = base_dir / sub
        if not trader_dir.exists():
            continue

        moved = move_flat_day_folders(trader_dir, dry_run=args.dry_run)
        print(f"[{sub}] Moved flat day folders: {moved}")

        for month_dir in sorted(trader_dir.iterdir()):
            if not month_dir.is_dir() or not MONTH_DIR_RE.match(month_dir.name):
                continue
            if month_dir.name >= current_month:
                continue

            count, b_before, b_after = convert_png_to_lossless_webp(month_dir, dry_run=args.dry_run)
            if count > 0:
                if args.dry_run:
                    print(f"[{sub}/{month_dir.name}] Would convert {count} PNGs ({b_before / 1024 / 1024:.2f} MB) -> lossless WebP")
                else:
                    saved_pct = (1 - (b_after / b_before)) * 100 if b_before else 0.0
                    print(
                        f"[{sub}/{month_dir.name}] Converted {count} PNGs -> lossless WebP: "
                        f"{b_before / 1024 / 1024:.2f} MB -> {b_after / 1024 / 1024:.2f} MB (-{saved_pct:.1f}%)"
                    )

            if not args.no_zip:
                archive_month_to_zip(month_dir, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
