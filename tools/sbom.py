"""Build the Delve SBOM and THIRD_PARTY_NOTICES.md.

Standard library only. Uses two pinned tools, installed by the caller:

* cyclonedx-py (tools/requirements-sbom.txt), for the Python environment
* @cyclonedx/cyclonedx-npm (tools/sbom-npm/package-lock.json), for package-lock.json

Commands

    python tools/sbom.py build --python <python.exe> --cyclonedx-py <exe> --out <file>
        Run both tools, add sbom/vendored.cdx.json, write one CycloneDX 1.6
        JSON file.

    python tools/sbom.py notices --sbom <file> [--sbom <file> ...] --write
        Write THIRD_PARTY_NOTICES.md from one or more SBOMs (union).

    python tools/sbom.py notices --sbom <file> --check
        Fail unless every component in the SBOM is listed in
        THIRD_PARTY_NOTICES.md with the same version and licence, and
        the file is otherwise as generated.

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
]


def delve_version() -> str:
    text = (ROOT / "delve" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else "unknown"


def _run(cmd: list[str], **kw) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def build(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / (out.stem + ".parts")
    tmp.mkdir(exist_ok=True)
    py_part = tmp / "python.cdx.json"
    npm_part = tmp / "npm.cdx.json"

    _run([
        args.cyclonedx_py, "environment", "--sv", SPEC, "--of", "JSON",
        "--output-reproducible", "-o", py_part, Path(args.python).resolve(),
    ])
    npm_bin = ROOT / "tools" / "sbom-npm" / "node_modules" / ".bin" / (
        "cyclonedx-npm.cmd" if sys.platform == "win32" else "cyclonedx-npm"
    )
    _run([
        npm_bin, "--package-lock-only", "--omit", "dev", "--spec-version", SPEC,
        "--output-format", "JSON", "--output-reproducible",
        "--output-file", npm_part, "package.json",
    ], cwd=ROOT)

    merged = merge(
        [json.loads(p.read_text(encoding="utf-8")) for p in (py_part, npm_part)]
        + [json.loads((ROOT / "sbom" / "vendored.cdx.json").read_text(encoding="utf-8"))]
    )
    out.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    for p in (py_part, npm_part):
        p.unlink()
    tmp.rmdir()
    print(f"wrote {out}: {len(merged['components'])} components")
    return 0


def merge(parts: list[dict]) -> dict:
    """Join component lists. Names are made unique by bom-ref."""
    components: list[dict] = []
    seen: set[str] = set()
    for part in parts:
        for comp in part.get("components", []):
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


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render(components: list[dict]) -> str:
    # Local import: keeps `build` working without the checker's tables.
    sys.path.insert(0, str(ROOT / "tools"))
    import check_licenses as chk

    rows = {"python": [], "npm": [], "vendored": []}
    for comp in components:
        kind = kind_of(comp)
        if kind == "other":
            continue
        rows[kind].append((comp["name"], comp.get("version", ""), licence_of(comp), url_of(comp)))
    for kind in rows:
        rows[kind] = sorted(set(rows[kind]), key=lambda r: (r[0].lower(), r[1]))

    out = [
        "# Third-party notices",
        "",
        "Delve is copyright McIndi Solutions, LLC and is licensed under the GNU Affero General Public License v3.0 (see LICENSE).",
        "",
        "This file lists the third-party software in a Delve release. It is generated from the",
        "CycloneDX SBOM (`python tools/sbom.py notices`). Do not edit it by hand. The SBOM is attached to each",
        "GitHub release and is also in the release zip. Full licence texts are in each package's own",
        "`dist-info/licenses` folder (Python), in `node_modules` (npm) and in `python/licenses` of the upstream",
        "python-build-standalone archive.",
        "",
        "Policy: McIndi licence policy of 2026-12-23. Allowed licences need no review. LGPL, MPL-2.0, dual",
        "licences, packages that bundle native libraries, CC BY and packages without licence metadata are",
        "listed under \"Reviewed packages\" with the reason.",
        "",
    ]
    titles = {
        "python": "Python packages (pinned in requirements.lock.txt)",
        "npm": "npm packages in the web bundle (package-lock.json, production only)",
        "vendored": "Vendored files and the bundled Python runtime",
    }
    for kind in ("python", "npm", "vendored"):
        out += [f"## {titles[kind]}", "", "| Name | Version | Licence | Source |", "| --- | --- | --- | --- |"]
        for name, version, lic, url in rows[kind]:
            out.append(f"| {_cell(name)} | {_cell(version)} | {_cell(lic)} | {_cell(url)} |")
        out.append("")

    out += ["## Bundled native libraries", "",
            "These wheels carry another project's shared libraries. Each library is listed with its licence.",
            "A wheel with a `*.libs/` or `.dylibs/` folder that is missing here fails the licence check.",
            "A bundled LGPL library needs a review entry on the package that bundles it (see Reviewed packages).",
            "Windows wheels and the Windows zip may carry the Microsoft Visual C++ Redistributable DLLs",
            "(vcruntime140, msvcp140): Microsoft Visual C++ Redistributable, Microsoft Software License Terms.",
            "They are never shipped alone or modified.", ""]
    for name, libs in sorted(chk.NATIVE_BUNDLERS.items()):
        out += [f"### {name}", ""]
        for lib, lic, note in libs:
            out.append(f"* {lib}: {lic}" + (f". {note}" if note else ""))
        out.append("")

    out += ["## Reviewed packages", "",
            "Each entry was read against the licence file of that exact version. The check fails if the",
            "version changes, so the review is repeated.", ""]
    for title, table in (
        ("Python", chk.REVIEWED_PACKAGES),
        ("npm", chk.REVIEWED_NPM),
        ("Vendored", chk.REVIEWED_VENDORED),
    ):
        out += [f"### {title}", ""]
        for (name, version), why in sorted(table.items()):
            out.append(f"* {name} {version}: {why}")
        out.append("")

    out += ["## Open questions", "",
            "The policy has no rule for these licences. They pass the check as provisional entries",
            "until McIndi decides. See `PROVISIONAL` in `tools/check_licenses.py`.", ""]
    for (kind, name, version), why in sorted(chk.PROVISIONAL.items()):
        out.append(f"* {kind} {name} {version}: {why}")
    out.append("")

    out += ["## Licence texts", "",
            "Texts for licences that the licence policy asks to ship with the software.", ""]
    for filename, title in LICENCE_TEXTS:
        body = (ROOT / "sbom" / "licenses" / filename).read_text(encoding="utf-8").strip("\n")
        out += [f"### {title}", "", "```text", body, "```", ""]

    out += ["## Attribution", "",
            "* Bootswatch themes: Copyright 2012-2024 Thomas Park, MIT. They include Bootstrap, Copyright the Bootstrap Authors, MIT.",
            "* Apache-2.0 packages (for example requests, tempora, tzdata, OpenSSL) ship no NOTICE file in the versions pinned here.",
            "  If a later version adds one, its text must be added to this file.",
            "* psycopg2-binary is LGPL-3.0 with the OpenSSL exception. It is a normal pip package that can be",
            "  replaced with a build from source: https://github.com/psycopg/psycopg2",
            "* certifi and mozilla-django-oidc are MPL-2.0 and unmodified. Source: https://github.com/certifi/python-certifi and",
            "  https://github.com/mozilla/mozilla-django-oidc",
            ""]
    return "\n".join(out)


def notices(args: argparse.Namespace) -> int:
    components: list[dict] = []
    for path in args.sbom:
        components += json.loads(Path(path).read_text(encoding="utf-8")).get("components", [])
    text = render(components)
    if args.write:
        NOTICES.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {NOTICES}")
        return 0
    have = NOTICES.read_text(encoding="utf-8") if NOTICES.exists() else ""
    have_rows = {tuple(c.strip() for c in line.strip("| \n").split("|")[:3]) for line in have.splitlines() if line.startswith("| ")}
    problems = []
    for comp in components:
        if kind_of(comp) == "other":
            continue
        row = (_cell(comp["name"]), _cell(comp.get("version", "")), _cell(licence_of(comp)))
        if row not in have_rows:
            problems.append(f"SBOM component missing from THIRD_PARTY_NOTICES.md: {' | '.join(row)}")
    if not problems and text != have:
        # Extra rows are allowed only for the other platform. Anything else is drift.
        regenerated_rows = {tuple(c.strip() for c in line.strip("| \n").split("|")[:3]) for line in text.splitlines() if line.startswith("| ")}
        extra = sorted(have_rows - regenerated_rows - {("Name", "Version", "Licence"), ("---", "---", "---")})
        lock = (ROOT / "requirements.lock.txt").read_text(encoding="utf-8")
        for name, version, _ in extra:
            if not re.search(rf"^{re.escape(name)}=={re.escape(version)}\s*;", lock, re.M | re.I):
                problems.append(f"THIRD_PARTY_NOTICES.md lists {name} {version}, which is not in the SBOM or a platform-marked lock line")
    for line in problems:
        print(line)
    if problems:
        print("Regenerate with: python tools/sbom.py notices --sbom <file> --write")
        return 1
    print("THIRD_PARTY_NOTICES.md matches the SBOM.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the merged SBOM")
    b.add_argument("--python", required=True, help="Python interpreter to inventory")
    b.add_argument("--cyclonedx-py", required=True, help="path to cyclonedx-py")
    b.add_argument("--out", required=True, help="output .cdx.json")
    b.set_defaults(func=build)
    n = sub.add_parser("notices", help="write or check THIRD_PARTY_NOTICES.md")
    n.add_argument("--sbom", action="append", required=True)
    group = n.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true")
    group.add_argument("--check", action="store_true")
    n.set_defaults(func=notices)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
