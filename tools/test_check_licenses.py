# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Tests for tools/check_licenses.py. Run: python -m unittest discover -s tools -p "test_*.py"

No network, no installed packages needed: distributions are faked.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from email.message import Message
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_licenses as chk  # noqa: E402


class FakeDist:
    def __init__(self, name, version="1.0", license_expression=None, license_field=None,
                 classifiers=(), files=()):
        msg = Message()
        msg["Name"] = name
        if license_expression:
            msg["License-Expression"] = license_expression
        if license_field:
            msg["License"] = license_field
        for c in classifiers:
            msg["Classifier"] = c
        self.metadata = msg
        self.version = version
        self.files = [PurePosixPath(f) for f in files]


class Isolated(unittest.TestCase):
    """Run each test with empty review tables."""

    def setUp(self):
        self._saved = (
            dict(chk.REVIEWED_PACKAGES), dict(chk.REVIEWED_NPM),
            dict(chk.REVIEWED_VENDORED), dict(chk.PROVISIONAL),
        )
        for table in (chk.REVIEWED_PACKAGES, chk.REVIEWED_NPM, chk.REVIEWED_VENDORED, chk.PROVISIONAL):
            table.clear()

    def tearDown(self):
        for table, saved in zip(
            (chk.REVIEWED_PACKAGES, chk.REVIEWED_NPM, chk.REVIEWED_VENDORED, chk.PROVISIONAL),
            self._saved,
        ):
            table.clear()
            table.update(saved)


class AllowList(Isolated):
    def test_allowed(self):
        for lic in ("MIT", "BSD-3-Clause", "ISC", "Apache-2.0", "Zlib", "0BSD", "ZPL-2.1", "OFL-1.1", "CC0-1.0"):
            self.assertEqual(chk.check_distributions([FakeDist("ok", license_expression=lic)]), [], lic)

    def test_blocked_licences_fail(self):
        for lic in ("GPL-3.0-only", "AGPL-3.0-or-later", "SSPL-1.0", "EUPL-1.2", "CC-BY-SA-4.0", "CC-BY-NC-4.0"):
            problems = chk.check_distributions([FakeDist("bad", license_expression=lic)])
            self.assertTrue(problems and "BLOCKED" in problems[0], (lic, problems))

    def test_blocked_is_not_cleared_by_a_review_entry(self):
        chk.REVIEWED_PACKAGES[("bad", "1.0")] = "wrongly reviewed"
        problems = chk.check_distributions([FakeDist("bad", license_expression="GPL-3.0-only")])
        self.assertTrue(problems)

    def test_unknown_licence_is_not_covered(self):
        problems = chk.check_distributions([FakeDist("odd", license_expression="bzip2-1.0.6")])
        self.assertIn("NOT COVERED BY POLICY", problems[0])

    def test_no_metadata_needs_review(self):
        problems = chk.check_distributions([FakeDist("blank")])
        self.assertIn("NEEDS REVIEW", problems[0])
        chk.REVIEWED_PACKAGES[("blank", "1.0")] = "read the LICENSE file: MIT"
        self.assertEqual(chk.check_distributions([FakeDist("blank")]), [])

    def test_review_entry_is_by_exact_version(self):
        chk.REVIEWED_PACKAGES[("blank", "1.0")] = "read the LICENSE file: MIT"
        self.assertTrue(chk.check_distributions([FakeDist("blank", version="1.1")]))


class ReviewedOnly(Isolated):
    def test_lgpl_and_mpl_need_an_entry(self):
        for lic in ("LGPL-3.0-or-later", "MPL-2.0", "CC-BY-4.0"):
            dist = FakeDist("rev", license_expression=lic)
            self.assertIn("NEEDS REVIEW", chk.check_distributions([dist])[0], lic)
            chk.REVIEWED_PACKAGES[("rev", "1.0")] = "reason"
            self.assertEqual(chk.check_distributions([dist]), [], lic)
            chk.REVIEWED_PACKAGES.clear()

    def test_legacy_lgpl_classifier(self):
        dist = FakeDist("rev", classifiers=["License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)"])
        self.assertIn("NEEDS REVIEW", chk.check_distributions([dist])[0])


