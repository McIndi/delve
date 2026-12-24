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
| both | 1.0 | MIT | any |  |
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
        problems = self.run_compare([comp("both", "1.0")], "linux", NOTICES + "| gone | 1 | MIT | any |  |\n")
        self.assertTrue(any("row not in the linux SBOM: gone" in p for p in problems), problems)

    def test_version_or_licence_change_fails(self):
        self.assertTrue(self.run_compare([comp("both", "1.1"), comp("winonly", "2.0")], "windows"))
        self.assertTrue(self.run_compare([comp("both", "1.0", "Apache-2.0"), comp("winonly", "2.0")], "windows"))

    def test_row_cannot_hide_under_the_wrong_platform(self):
        hidden = NOTICES.replace("| both | 1.0 | MIT | any |", "| both | 1.0 | MIT | windows |")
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
    VERSION = "1.0.0"

    def sbom_json(self, version=None):
        import json
        return json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.6",
                           "metadata": {"component": {"version": version or self.VERSION}},
                           "components": [{"name": "x"}]})

    def make_zip(self, path: Path, plat: str, update: bool, version=None, content=None):
        import zipfile
        v = version or self.VERSION
        sbom_name = f"sbom/delve-{v}-{plat}{'-update' if update else ''}.cdx.json"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(sbom_name, content if content is not None else self.sbom_json(v))
            z.writestr("THIRD_PARTY_NOTICES.md", "n")
            z.writestr("LICENSE", "l")
            if not update:
                z.writestr("python/python.exe", "p")

    def build_tree(self, root: Path, skip: str | None = None):
        v = self.VERSION
        for plat in assets.PLATFORMS:
            folder = root / "dist" / f"{plat}-dist"
            (folder / "sbom").mkdir(parents=True)
            if skip != f"DELVE_v{v}_cpython-3.15.3_{plat}.zip":
                self.make_zip(folder / f"DELVE_v{v}_cpython-3.15.3_{plat}.zip", plat, False)
            self.make_zip(folder / f"DELVE_v{v}_{plat}_update.zip", plat, True)
            for name in (f"delve-{v}-{plat}.cdx.json", f"delve-{v}-{plat}-update.cdx.json"):
                if skip != name:
                    (folder / "sbom" / name).write_text(self.sbom_json(), encoding="utf-8")
        (root / "THIRD_PARTY_NOTICES.md").write_text("notices")

    def run_assets(self, root: Path, version=None):
        return assets.assets(root / "dist", root / "THIRD_PARTY_NOTICES.md", self.VERSION if version is None else version)

    def test_names_every_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            found, problems = self.run_assets(root)
            self.assertEqual(problems, [])
            self.assertEqual(len(found), 9)
            self.assertTrue(all(p.is_file() for p in found))

    def test_missing_file_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root, skip="delve-1.0.0-linux-update.cdx.json")
            _found, problems = self.run_assets(root)
            self.assertTrue(any("linux: expected exactly one update SBOM" in p for p in problems), problems)

    def test_wrong_version_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            _found, problems = self.run_assets(root, "2.0.0")
            self.assertTrue(problems)

    def test_version_is_compared_exactly_not_by_substring(self):
        # Files for 1.0.10 must not satisfy a release of 1.0.1, and 1.0.0 must not satisfy 1.0.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.VERSION = "1.0.10"
            try:
                self.build_tree(root)
            finally:
                self.VERSION = "1.0.0"
            _found, problems = self.run_assets(root, "1.0.1")
            self.assertTrue(problems)
            self.assertEqual(self.run_assets(root, "1.0.10")[1], [])

    def test_version_must_be_major_minor_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            for bad in ("1.0", "v1.0.0", "1.0.0-rc1", "1.0.*", ""):
                self.assertTrue(self.run_assets(root, bad)[1], bad)

    def test_extra_zip_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            (root / "dist" / "linux-dist" / "DELVE_v1.0.0_cpython-3.15.3_linux.zip.bak.zip").write_bytes(b"x")
            self.assertTrue(any("unexpected file" in p for p in self.run_assets(root)[1]))

    def test_corrupt_zip_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            (root / "dist" / "windows-dist" / "DELVE_v1.0.0_windows_update.zip").write_bytes(b"not a zip")
            self.assertTrue(any("not a readable zip" in p for p in self.run_assets(root)[1]))

    def test_update_zip_with_python_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            self.make_zip(root / "dist" / "linux-dist" / "DELVE_v1.0.0_linux_update.zip", "linux", False)
            self.assertTrue(any("update archive but contains python/" in p for p in self.run_assets(root)[1]))

    def test_embedded_sbom_that_differs_from_the_asset_fails(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            other = json.loads(self.sbom_json())
            other["components"] = [{"name": "x", "version": ""}, {"name": "berkeley-db", "version": "1"}]
            self.make_zip(root / "dist" / "linux-dist" / "DELVE_v1.0.0_cpython-3.15.3_linux.zip", "linux", False,
                          content=json.dumps(other))
            problems = self.run_assets(root)[1]
            self.assertTrue(any("embedded SBOM lists berkeley-db" in p for p in problems), problems)

    def test_embedded_sbom_missing_a_component_fails(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            fewer = json.loads(self.sbom_json())
            fewer["components"] = []
            self.make_zip(root / "dist" / "windows-dist" / "DELVE_v1.0.0_windows_update.zip", "windows", True,
                          content=json.dumps(fewer))
            problems = self.run_assets(root)[1]
            self.assertTrue(any("embedded SBOM lacks x" in p for p in problems), problems)

    def test_embedded_sbom_that_is_not_json_or_not_cyclonedx_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            zpath = root / "dist" / "linux-dist" / "DELVE_v1.0.0_linux_update.zip"
            self.make_zip(zpath, "linux", True, content="{not json")
            self.assertTrue(any("not valid JSON" in p for p in self.run_assets(root)[1]))
            self.make_zip(zpath, "linux", True, content='{"bomFormat": "SPDX"}')
            self.assertTrue(any("not CycloneDX 1.6" in p for p in self.run_assets(root)[1]))

    def test_sbom_for_another_version_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            (root / "dist" / "linux-dist" / "sbom" / "delve-1.0.0-linux.cdx.json").write_text(self.sbom_json("0.9.9"))
            self.assertTrue(any("is for version" in p for p in self.run_assets(root)[1]))

    def test_main_requires_version_and_exits_nonzero_on_problems(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build_tree(root)
            args = ["--dist", str(root / "dist"), "--notices", str(root / "THIRD_PARTY_NOTICES.md")]
            with self.assertRaises(SystemExit):
                assets.main(args)
            self.assertEqual(assets.main(args + ["--version", "9.9.9"]), 1)


class WorkflowFiles(unittest.TestCase):
    """The workflows must keep their pins, permissions and dry run."""

    def read(self, name: str) -> str:
        return (sbom.ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")

    def test_actions_in_release_and_tests_are_pinned_to_shas(self):
        import re
        for name in ("release.yml", "tests.yml"):
            for use in re.findall(r"uses:\s*(\S+)", self.read(name)):
                self.assertRegex(use, r"@[0-9a-f]{40}$", f"{name}: {use}")

    def test_release_job_has_declared_write_and_the_rest_read(self):
        text = self.read("release.yml")
        self.assertRegex(text, r"(?m)^permissions:\n  contents: read")
        release = text[text.index("\n  release:\n"):]
        self.assertIn("contents: write", release.split("steps:")[0])
        self.assertEqual(text.count("contents: write"), 1)

    def test_pull_requests_run_a_dry_run_without_a_release(self):
        text = self.read("release.yml")
        self.assertIn("pull_request:", text)
        check = text[text.index("\n  release-check:\n"):text.index("\n  release:\n")]
        self.assertIn("tools/release_assets.py", check)
        self.assertNotIn("gh release create", check)
        release = text[text.index("\n  release:\n"):]
        self.assertIn("github.event_name == 'push'", release)

    def test_validation_comes_before_the_release_is_created(self):
        release = self.read("release.yml")
        release = release[release.index("\n  release:\n"):]
        self.assertLess(release.index("tools/release_assets.py"), release.index("gh release create"))

    def test_tee_steps_use_pipefail(self):
        text = self.read("release.yml")
        for block in text.split("      - name:")[1:]:
            if "| tee" in block:
                self.assertIn("set -euo pipefail", block)
                self.assertIn("shell: bash", block)

    def test_images_are_pinned_by_digest(self):
        import re
        for line in (sbom.ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines():
            if line.startswith("FROM "):
                self.assertRegex(line, r"@sha256:[0-9a-f]{64}", line)
        self.assertRegex(self.read("tests.yml"), r"image: postgres:16@sha256:[0-9a-f]{64}")


class SbomForArchives(unittest.TestCase):
    """The SBOM and notices list what an archive holds, and the Berkeley DB entry follows the strip."""

    @classmethod
    def setUpClass(cls):
        import json
        cls.vendored = json.loads((sbom.ROOT / "sbom" / "vendored.cdx.json").read_text(encoding="utf-8"))

    def names(self, **kw):
        merged = sbom.merge([self.vendored], **kw)
        return merged, {c["name"] for c in merged["components"]}

    def test_berkeley_db_is_kept_with_its_open_line_when_not_stripped(self):
        merged, names = self.names(platform="linux")
        self.assertIn("berkeley-db", names)
        text = sbom.render(merged["components"])
        self.assertRegex(text, r"(?m)^\* OPEN: vendored berkeley-db")

    def test_berkeley_db_is_dropped_everywhere_when_stripped(self):
        merged, names = self.names(platform="linux", without=["berkeley-db"])
        self.assertNotIn("berkeley-db", names)
        text = sbom.render(merged["components"])
        self.assertNotRegex(text, r"(?m)^\* OPEN: vendored berkeley-db")
        self.assertNotIn("Sleepycat", text)

    def test_windows_never_lists_berkeley_db(self):
        _merged, names = self.names(platform="windows")
        self.assertNotIn("berkeley-db", names)

    def test_update_archive_has_no_runtime_entries(self):
        merged, names = self.names(platform="linux", no_runtime=True)
        self.assertEqual(names, {"bootswatch-themes"})
        text = sbom.render(merged["components"])
        self.assertNotRegex(text, r"(?m)^\* OPEN:")

    def test_any_is_defined_as_no_recorded_restriction(self):
        text = sbom.render(sbom.merge([self.vendored], platform="linux")["components"])
        self.assertIn("no platform restriction is recorded", text)
        self.assertNotIn("listed for both", text)
        guide = (sbom.ROOT / "docs" / "licences-and-sbom.md").read_text(encoding="utf-8")
        self.assertIn("`any` means no platform restriction is recorded", guide)

    def test_platform_labels_are_only_any_linux_windows(self):
        for comp in self.vendored["components"]:
            self.assertIn(sbom.prop(comp, "delve:platform"), ("any", "linux", "windows"), comp["name"])
            self.assertIn(sbom.prop(comp, "delve:part"), ("runtime", "app"), comp["name"])


class RunHelperTests(unittest.TestCase):
    def test_timeout_gives_short_message(self):
        with self.assertRaises(SystemExit) as ctx:
            sbom._run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)
        self.assertIn("timed out after 1 seconds", str(ctx.exception))

    def test_failure_gives_short_message(self):
        with self.assertRaises(SystemExit) as ctx:
            sbom._run([sys.executable, "-c", "import sys; sys.exit(4)", "--token=SECRET123"])
        self.assertIn("exit code 4", str(ctx.exception))
        self.assertNotIn("SECRET123", str(ctx.exception))

    def test_no_shell_in_tools(self):
        for path in Path(__file__).parent.glob("*.py"):
            if not path.name.startswith("test_"):
                self.assertNotIn("shell=True", path.read_text(encoding="utf-8"), path.name)


if __name__ == "__main__":
    unittest.main()
