# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Fail-closed licence check for Delve (McIndi licence policy).

Adapted from McIndi/adapt tools/check_licenses.py. Changes: LGPL and MPL-2.0
are reviewed-only, dual licences with a disallowed option need a review
entry, native-library wheels must be named in the notices, and the npm lock and
the vendored SBOM are checked too.

Run from the repo root, in an environment with the pinned Python lock installed:

    python tools/check_licenses.py

What it checks
* Installed Python packages (importlib.metadata): License-Expression, a short
  License field, and each "License ::" classifier. Each is judged alone.
* package-lock.json: the "license" field of every package.
* sbom/vendored.cdx.json: every licence id on every hand-written component.

Verdicts
* ok: every declaration is on the allow list (ALLOWED).
* needs review: LGPL, MPL-2.0, CC-BY-4.0 (REVIEW_ONLY), a dual licence (OR)
  with any option outside the allow list, or no usable licence metadata.
  These pass only with an exact (name, version) entry in REVIEWED_PACKAGES,
  REVIEWED_NPM or REVIEWED_VENDORED and a written reason. A dual licence
  where every option is allowed ("Apache-2.0 OR BSD-3-Clause") needs no entry.
* native libraries (Python only): a wheel that bundles another project's
  shared libraries (a *.libs/ or .dylibs/ folder in RECORD, or a name in
  NATIVE_BUNDLERS) must be named in a heading of THIRD_PARTY_NOTICES.md.
* blocked: GPL, AGPL, SSPL, EUPL, CC BY-SA/NC/ND, non-commercial terms. A
  review entry does not unblock these.
* not covered: anything else. The policy does not name it. It fails until
  Grant decides. PROVISIONAL holds entries that let the tree pass while that
  question is open. The check prints them as warnings on every run.

Rules inherited from the adapt base
* Normalise first: whitespace and folded lines collapse to single spaces.
* In an expression, a leaf that is not allowed must still look like one plain
  SPDX id. A leaf with spaces, ";", "/" or "," fails the whole declaration.
* Fail closed: WITH exceptions, LicenseRef-*, UNKNOWN, semicolons, slashes,
  commas, unbalanced or empty expressions.
* A legacy License field over 200 characters is licence prose. It is never
  accepted by itself.
* AND and OR count only as separate uppercase words. "Foo-AND" is one id.

Scope: package metadata and wheel file lists. It cannot see libraries linked
statically into a wheel, so NATIVE_BUNDLERS names those by hand. The text of the
bundled licences is checked in review, not in code.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from importlib import metadata
from pathlib import Path

