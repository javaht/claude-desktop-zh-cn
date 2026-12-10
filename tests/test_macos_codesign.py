"""Tests for macOS ad-hoc codesign entitlement sanitization (issue #270)."""
import importlib.util
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("patcher", ROOT / "scripts/patch_claude_zh_cn.py")
patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patcher)


CLAUDE_18_57950_ENTITLEMENTS = {
    "com.apple.application-identifier": "Q6L2SF6YDW.com.anthropic.claudefordesktop",
    "com.apple.developer.associated-domains": ["webcredentials:claude.ai"],
    "com.apple.developer.team-identifier": "Q6L2SF6YDW",
    "com.apple.security.automation.apple-events": True,
    "com.apple.security.cs.allow-jit": True,
    "com.apple.security.device.audio-input": True,
    "com.apple.security.device.bluetooth": True,
    "com.apple.security.device.camera": True,
    "com.apple.security.device.print": True,
    "com.apple.security.device.usb": True,
    "com.apple.security.personal-information.location": True,
    "com.apple.security.personal-information.photos-library": True,
    "com.apple.security.virtualization": True,
    "keychain-access-groups": [
        "Q6L2SF6YDW.com.anthropic.claude.webauthn",
        "Q6L2SF6YDW.com.anthropic.claude.hwkey",
    ],
}


