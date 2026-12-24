# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Build the Delve SBOM and THIRD_PARTY_NOTICES.md.

Standard library only. Uses two pinned tools, installed by the caller:

* cyclonedx-py (tools/requirements-sbom.txt), for the Python environment
* @cyclonedx/cyclonedx-npm (tools/sbom-npm/package-lock.json), for package-lock.json

Commands

    python tools/sbom.py build --python <python.exe> --cyclonedx-py <exe> --out <file>
        [--platform windows|linux] [--no-runtime] [--without NAME]
        Run both tools, add sbom/vendored.cdx.json, write one CycloneDX 1.6
        JSON file.

    python tools/sbom.py notices --sbom <file> [--sbom <file> ...] --write
        Write THIRD_PARTY_NOTICES.md from one or more SBOMs (union).

    python tools/sbom.py notices --sbom <file> --check [--platform windows|linux]
        Compare this platform's real SBOM with the notices rows marked "any"
        or this platform. They must be equal both ways. Rows marked
        "windows" must match the sys_platform == "win32" lines of
        requirements.lock.txt.

See docs/licences-and-sbom.md.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
SPEC = "1.6"
INSTALLER_TOOLS = {"pip", "setuptools", "wheel"}
LICENCE_TEXTS = [
    ("TCL.txt", "TCL licence (Tcl/Tk, Tix in the bundled Python)"),
    ("BlueOak-1.0.0.txt", "Blue Oak Model License 1.0.0 (graceful-fs, build-time only)"),
    ("LGPL-2.1.txt", "GNU LGPL 2.1 (libkeyutils and libcrypt in psycopg2-binary, Linux)"),
    ("LGPL-3.0.txt", "GNU LGPL 3.0 (psycopg2)"),
    ("psycopg2-LICENSE.txt", "psycopg2 licence notice and OpenSSL exception"),
    ("requests-NOTICE.txt", "requests 2.34.2 NOTICE (Apache-2.0)"),
    ("bzip2.txt", "bzip2 licence (bundled Python runtime)"),
    ("sqlite.txt", "SQLite public domain statement (bundled Python runtime)"),
    ("ncurses.txt", "ncurses licence (bundled Python runtime, Linux)"),
    ("freetype.txt", "FreeType Project License, FTL (bundled Python runtime, Linux)"),
    ("fontconfig.txt", "fontconfig licence (bundled Python runtime, Linux)"),
    ("libX11.txt", "libX11 licence (bundled Python runtime, Linux)"),
    ("libXau.txt", "libXau licence (bundled Python runtime, Linux)"),
    ("libXft.txt", "libXft licence (bundled Python runtime, Linux)"),
    ("libXrender.txt", "libXrender licence (bundled Python runtime, Linux)"),
    ("libxcb.txt", "libxcb licence (bundled Python runtime, Linux)"),
    ("libtommath.txt", "libtommath, Unlicense (bundled Tcl, Windows)"),
    ("cyrus-sasl.txt", "Cyrus SASL licence (libsasl2 in psycopg2-binary, Linux)"),
    ("libselinux.txt", "libselinux public domain statement (psycopg2-binary, Linux)"),
]


# Which component makes a licence text relevant. A text is printed only when one of them is in the SBOM.
TEXT_COMPONENTS = {
    "TCL.txt": ("tcl-tk",),
    "BlueOak-1.0.0.txt": ("graceful-fs",),
    "LGPL-2.1.txt": ("psycopg2-binary",),
    "LGPL-3.0.txt": ("psycopg2-binary",),
    "psycopg2-LICENSE.txt": ("psycopg2-binary",),
    "requests-NOTICE.txt": ("requests",),
    "bzip2.txt": ("bzip2",),
    "sqlite.txt": ("sqlite",),
    "ncurses.txt": ("ncurses",),
    "freetype.txt": ("freetype",),
    "fontconfig.txt": ("fontconfig",),
    "libX11.txt": ("libx11",),
    "libXau.txt": ("libxau",),
    "libXft.txt": ("libxft",),
    "libXrender.txt": ("libxrender",),
    "libxcb.txt": ("libxcb",),
    "libtommath.txt": ("libtommath",),
    "cyrus-sasl.txt": ("psycopg2-binary",),
    "libselinux.txt": ("psycopg2-binary",),
}