# Families of equivalent spellings. Two different families on one package
# with no License-Expression means a dual licence (needs review).
_FAMILIES = {
    "mit": ["MIT", "MIT License", "The MIT License"],
    "mit-0": ["MIT-0"],
    "bsd": [
        "BSD-2-Clause", "BSD-3-Clause", "BSD", "BSD License", "BSD 2-Clause",
        "BSD 3-Clause", "BSD 2-Clause License", "BSD 3-Clause License",
        "New BSD License", "Simplified BSD License",
    ],
    "isc": ["ISC", "ISC License", "ISC License (ISCL)"],
    "zlib": ["Zlib", "zlib/libpng License"],
    "0bsd": ["0BSD"],
    "unlicense": ["Unlicense", "The Unlicense (Unlicense)"],
    "cc0": ["CC0-1.0"],
    "apache": [
        "Apache-2.0", "Apache 2.0", "Apache License 2.0",
        "Apache License, Version 2.0", "Apache Software License", "Apache-2",
    ],
    "psf": [
        "PSF", "PSF-2.0", "Python-2.0", "CNRI-Python",
        "Python Software Foundation License",
    ],
    "hpnd": ["HPND", "Historical Permission Notice and Disclaimer (HPND)"],
    "zpl": ["ZPL-2.1", "Zope Public License"],
    "ofl": ["OFL-1.1"],
    # Grant, 2026-12-23: ruled allowed. The notice carries the text.
    "tcl": ["TCL"],
    "blueoak": ["BlueOak-1.0.0"],
    # Microsoft Visual C++ Redistributable DLLs (vcruntime140, msvcp140). Never
    # ship them alone or modified.
    "msvc": ["Microsoft Software License Terms"],
    # Grant, 2026-12-23: components of the bundled Python runtime. Texts are in the notices.
    "bzip2": ["bzip2-1.0.6"],
    "public-domain": ["Public Domain"],
    "x11": ["X11", "HPND-sell-variant"],
    "ftl": ["FTL"],
}
# Policy: needs a review entry even though the licence is understood.
_REVIEW_FAMILIES = {
    "lgpl": [
        "LGPL", "LGPLv2", "LGPLv2+", "LGPLv3", "LGPLv3+", "LGPL-2.1", "LGPL-3.0",
        "LGPL-2.1-only", "LGPL-2.1-or-later", "LGPL-3.0-only", "LGPL-3.0-or-later",
        "LGPL with exceptions",
        "GNU Library or Lesser General Public License (LGPL)",
        "GNU Lesser General Public License v2 (LGPLv2)",
        "GNU Lesser General Public License v2 or later (LGPLv2+)",
        "GNU Lesser General Public License v3 (LGPLv3)",
        "GNU Lesser General Public License v3 or later (LGPLv3+)",
    ],
    "mpl": ["MPL-2.0", "MPL 2.0", "Mozilla Public License 2.0 (MPL 2.0)"],
    "cc-by": ["CC-BY-4.0"],
}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


ALLOWED = {_norm(x).casefold(): fam for fam, xs in _FAMILIES.items() for x in xs}
REVIEW_ONLY = {_norm(x).casefold(): fam for fam, xs in _REVIEW_FAMILIES.items() for x in xs}

# Blocked outright. Checked on the raw declaration, LGPL names removed first.
_BLOCKED = re.compile(
    r"(?<![A-Za-z])A?GPL|GNU General Public|GNU Affero|SSPL|Server Side Public"
    r"|EUPL|European Union Public|CC-BY-(?:SA|NC|ND)|Creative Commons.{0,40}(?:ShareAlike|NonCommercial|NoDerivatives)"
    r"|non[- ]?commercial",
    re.IGNORECASE,
)

# Key: (lower-case name, exact version). Value: the reason, written down.
# Python packages. Add one only after reading the licence file of that version.
REVIEWED_PACKAGES: dict[tuple[str, str], str] = {
    ("cherrypy", "18.10.0"): (
        "Metadata says 'Freely Distributable' plus the BSD classifier. The "
        "LICENSE.md in the wheel is the standard 3-clause BSD text. Treated as BSD-3-Clause."
    ),
    ("certifi", "2026.11.20"): (
        "MPL-2.0. Ships unmodified from PyPI; we change no certifi file. "
        "Notice and source link are in THIRD_PARTY_NOTICES.md."
    ),
    ("mozilla-django-oidc", "5.0.2"): (
        "MPL-2.0. Ships unmodified from PyPI; we change no file. "
        "Notice and source link are in THIRD_PARTY_NOTICES.md."
    ),
    ("psycopg2-binary", "2.9.13"): (
        "psycopg2 is LGPL-3.0 with the OpenSSL exception. It stays a replaceable pip package "
        "(psycopg2 builds from source against a system libpq). The Linux wheel bundles two "
        "more LGPL libraries as separate shared libraries in psycopg2_binary.libs, unmodified "
        "and replaceable: libkeyutils (LGPL-2.1-or-later) and libcrypt (LGPL-2.1-or-later). "
        "The Windows wheel bundles no LGPL library. Every bundled library, its licence, the "
        "LGPL texts and source links are in THIRD_PARTY_NOTICES.md."
    ),
}
REVIEWED_NPM: dict[tuple[str, str], str] = {
    ("jszip", "3.10.2"): (
        "Dual (MIT OR GPL-3.0-or-later). We take MIT. Bundled into the webpack output."
    ),
    ("caniuse-lite", "1.0.30001835"): (
        "CC-BY-4.0 data package. Dev-only (autoprefixer and browserslist at build "
        "time). Not in the shipped bundle. Attribution is kept in THIRD_PARTY_NOTICES.md."
    ),
}
# Vendored components (sbom/vendored.cdx.json). Key: (name, version).
REVIEWED_VENDORED: dict[tuple[str, str], str] = {
    ("python-build-standalone", "20261215"): (
        "MPL-2.0. The licence covers the PBS repo files (build scripts, patches). "
        "The zips hold its output only: we ship none of its files and change none."
    ),
    ("pip-bundled-libraries", "26.3.1"): (
        "pip's vendored libraries are MIT, Apache-2.0, BSD, ISC and PSF, plus certifi "
        "(MPL-2.0). certifi is unmodified inside pip. Licence files are in "
        "pip-26.3.1.dist-info/licenses. packaging is Apache-2.0 OR BSD-2-Clause: we take BSD-2-Clause."
    ),
}

