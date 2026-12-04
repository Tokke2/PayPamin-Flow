import hashlib
import importlib.util
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from app_info import (
    APP_VERSION,
    PYTHON_PACKAGE_REQUIRED_FILES,
    PYTHON_RELEASE_ASSET,
    PYTHON_RELEASE_MANIFEST,
    RELEASE_ASSET_NAMES,
    fingerprint_package_files,
    is_python_package_file,
)
from update_checker import ReleaseInfo
from update_installer import _extract_source_tree, _validate_package_build
from ui_icons import ICON_NAMES


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("paypamin_release_packaging", ROOT / "packaging" / "package_release.py")
packaging = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(packaging)


class ReleasePackagingTests(unittest.TestCase):
    def test_symlinks_cannot_leak_external_files_into_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            external = Path(tmp) / "private.py"
            external.write_text("private data", encoding="utf-8")
            link = source / "leak.py"
            try:
                link.symlink_to(external)
            except OSError as exc:
                self.skipTest(f"Symbolic links are unavailable: {exc}")
            with self.assertRaises(ValueError):
                packaging.package_files(source)

    def test_licence_and_notice_ship_with_every_package(self):
        """The terms of use must travel with the app, not live on a web page."""
        for name in ("LICENSE", "NOTICE"):
            self.assertIn(name, PYTHON_PACKAGE_REQUIRED_FILES)
            self.assertTrue(is_python_package_file(name), name)

    def test_licence_allows_free_private_and_commercial_use(self):
        licence = " ".join((ROOT / "LICENSE").read_text(encoding="utf-8").split())
        self.assertIn("gratis, både privat och i kommersiell verksamhet", licence)
        self.assertIn("Du får inte ändra", licence)
        self.assertIn("utan skriftligt tillstånd", licence)
        self.assertIn("free of charge, both privately and commercially", licence)
        self.assertIn("Rickard Längkvist", licence)

    def test_all_platforms_use_one_python_package(self):
        self.assertEqual(set(RELEASE_ASSET_NAMES.values()), {PYTHON_RELEASE_ASSET})
        self.assertEqual(PYTHON_RELEASE_ASSET, "PayPamin-Flow-Python.zip")

    def test_official_release_stamp_contains_id_commit_and_file_fingerprint(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory)
            commit = "a" * 40
            fingerprint = "b" * 64
            build_info = packaging.stamp_release_build(source, "424038701", commit, fingerprint)
            self.assertEqual(
                build_info.read_text(encoding="utf-8"),
                '"""Official release identity for same-version commit and file checks."""\n\n'
                'APP_RELEASE_ID = "424038701"\n'
                f'APP_RELEASE_COMMIT = "{commit}"\n'
                f'APP_PACKAGE_FINGERPRINT = "{fingerprint}"\n',
            )
            for invalid in ("main", "arena/cae09411-paypamin-flow", "0", "12x"):
                with self.assertRaises(ValueError):
                    packaging.stamp_release_build(source, invalid, commit, fingerprint)
            with self.assertRaises(ValueError):
                packaging.stamp_release_build(source, "424038701", "main", fingerprint)
            with self.assertRaises(ValueError):
                packaging.stamp_release_build(source, "424038701", commit, "not-a-hash")

    def test_official_package_embeds_matching_commit_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "source"
            output = root / "output"
            source.mkdir()
            for path in packaging.package_files(ROOT):
                relative = path.relative_to(ROOT)
                (source / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, source / relative)
            (source / "test-results.txt").write_text("transient CI test output", encoding="utf-8")
            (source / "release-body.md").write_text("transient CI release page", encoding="utf-8")
            commit = "c" * 40
            asset, _, manifest_path = packaging.build_python_package(
                source, output, release_id="424038701", release_commit=commit
            )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            with zipfile.ZipFile(asset) as archive:
                names = set(archive.namelist())
                build_info = archive.read("build_info.py").decode("utf-8")
            self.assertNotIn("release-body.md", names)
            self.assertNotIn("release-body.md", manifest["files"])
            self.assertFalse(is_python_package_file("release-body.md"))
            self.assertNotIn("test-results.txt", names)
            self.assertNotIn("test-results.txt", manifest["files"])
            self.assertFalse(is_python_package_file("test-results.txt"))
            self.assertIn('APP_RELEASE_ID = "424038701"', build_info)
            self.assertIn(f'APP_RELEASE_COMMIT = "{commit}"', build_info)
            self.assertIn(f'APP_PACKAGE_FINGERPRINT = "{manifest["package_fingerprint"]}"', build_info)
            self.assertEqual(manifest["commit"], commit)
            validated = output / "validated"
            _extract_source_tree(asset, validated, "", APP_VERSION)
            _validate_package_build(validated, ReleaseInfo(
                APP_VERSION,
                f"v{APP_VERSION}",
                "https://github.com/Tokke2/PayPamin-Flow/releases/tag/v0.6.0",
                release_id="424038701",
                release_commit=commit,
                package_fingerprint=manifest["package_fingerprint"],
            ))

    def test_package_contains_python_sources_icons_and_no_native_binaries(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory)
            asset, checksum, manifest_path = packaging.build_python_package(ROOT, output)
            self.assertEqual(asset.name, PYTHON_RELEASE_ASSET)
            self.assertEqual(checksum.name, PYTHON_RELEASE_ASSET + ".sha256")
            self.assertEqual(manifest_path.name, PYTHON_RELEASE_MANIFEST)
            digest = hashlib.sha256(asset.read_bytes()).hexdigest()
            self.assertEqual(checksum.read_text(encoding="ascii"), f"{digest}  {PYTHON_RELEASE_ASSET}\n")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["format"], 1)
            self.assertEqual(manifest["version"], APP_VERSION)
            self.assertEqual(manifest["release_id"], "")
            self.assertEqual(manifest["commit"], "")
            self.assertNotIn("build_info.py", manifest["files"])
            self.assertEqual(manifest["package_fingerprint"], fingerprint_package_files(manifest["files"]))
            for name, expected_hash in manifest["files"].items():
                self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), expected_hash)
            with zipfile.ZipFile(asset) as archive:
                names = set(archive.namelist())
                self.assertTrue(set(PYTHON_PACKAGE_REQUIRED_FILES).issubset(names))
                self.assertIn("paypamin_flow.py", names)
                self.assertIn("paypamin_flow_launcher.py", names)
                self.assertIn("paypamin_flow.pyw", names)
                self.assertIn("app_backup.py", names)
                self.assertIn("activity_log.py", names)
                self.assertIn("log_archive.py", names)
                self.assertIn("build_info.py", names)
                self.assertIn("tray.py", names)
                self.assertIn("reminder_journal.py", names)
                self.assertIn("supplier_matching.py", names)
                self.assertIn("logo_matching.py", names)
                self.assertIn("ui_icons.py", names)
                self.assertIn("assets/paypamin_flow.ico", names)
                self.assertIn("assets/paypamin_flow.icns", names)
                self.assertIn("LICENSE", names)
                self.assertIn("NOTICE", names)
                self.assertIn("LICENSE", manifest["files"])
                self.assertIn("assets/paypamin_logo.png", names)
                self.assertIn("assets/paypamin_logo.svg", names)
                # Print files travel inside the package; nothing is a separate download.
                for print_name in (
                    "assets/print/paypamin_logo_print.svg",
                    "assets/print/paypamin_logo_print_mono.svg",
                    "assets/print/paypamin_logo_print.pdf",
                    "assets/print/paypamin_logo_print_mono.pdf",
                    "assets/print/paypamin_logo_print.png",
                    "assets/print/paypamin_logo_print_mono.png",
                    "assets/print/README.txt",
                ):
                    self.assertIn(print_name, names)
                    self.assertIn(print_name, manifest["files"])
                self.assertEqual(
                    sorted(name for name in names if name.startswith("assets/print/")),
                    sorted(name for name in PYTHON_PACKAGE_REQUIRED_FILES if name.startswith("assets/print/")),
                )
                for icon_name in ICON_NAMES:
                    self.assertIn(f"assets/icons/{icon_name}.png", names)
                    self.assertIn(f"assets/icons/{icon_name}_light.png", names)
                self.assertTrue(all(is_python_package_file(name) for name in names))
                self.assertFalse(any(name.lower().endswith((".exe", ".dll", ".so", ".dylib", ".spec")) for name in names))
                self.assertFalse(any(name.startswith(("tests/", ".git/", "import/", "export/", "svg/")) for name in names))
                # One start file per platform is shipped, so every archive can
                # be started by double-click on the platform it belongs to.
                self.assertIn("start_paypamin_flow.command", names)
                self.assertIn("start_paypamin_flow.sh", names)
                self.assertIn("start_paypamin_flow.vbs", names)
                self.assertFalse(any(name.lower().endswith((".bat", ".cmd")) for name in names))
                self.assertNotIn("paypaminn_flow.py", names)
                self.assertNotIn("paypaminn_flow.pyw", names)
            validated = output / "validated"
            _extract_source_tree(asset, validated, "", APP_VERSION)
            self.assertTrue((validated / "paypamin_flow.py").is_file())
            self.assertTrue((validated / "activity_log.py").is_file())
            self.assertTrue((validated / "log_archive.py").is_file())
            self.assertTrue((validated / "tray.py").is_file())
            self.assertTrue((validated / "supplier_matching.py").is_file())
            self.assertTrue((validated / "logo_matching.py").is_file())
            self.assertTrue((validated / "ui_icons.py").is_file())
            self.assertTrue((validated / "assets" / "paypamin_logo.png").is_file())
            self.assertTrue((validated / "assets" / "icons" / "save_light.png").is_file())
            self.assertTrue((validated / "assets" / "icons" / "save_light_4x.png").is_file())

    def test_built_package_is_accepted_by_installed_0_6_0_b2f6ac48f496_rules(self):
        """Existing 0.6.0 installs (b2f6ac48f496) only allow <=3-part asset paths."""
        from pathlib import PurePosixPath

        def legacy_is_python_package_file(filename: str) -> bool:
            if filename == "test-results.txt":
                return False
            path = PurePosixPath(filename)
            if (
                not filename
                or filename.endswith("/")
                or "\\" in filename
                or path.is_absolute()
                or ".." in path.parts
                or any(not part or part == "." or part.startswith(".") for part in path.parts)
            ):
                return False
            if len(path.parts) == 1:
                if filename in {"LICENSE", "NOTICE"}:
                    return True
                return path.suffix.lower() in {".py", ".pyw", ".txt", ".md", ".vbs", ".sh", ".command"}
            if len(path.parts) == 2 and path.parts[0] == "assets":
                return path.suffix.lower() in {".png", ".svg", ".ico", ".icns"}
            if len(path.parts) == 3 and path.parts[:2] in (("assets", "icons"), ("assets", "print")):
                return path.suffix.lower() in {".png", ".pdf", ".svg", ".txt"}
            if len(path.parts) == 2 and path.parts[0] == "packaging":
                return filename in {
                    "packaging/install_linux.sh",
                    "packaging/paypamin-flow.desktop",
                }
            return False

        with tempfile.TemporaryDirectory() as folder:
            source_copy = Path(folder) / "src"
            shutil.copytree(
                ROOT,
                source_copy,
                ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache"),
            )
            output = Path(folder) / "dist"
            asset, checksum, _manifest = packaging.build_python_package(
                source_copy,
                output,
                release_id="444043893",
                release_commit="8" * 40,
            )
            self.assertTrue(asset.is_file())
            self.assertTrue(checksum.is_file())
            with zipfile.ZipFile(asset) as archive:
                infos = [info for info in archive.infolist() if not info.is_dir()]
                self.assertLessEqual(len(infos), 500)
                disallowed = [info.filename for info in infos if not legacy_is_python_package_file(info.filename)]
                self.assertEqual(disallowed, [], f"b2f6ac48f496 would reject: {disallowed}")


if __name__ == "__main__":
    unittest.main()
