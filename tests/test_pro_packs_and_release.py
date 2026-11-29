"""CPU unit tests for Open-Core Pro Studio Packs (atlas-pro-pack/v1) and Release Compliance Gate."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas_blender.pro_packs import (
    AtlasProPackRegistry,
    build_pack_archive,
    verify_pack_archive,
    verify_pack_directory,
)
from tools.build_pro_pack import build_starter_pack


class TestProPacksAndFirewall(unittest.TestCase):
    def test_starter_pack_build_verify_and_registry_install(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            summary = build_starter_pack(root / "out", version="1.0.0", alpha_size=64)
            self.assertTrue(Path(summary["archive_path"]).is_file())
            self.assertGreaterEqual(summary["file_count"], 15)

            chk = verify_pack_archive(summary["archive_path"])
            self.assertTrue(chk.ok, chk.errors)
            self.assertEqual(chk.tier, "open_starter")
            self.assertEqual(chk.bundle_sha256, summary["bundle_sha256"])

            reg = AtlasProPackRegistry(root / "packs")
            inst = reg.install_archive(summary["archive_path"])
            self.assertTrue(inst.ok, inst.errors)
            alphas = reg.query_assets(kind="sculpt_alpha_16bit")
            self.assertEqual(len(alphas), 5)
            for a in alphas:
                self.assertEqual(a["metadata"]["bit_depth"], 16)
                self.assertEqual(
                    a["metadata"]["border_max_error"] if a["metadata"]["mode"] == "stamp" else a["metadata"]["seam_max_diff"],
                    0.0,
                )

    def test_data_only_firewall_blocks_executable_code(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stage = root / "stage"
            stage.mkdir()
            (stage / "evil.py").write_text("import os; os.system('echo pwn')\n", encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                build_pack_archive(
                    staging_dir=stage,
                    output_zip=root / "bad.atlaspack.zip",
                    pack_id="bad-code-pack",
                    version="1.0.0",
                    tier="pro_studio",
                    title="Bad Code Pack",
                    description="Attempts to smuggle python code inside a data pack.",
                    license_info={"spdx_or_id": "Commercial", "commercial_use_allowed": True, "redistributable": False},
                    file_specs=[{"relpath": "evil.py", "kind": "omni_brush_preset"}],
                )
            self.assertIn("Data-only firewall violation", str(ctx.exception))

            # Also verify a hand-crafted zip smuggling a .py file is rejected by verify_pack_archive
            smuggled = root / "smuggled.atlaspack.zip"
            with zipfile.ZipFile(smuggled, "w") as zf:
                zf.writestr("manifest.json", json.dumps({"schema": "atlas-pro-pack/v1"}))
                zf.writestr("payload.py", "print('smuggled')")
            res = verify_pack_archive(smuggled)
            self.assertFalse(res.ok)
            self.assertTrue(any("firewall" in e.lower() for e in res.errors), res.errors)

    def test_tamper_detection_and_hmac_signed_pro_pack(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            secret = b"atlas-studio-test-signing-key-2026"
            summary = build_starter_pack(root / "signed", version="1.0.0", alpha_size=64, hmac_secret=secret)
            self.assertTrue(summary["signed"])

            ok_res = verify_pack_archive(summary["archive_path"], hmac_secret=secret, require_signature=True)
            self.assertTrue(ok_res.ok, ok_res.errors)

            wrong_key_res = verify_pack_archive(summary["archive_path"], hmac_secret=b"wrong-key", require_signature=True)
            self.assertFalse(wrong_key_res.ok)
            self.assertTrue(any("signature" in e.lower() for e in wrong_key_res.errors), wrong_key_res.errors)

            # Install and then tamper with one installed file -> verify_pack_directory must fail & query_assets must skip it
            reg = AtlasProPackRegistry(root / "reg")
            inst = reg.install_archive(summary["archive_path"], hmac_secret=secret, require_signature=True)
            self.assertTrue(inst.ok, inst.errors)
            tamper_file = root / "reg" / inst.pack_id / "presets/omni_brush_presets.json"
            tamper_file.write_text(tamper_file.read_text(encoding="utf-8") + "\n ", encoding="utf-8")
            bad_dir = verify_pack_directory(root / "reg" / inst.pack_id)
            self.assertFalse(bad_dir.ok)
            self.assertTrue(any("mismatch" in e.lower() for e in bad_dir.errors), bad_dir.errors)
            self.assertEqual(reg.query_assets(), [])

    def test_zip_path_traversal_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad_zip = Path(td) / "traversal.atlaspack.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.json", "{}")
            res = verify_pack_archive(bad_zip)
            self.assertFalse(res.ok)


if __name__ == "__main__":
    unittest.main()