# Entries that let the tree pass while the policy has no rule for the licence.
# Each one is a question for Grant. The check prints them on every run.
PROVISIONAL: dict[tuple[str, str, str], str] = {
}


_NOT_NAMED = "The policy does not name this licence. Component of python-build-standalone in the release zips."
for _name, _why in {
    "berkeley-db": (
        "Sleepycat licence, clause 3 (source for software that uses DB must be available). "
        "Grant, 2026-12-23: blocks a CLOSED build, the AGPL release may keep it. Linked into the "
        "_dbm module of the Linux runtime. A closed build must run bootstrap.py all --strip-dbm. "
        "No closed-build workflow exists yet"
    ),
}.items():
    PROVISIONAL[("vendored", _name.lower(), "pbs-20261215")] = _why

# Facts nobody has proven yet. Each becomes a line "OPEN: <component>: <missing fact>" in
# THIRD_PARTY_NOTICES.md. PROVISIONAL entries become OPEN lines too. The release
# workflow for a closed build fails while any OPEN line exists
# (tools/check_notices_open.py). Remove an item only when the fact is proven.
OPEN_NOTES: list[tuple[str, str]] = [
    (
        "psycopg2-binary libcrypt (Linux)",
        "Grant says it is libxcrypt (LGPL-2.1-or-later), but the wheel names the file libcrypt-bc2db45e.so.1 "
        "(soname only, no version, no version string inside), so the libxcrypt release tag for the LGPL "
        "source link cannot be pinned. Blocks a CLOSED build",
    ),
]