class DualLicences(Isolated):
    """Grant, 2026-12-23: all options allowed means no entry. Any option outside it needs an entry."""

    def test_all_options_allowed_needs_no_entry(self):
        dist = FakeDist("dual", license_expression="Apache-2.0 OR BSD-3-Clause")
        self.assertEqual(chk.check_distributions([dist]), [])

    def test_option_outside_allow_list_fails_without_entry(self):
        dist = FakeDist("jszip-like", license_expression="MIT OR GPL-3.0-or-later")
        problems = chk.check_distributions([dist])
        self.assertTrue(problems and "NEEDS REVIEW" in problems[0], problems)

    def test_option_outside_allow_list_passes_with_entry_naming_the_choice(self):
        dist = FakeDist("jszip-like", version="3.10.2", license_expression="MIT OR GPL-3.0-or-later")
        chk.REVIEWED_PACKAGES[("jszip-like", "3.10.2")] = "Dual. We take MIT."
        self.assertEqual(chk.check_distributions([dist]), [])

    def test_or_with_review_only_option_needs_entry(self):
        dist = FakeDist("mixed", license_expression="MIT OR LGPL-3.0-only")
        self.assertTrue(chk.check_distributions([dist]))

    def test_all_options_blocked_fails(self):
        dist = FakeDist("copyleft", license_expression="GPL-2.0-only OR GPL-3.0-only")
        self.assertIn("BLOCKED", chk.check_distributions([dist])[0])

    def test_malformed_leaf_inside_or_fails(self):
        dist = FakeDist("sneaky", license_expression="MIT OR Some Custom Text")
        self.assertTrue(chk.check_distributions([dist]))

    def test_and_with_blocked_fails(self):
        dist = FakeDist("both", license_expression="MIT AND GPL-3.0-only")
        self.assertTrue(chk.check_distributions([dist]))

    def test_npm_or_expression(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "package-lock.json"
            lock.write_text(json.dumps({"packages": {
                "": {"name": "root"},
                "node_modules/jszip": {"version": "3.10.2", "license": "(MIT OR GPL-3.0-or-later)"},
            }}))
            self.assertTrue(chk.check_npm_lock(lock))
            chk.REVIEWED_NPM[("jszip", "3.10.2")] = "Dual. We take MIT."
            self.assertEqual(chk.check_npm_lock(lock), [])


class NativeLibraries(Isolated):
    """Grant, 2026-12-23: a *.libs/ or .dylibs/ folder in RECORD means the wheel must be named in the notices."""

    def numpy_like(self, name="numpy"):
        return FakeDist(
            name, version="2.0", license_expression="BSD-3-Clause",
            files=[f"{name}/__init__.py", f"{name}.libs/libopenblas-r0-abc.so", f"{name}-2.0.dist-info/METADATA"],
        )

    def test_missing_from_notices_fails(self):
        problems = chk.check_native_notices([self.numpy_like()], "# Third-party notices\n\n## Python packages\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("numpy 2.0", problems[0])

    def test_named_in_notices_passes(self):
        text = "# Third-party notices\n\n## Bundled native libraries\n\n### numpy\n\n* OpenBLAS: BSD-3-Clause\n"
        self.assertEqual(chk.check_native_notices([self.numpy_like()], text), [])

    def test_a_table_row_is_not_enough(self):
        text = "# Notices\n\n| numpy | 2.0 | BSD-3-Clause |\n"
        self.assertTrue(chk.check_native_notices([self.numpy_like()], text))

    def test_dylibs_folder(self):
        dist = FakeDist("pandas", license_expression="BSD-3-Clause", files=["pandas.dylibs/libx.dylib"])
        self.assertTrue(chk.check_native_notices([dist], "# Notices\n"))

    def test_nested_libs_folder_anywhere_in_the_path(self):
        # A *.libs or .dylibs folder inside the package counts, not only at the top.
        for path in (
            "pkg/vendor/deep.libs/libx.so",
            "pkg/.dylibs/libx.dylib",
            "data/lib/pkg_x.libs/sub/libx.so.1",
        ):
            dist = FakeDist("nested", license_expression="MIT", files=["nested/__init__.py", path])
            self.assertTrue(chk.bundles_native_libraries(dist), path)
            self.assertTrue(chk.check_native_notices([dist], "# Notices\n"), path)
            self.assertEqual(chk.check_native_notices([dist], "### nested\n"), [], path)

    def test_a_file_named_like_a_libs_folder_does_not_count(self):
        dist = FakeDist("plain", license_expression="MIT", files=["plain/notes.libs", "plain/x.dylibs"])
        self.assertFalse(chk.bundles_native_libraries(dist))

    def test_underscore_and_dash_names_match(self):
        dist = FakeDist("psycopg2-binary", license_expression="MIT", files=["psycopg2_binary.libs/libpq.dll"])
        self.assertEqual(chk.check_native_notices([dist], "### psycopg2_binary\n"), [])

    def test_own_compiled_extension_needs_nothing(self):
        dist = FakeDist("fast", license_expression="MIT", files=["fast/_speedups.cpython-314-x86_64-linux-gnu.so", "fast/__init__.py"])
        self.assertEqual(chk.check_native_notices([dist], "# Notices\n"), [])

    def test_known_bundle_without_a_libs_folder(self):
        dist = FakeDist("cryptography", license_expression="Apache-2.0 OR BSD-3-Clause", files=["cryptography/__init__.py"])
        self.assertTrue(chk.check_native_notices([dist], "# Notices\n"))
        self.assertEqual(chk.check_native_notices([dist], "### cryptography\n"), [])

    def test_no_review_entry_needed_for_allowed_licences(self):
        self.assertEqual(chk.check_distributions([self.numpy_like()]), [])


class BundledLgpl(Isolated):
    def test_bundled_lgpl_needs_a_review_entry_on_the_bundler(self):
        saved = dict(chk.NATIVE_BUNDLERS)
        try:
            chk.NATIVE_BUNDLERS["wheelx"] = [("libfoo", "LGPL-2.1-or-later", "")]
            dist = FakeDist("wheelx", license_expression="MIT")
            problems = chk.check_distributions([dist])
            self.assertTrue(problems and "bundles LGPL libraries" in problems[0], problems)
            chk.REVIEWED_PACKAGES[("wheelx", "1.0")] = "bundles LGPL libfoo, unmodified, replaceable"
            self.assertEqual(chk.check_distributions([dist]), [])
        finally:
            chk.NATIVE_BUNDLERS.clear()
            chk.NATIVE_BUNDLERS.update(saved)


class RuledLicences(Isolated):
    """Grant rulings of 2026-12-23."""

    def test_tcl_blueoak_and_microsoft_terms_are_allowed(self):
        for lic in ("TCL", "BlueOak-1.0.0", "BSD-3-Clause AND TCL", "Microsoft Software License Terms"):
            self.assertEqual(chk.check_distributions([FakeDist("ok", license_expression=lic)]), [], lic)

    def test_licence_texts_exist(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import sbom
        for filename, _title in sbom.LICENCE_TEXTS:
            text = (sbom.ROOT / "sbom" / "licenses" / filename).read_text(encoding="utf-8")
            self.assertGreater(len(text.strip()), 20, filename)


class VendoredAndLock(Isolated):
    def write(self, tmp, components):
        path = Path(tmp) / "vendored.cdx.json"
        path.write_text(json.dumps({"components": components}))
        return path

    def test_vendored_blocked_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, [{"name": "lib", "version": "1", "licenses": [{"license": {"id": "GPL-3.0-only"}}]}])
            self.assertIn("BLOCKED", chk.check_vendored(path)[0])

    def test_vendored_without_licence_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(chk.check_vendored(self.write(tmp, [{"name": "lib", "version": "1"}])))

    def test_vendored_mit_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, [{"name": "lib", "version": "1", "licenses": [{"license": {"id": "MIT"}}]}])
            self.assertEqual(chk.check_vendored(path), [])

    def test_provisional_passes_but_warns(self):
        chk.PROVISIONAL[("vendored", "lib", "1")] = "ask Grant"
        warnings: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, [{"name": "lib", "version": "1", "licenses": [{"license": {"id": "BlueOak-1.0.0"}}]}])
            self.assertEqual(chk.check_vendored(path, warnings), [])
        self.assertIn("PROVISIONAL", warnings[0])

    def test_npm_lock_blocked_and_missing_licence(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "package-lock.json"
            lock.write_text(json.dumps({"packages": {
                "": {},
                "node_modules/a": {"version": "1.0.0", "license": "AGPL-3.0"},
                "node_modules/b": {"version": "1.0.0"},
                "node_modules/c": {"version": "1.0.0", "license": "MIT"},
            }}))
            problems = chk.check_npm_lock(lock)
            self.assertEqual(len(problems), 2)
            self.assertTrue(any("npm a 1.0.0: BLOCKED" in p for p in problems))
            self.assertTrue(any("npm b 1.0.0: NEEDS REVIEW" in p for p in problems))

    def test_lock_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "requirements.lock.txt"
            lock.write_text("# c\nfoo==1.0\nbar==2.0\nwinonly==3.0; sys_platform == \"win32\"\n")
            dists = [FakeDist("foo", "1.0"), FakeDist("bar", "2.1"), FakeDist("extra", "1")]
            if sys.platform == "win32":
                dists.append(FakeDist("winonly", "3.0"))
            problems = chk.check_lock_match(lock, dists)
            self.assertEqual(len(problems), 2)


if __name__ == "__main__":
    unittest.main()
