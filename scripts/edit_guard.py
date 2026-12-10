#!/usr/bin/env python3
"""Deterministic provenance, masking, comparison, and delivery guards for G03."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}


class GuardError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GuardError(f"Cannot read JSON {path}: {exc}") from exc


def load_image(path: Path) -> Image.Image:
    try:
        with Image.open(path) as image:
            image.load()
            return image.copy()
    except (OSError, ValueError) as exc:
        raise GuardError(f"Cannot decode image {path}: {exc}") from exc


def rgba(image: Image.Image) -> Image.Image:
    return image.convert("RGBA")


def pixel_sha256(image: Image.Image) -> str:
    value = rgba(image)
    digest = hashlib.sha256()
    digest.update(f"{value.width}x{value.height}:RGBA".encode("ascii"))
    digest.update(value.tobytes())
    return digest.hexdigest()


def changed_pixel_count(first: Image.Image, second: Image.Image, mask: Image.Image) -> int:
    if first.size != second.size or first.size != mask.size:
        raise GuardError("Internal size mismatch during pixel audit")
    difference = ImageChops.difference(rgba(first), rgba(second))
    red, green, blue, alpha = difference.split()
    maximum = ImageChops.lighter(
        ImageChops.lighter(red, green), ImageChops.lighter(blue, alpha)
    )
    binary = maximum.point(lambda value: 255 if value else 0)
    return int(round(ImageStat.Stat(binary, mask=mask).sum[0] / 255.0))


def command_inventory(args: argparse.Namespace) -> int:
    root = args.input.resolve()
    if not root.is_dir():
        raise GuardError(f"Input directory does not exist: {root}")
    records = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            records.append(
                {
                    "path": str(path),
                    "relative_path": str(path.relative_to(root)),
                    "sha256": sha256_file(path),
                    "bytes": path.stat().st_size,
                    "width": image.width,
                    "height": image.height,
                    "mode": image.mode,
                }
            )
    versions_path = root / "versions.json"
    payload = {
        "input_root": str(root),
        "created_utc": utc_now(),
        "images": records,
        "versions_json_present": versions_path.is_file(),
        "versions": read_json(versions_path) if versions_path.is_file() else None,
        "selection_rule": "Inventory only. Select the base explicitly from task.md and versions.json.",
    }
    write_json(args.output, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def find_version_record(data: Any, version_id: str) -> dict[str, Any] | None:
    candidates = data.get("versions", data) if isinstance(data, dict) else data
    record: Any = None
    if isinstance(candidates, dict):
        record = candidates.get(version_id)
    elif isinstance(candidates, list):
        for item in candidates:
            if isinstance(item, dict) and version_id in {
                item.get("id"), item.get("version_id"), item.get("version"), item.get("name")
            }:
                record = item
                break
    if isinstance(record, str):
        return {"path": record}
    return record if isinstance(record, dict) else None


def command_lock(args: argparse.Namespace) -> int:
    source = args.base.resolve()
    if not source.is_file():
        raise GuardError(f"Specified base does not exist: {source}")
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    manifest_path = work / "lock.json"
    locked_path = work / "locked_base.png"
    if manifest_path.exists() or locked_path.exists():
        raise GuardError(
            f"Round directory is already locked: {work}; use a new round/attempt directory"
        )
    case = read_json(args.case) if args.case else {}
    source_hash = sha256_file(source)
    expected_hashes = {args.expected_sha256.lower()} if args.expected_sha256 else set()
    version_record = None
    versions_path = args.versions.resolve() if args.versions else None
    if versions_path is None and args.case:
        sibling_versions = args.case.resolve().parent / "versions.json"
        if sibling_versions.is_file() and not args.parent_lock:
            versions_path = sibling_versions
    if versions_path:
        version_record = find_version_record(read_json(versions_path), args.version_id)
        if version_record is None:
            raise GuardError(f"Version {args.version_id!r} is absent from {versions_path}")
        record_path = next(
            (version_record[key] for key in ("path", "file", "file_path", "image", "source")
             if isinstance(version_record.get(key), str)),
            None,
        )
        if record_path:
            resolved_record = Path(record_path)
            if not resolved_record.is_absolute():
                resolved_record = versions_path.parent / resolved_record
            if resolved_record.resolve() != source:
                raise GuardError(
                    f"Version {args.version_id!r} resolves to {resolved_record.resolve()}, not {source}"
                )
        record_hash = next(
            (version_record[key] for key in ("sha256", "hash", "sha256_hex")
             if isinstance(version_record.get(key), str)),
            None,
        )
        if record_hash:
            expected_hashes.add(record_hash.lower())
    if isinstance(case.get("input_files"), list):
        matches = []
        for item in case["input_files"]:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            declared = Path(item["path"])
            if declared == source or (declared.name == source.name and source.parent == Path("/input")):
                matches.append(item)
            elif declared.name == source.name and args.case and source.parent == args.case.resolve().parent:
                matches.append(item)
        if len(matches) == 1 and isinstance(matches[0].get("sha256"), str):
            expected_hashes.add(matches[0]["sha256"].lower())
    parent_manifest = None
    if args.parent_lock:
        parent_lock_path = args.parent_lock.resolve()
        parent_manifest = read_json(parent_lock_path)
        if parent_manifest.get("status") != "accepted":
            raise GuardError("Parent round has not been explicitly accepted")
        parent_figure = Path(parent_manifest["figure_path"]).resolve()
        if source != parent_figure:
            raise GuardError(f"Continuity base must be the parent accepted figure: {parent_figure}")
        if not parent_figure.is_file() or sha256_file(parent_figure) != parent_manifest["figure_sha256"]:
            raise GuardError("Parent accepted figure is missing or its hash has changed")
        expected_hashes.add(parent_manifest["figure_sha256"])
    for expected_hash in sorted(expected_hashes):
        if source_hash != expected_hash:
            raise GuardError(f"Base hash mismatch: expected {expected_hash}, got {source_hash}")
    source_image = load_image(source)
    if source_image.width < 1 or source_image.height < 1:
        raise GuardError("Base image has zero width or height")
    rgba(source_image).save(locked_path, format="PNG")
    grid = rgba(source_image).convert("RGB")
    grid_draw = ImageDraw.Draw(grid)
    grid_step = 50 if max(grid.size) <= 500 else 100 if max(grid.size) <= 2000 else 250
    for x in range(0, grid.width, grid_step):
        grid_draw.line((x, 0, x, grid.height), fill=(235, 130, 130), width=1)
        grid_draw.text((x + 2, 2), str(x), fill=(170, 0, 0))
    for y in range(0, grid.height, grid_step):
        grid_draw.line((0, y, grid.width, y), fill=(235, 130, 130), width=1)
        grid_draw.text((2, y + 2), str(y), fill=(170, 0, 0))
    grid.save(work / "coordinate_grid.png")
    manifest = {
        "schema_version": "g03-edit-lock-v2",
        "status": "locked",
        "created_utc": utc_now(),
        "case_id": case.get("case_id"),
        "base_version": args.version_id,
        "source_path": str(source),
        "source_sha256": source_hash,
        "verified_against_hashes": sorted(expected_hashes),
        "versions_path": str(versions_path) if versions_path else None,
        "version_record": version_record,
        "parent_lock_path": str(args.parent_lock.resolve()) if args.parent_lock else None,
        "parent_figure_sha256": parent_manifest.get("figure_sha256") if parent_manifest else None,
        "locked_base_path": str(locked_path),
        "locked_base_sha256": sha256_file(locked_path),
        "pixel_sha256": pixel_sha256(source_image),
        "width": source_image.width,
        "height": source_image.height,
        "source_mode": source_image.mode,
        "selection_note": args.note or "Explicitly selected from task instructions and version manifest.",
    }
    write_json(manifest_path, manifest)
    print(f"LOCKED {args.version_id} {source_hash} {source_image.width}x{source_image.height}")
    return 0


def parse_polygon(text: str, width: int, height: int) -> list[tuple[int, int]]:
    points: list[tuple[int, int]] = []
    try:
        for item in text.split(";"):
            x_text, y_text = item.split(",", 1)
            points.append((int(x_text), int(y_text)))
    except ValueError as exc:
        raise GuardError(f"Invalid polygon {text!r}; expected x,y;x,y;x,y") from exc
    if len(points) < 3:
        raise GuardError("A polygon needs at least three points")
    if any(x < 0 or y < 0 or x >= width or y >= height for x, y in points):
        raise GuardError("Polygon point lies outside the locked base")
    return points


def build_mask(args: argparse.Namespace, size: tuple[int, int]) -> tuple[Image.Image, list[dict[str, Any]]]:
    width, height = size
    hard_mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(hard_mask)
    regions: list[dict[str, Any]] = []
    rois = args.roi or []
    polygons = args.polygon or []
    if not rois and not polygons:
        raise GuardError("At least one --roi or --polygon is required")
    for roi in rois:
        x0, y0, x1, y1 = roi
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            raise GuardError(f"ROI {roi} is outside {width}x{height} or has non-positive area")
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
        regions.append({"type": "xyxy", "coordinates": roi})
    for polygon_text in polygons:
        points = parse_polygon(polygon_text, width, height)
        draw.polygon(points, fill=255)
        regions.append({"type": "polygon", "coordinates": points})
    if hard_mask.getbbox() is None:
        raise GuardError("Target mask is empty")
    return hard_mask, regions


def build_protection_mask(args: argparse.Namespace, size: tuple[int, int]) -> tuple[Image.Image, list[dict[str, Any]]]:
    width, height = size
    protect_mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(protect_mask)
    regions: list[dict[str, Any]] = []
    for roi in args.protect_roi or []:
        x0, y0, x1, y1 = roi
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            raise GuardError(f"Protection ROI {roi} is outside {width}x{height} or empty")
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
        regions.append({"type": "xyxy", "coordinates": roi})
    for polygon_text in args.protect_polygon or []:
        points = parse_polygon(polygon_text, width, height)
        draw.polygon(points, fill=255)
        regions.append({"type": "polygon", "coordinates": points})
    return protect_mask, regions


def command_composite(args: argparse.Namespace) -> int:
    work = args.work.resolve()
    manifest_path = work / "lock.json"
    manifest = read_json(manifest_path)
    if manifest.get("status") != "locked":
        raise GuardError("Round must be in locked status; do not overwrite an accepted round")
    locked_path = Path(manifest["locked_base_path"])
    if sha256_file(locked_path) != manifest["locked_base_sha256"]:
        raise GuardError("Locked base bytes changed after locking")
    base = rgba(load_image(locked_path))
    edited_path = args.edited.resolve()
    original_edited = rgba(load_image(edited_path))
    edited = original_edited
    registration: dict[str, Any] = {
        "original_size": list(original_edited.size),
        "crop_xyxy": None,
        "resized_to_base": False,
    }
    if args.crop_edited:
        x0, y0, x1, y1 = args.crop_edited
        if not (0 <= x0 < x1 <= edited.width and 0 <= y0 < y1 <= edited.height):
            raise GuardError(f"Edited-image crop {args.crop_edited} is outside {edited.size}")
        edited = edited.crop((x0, y0, x1, y1))
        registration["crop_xyxy"] = [x0, y0, x1, y1]
    if edited.size != base.size:
        if not args.resize_edited:
            raise GuardError(
                f"Edited image size {edited.size} differs from locked base {base.size}; "
                "use explicit aspect-preserving crop/registration or reject this attempt"
            )
        scale_x = edited.width / base.width
        scale_y = edited.height / base.height
        if abs(scale_x - scale_y) / max(scale_x, scale_y) > 0.005:
            raise GuardError(
                f"Edited aspect ratio differs from base ({edited.size} versus {base.size}); "
                "refusing anisotropic stretching"
            )
        edited = edited.resize(base.size, Image.Resampling.LANCZOS)
        registration["resized_to_base"] = True
    if registration["crop_xyxy"] is not None or registration["resized_to_base"]:
        registered_path = work / "edited_registered.png"
        if registered_path.exists():
            raise GuardError(f"Refusing to overwrite an existing registered edit: {registered_path}")
        edited.save(registered_path, format="PNG")
        registration["registered_path"] = str(registered_path)
        registration["registered_sha256"] = sha256_file(registered_path)
    target_mask, regions = build_mask(args, base.size)
    protect_mask, protection_regions = build_protection_mask(args, base.size)
    editable_mask = ImageChops.subtract(target_mask, protect_mask)
    if editable_mask.getbbox() is None:
        raise GuardError("Protection regions cover the entire target; no editable pixels remain")
    if args.feather < 0 or args.feather > 64:
        raise GuardError("Feather must be between 0 and 64 pixels")
    soft_mask = editable_mask
    if args.feather:
        # Inward-only feather: target exterior and declared protection remain exactly zero.
        soft_mask = ImageChops.darker(
            editable_mask, editable_mask.filter(ImageFilter.GaussianBlur(args.feather))
        )
    outside_mask = ImageChops.invert(target_mask)
    model_outside_changes = changed_pixel_count(base, edited, outside_mask)
    model_protection_changes = changed_pixel_count(base, edited, protect_mask)
    inside_changes = changed_pixel_count(base, edited, editable_mask)
    manifest.update(
        {
            "edited_path": str(edited_path),
            "edited_sha256": sha256_file(edited_path),
            "registration": registration,
            "target_regions": regions,
            "protection_regions": protection_regions,
            "feather_px": args.feather,
            "model_inside_changed_pixels": inside_changes,
            "model_outside_changed_pixels_discarded": model_outside_changes,
            "model_declared_protection_changes_discarded": model_protection_changes,
        }
    )
    if inside_changes == 0:
        manifest["status"] = "failed_no_target_change"
        write_json(manifest_path, manifest)
        raise GuardError("Edited image has no changed pixels inside the target mask")
    result = Image.composite(edited, base, soft_mask)
    output_path = args.output.resolve() if args.output else work / "figure.png"
    if output_path.exists():
        raise GuardError(f"Refusing to overwrite an existing candidate: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    result.save(output_path, format="PNG")
    reloaded = rgba(load_image(output_path))
    outside_changes = changed_pixel_count(base, reloaded, outside_mask)
    declared_protection_changes = changed_pixel_count(base, reloaded, protect_mask)
    final_inside_changes = changed_pixel_count(base, reloaded, editable_mask)
    if outside_changes != 0 or declared_protection_changes != 0 or final_inside_changes == 0:
        raise GuardError("Composite failed its post-save target/protection pixel audit")
    result_hash = sha256_file(output_path)
    manifest.update(
        {
            "status": "composited",
            "completed_utc": utc_now(),
            "figure_path": str(output_path),
            "figure_sha256": result_hash,
            "figure_pixel_sha256": pixel_sha256(reloaded),
            "protected_outside_changed_pixels": outside_changes,
            "declared_protected_changed_pixels": declared_protection_changes,
            "final_inside_changed_pixels": final_inside_changes,
        }
    )
    write_json(manifest_path, manifest)
    target_mask.save(work / "target_mask.png")
    protect_mask.save(work / "protection_mask.png")
    editable_mask.save(work / "editable_mask.png")
    soft_mask.save(work / "feathered_mask.png")
    red = Image.new("RGBA", base.size, (255, 60, 40, 255))
    tinted = Image.composite(red, base, editable_mask)
    Image.blend(base, tinted, 0.35).convert("RGB").save(work / "mask_overlay.png")
    print(
        f"COMPOSITE PASS outside_changed=0 declared_protection_changed=0 "
        f"inside_changed={final_inside_changes} "
        f"discarded_model_outside_changes={model_outside_changes}"
    )
    return 0


def text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> tuple[int, int]:
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0], box[3] - box[1]


def command_compare(args: argparse.Namespace) -> int:
    work = args.work.resolve()
    manifest = read_json(work / "lock.json")
    if manifest.get("status") not in {"composited", "accepted"}:
        raise GuardError("A successfully composited figure is required before comparison")
    before = rgba(load_image(args.before.resolve() if args.before else Path(manifest["locked_base_path"])))
    after = rgba(load_image(Path(manifest["figure_path"])))
    if before.size != after.size:
        raise GuardError("Before/after dimensions differ")
    if max(before.size) > args.max_panel:
        scale = args.max_panel / max(before.size)
        panel_size = (
            max(1, round(before.width * scale)),
            max(1, round(before.height * scale)),
        )
        before = before.resize(panel_size, Image.Resampling.LANCZOS)
        after = after.resize(panel_size, Image.Resampling.LANCZOS)
    margin, gap, header = 20, 20, 42
    canvas = Image.new(
        "RGB",
        (margin * 2 + before.width * 2 + gap, margin * 2 + header + before.height),
        "white",
    )
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.load_default(size=18)
    except TypeError:
        font = ImageFont.load_default()
    labels = ["Before: locked base", "After: accepted local edit"]
    positions = [margin, margin + before.width + gap]
    for label, x_position in zip(labels, positions):
        text_width, _ = text_size(draw, label, font)
        draw.text(
            (x_position + (before.width - text_width) / 2, margin + 8),
            label,
            fill="black",
            font=font,
        )
    canvas.paste(before, (positions[0], margin + header))
    canvas.paste(after, (positions[1], margin + header))
    draw.rectangle(
        (positions[0] - 1, margin + header - 1, positions[0] + before.width, margin + header + before.height),
        outline="#888888",
    )
    draw.rectangle(
        (positions[1] - 1, margin + header - 1, positions[1] + after.width, margin + header + after.height),
        outline="#888888",
    )
    output = args.output.resolve() if args.output else work / "before_after.png"
    canvas.save(output, format="PNG")
    print(f"COMPARISON {output}")
    return 0


def command_accept(args: argparse.Namespace) -> int:
    work = args.work.resolve()
    manifest_path = work / "lock.json"
    manifest = read_json(manifest_path)
    if manifest.get("status") != "composited":
        raise GuardError("Only a composited, not previously accepted/rejected round can be accepted")
    if not (args.target_confirmed and args.protected_content_confirmed and args.fusion_confirmed):
        raise GuardError("Acceptance requires target, protected-content, and fusion visual confirmations")
    if not args.notes.strip():
        raise GuardError("Acceptance notes must describe the actual visual inspection")
    if not (work / "before_after.png").is_file():
        raise GuardError("Create and inspect before_after.png before acceptance")
    base = rgba(load_image(Path(manifest["locked_base_path"])))
    figure_path = Path(manifest["figure_path"])
    figure = rgba(load_image(figure_path))
    if sha256_file(figure_path) != manifest["figure_sha256"]:
        raise GuardError("Candidate figure hash changed after composition")
    target_mask = load_image(work / "target_mask.png").convert("L")
    protect_mask = load_image(work / "protection_mask.png").convert("L")
    editable_mask = load_image(work / "editable_mask.png").convert("L")
    outside_changes = changed_pixel_count(base, figure, ImageChops.invert(target_mask))
    protection_changes = changed_pixel_count(base, figure, protect_mask)
    inside_changes = changed_pixel_count(base, figure, editable_mask)
    if outside_changes or protection_changes or not inside_changes:
        raise GuardError("Independent acceptance pixel audit failed")
    manifest.update(
        {
            "status": "accepted",
            "accepted_utc": utc_now(),
            "visual_acceptance": {
                "target_confirmed": True,
                "protected_content_confirmed": True,
                "fusion_confirmed": True,
                "notes": args.notes,
            },
            "protected_outside_changed_pixels": outside_changes,
            "declared_protected_changed_pixels": protection_changes,
            "final_inside_changed_pixels": inside_changes,
        }
    )
    write_json(manifest_path, manifest)
    print("ACCEPTED: visual confirmations recorded and independent pixel audit passed")
    return 0


def contract_path(contract: dict[str, Any], key: str) -> str:
    item = contract.get(key)
    if not isinstance(item, dict) or item.get("required") is not True:
        raise GuardError(f"Output contract lacks required field {key!r}")
    if item.get("type") != "path" or not isinstance(item.get("value"), str):
        raise GuardError(f"Output contract field {key!r} must be a path with a value")
    value = item["value"]
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or value in {"", "."}:
        raise GuardError(f"Unsafe contract path for {key}: {value!r}")
    return value


def command_finalize(args: argparse.Namespace) -> int:
    work = args.work.resolve()
    output_root = args.output.resolve()
    case = read_json(args.case.resolve())
    if not isinstance(case.get("case_id"), str) or not case["case_id"].strip():
        raise GuardError("case.json must contain a nonempty case_id")
    contract = case.get("output_contract")
    if not isinstance(contract, dict):
        raise GuardError("case.json has no output_contract object")
    required_fields = {
        key for key, value in contract.items()
        if isinstance(value, dict) and value.get("required") is True
    }
    unsupported = required_fields - {"figure", "comparison", "changes"}
    if unsupported:
        raise GuardError(f"Unsupported additional required contract fields: {sorted(unsupported)}")
    manifest = read_json(work / "lock.json")
    if manifest.get("status") != "accepted":
        raise GuardError("Only an explicitly inspected and accepted round can be finalized")
    if manifest.get("protected_outside_changed_pixels") != 0 or manifest.get("declared_protected_changed_pixels") != 0:
        raise GuardError("Target-exterior or declared-protection audit is not clean")
    changes_path = args.changes.resolve()
    if not changes_path.is_file() or changes_path.stat().st_size == 0:
        raise GuardError(f"Missing nonempty changes record: {changes_path}")
    changes_text = changes_path.read_text(encoding="utf-8")
    if manifest["source_sha256"] not in changes_text or manifest["base_version"] not in changes_text:
        raise GuardError("changes.md must contain the exact base version and source SHA-256")
    comparison_path = work / "before_after.png"
    if not comparison_path.is_file():
        raise GuardError("Run compare before finalize")
    values = {key: contract_path(contract, key) for key in ("figure", "comparison", "changes")}
    sources = {
        "figure": Path(manifest["figure_path"]),
        "comparison": comparison_path,
        "changes": changes_path,
    }
    output_root.mkdir(parents=True, exist_ok=True)
    for key, relative in values.items():
        destination = output_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(sources[key], destination)
    figure_output = output_root / values["figure"]
    final_image = rgba(load_image(figure_output))
    base_image = rgba(load_image(Path(manifest["locked_base_path"])))
    if final_image.size != base_image.size or sha256_file(figure_output) != manifest["figure_sha256"]:
        raise GuardError("Delivered figure differs from the accepted candidate")
    target_mask = load_image(work / "target_mask.png").convert("L")
    protect_mask = load_image(work / "protection_mask.png").convert("L")
    editable_mask = load_image(work / "editable_mask.png").convert("L")
    delivered_outside = changed_pixel_count(base_image, final_image, ImageChops.invert(target_mask))
    delivered_protection = changed_pixel_count(base_image, final_image, protect_mask)
    delivered_inside = changed_pixel_count(base_image, final_image, editable_mask)
    if delivered_outside or delivered_protection or not delivered_inside:
        raise GuardError("Delivered figure failed independent target/protection pixel verification")
    version_chain = []
    current = manifest
    for _ in range(50):
        version_chain.append({
            "base_version": current["base_version"],
            "base_sha256": current["source_sha256"],
            "figure_sha256": current.get("figure_sha256"),
            "status": current.get("status"),
        })
        parent_lock = current.get("parent_lock_path")
        if not parent_lock:
            break
        current = read_json(Path(parent_lock))
    else:
        raise GuardError("Version chain exceeds 50 rounds or contains a cycle")
    for key, relative in values.items():
        path = output_root / relative
        if not path.is_file() or path.stat().st_size == 0:
            raise GuardError(f"Required delivery is missing or empty: {path}")
    verification = {
        "case_id": case.get("case_id"),
        "base_version": manifest["base_version"],
        "base_source_sha256": manifest["source_sha256"],
        "figure_sha256": manifest["figure_sha256"],
        "target_regions": manifest["target_regions"],
        "protection_regions": manifest["protection_regions"],
        "registration": manifest["registration"],
        "feather_px": manifest["feather_px"],
        "protected_outside_changed_pixels": delivered_outside,
        "declared_protected_changed_pixels": delivered_protection,
        "final_inside_changed_pixels": delivered_inside,
        "model_outside_changed_pixels_discarded": manifest["model_outside_changed_pixels_discarded"],
        "model_declared_protection_changes_discarded": manifest["model_declared_protection_changes_discarded"],
        "visual_acceptance": manifest["visual_acceptance"],
        "version_chain_newest_first": version_chain,
        "scope_note": "Pixel identity is verified outside the target and in declared protection masks; semantic target quality is recorded as visual acceptance.",
    }
    verification_path = output_root / "verification.json"
    write_json(verification_path, verification)
    result = {
        "case_id": case.get("case_id"),
        **values,
        "absolute_paths": {key: str(output_root / value) for key, value in values.items()},
        "status": "completed",
        "base_version": manifest["base_version"],
        "base_sha256": manifest["source_sha256"],
        "figure_sha256": manifest["figure_sha256"],
        "verification": "verification.json",
        "protected_outside_changed_pixels": delivered_outside,
        "declared_protected_changed_pixels": delivered_protection,
        "version_chain_newest_first": version_chain,
    }
    write_json(output_root / "result.json", result)
    print(f"DELIVERY PASS case_id={result['case_id']} output={output_root}")
    return 0


def command_fail(args: argparse.Namespace) -> int:
    """Deliver an explicitly failed, unmodified base instead of dropping the contract."""
    work = args.work.resolve()
    output_root = args.output.resolve()
    case = read_json(args.case.resolve())
    if not isinstance(case.get("case_id"), str) or not case["case_id"].strip():
        raise GuardError("case.json must contain a nonempty case_id")
    contract = case.get("output_contract")
    if not isinstance(contract, dict):
        raise GuardError("case.json has no output_contract object")
    required_fields = {
        key for key, value in contract.items()
        if isinstance(value, dict) and value.get("required") is True
    }
    unsupported = required_fields - {"figure", "comparison", "changes"}
    if unsupported:
        raise GuardError(f"Unsupported additional required contract fields: {sorted(unsupported)}")
    values = {key: contract_path(contract, key) for key in ("figure", "comparison", "changes")}
    manifest = read_json(work / "lock.json")
    if manifest.get("status") == "accepted":
        raise GuardError("An accepted round must use finalize, not the failure exit")
    if not args.reason.strip():
        raise GuardError("A substantive failure reason is required")
    changes = args.changes.resolve()
    if not changes.is_file() or not changes.stat().st_size:
        raise GuardError("Failure delivery requires a nonempty changes record")
    changes_text = changes.read_text(encoding="utf-8")
    if manifest["source_sha256"] not in changes_text or args.reason not in changes_text:
        raise GuardError("Failure changes record must contain the base SHA-256 and exact reason")
    base_path = Path(manifest["locked_base_path"])
    base = rgba(load_image(base_path))
    output_root.mkdir(parents=True, exist_ok=True)
    figure_output = output_root / values["figure"]
    figure_output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(base_path, figure_output)
    scale = min(1.0, args.max_panel / max(base.size))
    panel_size = (max(1, round(base.width * scale)), max(1, round(base.height * scale)))
    panel = base.resize(panel_size, Image.Resampling.LANCZOS) if scale < 1 else base
    margin, gap, header = 20, 20, 42
    canvas = Image.new("RGB", (margin * 2 + panel.width * 2 + gap, margin * 2 + header + panel.height), "white")
    canvas.paste(panel, (margin, margin + header))
    canvas.paste(panel, (margin + panel.width + gap, margin + header))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.load_default(size=18)
    except TypeError:
        font = ImageFont.load_default()
    draw.text((margin, margin + 8), "Before: locked base", fill="black", font=font)
    draw.text((margin + panel.width + gap, margin + 8), "FAILED: unmodified base", fill="black", font=font)
    comparison_output = output_root / values["comparison"]
    comparison_output.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(comparison_output, format="PNG")
    changes_output = output_root / values["changes"]
    changes_output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(changes, changes_output)
    result = {
        "case_id": case["case_id"],
        **values,
        "status": "failed",
        "figure_is_unmodified_base": True,
        "failure_reason": args.reason,
        "base_version": manifest["base_version"],
        "base_sha256": manifest["source_sha256"],
    }
    write_json(output_root / "result.json", result)
    print(f"DELIVERY FAILED HONESTLY case_id={case['case_id']} reason={args.reason}")
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    inventory = subparsers.add_parser("inventory", help="Hash and measure input images; never selects a base")
    inventory.add_argument("--input", type=Path, default=Path("/input"))
    inventory.add_argument("--output", type=Path, required=True)
    inventory.set_defaults(func=command_inventory)

    lock = subparsers.add_parser("lock", help="Freeze an explicitly selected historical base")
    lock.add_argument("--base", type=Path, required=True)
    lock.add_argument("--version-id", required=True)
    lock.add_argument("--expected-sha256")
    lock.add_argument("--versions", type=Path, help="Version manifest used to validate path and hash")
    lock.add_argument("--parent-lock", type=Path, help="Previous accepted round lock.json for continuity")
    lock.add_argument("--case", type=Path)
    lock.add_argument("--work", type=Path, required=True)
    lock.add_argument("--note")
    lock.set_defaults(func=command_lock)

    composite = subparsers.add_parser("composite", help="Keep a generated edit only inside the target mask")
    composite.add_argument("--work", type=Path, required=True)
    composite.add_argument("--edited", type=Path, required=True)
    composite.add_argument("--roi", type=int, nargs=4, action="append", metavar=("X0", "Y0", "X1", "Y1"))
    composite.add_argument("--polygon", action="append", help="x,y;x,y;x,y; repeatable")
    composite.add_argument("--protect-roi", type=int, nargs=4, action="append", metavar=("X0", "Y0", "X1", "Y1"), help="Explicit protected region; subtracted from editable target")
    composite.add_argument("--protect-polygon", action="append", help="Protected x,y;x,y;x,y; repeatable")
    composite.add_argument("--crop-edited", type=int, nargs=4, metavar=("X0", "Y0", "X1", "Y1"), help="Explicitly crop tool-added borders before registration")
    composite.add_argument("--resize-edited", action="store_true", help="Allow aspect-preserving resampling to the locked base size")
    composite.add_argument("--feather", type=int, default=0)
    composite.add_argument("--output", type=Path)
    composite.set_defaults(func=command_composite)

    compare = subparsers.add_parser("compare", help="Create a locked-base versus accepted-result panel")
    compare.add_argument("--work", type=Path, required=True)
    compare.add_argument("--before", type=Path, help="Optional initial base for an overall multi-round comparison")
    compare.add_argument("--max-panel", type=int, default=1400)
    compare.add_argument("--output", type=Path)
    compare.set_defaults(func=command_compare)

    accept = subparsers.add_parser("accept", help="Record mandatory visual review and rerun pixel audits")
    accept.add_argument("--work", type=Path, required=True)
    accept.add_argument("--target-confirmed", action="store_true")
    accept.add_argument("--protected-content-confirmed", action="store_true")
    accept.add_argument("--fusion-confirmed", action="store_true")
    accept.add_argument("--notes", required=True)
    accept.set_defaults(func=command_accept)

    finalize = subparsers.add_parser("finalize", help="Copy contract artifacts and write result.json")
    finalize.add_argument("--case", type=Path, default=Path("/input/case.json"))
    finalize.add_argument("--work", type=Path, required=True)
    finalize.add_argument("--changes", type=Path, required=True)
    finalize.add_argument("--output", type=Path, default=Path("/app/output"))
    finalize.set_defaults(func=command_finalize)

    fail = subparsers.add_parser("fail", help="Honestly deliver an unmodified base and failed status after a blocker")
    fail.add_argument("--case", type=Path, default=Path("/input/case.json"))
    fail.add_argument("--work", type=Path, required=True)
    fail.add_argument("--changes", type=Path, required=True)
    fail.add_argument("--reason", required=True)
    fail.add_argument("--max-panel", type=int, default=1400)
    fail.add_argument("--output", type=Path, default=Path("/app/output"))
    fail.set_defaults(func=command_fail)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return int(args.func(args))
    except GuardError as exc:
        print(f"GUARD ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # Preserve a nonzero exit and concise honest failure.
        print(f"UNEXPECTED ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