def delve_version() -> str:
    text = (ROOT / "delve" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else "unknown"


RUN_TIMEOUT = 1800  # seconds a tool may run before the build stops


def _run(cmd: list[str], timeout: int = RUN_TIMEOUT, **kw) -> None:
    """Run a tool from an argument list (no shell). Stop with a short message on failure or timeout."""
    print("+", " ".join(str(c) for c in cmd), flush=True)
    name = Path(str(cmd[0])).name
    try:
        subprocess.run([str(c) for c in cmd], check=True, timeout=timeout, **kw)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"{name} timed out after {timeout} seconds")
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"{name} failed with exit code {exc.returncode}")
    except OSError as exc:
        raise SystemExit(f"{name} could not start: {exc.strerror or type(exc).__name__}")


def build(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    platform = args.platform or current_platform()
    parts: list[dict] = []
    tmp = out.parent / (out.stem + ".parts")
    tmp.mkdir(exist_ok=True)
    py_part = tmp / "python.cdx.json"
    npm_part = tmp / "npm.cdx.json"

    if not args.no_runtime:
        if not args.python or not args.cyclonedx_py:
            print("build needs --python and --cyclonedx-py (or --no-runtime)", file=sys.stderr)
            return 2
        _run([
            args.cyclonedx_py, "environment", "--sv", SPEC, "--of", "JSON",
            "--output-reproducible", "-o", py_part, Path(args.python).resolve(),
        ])
        parts.append(json.loads(py_part.read_text(encoding="utf-8")))
    npm_bin = ROOT / "tools" / "sbom-npm" / "node_modules" / ".bin" / (
        "cyclonedx-npm.cmd" if sys.platform == "win32" else "cyclonedx-npm"
    )
    _run([
        npm_bin, "--package-lock-only", "--omit", "dev", "--spec-version", SPEC,
        "--output-format", "JSON", "--output-reproducible",
        "--output-file", npm_part, "package.json",
    ], cwd=ROOT)
    parts.append(json.loads(npm_part.read_text(encoding="utf-8")))
    parts.append(json.loads((ROOT / "sbom" / "vendored.cdx.json").read_text(encoding="utf-8")))

    merged = merge(parts, platform=platform, no_runtime=args.no_runtime, without=args.without or [])
    out.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    for p in (py_part, npm_part):
        p.unlink(missing_ok=True)
    tmp.rmdir()
    print(f"wrote {out}: {len(merged['components'])} components ({platform}{', no runtime' if args.no_runtime else ''})")
    return 0


def prop(comp: dict, name: str, default: str = "") -> str:
    for item in comp.get("properties", []):
        if item.get("name") == name:
            return item.get("value", default)
    return default


def component_platform(comp: dict, lock: dict[str, str]) -> str:
    """Which platform archive lists this component: "any", "windows" or "linux".

    Python packages: "windows" when requirements.lock.txt marks them sys_platform == "win32", else "any".
    Vendored entries: their delve:platform property. npm packages: "any".
    """
    kind = kind_of(comp)
    if kind == "python":
        return lock.get(re.sub(r"[-_.]+", "-", comp["name"]).lower(), "any")
    if kind == "vendored":
        return prop(comp, "delve:platform", "any")
    return "any"


def merge(parts: list[dict], platform: str | None = None, no_runtime: bool = False, without: list[str] | None = None,
          lock_path: Path | None = None) -> dict:
    """Join component lists, unique by bom-ref, for one platform archive.

    Keeps a component only if it belongs in that archive: Python packages the lock marks for
    another platform, vendored entries evidenced for another platform, the runtime
    when no_runtime is set (update archive: no python/ folder, so no Python packages and no
    vendored runtime entries), and any name in `without` (for example berkeley-db after _dbm is stripped).
    """
    platform = platform or current_platform()
    lock = lock_platforms(lock_path)
    skip_names = {n.casefold() for n in (without or [])}
    components: list[dict] = []
    seen: set[str] = set()
    for part in parts:
        for comp in part.get("components", []):
            if comp.get("name", "").casefold() in skip_names:
                continue
            kind = kind_of(comp)
            if no_runtime and (kind == "python" or (kind == "vendored" and prop(comp, "delve:part") == "runtime")):
                continue
            if component_platform(comp, lock) not in ("any", platform):
                continue
            if kind_of(comp) == "python" and comp["name"].lower() in INSTALLER_TOOLS:
                continue  # the bundled pip is listed by hand in sbom/vendored.cdx.json
            ref = comp.get("bom-ref") or f"{comp['name']}@{comp.get('version', '')}"
            if ref in seen:
                continue
            seen.add(ref)
            components.append(comp)
    components.sort(key=lambda c: (c.get("name", "").lower(), c.get("version", "")))
    return {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC,
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "bom-ref": "delve",
                "name": "delve",
                "version": delve_version(),
                "supplier": {"name": "McIndi Solutions, LLC"},
                "licenses": [{"license": {"id": "AGPL-3.0-only"}}],
            },
            "tools": {"components": [
                {"type": "application", "name": "tools/sbom.py"},
            ]},
        },
        "components": components,
    }


