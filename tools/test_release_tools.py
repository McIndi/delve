# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""Tests for tools/sbom.py (notices comparison), check_notices_open.py and release_assets.py.

Run: python -m unittest discover -s tools -p "test_*.py"
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_notices_open as opens  # noqa: E402
import release_assets as assets  # noqa: E402
import sbom  # noqa: E402


def comp(name, version, licence="MIT"):
    return {"name": name, "version": version, "purl": f"pkg:pypi/{name}@{version}",
            "licenses": [{"license": {"id": licence}}]}


NOTICES = """# Third-party notices

| Name | Version | Licence | Platform | Source |
| --- | --- | --- | --- | --- |
| both | 1.0 | MIT | all |  |
| winonly | 2.0 | MIT | windows |  |
"""
LOCK = 'both==1.0\nwinonly==2.0; sys_platform == "win32"\n'


class NoticesCompare(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lock = Path(self.tmp.name) / "requirements.lock.txt"
        self.lock.write_text(LOCK)

    def tearDown(self):
        self.tmp.cleanup()

    def run_compare(self, components, platform, notices=NOTICES):
        return sbom.compare(components, notices, platform, self.lock)

    def test_windows_sbom_matches(self):
        self.assertEqual(self.run_compare([comp("both", "1.0"), comp("winonly", "2.0")], "windows"), [])

    def test_linux_sbom_matches_without_the_windows_row(self):
        self.assertEqual(self.run_compare([comp("both", "1.0")], "linux"), [])

    def test_linux_sbom_with_a_windows_only_package_fails(self):
        problems = self.run_compare([comp("both", "1.0"), comp("winonly", "2.0")], "linux")
        self.assertTrue(any("not in THIRD_PARTY_NOTICES.md for linux: winonly" in p for p in problems), problems)

    def test_windows_sbom_missing_a_row_fails(self):
        problems = self.run_compare([comp("both", "1.0")], "windows")
        self.assertTrue(any("row not in the windows SBOM: winonly" in p for p in problems), problems)

    def test_stale_all_row_fails(self):
        problems = self.run_compare([comp("both", "1.0")], "linux", NOTICES + "| gone | 1 | MIT | all |  |\n")
        self.assertTrue(any("row not in the linux SBOM: gone" in p for p in problems), problems)

    def test_version_or_licence_change_fails(self):
        self.assertTrue(self.run_compare([comp("both", "1.1"), comp("winonly", "2.0")], "windows"))
        self.assertTrue(self.run_compare([comp("both", "1.0", "Apache-2.0"), comp("winonly", "2.0")], "windows"))

    def test_row_cannot_hide_under_the_wrong_platform(self):
        hidden = NOTICES.replace("| both | 1.0 | MIT | all |", "| both | 1.0 | MIT | windows |")
        problems = self.run_compare([comp("both", "1.0"), comp("winonly", "2.0")], "windows", hidden)
        self.assertTrue(any("marks both as windows" in p for p in problems), problems)


class OpenLines(unittest.TestCase):
    def test_no_open_line_passes(self):
        self.assertEqual(opens.open_lines("# Notices\n\nAll proven.\n"), [])

    def test_open_line_is_found(self):
        lines = opens.open_lines("x\n* OPEN: libfoo: licence file not read\ny\n")
        self.assertEqual([n for n, _ in lines], [2])

    def test_main_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "n.md"
            path.write_text("fine\n", encoding="utf-8")
            self.assertEqual(opens.main([str(path)]), 0)
            path.write_text("* OPEN: libfoo: licence file not read\n", encoding="utf-8")
            self.assertEqual(opens.main([str(path)]), 1)

    def test_prose_mentioning_open_does_not_count(self):
        self.assertEqual(opens.open_lines("Each line starts with OPEN: and names the component.\nopen question\n"), [])

    def test_the_committed_notices_use_the_marker_correctly(self):
        text = (sbom.ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for _number, line in opens.open_lines(text):
            self.assertTrue(opens.WELL_FORMED.match(line), line)


class ReleaseAssets(unittest.TestCase):
    def build_tree(self, root: Path, skip: str | None = None):
        for plat in assets.PLATFORMS:
            folder = root / "dist" / f"{plat}-dist"
            (folder / "sbom").mkdir(parents=True)
            files = [
                folder / f"DELVE_v1.0_cpython-3.15.3_{plat}.zip",
                folder / f"DELVE_v1.0_{plat}_update.zip",
                folder / "sbom" / f"delve-1.0-{plat}.cdx.json",
            ]
            for f in files:
                if skip and f.name == skip:
                    continue
                f.write_bytes(b"x")
        (root / "THIRD_PARTY_NOTICES.md").write_text("notices")

    def test_names_every_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            found, problems = assets.assets(root / "dist", root / "THIRD_PARTY_NOTICES.md", "1.0")
            self.assertEqual(problems, [])
            self.assertEqual(len(found), 7)
            self.assertTrue(all(p.is_file() for p in found))

    def test_missing_file_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root, skip="delve-1.0-linux.cdx.json")
            _found, problems = assets.assets(root / "dist", root / "THIRD_PARTY_NOTICES.md")
            self.assertTrue(any("linux: expected exactly one SBOM" in p for p in problems), problems)

    def test_wrong_version_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            _found, problems = assets.assets(root / "dist", root / "THIRD_PARTY_NOTICES.md", "2.0")
            self.assertTrue(problems)

    def test_extra_zip_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            (root / "dist" / "linux-dist" / "DELVE_v0.9_cpython-3.14.1_linux.zip").write_bytes(b"x")
            _found, problems = assets.assets(root / "dist", root / "THIRD_PARTY_NOTICES.md")
            self.assertTrue(problems)


if __name__ == "__main__":
    unittest.main()