# Wheels that bundle ANOTHER project's shared libraries (Grant, 2026-12-23).
# A wheel counts if its RECORD has a *.libs/ or .dylibs/ folder (auditwheel,
# delvewheel) or if it is listed here (libraries linked in statically, which
# leave no folder). A package's own compiled extension does not count.
# Each such wheel needs a section in THIRD_PARTY_NOTICES.md, which is rendered
# from this table: (library, licence, note). No REVIEWED_PACKAGES entry is
# needed unless a bundled licence is itself outside the allow list.
# Keys are lower-case names. What was read, exactly: the psycopg2-binary 2.9.13 wheel for
# Windows x86_64 (installed, CPython 3.14) and for Linux x86_64 (manylinux2014 download,
# CPython 3.14); the cryptography 51.0.1 wheel for Windows (installed) and its sboms/sbom.json
# (the Linux wheel carries the same file). Not covered: macOS, arm64, musl, other Python
# versions and other wheel builds, which can bundle other libraries. The labels (Linux)
# and (Linux and Windows) below say which of those two wheels the library was seen in.
# The comparison of bundled libraries per platform is a separate follow-up.
NATIVE_BUNDLERS: dict[str, list[tuple[str, str, str]]] = {
    "cryptography": [
        (
            "OpenSSL 4.1.1", "Apache-2.0",
            "statically linked, no folder. Version from dist-info/sboms/sbom.json in the wheel. "
            "Source: https://github.com/openssl/openssl",
        ),
    ],
    "psycopg2-binary": [
        ("libpq 5.17 (Linux and Windows)", "PostgreSQL", "https://www.postgresql.org"),
        ("OpenSSL 3: libssl, libcrypto (Linux and Windows)", "Apache-2.0", "https://github.com/openssl/openssl"),
        ("OpenLDAP: libldap, liblber (Linux)", "OLDAP-2.8", "permissive. https://www.openldap.org"),
        ("MIT Kerberos: libkrb5, libgssapi_krb5, libk5crypto, libkrb5support (Linux)", "MIT", "https://web.mit.edu/kerberos"),
        ("libcom_err (Linux)", "MIT", "part of e2fsprogs. https://github.com/tytso/e2fsprogs"),
        ("PCRE 8.32: libpcre (Linux)", "BSD-3-Clause", "https://www.pcre.org"),
        (
            "libkeyutils (Linux)", "LGPL-2.1-or-later",
            "LGPL: separate shared library, unmodified, replaceable. Text: LGPL-2.1 below. "
            "Source for keyutils 1.5.8-3.el7: https://vault.centos.org/7.9.2009/os/Source/SPackages/keyutils-1.5.8-3.el7.src.rpm",
        ),
        (
            "libcrypt (Linux)", "LGPL-2.1-or-later",
            "LGPL: separate shared library, unmodified, replaceable. Text: LGPL-2.1 below. "
            "libxcrypt per Grant, 2026-12-23. Source link: see the OPEN line below. https://github.com/besser82/libxcrypt",
        ),
        (
            "Cyrus SASL: libsasl2 (Linux)", "BSD-style (CMU)",
            "allowed by Grant, 2026-12-23; text below. https://www.cyrusimap.org/sasl/",
        ),
        (
            "libselinux (Linux)", "public domain",
            "allowed by Grant, 2026-12-23; text below. https://github.com/SELinuxProject/selinux",
        ),
    ],
}


_WORD = re.compile(r"\(|\)|[^\s()]+")


def _tokenize(text: str) -> list[str]:
    """Split into "(", ")", "AND", "OR" and leaves. AND and OR count only as
    whole uppercase words, so an id such as "Foo-AND" or "Foo-OR" stays one
    leaf. Adjacent non-operator words join into one leaf."""
    tokens: list[str] = []
    for word in _WORD.findall(text):
        if word in ("(", ")", "AND", "OR"):
            tokens.append(word)
        elif tokens and tokens[-1] not in ("(", ")", "AND", "OR"):
            tokens[-1] += " " + word
        else:
            tokens.append(word)
    return tokens
_LGPL_NAMES = re.compile(
    r"GNU\s+(?:Library\s+or\s+)?(?:Lesser|Library)\s+General\s+Public"
    r"|(?:Library\s+or\s+)?Lesser\s+General\s+Public|LGPL[\w.+-]*",
    re.IGNORECASE,
)

OK, REVIEW, BAD = 0, 1, 2  # grades; the worst one wins
BLOCKED_KIND = "BLOCKED"
REVIEW_KIND = "NEEDS REVIEW"
UNCOVERED_KIND = "NOT COVERED BY POLICY"


class _Bad(ValueError):
    pass


_SPDX_ID = re.compile(r"[A-Za-z0-9.+-]+")


def _is_blocked(text: str) -> bool:
    return bool(_BLOCKED.search(_LGPL_NAMES.sub(" ", text)))


def _leaf(text: str) -> tuple[int, str]:
    """Grade one licence name. A leaf that is neither known nor shaped like a
    plain SPDX id (spaces, ";", "/", "," inside) is malformed: reject the
    whole declaration, even inside an OR."""
    text = text.strip()
    key = text.casefold()
    if key in ALLOWED:
        return OK, ""
    if key in REVIEW_ONLY:
        return REVIEW, f"{text} is reviewed-only"
    if _is_blocked(text):
        return BAD, BLOCKED_KIND
    if not _SPDX_ID.fullmatch(text):
        raise _Bad(f"malformed leaf {text!r}")
    return BAD, UNCOVERED_KIND