_CLASSIFIER = re.compile(r"^License :: (?:OSI Approved :: )?")


def licence_of(comp: dict) -> str:
    names = []
    for entry in comp.get("licenses", []):
        if "expression" in entry:
            names.append(entry["expression"])
        else:
            lic = entry.get("license", {})
            names.append(lic.get("id") or lic.get("name") or "unknown")
    names = [_CLASSIFIER.sub("", n) for n in names]
    return " AND ".join(dict.fromkeys(names)) if names else "NOASSERTION"


def kind_of(comp: dict) -> str:
    ref = comp.get("bom-ref", "")
    purl = comp.get("purl", "")
    if ref.startswith("vendored/"):
        return "vendored"
    if purl.startswith("pkg:pypi"):
        return "python"
    if purl.startswith("pkg:npm"):
        return "npm"
    return "other"


def url_of(comp: dict) -> str:
    for ref in comp.get("externalReferences", []):
        if ref.get("type") in ("website", "vcs"):
            return ref.get("url", "")
    return ""


def lock_platforms(lock_path: Path | None = None) -> dict[str, str]:
    """Map normalised package name to "windows" (marker sys_platform == "win32") or "any" (no marker)."""
    path = lock_path or ROOT / "requirements.lock.txt"
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        spec, _, marker = line.partition(";")
        name = re.sub(r"[-_.]+", "-", spec.partition("==")[0].strip()).lower()
        result[name] = "windows" if "win32" in marker else "any"
    return result