class MacOSCodesignTests(unittest.TestCase):
    def test_sanitize_strips_associated_domains_and_restricted_keys(self):
        entitlements = dict(CLAUDE_18_57950_ENTITLEMENTS)
        entitlements["com.apple.developer.usernotifications.time-sensitive"] = True
        entitlements["com.apple.private.security.storage.AppData"] = True
        entitlements["aps-environment"] = "production"

        cleaned = patcher.sanitize_entitlements_for_adhoc(entitlements)

        for key in (
            "com.apple.application-identifier",
            "com.apple.developer.associated-domains",
            "com.apple.developer.team-identifier",
            "com.apple.developer.usernotifications.time-sensitive",
            "com.apple.private.security.storage.AppData",
            "aps-environment",
            "keychain-access-groups",
        ):
            self.assertNotIn(key, cleaned)

        for key in (
            "com.apple.security.automation.apple-events",
            "com.apple.security.cs.allow-jit",
            "com.apple.security.device.audio-input",
            "com.apple.security.device.bluetooth",
            "com.apple.security.device.camera",
            "com.apple.security.device.print",
            "com.apple.security.device.usb",
            "com.apple.security.personal-information.location",
            "com.apple.security.personal-information.photos-library",
            "com.apple.security.virtualization",
        ):
            self.assertIs(cleaned[key], True)

        self.assertIs(cleaned["com.apple.security.cs.disable-library-validation"], True)

    def test_sanitize_empty_entitlements_stays_empty(self):
        self.assertEqual(patcher.sanitize_entitlements_for_adhoc({}), {})

    def test_load_provisioning_profile_entitlement_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Claude.app"
            self.assertEqual(patcher.load_provisioning_profile_entitlement_keys(app), frozenset())

            profile_path = app / "Contents/embedded.provisionprofile"
            profile_path.parent.mkdir(parents=True, exist_ok=True)
            plist_bytes = plistlib.dumps(
                {
                    "Name": "Claude - Developer ID",
                    "Entitlements": {
                        "com.apple.developer.associated-domains": "*",
                        "com.apple.application-identifier": "Q6L2SF6YDW.com.anthropic.claudefordesktop",
                        "keychain-access-groups": ["Q6L2SF6YDW.*"],
                        "com.apple.developer.team-identifier": "Q6L2SF6YDW",
                    },
                },
                fmt=plistlib.FMT_XML,
            )
            profile_path.write_bytes(b"\x30\x82\x01\x00DER_HEADER" + plist_bytes + b"\x00TRAILER")

            keys = patcher.load_provisioning_profile_entitlement_keys(app)
            self.assertEqual(
                keys,
                frozenset(
                    {
                        "com.apple.developer.associated-domains",
                        "com.apple.application-identifier",
                        "keychain-access-groups",
                        "com.apple.developer.team-identifier",
                    }
                ),
            )

    def test_sanitize_strips_extra_profile_keys(self):
        entitlements = {
            "com.apple.security.virtualization": True,
            "com.example.custom-provisioned-key": True,
        }
        cleaned = patcher.sanitize_entitlements_for_adhoc(
            entitlements,
            extra_restricted_keys=frozenset({"com.example.custom-provisioned-key"}),
        )
        self.assertNotIn("com.example.custom-provisioned-key", cleaned)
        self.assertIs(cleaned["com.apple.security.virtualization"], True)

    def test_sign_path_writes_sanitized_entitlements_plist(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target = tmp_path / "Claude"
            target.write_bytes(b"binary")
            ent_dir = tmp_path / "ents"
            ent_dir.mkdir()
            captured_cmds = []

            def fake_run(cmd, check=False):
                captured_cmds.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with patch.object(patcher, "load_entitlements", return_value=dict(CLAUDE_18_57950_ENTITLEMENTS)), \
                 patch.object(patcher, "run", side_effect=fake_run):
                patcher.sign_path(
                    target,
                    ent_dir,
                    restricted_entitlement_keys=frozenset({"com.apple.developer.associated-domains"}),
                )

            self.assertEqual(len(captured_cmds), 1)
            cmd = captured_cmds[0]
            self.assertIn("--entitlements", cmd)
            ent_file = Path(cmd[cmd.index("--entitlements") + 1])
            written = plistlib.loads(ent_file.read_bytes())
            self.assertNotIn("com.apple.developer.associated-domains", written)
            self.assertNotIn("com.apple.application-identifier", written)
            self.assertNotIn("com.apple.developer.team-identifier", written)
            self.assertNotIn("keychain-access-groups", written)
            self.assertIs(written["com.apple.security.virtualization"], True)
            self.assertIs(written["com.apple.security.cs.disable-library-validation"], True)

    def test_verify_rejects_remaining_restricted_entitlements(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Claude.app"
            (app / "Contents").mkdir(parents=True)
            ok_proc = subprocess.CompletedProcess(["codesign"], 0, stdout="", stderr="")

            with patch.object(patcher, "read_frontend_entry", return_value='{"Hello":"你好"}'.encode("utf-8")), \
                 patch.object(patcher, "verify_electron_asar_integrity"), \
                 patch.object(patcher, "run", return_value=ok_proc), \
                 patch.object(patcher, "read_entitlements", return_value="com.apple.security.virtualization"), \
                 patch.object(patcher, "load_entitlements", return_value={"com.apple.developer.associated-domains": ["webcredentials:claude.ai"]}), \
                 patch.object(patcher, "load_provisioning_profile_entitlement_keys", return_value=frozenset()):
                with self.assertRaises(SystemExit) as ctx:
                    patcher.verify(app, "zh-CN")
                self.assertIn("com.apple.developer.associated-domains", str(ctx.exception))

    @unittest.skipUnless(sys.platform == "darwin", "requires macOS codesign")
    def test_mac_adhoc_resigned_binary_launches(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_path = tmp_path / "claude-test"
            shutil.copy("/usr/bin/true", bin_path)

            ent_dir = tmp_path / "ents"
            ent_dir.mkdir()
            seed_plist = tmp_path / "seed.plist"
            seed_plist.write_bytes(plistlib.dumps(CLAUDE_18_57950_ENTITLEMENTS, fmt=plistlib.FMT_XML))

            subprocess.run(
                [
                    "codesign",
                    "--force",
                    "--sign",
                    "-",
                    "--timestamp=none",
                    "--options",
                    "runtime",
                    "--entitlements",
                    str(seed_plist),
                    str(bin_path),
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            patcher.sign_path(
                bin_path,
                ent_dir,
                restricted_entitlement_keys=frozenset(
                    {
                        "com.apple.developer.associated-domains",
                        "com.apple.application-identifier",
                        "com.apple.developer.team-identifier",
                        "keychain-access-groups",
                    }
                ),
            )

            verify_proc = subprocess.run(
                ["codesign", "--verify", "--strict", str(bin_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertEqual(verify_proc.returncode, 0, verify_proc.stderr)

            final_entitlements = patcher.load_entitlements(bin_path)
            self.assertEqual(patcher.find_restricted_entitlement_keys(final_entitlements), [])
            self.assertIs(final_entitlements.get("com.apple.security.virtualization"), True)

            launch_proc = subprocess.run([str(bin_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(launch_proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