def _or(tokens, pos):
    grade, why, pos = _and(tokens, pos)
    alts = [grade]
    reasons = [why]
    while pos < len(tokens) and tokens[pos] == "OR":
        g, w, pos = _and(tokens, pos + 1)
        alts.append(g)
        reasons.append(w)
    if len(alts) == 1:
        return grade, why, pos
    if all(a == OK for a in alts):
        return OK, "", pos  # every option is allowed: no entry needed
    if all(a == BAD for a in alts):
        return BAD, next(r for r in reasons if r), pos
    return REVIEW, "dual licence with an option outside the allow list: name the choice in a review entry", pos


def _and(tokens, pos):
    grade, why, pos = _primary(tokens, pos)
    while pos < len(tokens) and tokens[pos] == "AND":
        g, w, pos = _primary(tokens, pos + 1)
        if g > grade or (g == grade and not why):
            grade, why = max(g, grade), w or why
    return grade, why, pos


def _primary(tokens, pos):
    if pos >= len(tokens):
        raise _Bad("unexpected end")
    token = tokens[pos]
    if token == "(":
        grade, why, pos = _or(tokens, pos + 1)
        if pos >= len(tokens) or tokens[pos] != ")":
            raise _Bad("missing )")
        return grade, why, pos + 1
    if token in (")", "AND", "OR"):
        raise _Bad(f"unexpected {token}")
    grade, why = _leaf(token)
    return grade, why, pos + 1


def classify(declaration: str) -> tuple[int, str]:
    """Return (grade, reason) for one declaration."""
    text = _norm(declaration)
    if not text:
        return BAD, UNCOVERED_KIND
    key = text.casefold()
    if key in ALLOWED:
        return OK, ""
    if key in REVIEW_ONLY:
        return REVIEW, f"{text} is reviewed-only"
    tokens = _tokenize(text)
    try:
        grade, why, pos = _or(tokens, 0)
        if pos != len(tokens):
            raise _Bad("trailing tokens")
    except _Bad:
        return BAD, UNCOVERED_KIND + " (unparseable)"
    return grade, why


def accepted(declaration: str) -> bool:
    """True when the declaration needs no review."""
    return classify(declaration)[0] == OK


def declarations(dist: metadata.Distribution) -> tuple[list[str], list[str], bool]:
    """Return (usable declarations, licence texts to scan, has License-Expression)."""
    meta = dist.metadata
    usable: list[str] = []
    texts: list[str] = []
    has_expression = False
    for key in ("License-Expression", "License"):
        value = _norm(meta.get(key) or "")
        if not value or value.upper() in {"UNKNOWN", "NONE"}:
            continue
        if key == "License" and len(value) > 200:
            texts.append(value)
        else:
            usable.append(value)
            has_expression = has_expression or key == "License-Expression"
    for classifier in meta.get_all("Classifier") or []:
        if not classifier.startswith("License ::"):
            continue
        parts = [p.strip() for p in classifier.split("::")]
        last = parts[-1]
        if not last or last in {"License", "OSI Approved"}:
            continue  # empty or generic: says nothing about the licence
        usable.append(last)
    return usable, texts, has_expression


def bundles_native_libraries(dist: metadata.Distribution) -> bool:
    """True for a wheel with a *.libs/ or .dylibs/ folder in its RECORD, or one
    listed in NATIVE_BUNDLERS."""
    if (dist.metadata.get("Name") or "").lower() in NATIVE_BUNDLERS:
        return True
    for f in dist.files or []:
        if any(part.endswith((".libs", ".dylibs")) for part in f.parts[:-1]):
            return True
    return False


