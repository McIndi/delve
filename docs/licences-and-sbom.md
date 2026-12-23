# Licences and SBOM

Delve follows the McIndi licence policy of 2026-12-23. This page says how the repo enforces it and how to build the SBOM.

## Files

| File | What it is |
| --- | --- |
| `requirements.txt` | Python ranges. This is the published metadata. |
| `requirements.lock.txt` | Exact version of every Python package, including transitive ones. CI, the container build and the release zips install from it. |
| `package.json` and `package-lock.json` | npm ranges and the committed npm lock. Builds use `npm ci`. |
| `sbom/vendored.cdx.json` | Hand entries for vendored files and the python-build-standalone runtime. |
| `tools/check_licenses.py` | The licence check. Fails closed. |
| `tools/sbom.py` | Builds the merged SBOM and writes or checks `THIRD_PARTY_NOTICES.md`. |
| `tools/requirements-sbom.txt`, `tools/sbom-npm/` | The SBOM tools, pinned to exact versions (cyclonedx-bom 9.0.2, @cyclonedx/cyclonedx-npm 7.0.1). |
| `THIRD_PARTY_NOTICES.md` | Generated from the SBOM. Do not edit by hand. |

## Update a dependency

1. Change the range in `requirements.txt` if needed.
2. In a clean venv: `pip install -r requirements.txt`, run the tests, then write the new pins:
   `pip list --format=freeze`, drop `pip`, and keep the `; sys_platform == "win32"` marker on `colorama`, `tzdata` and `pywin32`.
3. Run the licence check. Fix or review what it reports.
4. Rebuild the SBOM and notices (below).

Keep `tempora<5.13` until a release with licence metadata exists. 5.13.0 has none.

## Build the SBOM

```sh
python -m venv .sbom-tools
.sbom-tools/bin/python -m pip install -r tools/requirements-sbom.txt     # Windows: .sbom-tools\Scripts\python
npm ci --prefix tools/sbom-npm
python -m pip install -r requirements.lock.txt                           # the environment to inventory
python tools/sbom.py build --python "$(which python)" \
    --cyclonedx-py .sbom-tools/bin/cyclonedx-py --out dist/sbom/delve-<version>-<platform>.cdx.json
python tools/sbom.py notices --sbom dist/sbom/delve-<version>-<platform>.cdx.json --write
```

The result is one CycloneDX 1.6 JSON file. It joins three parts:

* `cyclonedx-py environment` on the Python environment (the interpreter you pass in).
* `cyclonedx-npm --package-lock-only --omit dev` on `package-lock.json`: the packages that go into the web bundle.
* `sbom/vendored.cdx.json`.

The release workflow (`.github/workflows/release.yml`) runs `bootstrap.py all` on Windows and Linux. The `sbom` step of `bootstrap.py` runs the licence check and the SBOM build against the interpreter inside the zip. The SBOM goes into the zip under `sbom/` next to `LICENSE` and `THIRD_PARTY_NOTICES.md`. The release job attaches each SBOM and `THIRD_PARTY_NOTICES.md` to the GitHub release.

## The licence check

```sh
python tools/check_licenses.py
```

Run it where the lock is installed. It reads installed Python metadata, `package-lock.json` and `sbom/vendored.cdx.json`. It also fails if the installed packages differ from `requirements.lock.txt`. CI runs it as the `licences` job. Unit tests for it are in `tools/test_check_licenses.py`.

Verdicts:

* ok: the licence is on the allow list (MIT, MIT-0, BSD-2/3, ISC, Zlib, 0BSD, Unlicense, CC0, Apache-2.0, PSF, HPND, ZPL-2.1, OFL-1.1). A dual licence where every option is allowed needs nothing.
* needs review: LGPL, MPL-2.0, CC BY, a dual licence with an option outside the allow list, or no licence metadata. Add an entry for that exact version to `REVIEWED_PACKAGES`, `REVIEWED_NPM` or `REVIEWED_VENDORED` and write the reason. For a dual licence, name the licence chosen.
* blocked: GPL, AGPL, SSPL, EUPL, CC BY-SA/NC/ND, non-commercial terms. A review entry does not help.
* not covered: the policy does not name the licence. Do not add a rule. Ask Grant. `PROVISIONAL` holds entries that keep the tree green until then. The check prints them as warnings every run.

Wheels that bundle another project's shared libraries (a `*.libs/` or `.dylibs/` folder in the wheel, or a name in `NATIVE_BUNDLERS`) must have a heading in `THIRD_PARTY_NOTICES.md` that lists every bundled library with its licence. The section is rendered from `NATIVE_BUNDLERS`. The licence text itself is checked in review.

## Scope and limits

* The Python check reads package metadata and wheel file lists. It cannot see a library linked statically into a wheel, so `NATIVE_BUNDLERS` names those.
* The release zips bundle python-build-standalone. `bootstrap.py` downloads its latest release at build time. `sbom/vendored.cdx.json` records the release audited (`20261215`). Pin the release in `bootstrap.py` if you need the SBOM to match the build exactly.
* Some Bootswatch themes import web fonts from `fonts.googleapis.com` when a user opens Delve. Those fonts are not shipped.
