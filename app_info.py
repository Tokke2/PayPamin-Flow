"""Central product information for PayPamin Flow."""
import hashlib
from collections.abc import Mapping
from pathlib import PurePosixPath

APP_NAME = "PayPamin Flow"
APP_SLUG = "paypamin-flow"
APP_ID = "se.paypamin.flow"
APP_VERSION = "0.7.55"
APP_AUTHOR = "PayPamin Flow"
COPYRIGHT_YEAR = "2026"
APP_COPYRIGHT = f"Copyright © {COPYRIGHT_YEAR} {APP_AUTHOR}"
APP_DESCRIPTION = "Local invoice and payment reminder app"
APP_DESCRIPTION_SV = "Lokal app för fakturor och betalningspåminnelser"
APP_REPOSITORY = "Tokke2/PayPamin-Flow"
APP_RELEASES_URL = f"https://github.com/{APP_REPOSITORY}/releases"
APP_LATEST_RELEASE_API = f"https://api.github.com/repos/{APP_REPOSITORY}/releases/latest"
# The release *is* the source code at the tag: GitHub generates the archive
# itself, so nothing has to be uploaded and the two can never disagree. The
# tag is moved to the branch's newest commit, which makes the archive the
# newest code.
APP_SOURCE_ARCHIVE_URL = f"https://github.com/{APP_REPOSITORY}/archive/refs/tags/{{tag}}.zip"
APP_TAG_REF_API = f"https://api.github.com/repos/{APP_REPOSITORY}/git/ref/tags/{{tag}}"
APP_GIT_TAG_API = f"https://api.github.com/repos/{APP_REPOSITORY}/git/tags/{{sha}}"
MINIMIZED_START_ARG = "--minimized"
PYTHON_RELEASE_ASSET = "PayPamin-Flow-Python.zip"
PYTHON_RELEASE_MANIFEST = "PayPamin-Flow-Python.manifest.json"
# Every desktop platform uses the same Python-only release package.
RELEASE_ASSET_NAMES = {
    platform: PYTHON_RELEASE_ASSET for platform in ("windows", "macos", "linux", "python")
}
PYTHON_PACKAGE_REQUIRED_FILES = (
    "activity_log.py",
    "accessibility.py",
    "app_backup.py",
    "app_info.py",
    "appearance.py",
    "autostart.py",
    "bankdays.py",
    "build_info.py",
    "cache_cleaner.py",
    "console_free.py",
    "company_profiles.py",
    "company_logo.py",
    "currency.py",
    "donations.py",
    "customer_contacts.py",
    "error_log.py",
    "fee_rules.py",
    "i18n.py",
    "import_watcher.py",
    "invoice_export.py",
    "invoice_parser.py",
    "invoice_attachments.py",
    "invoice_trash.py",
    "learning.py",
    "ledger_export.py",
    "ledger_import.py",
    "logo_matching.py",
    "mail_compose.py",
    "payment_watch.py",
    "payment_import.py",
    "payment_matching.py",
    "payment_suggestions.py",
    "payment_regions.py",
    "region_fields.py",
    "payment_register.py",
    "payment_file_rules.py",
    "payment_match_ui.py",
    "payment_templates.py",
    "payment_base_templates.py",
    "payment_template_ui.py",
    "paypamin_flow.py",
    "paypamin_flow_launcher.py",
    "paypamin_flow.pyw",
    "python_maintenance.py",
    "qr_code.py",
    "reminder_archive.py",
    "reminder_journal.py",
    "single_instance.py",
    "supplier_matching.py",
    "tray.py",
    "ui_icons.py",
    "update_checker.py",
    "update_installer.py",
    "update_state.py",
    "requirements.txt",
    # The terms of use travel inside the package, not as a web page.
    "LICENSE",
    "NOTICE",
    # One start file per platform, all shipped and all required.
    "start_paypamin_flow.command",
    "start_paypamin_flow.sh",
    "start_paypamin_flow.vbs",
    "assets/paypamin_flow.png",
    "assets/paypamin_flow.ico",
    "assets/paypamin_flow.icns",
    "assets/paypamin_flow_16.png",
    "assets/paypamin_flow_32.png",
    "assets/paypamin_flow_48.png",
    "assets/paypamin_flow_256.png",
    "assets/paypamin_flow_512.png",
    "assets/paypamin_logo.png",
    "assets/paypamin_logo_1024.png",
    "assets/paypamin_logo_2048.png",
    "assets/paypamin_logo.svg",
    "assets/paypamin_logo_dark.png",
    "assets/paypamin_logo_dark_1024.png",
    "assets/paypamin_logo_dark_2048.png",
    "assets/paypamin_logo_dark.svg",
    "assets/paypamin_flow_small.svg",
    "assets/paypamin_flow_tiny.svg",
    "assets/print/paypamin_logo_print.svg",
    "assets/print/paypamin_logo_print_mono.svg",
    "assets/print/paypamin_logo_print.pdf",
    "assets/print/paypamin_logo_print_mono.pdf",
    "assets/print/paypamin_logo_print.png",
    "assets/print/paypamin_logo_print_mono.png",
    "assets/print/README.txt",
)
SUPPORTED_PLATFORMS = "Windows · macOS · Linux"


def fingerprint_package_files(file_hashes: Mapping[str, str]) -> str:
    """Fingerprint every shipped filename and content hash deterministically.

    ``build_info.py`` is excluded by the caller because it contains this
    fingerprint and the release identity itself.
    """
    digest = hashlib.sha256()
    for name in sorted(file_hashes):
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(file_hashes[name]))
    return digest.hexdigest()


def is_python_package_file(filename: str) -> bool:
    """Return whether a path is an application-owned file allowed in updates."""
    # CI writes this transient report before packaging; it is not app content.
    if filename in {"test-results.txt", "release-body.md"}:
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
        # The licence and the copyright notice have no file extension and must
        # travel with every copy, so they are allowed by their exact names.
        if filename in {"LICENSE", "NOTICE"}:
            return True
        # .command is the double-clickable start file on macOS. A Windows .bat
        # is deliberately not accepted: start_paypamin_flow.vbs is the one
        # Windows start file, and no separate installer script is shipped.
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