def check_native_notices(dists, notices_text: str) -> list[str]:
    """Each wheel that bundles native libraries must be named in a heading of
    THIRD_PARTY_NOTICES.md. The licence text is checked in review, not here."""
    headings = [
        re.sub(r"[-_.]+", "-", line.lstrip("# ").strip()).casefold()
        for line in notices_text.splitlines() if line.startswith("#")
    ]
    problems = []
    for dist in dists:
        name = dist.metadata.get("Name") or ""
        if name and bundles_native_libraries(dist):
            norm = re.sub(r"[-_.]+", "-", name).casefold()
            if not any(norm in h for h in headings):
                problems.append(
                    f"python {name} {dist.version}: bundles native libraries but is not "
                    "named in a THIRD_PARTY_NOTICES.md heading: list every bundled library with its licence"
                )
    return problems


def _entry(label: str, grade_kinds: list[str], reviewed: bool, provisional: str | None):
    """Turn findings into problem lines. A review entry never clears BLOCKED."""
    lines = []
    for kind, detail in grade_kinds:
        if kind == BLOCKED_KIND:
            lines.append(f"{label}: {kind}: {detail}")
        elif not reviewed and provisional is None:
            lines.append(f"{label}: {kind}: {detail}")
    return lines


def _judge(label, decls, texts, has_expression, extra_review, reviewed, provisional):
    found: list[tuple[str, str]] = []
    grades = []
    for d in decls:
        grade, why = classify(d)
        grades.append((grade, d))
        if grade == BAD:
            kind = BLOCKED_KIND if why.startswith(BLOCKED_KIND) else UNCOVERED_KIND
            found.append((kind, repr(d[:80])))
        elif grade == REVIEW:
            found.append((REVIEW_KIND, f"{d[:80]!r}: {why}"))
    for t in texts:
        if _is_blocked(t):
            found.append((BLOCKED_KIND, repr(t[:60] + "...")))
    if not decls:
        found.append((
            REVIEW_KIND,
            "only a long legacy License text, which is not accepted" if texts
            else "no usable licence metadata",
        ))
    if extra_review:
        found.append((REVIEW_KIND, extra_review))
    return _entry(label, found, reviewed, provisional)


def _key(name: str, version: str):
    return (name.lower(), version)


def check_distributions(dists, warnings: list[str] | None = None) -> list[str]:
    """Return one problem line per failing finding on installed packages."""
    problems = []
    for dist in dists:
        name = dist.metadata.get("Name") or ""
        if not name:
            continue
        version = dist.version or ""
        label = f"python {name} {version}"
        reviewed = _key(name, version) in REVIEWED_PACKAGES
        prov = PROVISIONAL.get(("python", name.lower(), version))
        if prov and warnings is not None:
            warnings.append(f"{label}: PROVISIONAL (OPEN line in the notices): {prov}")
        usable, texts, has_expr = declarations(dist)
        problems += _judge(label, usable, texts, has_expr, "", reviewed, prov)
        # A bundled LGPL library always needs a review entry on the bundling package.
        lgpl = [lib for lib, lic, _ in NATIVE_BUNDLERS.get(name.lower(), []) if "LGPL" in lic]
        if lgpl and not reviewed:
            problems.append(
                f"{label}: {REVIEW_KIND}: bundles LGPL libraries ({', '.join(lgpl)}): add a "
                "REVIEWED_PACKAGES entry for this exact version that names them"
            )
    return sorted(set(problems))


def check_npm_lock(path: Path, warnings: list[str] | None = None) -> list[str]:
    problems = []
    data = json.loads(path.read_text(encoding="utf-8"))
    for pkg_path, info in data.get("packages", {}).items():
        if not pkg_path:
            continue  # the root project
        name = info.get("name") or pkg_path.rsplit("node_modules/", 1)[-1]
        version = info.get("version", "")
        label = f"npm {name} {version}"
        lic = info.get("license")
        decls = [lic] if isinstance(lic, str) and lic.strip() else []
        reviewed = _key(name, version) in REVIEWED_NPM
        prov = PROVISIONAL.get(("npm", name.lower(), version))
        if prov and warnings is not None:
            warnings.append(f"{label}: PROVISIONAL (OPEN line in the notices): {prov}")
        problems += _judge(label, decls, [], bool(decls), "", reviewed, prov)
    return sorted(set(problems))


