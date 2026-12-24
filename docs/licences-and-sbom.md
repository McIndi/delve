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
| `sbom/licenses/` | Licence texts that the notices carry (TCL, Blue Oak, LGPL, the requests NOTICE). |
| `tools/check_notices_open.py` | Fails while the notices contain an `OPEN:` line. For the closed release. |
| `tools/release_assets.py` | Names every file the release uploads and fails when one is missing. |

## Update a dependency

1. Change the range in `requirements.txt` if needed.
2. In a clean venv: `pip install -r requirements.txt`, run the tests, then write the new pins:
   `pip list --format=freeze`, drop `pip`, and keep the `; sys_platform == "win32"` marker on `colorama` and `pywin32` (`tzdata` is needed on Linux too, by croniter).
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

Check the notices against that platform's SBOM:

```sh
python tools/sbom.py notices --sbom dist/sbom/delve-<version>-<platform>.cdx.json --check --platform linux   # or windows
```

Rows in the notices carry a Platform column with three labels. `windows` or `linux` means the entry is evidenced for that platform only (a Python package the lock marks `sys_platform == "win32"`, or a vendored runtime entry that was found in one platform's runtime). `any` means no platform restriction is recorded. It does not claim that either build contains the entry. The check compares the SBOM of one platform with the rows marked `any` or that platform. They must be equal both ways. A row cannot hide by claiming the wrong platform. The checked-in notices are the union of a Windows SBOM and a Linux SBOM: build both and pass both `--sbom` files to `notices --write`.

The check covers Python packages, npm packages and vendored entries. It does not compare the contents of bundled native libraries per platform. The "Bundled native libraries" section says which wheels were read (the Windows x86_64 and Linux x86_64 manylinux CPython 3.14 wheels at the pinned versions) and what is not covered (macOS, arm64, musl). A per-platform inventory comparison is separate follow-up work.

The result is one CycloneDX 1.6 JSON file. It joins three parts:

* `cyclonedx-py environment` on the Python environment (the interpreter you pass in).
* `cyclonedx-npm --package-lock-only --omit dev` on `package-lock.json`: the packages that go into the web bundle.
* `sbom/vendored.cdx.json`.

The release workflow (`.github/workflows/release.yml`) runs `bootstrap.py all` on Windows and Linux. The `sbom` step of `bootstrap.py` runs the licence check and the SBOM build against the interpreter inside the zip. Each platform builds two SBOMs and two notices files. The full archive gets the SBOM and notices for everything in it, runtime included. The update archive has no `python/` folder, so it gets an SBOM and notices without Python packages and without runtime entries, and it does not ship `sbom/vendored.cdx.json`. Both SBOMs go to `dist/sbom/`.

Archives are staged from an explicit allow-list of paths in `bootstrap.py` (`STAGE_DIRS`, `STAGE_FILES`). A stray `.env`, `.sbom-tools`, `.venv` or any new top-level file is not copied, and the build fails if one is found in the tree before either zip is made. The runtime folder `python/` is checked too: every top-level entry listed in `top_level` in `python-runtime.lock.json` must be there and no other entry may be (an entry may be listed in `top_level_optional` to allow it to be absent; the list is empty because every entry was read from the pinned archive), and no `.env*`, `.venv*`, `.sbom-tools*`, `.git`, `*.log`, `*.sqlite3` or tool cache folder may be inside it.

Before each zip is made, the build also checks that every shipped inventory (`sbom/*.cdx.json`, including `vendored.cdx.json`, and `THIRD_PARTY_NOTICES.md`) lists only what the archive holds. A stripped runtime (no `_dbm`) must not be listed with Berkeley DB, in the SBOM, the notices or the vendored file, and the update archive must not list any runtime entry or Python package. The build fails on a mismatch.

`tools/release_assets.py --version X.Y.Z` checks the exact version (an anchored match, never a substring) and names the nine files to upload: per platform a full zip, an update zip, a full SBOM and an update SBOM, plus `THIRD_PARTY_NOTICES.md`. It opens each zip, checks that it holds the matching SBOM and notices, parses the SBOM inside the zip (CycloneDX 1.6, this version) and requires it to list the same components and versions as the SBOM asset for that archive. It also checks that each SBOM asset is CycloneDX 1.6 for that version. It fails on any missing, extra or wrong file. The `release-check` job runs it on every pull request and push, with no release created. The `release` job runs it again before `gh release create`, and is the only job with `contents: write`. All other jobs have `contents: read`. `--clobber` stays because a re-run after a partial upload must replace the files already attached. All actions in `release.yml` and `tests.yml` are pinned to full commit SHAs, and `pip` is pinned to an exact version.

## OPEN lines and the closed release

A fact nobody has proven yet is an `OPEN:` line in the notices, in the form `OPEN: <component>: <missing fact>`. The lines come from `OPEN_NOTES` and `PROVISIONAL` in `tools/check_licenses.py`. The source repo and the free AGPL release may carry them. A closed-build release must not. `release.yml` has a step for that (`python3 tools/check_notices_open.py`). It is disabled with `if: ${{ false }}` because this repo has no closed release path yet. Enable it in the closed release workflow. Remove an OPEN line only when the fact is proven.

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
* The release zips bundle python-build-standalone, pinned in `python-runtime.lock.json` (release tag, exact file name and SHA-256 per platform). `bootstrap.py` downloads exactly those files. It checks the name and the SHA-256 again at extraction time, whatever put the file in the downloads folder, deletes a file that does not match and fails the build. To update the runtime, copy new names and hashes from the release `SHA256SUMS`, update `sbom/vendored.cdx.json`, and rebuild the notices.
* Pinned: GitHub actions (SHAs), the base images in the `Dockerfile` and the `postgres` service image in `tests.yml` (digests, with the tag in a comment), `pip` and the Python and npm packages (locks). Not pinned: apt packages inside the base images, the npm that ships with the node image, and the `ubuntu-latest` and `windows-latest` runner images (GitHub controls them). `container-build.yml` and `pages.yml` still use tags and are not part of the release path.
* Some Bootswatch themes import web fonts from `fonts.googleapis.com` when a user opens Delve. Those fonts are not shipped.

## Berkeley DB and closed builds

The Linux Python runtime links Berkeley DB (Sleepycat licence, clause 3) into the `_dbm` extension module. Delve imports neither `dbm` nor `shelve` (a test checks the repo). The free AGPL release may keep `_dbm`. A closed build must not: run `python bootstrap.py all --strip-dbm ...`. It removes `_dbm` from the runtime and fails the build if the runtime tree is missing or any `_dbm*` file is left. When the archive was stripped, the SBOM, the notices and the shipped `vendored.cdx.json` drop the `berkeley-db` entry and its OPEN line. For a build that was not stripped they keep both. Windows runtimes have no `_dbm`. The OPEN line for Berkeley DB stays in the checked-in notices until a closed-build workflow exists and uses that flag.
