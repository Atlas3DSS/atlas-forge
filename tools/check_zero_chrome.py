#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify 3-state Zero-Chrome pixel invariance from tools/capture_windowed_screenshots.py output.

Compares three Creative Mode rest captures against `blender_creative_no_hud_ref.png` outside the
bottom-centered Omni Input bounding box (plus 40px drop-shadow margin) and verifies 0 diff pixels
across initial rest, post-reveal-dismiss, and post-Ctrl+F10 Power User roundtrip.

Usage:
  python3 tools/check_zero_chrome.py --capture-dir ./screenshots --out docs/evidence/zero_chrome_3state.json \
    --binary-version "Atlas Forge 5.2.5 LTS" --release-tarball atlas-forge-5.2.5-linux-x64.tar.gz \
    --bundle-sha256 <sha256> --renderer "Xvfb + Mesa Vulkan Lavapipe"
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def check_zero_chrome(
    capture_dir: Path,
    *,
    shadow_pad_px: int = 40,
    binary_version_line: str = "",
    release_tarball_name: str = "",
    release_tarball_sha256: str = "",
    renderer: str = "Xvfb + Mesa Vulkan Lavapipe (software Vulkan, 0 GPUs)",
) -> dict[str, Any]:
    capture_dir = capture_dir.resolve()
    rep = json.loads((capture_dir / "capture_report.json").read_text(encoding="utf-8"))
    ref_im = Image.open(capture_dir / "blender_creative_no_hud_ref.png").convert("RGB")
    width, height = ref_im.size
    ref = np.asarray(ref_im, dtype=np.int16)
    init_rest = np.asarray(Image.open(capture_dir / "blender_creative_mode.png").convert("RGB"), dtype=np.int16)

    ox, oy, ow, oh = rep["omni_rect_px"]
    # Blender GPU/BLF coordinates have y=0 at bottom; PIL has y=0 at top.
    x0 = max(0, int(ox - shadow_pad_px))
    x1 = min(width, int(ox + ow + shadow_pad_px) + 1)
    y0 = max(0, int(height - (oy + oh) - shadow_pad_px))
    y1 = min(height, int(height - oy + shadow_pad_px) + 1)

    mask = np.ones((height, width), dtype=bool)
    mask[y0:y1, x0:x1] = False

    states: dict[str, dict[str, int]] = {}
    all_zero = True
    for name in (
        "blender_creative_mode.png",
        "blender_creative_after_reveal.png",
        "blender_creative_after_roundtrip.png",
    ):
        arr = np.asarray(Image.open(capture_dir / name).convert("RGB"), dtype=np.int16)
        diff_out = int(np.any(arr != ref, axis=-1)[mask].sum())
        diff_init = int(np.any(arr != init_rest, axis=-1).sum())
        states[name] = {
            "diff_outside_mask_px": diff_out,
            "diff_vs_initial_rest_px": diff_init,
        }
        if diff_out != 0 or diff_init != 0:
            all_zero = False

    return {
        "schema": "atlas-zero-chrome-3state/v1",
        "all_zero": all_zero,
        "binary_version_line": binary_version_line or f"Atlas Forge {rep.get('version', '5.2.5 LTS')}",
        "release_tarball_name": release_tarball_name or None,
        "release_tarball_sha256": release_tarball_sha256 or None,
        "display_size": f"{width}x{height}",
        "renderer": renderer,
        "shadow_mask_pad_px": shadow_pad_px,
        "omni_rect_px": [round(float(v), 2) for v in rep["omni_rect_px"]],
        "creative_areas": int(rep.get("creative_areas", 1)),
        "power_user_areas": int(rep.get("power_user_areas", 4)),
        "captured_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "states": states,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify 3-state Zero-Chrome pixel invariance")
    ap.add_argument("--capture-dir", required=True, help="Directory produced by tools/capture_windowed_screenshots.py")
    ap.add_argument("--out", default="", help="Optional path to write zero_chrome_3state.json")
    ap.add_argument("--shadow-pad-px", type=int, default=40)
    ap.add_argument("--binary-version", default="")
    ap.add_argument("--release-tarball", default="")
    ap.add_argument("--bundle-sha256", default="")
    ap.add_argument("--renderer", default="Xvfb + Mesa Vulkan Lavapipe (software Vulkan, 0 GPUs)")
    args = ap.parse_args(argv)

    result = check_zero_chrome(
        Path(args.capture_dir),
        shadow_pad_px=args.shadow_pad_px,
        binary_version_line=args.binary_version,
        release_tarball_name=args.release_tarball,
        release_tarball_sha256=args.bundle_sha256,
        renderer=args.renderer,
    )
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if result["all_zero"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