def check_vendored(path: Path, warnings: list[str] | None = None) -> list[str]:
    problems = []
    data = json.loads(path.read_text(encoding="utf-8"))
    for comp in data.get("components", []):
        name, version = comp.get("name", "?"), comp.get("version", "")
        label = f"vendored {name} {version}"
        decls = []
        for entry in comp.get("licenses", []):
            lic = entry.get("license", {})
            decls.append(entry.get("expression") or lic.get("id") or lic.get("name") or "")
        decls = [d for d in decls if d]
        reviewed = _key(name, version) in REVIEWED_VENDORED
        prov = PROVISIONAL.get(("vendored", name.lower(), version))
        if prov and warnings is not None:
            warnings.append(f"{label}: PROVISIONAL (OPEN line in the notices): {prov}")
        problems += _judge(label, decls, [], bool(decls), "", reviewed, prov)
    return sorted(set(problems))


def _lock_pins(path: Path) -> dict[str, str]:
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        spec, _, marker = line.partition(";")
        if "win32" in marker and sys.platform != "win32":
            continue
        name, _, version = spec.strip().partition("==")
        pins[re.sub(r"[-_.]+", "-", name).lower()] = version.strip()
    return pins


def check_lock_match(path: Path, dists) -> list[str]:
    """Installed packages must equal the Python lock."""
    pins = _lock_pins(path)
    seen = {}
    for dist in dists:
        name = dist.metadata.get("Name") or ""
        if name:
            seen[re.sub(r"[-_.]+", "-", name).lower()] = dist.version
    problems = []
    for name, version in sorted(seen.items()):
        if name in {"pip", "setuptools", "wheel"}:
            continue
        if name not in pins:
            problems.append(f"python {name} {version}: installed but not in {path.name}")
        elif pins[name] != version:
            problems.append(f"python {name}: installed {version}, lock says {pins[name]}")
    for name in sorted(set(pins) - set(seen)):
        problems.append(f"python {name}: in {path.name} but not installed")
    return problems


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description=(
            "Check licences of installed Python packages, package-lock.json and "
            "sbom/vendored.cdx.json against the McIndi licence policy. Fails closed."
        ),
        epilog=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--root", type=Path, default=root, help="repo root")
    parser.add_argument("--no-python", action="store_true", help="skip installed Python packages")
    args = parser.parse_args(argv)

    warnings: list[str] = []
    problems: list[str] = []
    if not args.no_python:
        dists = list(metadata.distributions())
        problems += check_distributions(dists, warnings)
        notices = args.root / "THIRD_PARTY_NOTICES.md"
        problems += check_native_notices(
            dists, notices.read_text(encoding="utf-8") if notices.exists() else ""
        )
        lock = args.root / "requirements.lock.txt"
        if lock.exists():
            problems += check_lock_match(lock, dists)
        else:
            problems.append("requirements.lock.txt is missing")
    npm_lock = args.root / "package-lock.json"
    if (args.root / "package.json").exists():
        if npm_lock.exists():
            problems += check_npm_lock(npm_lock, warnings)
        else:
            problems.append("package.json has no package-lock.json: commit the lock")
    vendored = args.root / "sbom" / "vendored.cdx.json"
    if vendored.exists():
        problems += check_vendored(vendored, warnings)
    else:
        problems.append("sbom/vendored.cdx.json is missing")

    for line in sorted(set(warnings)):
        print("warning:", line)
    for line in problems:
        print(line)
    if problems:
        print(
            "To review a package: read its licence file, then add (name, version): reason "
            "to REVIEWED_PACKAGES, REVIEWED_NPM or REVIEWED_VENDORED in tools/check_licenses.py. "
            "BLOCKED licences cannot be reviewed away. NOT COVERED: ask Grant."
        )
        return 1
    print("All licences are on the allow list or reviewed by exact version.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