def current_platform() -> str:
    return "windows" if sys.platform == "win32" else "linux"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render(components: list[dict]) -> str:
    """Write the notices for exactly the components given. Every section is filtered by what is present."""
    # Local import: keeps `build` working without the checker's tables.
    sys.path.insert(0, str(ROOT / "tools"))
    import check_licenses as chk

    lock = lock_platforms()
    names = {c["name"].casefold() for c in components}
    versions = {(kind_of(c), c["name"].casefold(), c.get("version", "")) for c in components}

    def here(name: str) -> bool:
        return name.casefold() in names

    rows = {"python": [], "npm": [], "vendored": []}
    for comp in components:
        kind = kind_of(comp)
        if kind == "other":
            continue
        rows[kind].append((comp["name"], comp.get("version", ""), licence_of(comp),
                           component_platform(comp, lock), url_of(comp)))
    for kind in rows:
        rows[kind] = sorted(set(rows[kind]), key=lambda r: (r[0].lower(), r[1]))

    out = [
        "# Third-party notices",
        "",
        "Delve is copyright McIndi Solutions, LLC and is licensed under the GNU Affero General Public License v3.0 (see LICENSE).",
        "",
        "This file lists the third-party software in the archive it ships with. It is generated from that",
        "archive's CycloneDX SBOM (`python tools/sbom.py notices`). Do not edit it by hand. The SBOM is attached to each",
        "GitHub release and is also in the zip. Full licence texts are in each package's own",
        "`dist-info/licenses` folder (Python), in `node_modules` (npm) and in `python/licenses` of the upstream",
        "python-build-standalone archive.",
        "",
        "The Platform column says which platform archive lists the entry. `windows`: only the Windows archive",
        "(Python packages the lock marks `sys_platform == \"win32\"`, and runtime parts seen only in the Windows",
        "build). `linux`: only the Linux archive (runtime libraries that only the Linux build links). `any`:",
        "no platform restriction is recorded for the entry. `any` is not a claim that either build contains the",
        "entry: it only means nothing limits the entry to one platform.",
        "",
        "Policy: McIndi licence policy of 2026-12-23. Allowed licences need no review. LGPL, MPL-2.0, dual",
        "licences with an option outside the allow list, CC BY and packages without licence metadata are",
        "listed under \"Reviewed packages\" with the reason.",
        "",
    ]
    titles = {
        "python": "Python packages (pinned in requirements.lock.txt)",
        "npm": "npm packages in the web bundle (package-lock.json, production only)",
        "vendored": "Vendored files and the bundled Python runtime",
    }
    for kind in ("python", "npm", "vendored"):
        if not rows[kind]:
            continue
        out += [f"## {titles[kind]}", "", "| Name | Version | Licence | Platform | Source |", "| --- | --- | --- | --- | --- |"]
        for name, version, lic, platform, url in rows[kind]:
            out.append(f"| {_cell(name)} | {_cell(version)} | {_cell(lic)} | {_cell(platform)} | {_cell(url)} |")
        out.append("")

    bundlers = {n: libs for n, libs in chk.NATIVE_BUNDLERS.items() if here(n)}
    if bundlers:
        out += ["## Bundled native libraries", "",
                "These wheels carry another project's shared libraries. Each library is listed with its licence.",
                "Covered: the Windows x86_64 and Linux x86_64 (manylinux) CPython 3.14 wheels at the pinned versions.",
                "Not covered: macOS, arm64, musl, other Python versions or other wheel builds. Their wheels can bundle",
                "other libraries. The per-platform comparison of bundled libraries is not done yet.",
                "A wheel with a `*.libs/` or `.dylibs/` folder that is missing here fails the licence check.",
                "A bundled LGPL library needs a review entry on the package that bundles it (see Reviewed packages).", ""]
        if here("microsoft-visual-cpp-redistributable"):
            out += ["The Windows zip carries the Microsoft Visual C++ Redistributable DLLs (vcruntime140):",
                    "Microsoft Visual C++ Redistributable, Microsoft Software License Terms.",
                    "They are never shipped alone or modified.", ""]
        for name, libs in sorted(bundlers.items()):
            out += [f"### {name}", ""]
            for lib, lic, note in libs:
                out.append(f"* {lib}: {lic}" + (f". {note}" if note else ""))
            out.append("")

    reviewed = []
    for title, kind, table in (
        ("Python", "python", chk.REVIEWED_PACKAGES),
        ("npm", "npm", chk.REVIEWED_NPM),
        ("Vendored", "vendored", chk.REVIEWED_VENDORED),
    ):
        entries = [(n, v, why) for (n, v), why in sorted(table.items()) if (kind, n.casefold(), v) in versions]
        if entries:
            reviewed += [f"### {title}", ""] + [f"* {n} {v}: {why}" for n, v, why in entries] + [""]
    if reviewed:
        out += ["## Reviewed packages", "",
                "Each entry was read against the licence file of that exact version. The check fails if the",
                "version changes, so the review is repeated.", ""] + reviewed

    open_lines = [
        f"* OPEN: {component}: {fact}" for component, fact in chk.OPEN_NOTES
        if here(component.split()[0])
    ] + [
        f"* OPEN: {kind} {name} {version}: {why}"
        for (kind, name, version), why in sorted(chk.PROVISIONAL.items())
        if (kind, name.casefold(), version) in versions
    ]
    out += ["## Open items", "",
            "Each line starts with `OPEN:` and names the component and the missing fact. A release of a closed",
            "build fails while any `OPEN:` line is here (`tools/check_notices_open.py`).", ""]
    out += open_lines or ["None for the components in this archive."]
    out.append("")

    texts = [(f, t) for f, t in LICENCE_TEXTS if any(here(c) for c in TEXT_COMPONENTS[f])]
    if texts:
        out += ["## Licence texts", "",
                "Texts for licences that the licence policy asks to ship with the software.", ""]
        for filename, title in texts:
            body = (ROOT / "sbom" / "licenses" / filename).read_text(encoding="utf-8").strip("\n")
            out += [f"### {title}", "", "```text", body, "```", ""]

    attribution = []
    if here("freetype"):
        attribution.append("* Portions of this software are copyright The FreeType Project (www.freetype.org). All rights reserved.")
    if here("bootswatch-themes"):
        attribution.append("* Bootswatch themes: Copyright 2012-2024 Thomas Park, MIT. They include Bootstrap, Copyright the Bootstrap Authors, MIT.")
    if here("requests"):
        attribution += ["* Apache-2.0 packages: requests 2.34.2 ships a NOTICE file, copied under Licence texts. No other Python package",
                        "  in the lock and no npm package in the web bundle ships a NOTICE file. When a version changes, look again."]
    if here("psycopg2-binary"):
        attribution += ["* psycopg2-binary 2.9.13 is LGPL-3.0 with the OpenSSL exception. It is a normal pip package that can be",
                        "  replaced with a build from source: https://github.com/psycopg/psycopg2/tree/2.9.13"]
    if here("certifi") or here("mozilla-django-oidc"):
        attribution += ["* certifi 2026.11.20 and mozilla-django-oidc 5.0.2 are MPL-2.0 and unmodified. Source:",
                        "  https://github.com/certifi/python-certifi/tree/2026.11.20 and",
                        "  https://github.com/mozilla/mozilla-django-oidc/tree/5.0.2"]
    if attribution:
        out += ["## Attribution", ""] + attribution + [""]
    return "\n".join(out)


