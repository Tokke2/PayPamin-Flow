#!/usr/bin/env python3
"""Refresh concise release notes and identify matching source/package artifacts.

The managed metadata block is replaced idempotently; handwritten notes outside
it are preserved. New releases get only this version's notes, not accumulated
claims from all previous releases.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

OPENING = "<!-- release -->"
CLOSING = "<!-- /release -->"


def package_block(commit: str, tag: str = "", built: str | None = None) -> str:
    """Build the block that describes the source archive on the release page."""
    short = str(commit or "").strip()[:7]
    built = built or datetime.now(timezone.utc).date().isoformat()
    lines = [OPENING, "**Releasen är källkoden på taggen.**", ""]
    lines.append(f"- Uppdaterad: {built}")
    if short:
        lines.append(f"- Commit: `{short}`")
    if tag:
        lines.append(f"- Tag: `{tag}`")
    lines.append(
        "- Uppdatera direkt inifrån PayPamin Flow (**Hjälp → Sök efter uppdateringar**), "
        "eller ladda ner `PayPamin-Flow-Python.zip` respektive **Source code (zip)** nedan."
    )
    lines.append(CLOSING)
    return "\n".join(lines)


def replace_block(body: str, block: str) -> str:
    """Swap the delimited block, or put one first when there is none yet.

    A description written before this existed has no markers, so the block is
    placed at the top and the original text follows unchanged. Text that holds
    only one of the markers is treated as if it had none: guessing which half
    to keep would silently delete someone's notes.
    """
    body = body or ""
    if OPENING in body and CLOSING in body:
        head, rest = body.split(OPENING, 1)
        tail = rest.split(CLOSING, 1)[1]
        return f"{head}{block}{tail}"
    return f"{block}\n\n{body}".rstrip() + "\n"


DEFAULT_NOTES = """## PayPamin Flow {version}

### Nytt i denna version
- **Självläkande JSON-spegeljournal**: Vid trasig JSON-syntax eller teckenkodning sparas originalfilen innan spegeln byggs om från en integritetskontrollerad SQLite-databas. Skadad databas, okända format och importfiler repareras inte automatiskt. Historik som bara fanns i den skadade spegeln kan kräva manuell återvinning.
- **Verifierat komplett uppdateringspaket**: Publicerar programpaket, SHA-256 och fillista. Releasekontrollen jämför varje programfil i paketet med källkodsarkivet från den testade commiten, inklusive byggidentiteten.
- **Stabilare fellogg**: Åtgärdade fel återkommer inte efter 30 dagar bara för att samma incident ligger kvar i källoggen. Nya incidenter visas fortfarande.
- **Säkrare uppdateringsstädning**: Tar inte längre bort godtyckliga .bak-filer ur installationsmappen. Uppdaterarens egna kvitterade temporära säkerhetskopior städas som tidigare.

### Ladda ned och uppdatera
- **PayPamin-Flow-Python.zip**: Alla programfiler, startfiler för Windows/macOS/Linux, ikoner och resurser. Befintlig Python och beroenden krävs; ingen ny Python installeras i smyg.
- **PayPamin-Flow-Python.zip.sha256**: Kontrollsumma för ZIP-filen.
- **PayPamin-Flow-Python.manifest.json**: Fillista, SHA-256 per programfil och byggidentitet.
- **Source code (zip/tar.gz)**: Hela versionsmärkta Git-källan, inklusive tester och dokumentation.

Uppdatera i appen via **Hjälp → Sök efter uppdateringar**. Fakturor, betalningar,
original-PDF:er och historiska påminnelsebelopp ändras inte av denna uppdatering.
Kontrollsummor upptäcker filskillnader; de är inte en oberoende digital signatur.
Äldre versionsnyheter finns i CHANGELOG.md i källkodsarkivet.
"""


def describe_release(
    *,
    tag: str,
    repository: str,
    commit: str = "",
    built: str | None = None,
) -> str:
    """Read the release body from GitHub and return the rewritten description."""
    result = subprocess.run(
        ["gh", "api", f"repos/{repository}/releases/tags/{tag}", "--jq", ".body // \"\""],
        check=False, capture_output=True, text=True,
    )
    version = str(tag or "").lstrip("v") or "0.7.0"
    body = result.stdout if result.returncode == 0 and result.stdout.strip() else DEFAULT_NOTES.format(version=version)
    return replace_block(body, package_block(commit, tag, built))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--commit", default="")
    parser.add_argument("--built", help="Date the tag moved (default: today, UTC)")
    parser.add_argument("--output", type=Path, help="Write the description here instead of stdout")
    arguments = parser.parse_args(argv)
    description = describe_release(
        tag=arguments.tag,
        repository=arguments.repository,
        commit=arguments.commit,
        built=arguments.built,
    )
    if arguments.output:
        arguments.output.write_text(description, encoding="utf-8")
    else:
        json.dump({"body": description}, sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
