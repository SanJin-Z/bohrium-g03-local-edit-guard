#!/usr/bin/env python3
"""Synthetic regression tests; these are not official cases or generated-model benchmarks."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

SKILL_ROOT = Path(__file__).resolve().parents[1]
GUARD = SKILL_ROOT / "scripts" / "edit_guard.py"


def run(*arguments: object, expected: int = 0) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, str(GUARD), *[str(item) for item in arguments]]
    completed = subprocess.run(command, text=True, capture_output=True)
    if completed.returncode != expected:
        raise AssertionError(
            f"Expected {expected}, got {completed.returncode}: {' '.join(command)}\n"
            f"stdout={completed.stdout}\nstderr={completed.stderr}"
        )
    return completed


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_fixture(path: Path, marker: tuple[int, int, int], size: tuple[int, int] = (80, 60)) -> None:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 29, 29), fill=marker)
    draw.rectangle((40, 10, 59, 29), fill="#444444")
    draw.rectangle((4, 45, 75, 55), fill="#2468b4")
    image.save(path)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="g03-skill-selftest-") as temporary:
        root = Path(temporary)
        inputs = root / "input"
        inputs.mkdir()
        v1 = inputs / "reference.png"
        v2 = inputs / "current.png"
        save_fixture(v1, "#c23b32")
        save_fixture(v2, "#e09022")
        versions = {
            "v1": {"path": "reference.png", "sha256": digest(v1)},
            "v2": {"path": "current.png", "sha256": digest(v2)},
        }
        (inputs / "versions.json").write_text(json.dumps(versions), encoding="utf-8")
        case = {
            "case_id": "SYNTHETIC-G03",
            "output_contract": {
                "figure": {"type": "path", "required": True, "value": "figure.png"},
                "comparison": {"type": "path", "required": True, "value": "before_after.png"},
                "changes": {"type": "path", "required": True, "value": "changes.md"},
            },
        }
        (inputs / "case.json").write_text(json.dumps(case), encoding="utf-8")

        inventory = root / "inventory.json"
        run("inventory", "--input", inputs, "--output", inventory)
        assert len(json.loads(inventory.read_text())["images"]) == 2

        first = root / "r01-a01"
        run(
            "lock", "--base", v1, "--version-id", "v1",
            "--expected-sha256", versions["v1"]["sha256"],
            "--case", inputs / "case.json", "--work", first,
        )
        assert Image.open(first / "locked_base.png").getpixel((15, 15)) == (194, 59, 50, 255)

        # The synthetic model edit changes both the target and protected pixels.
        generated = Image.open(v1).convert("RGB")
        draw = ImageDraw.Draw(generated)
        draw.rectangle((10, 10, 29, 29), fill="#22a066")
        draw.rectangle((4, 45, 75, 55), fill="#f0c000")
        generated_path = first / "generated.png"
        generated.save(generated_path)
        run(
            "composite", "--work", first, "--edited", generated_path,
            "--roi", 8, 8, 32, 32, "--feather", 0,
        )
        accepted = Image.open(first / "figure.png").convert("RGBA")
        base = Image.open(first / "locked_base.png").convert("RGBA")
        assert accepted.getpixel((15, 15)) == (34, 160, 102, 255)
        assert accepted.getpixel((50, 50)) == base.getpixel((50, 50))
        manifest = json.loads((first / "lock.json").read_text())
        assert manifest["protected_outside_changed_pixels"] == 0
        assert manifest["model_outside_changed_pixels_discarded"] > 0

        run("compare", "--work", first)
        run(
            "accept", "--work", first, "--target-confirmed",
            "--protected-content-confirmed", "--fusion-confirmed",
            "--notes", "Synthetic target is green; protected blue band and all other pixels match.",
        )
        changes = root / "changes.md"
        changes.write_text(
            f"# Synthetic change\n\nBase version: v1\nBase SHA-256: {digest(v1)}\n"
            "Changed the upper-left target only; protected exterior measured at zero changed pixels.\n",
            encoding="utf-8",
        )
        output = root / "output"
        run(
            "finalize", "--case", inputs / "case.json", "--work", first,
            "--changes", changes, "--output", output,
        )
        result = json.loads((output / "result.json").read_text())
        assert result["case_id"] == "SYNTHETIC-G03"
        assert result["figure"] == "figure.png"
        assert (output / "before_after.png").stat().st_size > 0

        # Round two must inherit round one, including its confirmed green target.
        second = root / "r02-a01"
        run(
            "lock", "--base", first / "figure.png", "--version-id", "accepted-r01",
            "--parent-lock", first / "lock.json",
            "--case", inputs / "case.json", "--work", second,
        )
        generated2 = Image.open(first / "figure.png").convert("RGB")
        draw2 = ImageDraw.Draw(generated2)
        draw2.rectangle((40, 10, 59, 29), fill="#bb44bb")
        generated2_path = second / "generated.png"
        generated2.save(generated2_path)
        run(
            "composite", "--work", second, "--edited", generated2_path,
            "--roi", 38, 8, 62, 32,
        )
        accepted2 = Image.open(second / "figure.png").convert("RGBA")
        assert accepted2.getpixel((15, 15)) == (34, 160, 102, 255)
        assert accepted2.getpixel((45, 15)) == (187, 68, 187, 255)
        run(
            "lock", "--base", second / "figure.png", "--version-id", "unaccepted-r02",
            "--parent-lock", second / "lock.json", "--work", root / "bad-parent",
            expected=2,
        )

        # A declared protection region remains immutable even when inside a broad target ROI.
        protected_overlap = root / "protected-overlap"
        run("lock", "--base", v1, "--version-id", "v1", "--work", protected_overlap)
        run(
            "composite", "--work", protected_overlap, "--edited", generated_path,
            "--roi", 0, 0, 80, 60, "--protect-roi", 0, 40, 80, 60,
        )
        overlap_image = Image.open(protected_overlap / "figure.png").convert("RGBA")
        assert overlap_image.getpixel((50, 50)) == base.getpixel((50, 50))
        overlap_manifest = json.loads((protected_overlap / "lock.json").read_text())
        assert overlap_manifest["model_declared_protection_changes_discarded"] > 0
        assert overlap_manifest["declared_protected_changed_pixels"] == 0

        # An unknown additional required field must not be silently omitted.
        extended_case = dict(case)
        extended_case["output_contract"] = {
            **case["output_contract"],
            "audit": {"type": "path", "required": True, "value": "audit.json"},
        }
        extended_case_path = root / "extended-case.json"
        extended_case_path.write_text(json.dumps(extended_case), encoding="utf-8")
        run(
            "finalize", "--case", extended_case_path, "--work", first,
            "--changes", changes, "--output", root / "extended-output", expected=2,
        )

        # Wrong historical hash is rejected before any editing.
        run(
            "lock", "--base", v2, "--version-id", "v1",
            "--expected-sha256", versions["v1"]["sha256"], "--work", root / "bad-hash",
            expected=2,
        )

        # A generated image with a different size must not be stretched into alignment.
        wrong_size = root / "wrong-size"
        run("lock", "--base", v1, "--version-id", "v1", "--work", wrong_size)
        resized = root / "resized.png"
        Image.open(v1).resize((160, 120)).save(resized)
        run(
            "composite", "--work", wrong_size, "--edited", resized,
            "--roi", 8, 8, 32, 32, expected=2,
        )
        assert not (wrong_size / "figure.png").exists()

        # Explicit aspect-preserving registration can remove a tool-added bottom band.
        registered = root / "registered"
        run("lock", "--base", v1, "--version-id", "v1", "--work", registered)
        with_band = Image.new("RGB", (160, 140), "black")
        with_band.paste(generated.resize((160, 120)), (0, 0))
        band_path = root / "with-band.png"
        with_band.save(band_path)
        run(
            "composite", "--work", registered, "--edited", band_path,
            "--crop-edited", 0, 0, 160, 120, "--resize-edited",
            "--roi", 8, 8, 32, 32,
        )
        registered_manifest = json.loads((registered / "lock.json").read_text())
        assert registered_manifest["registration"]["resized_to_base"] is True
        assert registered_manifest["protected_outside_changed_pixels"] == 0

        # An unchanged target cannot be reported as a completed edit.
        no_change = root / "no-change"
        run("lock", "--base", v1, "--version-id", "v1", "--work", no_change)
        run(
            "composite", "--work", no_change, "--edited", v1,
            "--roi", 8, 8, 32, 32, expected=2,
        )
        assert json.loads((no_change / "lock.json").read_text())["status"] == "failed_no_target_change"
        failure_reason = "Synthetic model returned a no-op edit"
        failure_changes = root / "failure-changes.md"
        failure_changes.write_text(
            f"Base SHA-256: {digest(v1)}\nFailure: {failure_reason}\n", encoding="utf-8"
        )
        failed_output = root / "failed-output"
        run(
            "fail", "--case", inputs / "case.json", "--work", no_change,
            "--changes", failure_changes, "--reason", failure_reason,
            "--output", failed_output, expected=1,
        )
        failed_result = json.loads((failed_output / "result.json").read_text())
        assert failed_result["status"] == "failed"
        assert failed_result["figure_is_unmodified_base"] is True
        assert digest(failed_output / "figure.png") == digest(no_change / "locked_base.png")

        # Feathering is inward-only and cannot alter the protected exterior.
        feathered = root / "feathered"
        run("lock", "--base", v1, "--version-id", "v1", "--work", feathered)
        run(
            "composite", "--work", feathered, "--edited", generated_path,
            "--roi", 8, 8, 32, 32, "--feather", 3,
        )
        assert json.loads((feathered / "lock.json").read_text())["protected_outside_changed_pixels"] == 0

        print("PASS: inventory, historical lock, protected composite, visual acceptance, delivery, round inheritance")
        print("PASS: ROI-internal protection, unaccepted parent rejection, extra contract-field rejection")
        print("PASS: wrong hash, size mismatch, explicit registration, no-op rejection, honest failed delivery, inward feather")
        print("All fixtures are synthetic; no official hidden image or model-quality score is claimed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