def table_rows(text: str) -> set[tuple[str, str, str, str]]:
    """(name, version, licence, platform) of every table row, header rows excluded."""
    rows = set()
    for line in text.splitlines():
        if not line.startswith("| "):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split(" | ")]
        if len(cells) < 4 or cells[0] in ("Name", "---"):
            continue
        rows.add(tuple(cells[:4]))
    return rows


def name_is_vendored(name: str) -> bool:
    """True for a vendored component name (its platform label comes from the SBOM, not the lock)."""
    data = json.loads((ROOT / "sbom" / "vendored.cdx.json").read_text(encoding="utf-8"))
    return any(c["name"] == name for c in data["components"])


def compare(components: list[dict], have: str, platform: str, lock_path: Path | None = None) -> list[str]:
    """Compare one platform's real SBOM with the notices rows for that platform.

    Rows marked "any" or the given platform must equal the SBOM, both ways. A
    Python row marked for another platform is ignored here, but its mark must match
    the lock, so a row cannot hide by claiming the wrong platform.
    This compares the package and vendored inventory only. It does not compare the
    libraries bundled inside wheels (see the notices section "Bundled native libraries").
    """
    platforms = lock_platforms(lock_path)
    expected = {
        (c["name"], c.get("version", ""), licence_of(c), component_platform(c, platforms))
        for c in components if kind_of(c) != "other"
    }
    expected = {tuple(_cell(x) for x in row) for row in expected}
    listed = table_rows(have)
    mine = {row for row in listed if row[3] in ("any", platform)}
    problems = []
    for name, version, lic, plat in sorted(expected - mine):
        problems.append(f"SBOM component not in THIRD_PARTY_NOTICES.md for {platform}: {name} {version} | {lic} | {plat}")
    for name, version, lic, plat in sorted(mine - expected):
        problems.append(f"THIRD_PARTY_NOTICES.md row not in the {platform} SBOM: {name} {version} | {lic} | {plat}")
    for name, version, lic, plat in sorted(listed):
        key = re.sub(r"[-_.]+", "-", name).lower()
        if plat not in ("any", "windows", "linux"):
            problems.append(f"THIRD_PARTY_NOTICES.md row has unknown platform {plat!r}: {name} {version}")
        elif key in platforms and not name_is_vendored(name) and platforms[key] != plat:
            problems.append(f"THIRD_PARTY_NOTICES.md marks {name} as {plat} but requirements.lock.txt says {platforms[key]}")
    return problems


def notices(args: argparse.Namespace) -> int:
    components: list[dict] = []
    for path in args.sbom:
        components += json.loads(Path(path).read_text(encoding="utf-8")).get("components", [])
    text = render(components)
    if args.write:
        target = Path(args.out) if args.out else NOTICES
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {target}")
        return 0
    have = NOTICES.read_text(encoding="utf-8") if NOTICES.exists() else ""
    platform = args.platform or current_platform()
    problems = compare(components, have, platform)
    for line in problems:
        print(line)
    if problems:
        print("Regenerate with: python tools/sbom.py notices --sbom <file> --write")
        return 1
    print(f"THIRD_PARTY_NOTICES.md matches the {platform} SBOM.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the merged SBOM")
    b.add_argument("--python", help="Python interpreter to inventory (not needed with --no-runtime)")
    b.add_argument("--cyclonedx-py", help="path to cyclonedx-py (not needed with --no-runtime)")
    b.add_argument("--platform", choices=["windows", "linux"], help="platform archive to describe (default: this one)")
    b.add_argument("--no-runtime", action="store_true", help="update archive: no python/ folder, so no Python packages or runtime entries")
    b.add_argument("--without", action="append", help="leave out a component by name (repeatable), for example berkeley-db after _dbm is stripped")
    b.add_argument("--out", required=True, help="output .cdx.json")
    b.set_defaults(func=build)
    n = sub.add_parser("notices", help="write or check THIRD_PARTY_NOTICES.md")
    n.add_argument("--sbom", action="append", required=True)
    n.add_argument("--platform", choices=["windows", "linux"], help="platform of the SBOM (default: this one)")
    n.add_argument("--out", help="with --write: file to write (default: THIRD_PARTY_NOTICES.md in the repo root)")
    group = n.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true")
    group.add_argument("--check", action="store_true")
    n.set_defaults(func=notices)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
