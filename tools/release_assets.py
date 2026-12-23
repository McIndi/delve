# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""List the files a release uploads, and fail if any is missing or wrong.

The release job downloads the build artifacts into dist/<platform>-dist/. This script
validates the exact version and every asset BEFORE a release is created, then names
every file to upload. It never returns a directory.

    python tools/release_assets.py --dist dist --notices THIRD_PARTY_NOTICES.md --version 0.9.6

Expected, per platform (windows, linux), in dist/<platform>-dist/:
  DELVE_v<version>_cpython-<python>_<platform>.zip      full archive
  DELVE_v<version>_<platform>_update.zip                update archive (no Python)
  sbom/delve-<version>-<platform>.cdx.json              SBOM of the full archive
  sbom/delve-<version>-<platform>-update.cdx.json       SBOM of the update archive
plus THIRD_PARTY_NOTICES.md.

Names are matched against the exact version (a full-name match, never a substring).
Each zip must be a readable zip and must hold the SBOM and notices that describe it.
Each SBOM must be CycloneDX 1.6 JSON for this version. --version is required.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

PLATFORMS = ("windows", "linux")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def _components(data: dict) -> set[tuple[str, str]]:
    return {(c.get("name", ""), c.get("version", "")) for c in data.get("components", [])}


def _check_zip(path: Path, version: str, plat: str, update: bool, problems: list[str],
               intended: Path | None = None) -> None:
    """Check one zip. `intended` is the SBOM asset that must describe it: the SBOM inside the zip
    must be valid CycloneDX 1.6 for this version and list the same components and versions."""
    embedded = None
    try:
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            names = set(z.namelist())
            member = f"sbom/delve-{version}-{plat}{'-update' if update else ''}.cdx.json"
            if member in names:
                embedded = z.read(member)
    except zipfile.BadZipFile:
        problems.append(f"not a readable zip: {path}")
        return
    if bad:
        problems.append(f"corrupt member {bad} in {path}")
    sbom = f"sbom/delve-{version}-{plat}{'-update' if update else ''}.cdx.json"
    wanted = [sbom, "THIRD_PARTY_NOTICES.md", "LICENSE"]
    for name in wanted:
        if name not in names:
            problems.append(f"{path.name} does not contain {name}")
    if embedded is not None:
        try:
            data = json.loads(embedded.decode("utf-8"))
        except ValueError as exc:
            problems.append(f"{path.name}: the embedded SBOM is not valid JSON ({exc})")
        else:
            if data.get("bomFormat") != "CycloneDX" or data.get("specVersion") != "1.6":
                problems.append(f"{path.name}: the embedded SBOM is not CycloneDX 1.6")
            elif data.get("metadata", {}).get("component", {}).get("version") != version:
                problems.append(f"{path.name}: the embedded SBOM is for another version")
            if intended is not None and intended.is_file():
                try:
                    want = _components(json.loads(intended.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    want = None  # the asset itself is reported by _check_sbom
                if want is not None:
                    have = _components(data)
                    for name, ver in sorted(have - want):
                        problems.append(f"{path.name}: embedded SBOM lists {name} {ver}, which {intended.name} does not")
                    for name, ver in sorted(want - have):
                        problems.append(f"{path.name}: embedded SBOM lacks {name} {ver}, which {intended.name} lists")
    other = f"sbom/delve-{version}-{plat}{'' if update else '-update'}.cdx.json"
    if other in names:
        problems.append(f"{path.name} contains the wrong archive's SBOM {other}")
    if update and any(n.startswith("python/") for n in names):
        problems.append(f"{path.name} is an update archive but contains python/")
    if not update and not any(n.startswith("python/") for n in names):
        problems.append(f"{path.name} is a full archive but has no python/")


def _check_sbom(path: Path, version: str, problems: list[str]) -> None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"SBOM is not valid JSON: {path} ({exc})")
        return
    if data.get("bomFormat") != "CycloneDX" or data.get("specVersion") != "1.6":
        problems.append(f"{path.name} is not CycloneDX 1.6")
    if data.get("metadata", {}).get("component", {}).get("version") != version:
        problems.append(f"{path.name} is for version {data.get('metadata', {}).get('component', {}).get('version')!r}, not {version!r}")
    if not data.get("components"):
        problems.append(f"{path.name} has no components")


def assets(dist: Path, notices: Path, version: str) -> tuple[list[Path], list[str]]:
    found: list[Path] = []
    problems: list[str] = []
    if not VERSION.fullmatch(version):
        return found, [f"version {version!r} is not MAJOR.MINOR.PATCH"]
    ver = re.escape(version)
    for plat in PLATFORMS:
        folder = dist / f"{plat}-dist"
        patterns = {
            "full zip": (folder, re.compile(rf"DELVE_v{ver}_cpython-[0-9]+\.[0-9]+\.[0-9]+_{plat}\.zip")),
            "update zip": (folder, re.compile(rf"DELVE_v{ver}_{plat}_update\.zip")),
            "SBOM": (folder / "sbom", re.compile(rf"delve-{ver}-{plat}\.cdx\.json")),
            "update SBOM": (folder / "sbom", re.compile(rf"delve-{ver}-{plat}-update\.cdx\.json")),
        }
        for label, (where, rx) in patterns.items():
            files = sorted(p for p in where.glob("*") if p.is_file() and rx.fullmatch(p.name)) if where.is_dir() else []
            if len(files) != 1:
                problems.append(f"{plat}: expected exactly one {label} for version {version} in {where}, found {len(files)}")
                continue
            path = files[0]
            if path.stat().st_size == 0:
                problems.append(f"empty file: {path}")
                continue
            found.append(path)
            if label in ("SBOM", "update SBOM"):
                _check_sbom(path, version, problems)
        for label, update in (("full zip", False), ("update zip", True)):
            zips = [p for p in found if p.parent == folder and p.suffix == ".zip"
                    and (p.name.endswith("_update.zip") == update)]
            sboms = [p for p in found if p.parent == folder / "sbom"
                     and (p.name.endswith("-update.cdx.json") == update)]
            if zips:
                _check_zip(zips[0], version, plat, update, problems, sboms[0] if sboms else None)
        # No stray archives or SBOMs in the folder that a loose glob would pick up.
        known = {p.name for p in found if p.parent in (folder, folder / "sbom")}
        for where in (folder, folder / "sbom"):
            if where.is_dir():
                for extra in sorted(where.glob("*")):
                    if extra.is_file() and extra.name not in known and extra.suffix in (".zip", ".json"):
                        problems.append(f"unexpected file in the release inputs: {extra}")
    if not notices.is_file() or notices.stat().st_size == 0:
        problems.append(f"missing or empty {notices}")
    else:
        found.append(notices)
    return found, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--notices", type=Path, default=Path("THIRD_PARTY_NOTICES.md"))
    parser.add_argument("--version", required=True, help="exact release version, for example 0.9.6")
    args = parser.parse_args(argv)
    found, problems = assets(args.dist, args.notices, args.version)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    for path in found:
        print(path.as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
