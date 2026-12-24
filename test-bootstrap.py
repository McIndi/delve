
"""
Sanity checks for delve-reorg/bootstrap.py subcommands using unittest.
"""
import shutil
import subprocess
import unittest
import tempfile
import pathlib
import sys

import bootstrap

BOOTSTRAP = pathlib.Path(__file__).parent / "bootstrap.py"
PYTHON = pathlib.Path(sys.executable)

def run_bootstrap(args, cwd=None, env=None):
    cmd = [str(PYTHON), str(BOOTSTRAP)] + args
    result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    return result


PINNED_NAME = bootstrap.load_runtime_pin(bootstrap.get_platform()[0])["name"]


class TestBootstrap(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self.tmpdir.name)
        # Create default structure
        (self.tmp_path / "build" / "downloads").mkdir(parents=True)
        (self.tmp_path / "build" / "assemble").mkdir(parents=True)
        (self.tmp_path / "build" / "assemble" / "python").mkdir(parents=True)
        (self.tmp_path / "dist").mkdir(parents=True)
        (self.tmp_path / "__pycache__").mkdir(parents=True)
        (self.tmp_path / "test.log").write_text("log")
        (self.tmp_path / "webpack.config.js").write_text("")
        (self.tmp_path / "manage.py").write_text("")
        (self.tmp_path / "requirements.txt").write_text("")

    def tearDown(self):
        self.tmpdir.cleanup()


    def test_clean_dry_run(self):
        result = run_bootstrap([
            "--dry-run", "clean", "--all", "--path", str(self.tmp_path)
        ])
        self.assertEqual(result.returncode, 0)
        self.assertTrue("Would remove" in result.stdout or result.stderr)


    def test_download_python_dry_run(self):
        downloads_dir = self.tmp_path / "build" / "downloads"
        result = run_bootstrap([
            "--dry-run", "download_python", "--target-dir", str(downloads_dir)
        ])
        self.assertEqual(result.returncode, 0)
        self.assertTrue("Would download" in result.stdout or result.stderr)


    def test_runtime_pin_names_exact_files_and_hashes(self):
        for plat in ("windows", "linux"):
            pin = bootstrap.load_runtime_pin(plat)
            self.assertEqual(pin["release_tag"], "20261215")
            self.assertIn("20261215", pin["name"])
            self.assertIn(pin["release_tag"], pin["url"])
            self.assertRegex(pin["sha256"], r"^[0-9a-f]{64}$")

    def test_runtime_pin_rejects_unpinned_platform(self):
        with self.assertRaises(RuntimeError):
            bootstrap.load_runtime_pin("darwin")

    def test_sha256_mismatch_fails_the_build_and_deletes_the_file(self):
        bad = self.tmp_path / "runtime.tar.gz"
        bad.write_bytes(b"not the pinned runtime")
        with self.assertRaises(SystemExit) as ctx:
            bootstrap.verify_sha256(bad, "0" * 64)
        self.assertEqual(ctx.exception.code, 1)
        self.assertFalse(bad.exists())

    def test_sha256_match_passes(self):
        good = self.tmp_path / "runtime.tar.gz"
        good.write_bytes(b"data")
        import hashlib
        bootstrap.verify_sha256(good, hashlib.sha256(b"data").hexdigest())
        self.assertTrue(good.exists())

    def test_strip_dbm_removes_the_module_and_verifies(self):
        self.make_runtime(self.tmp_path / "python")
        dyn = self.tmp_path / "python" / "lib" / "python3.14" / "lib-dynload"
        dyn.mkdir(parents=True)
        (dyn / "_dbm.cpython-314-x86_64-linux-gnu.so").write_bytes(b"x")
        (dyn / "_sqlite3.cpython-314-x86_64-linux-gnu.so").write_bytes(b"x")
        with self.assertRaises(SystemExit):
            bootstrap.verify_dbm_gone(self.tmp_path / "python")
        removed = bootstrap.strip_dbm(self.tmp_path / "python")
        self.assertEqual([p.name for p in removed], ["_dbm.cpython-314-x86_64-linux-gnu.so"])
        bootstrap.verify_dbm_gone(self.tmp_path / "python")
        self.assertTrue((dyn / "_sqlite3.cpython-314-x86_64-linux-gnu.so").exists())

    def make_runtime(self, python_dir):
        exe = bootstrap.runtime_python_exe(python_dir)
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"x")

    def test_strip_dbm_fails_when_the_runtime_tree_is_missing(self):
        for func in (bootstrap.strip_dbm, bootstrap.verify_dbm_gone):
            with self.assertRaises(SystemExit):
                func(self.tmp_path / "no-such-python")
        empty = self.tmp_path / "empty-python"
        empty.mkdir()
        with self.assertRaises(SystemExit):
            bootstrap.strip_dbm(empty)

    def test_runtime_has_dbm_follows_the_strip(self):
        python_dir = self.tmp_path / "python"
        self.make_runtime(python_dir)
        dyn = python_dir / "lib" / "python3.14" / "lib-dynload"
        dyn.mkdir(parents=True)
        (dyn / "_dbm.cpython-314-x86_64-linux-gnu.so").write_bytes(b"x")
        self.assertTrue(bootstrap.runtime_has_dbm(python_dir))
        bootstrap.strip_dbm(python_dir)
        self.assertFalse(bootstrap.runtime_has_dbm(python_dir))

    def extract_args(self, downloads, assemble):
        import argparse
        return argparse.Namespace(downloads_dir=downloads, assemble_dir=assemble, dry_run=False)

    def test_extract_refuses_a_tampered_pre_existing_archive(self):
        downloads = self.tmp_path / "build" / "downloads"
        assemble = self.tmp_path / "build" / "assemble2"
        planted = downloads / PINNED_NAME
        planted.write_bytes(b"not the pinned archive")
        with self.assertRaises(SystemExit):
            bootstrap.extract_python(self.extract_args(downloads, assemble))
        self.assertFalse(planted.exists(), "the bad archive must be deleted")
        self.assertFalse((assemble / "python").exists(), "nothing may be extracted")

    def test_extract_ignores_an_archive_with_another_name(self):
        import io, tarfile
        downloads = self.tmp_path / "build" / "downloads"
        assemble = self.tmp_path / "build" / "assemble3"
        other = downloads / "cpython-evil-install_only_stripped.tar.gz"
        with tarfile.open(other, "w:gz") as tar:
            info = tarfile.TarInfo("python/evil.txt")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
        with self.assertRaises(SystemExit):
            bootstrap.extract_python(self.extract_args(downloads, assemble))
        self.assertFalse((assemble / "python").exists())

    def stage(self, src, dest):
        import argparse
        bootstrap.stage_for_package(argparse.Namespace(src_root=src, dest_root=dest, dry_run=False, rename_settings=False))

    def make_source_tree(self):
        src = self.tmp_path / "src"
        (src / "delve").mkdir(parents=True)
        (src / "delve" / "app.py").write_text("x")
        (src / "delve" / ".env").write_text("SECRET=1")
        (src / "LICENSE").write_text("l")
        (src / ".env").write_text("SECRET=1")
        (src / ".env.local").write_text("SECRET=1")
        (src / ".env.example").write_text("EXAMPLE=1")
        (src / ".sbom-tools" / "Scripts").mkdir(parents=True)
        (src / ".sbom-tools" / "Scripts" / "cyclonedx-py.exe").write_bytes(b"x")
        (src / ".sbom-tools-local").mkdir()
        (src / ".venv").mkdir()
        (src / ".venv" / "pyvenv.cfg").write_text("x")
        (src / "notes-private.txt").write_text("not on the allow-list")
        (src / "db.sqlite3").write_bytes(b"x")
        return src

    def test_stray_env_and_sbom_tools_never_reach_the_staged_tree_or_an_archive(self):
        import zipfile
        src = self.make_source_tree()
        dest = self.tmp_path / "staged"
        self.stage(src, dest)
        self.assertTrue((dest / "delve" / "app.py").is_file())
        self.assertTrue((dest / "LICENSE").is_file())
        self.assertTrue((dest / ".env.example").is_file())
        for gone in (".env", ".env.local", ".sbom-tools", ".sbom-tools-local", ".venv", "notes-private.txt", "db.sqlite3"):
            self.assertFalse((dest / gone).exists(), gone)
        self.assertFalse((dest / "delve" / ".env").exists())
        bootstrap.assert_clean_tree(dest)
        archive = pathlib.Path(self.tmpdir.name) / "out"
        import shutil
        shutil.make_archive(str(archive), "zip", root_dir=dest, base_dir=".")
        names = zipfile.ZipFile(str(archive) + ".zip").namelist()
        self.assertFalse([n for n in names if ".env" in n.replace(".env.example", "") or ".sbom-tools" in n or ".venv" in n], names)

    def test_assert_clean_tree_refuses_a_planted_secret_or_tool_env(self):
        for planted in (".env", ".sbom-tools", ".venv-lic"):
            root = self.tmp_path / ("tree" + planted)
            (root / "delve").mkdir(parents=True)
            (root / "delve" / planted).mkdir() if planted != ".env" else (root / "delve" / planted).write_text("S=1")
            with self.assertRaises(SystemExit):
                bootstrap.assert_clean_tree(root)

    def test_assert_clean_tree_ignores_dotfiles_inside_python(self):
        root = self.tmp_path / "treepy"
        python_dir = self.make_full_runtime(root)
        (python_dir / self.LIB).mkdir(exist_ok=True)
        (python_dir / self.LIB / ".gitignore").write_text("x")
        bootstrap.assert_clean_tree(root)

    PLAT = bootstrap.get_platform()[0]
    LIB = "Lib" if PLAT == "windows" else "lib"

    def make_full_runtime(self, root):
        python_dir = root / "python"
        python_dir.mkdir(parents=True, exist_ok=True)
        for name in bootstrap.load_runtime_pin(self.PLAT)["top_level"]:
            if "." in name:
                (python_dir / name).write_bytes(b"x")
            else:
                (python_dir / name).mkdir(exist_ok=True)
        self.make_runtime(python_dir)
        return python_dir

    def test_runtime_subtree_is_validated_before_archiving(self):
        root = self.tmp_path / "full"
        python_dir = self.make_full_runtime(root)
        (python_dir / self.LIB).mkdir(exist_ok=True)
        (python_dir / self.LIB / ".gitignore").write_text("package dotfile is fine")
        bootstrap.assert_clean_tree(root)
        for planted in (python_dir / ".env", python_dir / self.LIB / ".venv", python_dir / self.LIB / "run.log",
                        python_dir / self.LIB / ".sbom-tools", python_dir / self.LIB / ".env.local",
                        python_dir / self.LIB / ".pytest_cache", python_dir / "stray-top-level.txt"):
            if planted.suffix in (".log", ".txt") or planted.name.startswith(".env"):
                planted.write_text("x")
            else:
                planted.mkdir()
            with self.assertRaises(SystemExit, msg=str(planted)):
                bootstrap.assert_clean_tree(root)
            if planted.is_dir():
                planted.rmdir()
            else:
                planted.unlink()
        bootstrap.assert_clean_tree(root)

    def test_runtime_layout_requires_every_listed_entry(self):
        root = self.tmp_path / "missing"
        python_dir = self.make_full_runtime(root)
        pin = bootstrap.load_runtime_pin(self.PLAT)
        victim = next(n for n in pin["top_level"] if "." not in n)  # a folder, such as share or Scripts
        shutil.rmtree(python_dir / victim)
        problems = bootstrap.runtime_tree_problems(python_dir, self.PLAT)
        self.assertTrue(any(victim in p and "missing" in p for p in problems), problems)
        with self.assertRaises(SystemExit):
            bootstrap.assert_clean_tree(root)

    def test_runtime_layout_allows_a_listed_optional_entry_to_be_absent(self):
        root = self.tmp_path / "optional"
        python_dir = self.make_full_runtime(root)
        pin = bootstrap.load_runtime_pin(self.PLAT)
        victim = next(n for n in pin["top_level"] if "." not in n)
        shutil.rmtree(python_dir / victim)
        self.assertTrue(bootstrap.runtime_tree_problems(python_dir, self.PLAT, pin))
        pin = dict(pin, top_level_optional=[victim])
        self.assertEqual(bootstrap.runtime_tree_problems(python_dir, self.PLAT, pin), [])

    def test_runtime_layout_still_rejects_an_extra_entry_when_others_are_optional(self):
        root = self.tmp_path / "extra"
        python_dir = self.make_full_runtime(root)
        pin = dict(bootstrap.load_runtime_pin(self.PLAT), top_level_optional=list(bootstrap.load_runtime_pin(self.PLAT)["top_level"]))
        (python_dir / "stray").mkdir()
        problems = bootstrap.runtime_tree_problems(python_dir, self.PLAT, pin)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("stray", problems[0])

    def test_the_pinned_layout_has_no_optional_entries_today(self):
        for plat in ("windows", "linux"):
            self.assertEqual(bootstrap.load_runtime_pin(plat)["top_level_optional"], [])

    def write_inventories(self, root, with_dbm_listed):
        import json
        sbom_dir = root / "sbom"
        sbom_dir.mkdir(parents=True, exist_ok=True)
        comps = [{"name": "bootswatch-themes", "version": "1"}]
        if with_dbm_listed:
            comps.append({"name": "berkeley-db", "version": "1"})
        (sbom_dir / "vendored.cdx.json").write_text(json.dumps({"components": comps}))
        (sbom_dir / "delve-1.0.0-x.cdx.json").write_text(json.dumps({"components": comps}))
        rows = "| bootswatch-themes | 1 | MIT | any |  |\n"
        if with_dbm_listed:
            rows += "| berkeley-db | 1 | Sleepycat | linux |  |\n* OPEN: vendored berkeley-db 1: clause 3\n"
        (root / "THIRD_PARTY_NOTICES.md").write_text(rows)

    def test_inventories_must_not_list_berkeley_db_in_a_stripped_archive(self):
        root = self.tmp_path / "stripped"
        python_dir = self.make_full_runtime(root)
        self.write_inventories(root, with_dbm_listed=True)
        problems = bootstrap.inventory_problems(root)
        self.assertEqual(len([p for p in problems if "berkeley-db" in p]), 4, problems)
        with self.assertRaises(SystemExit):
            bootstrap.assert_inventories_match(root)
        # The strip alignment: drop it from the shipped vendored file, then SBOM and notices still fail
        self.assertEqual(bootstrap.drop_from_vendored(root / "sbom" / "vendored.cdx.json", ["berkeley-db"]), ["berkeley-db"])
        self.assertFalse([p for p in bootstrap.inventory_problems(root) if "vendored.cdx.json" in p])

    def test_inventories_may_list_berkeley_db_when_the_runtime_still_has_it(self):
        root = self.tmp_path / "unstripped"
        python_dir = self.make_full_runtime(root)
        dyn = python_dir / "lib" / "python3.14" / "lib-dynload"
        dyn.mkdir(parents=True)
        (dyn / "_dbm.cpython-314-x86_64-linux-gnu.so").write_bytes(b"x")
        self.write_inventories(root, with_dbm_listed=True)
        self.assertEqual(bootstrap.inventory_problems(root), [])

    def test_update_archive_inventories_list_no_runtime_component(self):
        root = self.tmp_path / "update"
        self.write_inventories(root, with_dbm_listed=True)  # no python/ folder here
        self.assertTrue(bootstrap.inventory_problems(root))
        self.write_inventories(root, with_dbm_listed=False)
        self.assertEqual(bootstrap.inventory_problems(root), [])

    def test_use_update_sbom_swaps_in_the_update_pair(self):
        dist = self.tmp_path / "dist2"
        (dist / "sbom").mkdir(parents=True)
        (dist / "sbom" / "delve-1.0.0-linux-update.cdx.json").write_text("update")
        (dist / "sbom" / "_notices-update.md").write_text("update notices")
        assemble = self.tmp_path / "asm"
        (assemble / "sbom").mkdir(parents=True)
        (assemble / "sbom" / "delve-1.0.0-linux.cdx.json").write_text("full")
        (assemble / "sbom" / "vendored.cdx.json").write_text("runtime entries")
        (assemble / "THIRD_PARTY_NOTICES.md").write_text("full notices")
        self.assertTrue(bootstrap.use_update_sbom(assemble, dist))
        self.assertEqual(sorted(p.name for p in (assemble / "sbom").iterdir()), ["delve-1.0.0-linux-update.cdx.json"])
        self.assertEqual((assemble / "THIRD_PARTY_NOTICES.md").read_text(), "update notices")

    def test_use_update_sbom_does_nothing_without_a_built_sbom(self):
        self.assertFalse(bootstrap.use_update_sbom(self.tmp_path / "asm", self.tmp_path / "no-dist"))

    def test_delve_does_not_import_dbm_or_shelve(self):
        import re
        root = pathlib.Path(bootstrap.__file__).parent
        pattern = re.compile(r"^\s*(?:import|from)\s+(?:dbm|shelve|_dbm)\b", re.M)
        skip = {".git", "node_modules", "build", "dist", "staticfiles", ".venv", ".venv-lic", ".sbom-tools", ".sbom-tools-local"}
        for path in root.rglob("*.py"):
            if skip & set(path.relative_to(root).parts):
                continue
            self.assertIsNone(pattern.search(path.read_text(encoding="utf-8", errors="ignore")), str(path))


    def test_extract_python_dry_run(self):
        downloads_dir = self.tmp_path / "build" / "downloads"
        assemble_dir = self.tmp_path / "build" / "assemble"
        # Always create a fake tarball so extract_python finds it, even in dry run
        tarball = downloads_dir / PINNED_NAME
        tarball.write_text("")
        result = run_bootstrap([
            "--dry-run", "extract_python",
            "--downloads-dir", str(downloads_dir),
            "--assemble-dir", str(assemble_dir),
        ])
        self.assertEqual(result.returncode, 0)
        self.assertIn("Would verify SHA-256 and extract", result.stdout + result.stderr)


    def test_run_pip_install_dry_run(self):
        assemble_python_dir = self.tmp_path / "build" / "assemble" / "python"
        fake_python = assemble_python_dir / "python3"
        fake_python.write_text("")
        fake_python.chmod(0o755)
        reqs = self.tmp_path / "requirements.txt"
        result = run_bootstrap([
            "--dry-run", "run_pip_install",
            "--python-executable", str(fake_python),
            "--requirements", str(reqs),
            "--assemble-dir", str(assemble_python_dir)
        ])
        self.assertEqual(result.returncode, 0)
        self.assertTrue("Would run" in result.stdout or result.stderr)


    def test_run_npm_install_dry_run(self):
        result = run_bootstrap([
            "--dry-run", "run_npm_install",
            "--directory", str(self.tmp_path)
        ])
        self.assertEqual(result.returncode, 0)
        self.assertTrue("Would run" in result.stdout or result.stderr)


    def test_build_frontend_dry_run(self):
        config = self.tmp_path / "webpack.config.js"
        result = run_bootstrap([
            "--dry-run", "build_frontend",
            "--webpack-config", str(config)
        ])
        self.assertEqual(result.returncode, 0)
        self.assertTrue("Would run" in result.stdout or result.stderr)


    def test_collectstatic_dry_run(self):
        assemble_python_dir = self.tmp_path / "build" / "assemble" / "python"
        fake_python = assemble_python_dir / "python3"
        fake_python.write_text("")
        fake_python.chmod(0o755)
        fake_manage = self.tmp_path / "manage.py"
        result = run_bootstrap([
            "--dry-run", "collectstatic",
            "--python-executable", str(fake_python),
            "--manage-py", str(fake_manage),
            "--assemble-dir", str(assemble_python_dir)
        ])
        self.assertEqual(result.returncode, 0)
        self.assertTrue("Would run" in result.stdout or result.stderr)


    def test_stage_for_package_dry_run(self):
        src = self.tmp_path
        dest = self.tmp_path / "build" / "assemble"
        result = run_bootstrap([
            "--dry-run", "stage_for_package",
            "--src-root", str(src),
            "--dest-root", str(dest)
        ])
        self.assertEqual(result.returncode, 0)
        # Should not error


    def test_package_dry_run(self):
        assemble = self.tmp_path / "build" / "assemble"
        dist = self.tmp_path / "dist"
        (assemble / "foo.txt").write_text("")
        result = run_bootstrap([
            "--dry-run", "package",
            "--assemble-dir", str(assemble),
            "--dist-dir", str(dist),
            "--output", str(dist / "out.zip")
        ])
        self.assertEqual(result.returncode, 0)
        self.assertTrue("Would create zip" in result.stdout or result.stderr)


    def test_all_dry_run(self):
        # This will run all steps in dry-run mode, using the correct structure
        downloads_dir = self.tmp_path / "build" / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)
        tarball = downloads_dir / PINNED_NAME
        tarball.write_text("")
        tmp = self.tmp_path
        result = run_bootstrap([
            "--dry-run", "all",
            "--clean-path", str(tmp),
            "--download-target-dir", str(tmp / "build" / "downloads"),
            "--extract-downloads-dir", str(tmp / "build" / "downloads"),
            "--extract-assemble-dir", str(tmp / "build" / "assemble"),
            "--pip-assemble-dir", str(tmp / "build" / "assemble" / "python"),
            "--npm-directory", str(tmp),
            "--frontend-webpack-config", str(tmp / "webpack.config.js"),
            "--static-assemble-dir", str(tmp / "build" / "assemble" / "python"),
            "--stage-src-root", str(tmp),
            "--stage-dest-root", str(tmp / "build" / "assemble"),
            "--package-assemble-dir", str(tmp / "build" / "assemble"),
            "--package-dist-dir", str(tmp / "dist"),
            "--sbom-cyclonedx-py", str(tmp / "cyclonedx-py"),
            "--strip-dbm",
        ])
        self.assertEqual(result.returncode, 0)
        self.assertTrue("Dry run" in result.stdout or result.stderr)


class TestSubprocessSafety(unittest.TestCase):
    ROOT = pathlib.Path(__file__).parent

    def test_no_shell_true_in_bootstrap_and_tools(self):
        for path in [self.ROOT / "bootstrap.py", *sorted((self.ROOT / "tools").glob("*.py"))]:
            if path.name.startswith("test_"):
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("shell=True", text, path.name)
            self.assertNotIn("os.system", text, path.name)

    def test_timeout_stops_with_clear_message(self):
        cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
        with self.assertLogs(level="ERROR") as logs, self.assertRaises(SystemExit) as ctx:
            bootstrap.run_checked(cmd, "slow step", timeout=1)
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("slow step timed out after 1 seconds", logs.output[0])

    def test_failing_command_stops_without_printing_secrets(self):
        cmd = [sys.executable, "-c", "import sys; sys.exit(3)", "--token=SECRET123"]
        with self.assertLogs(level="ERROR") as logs, self.assertRaises(SystemExit) as ctx:
            bootstrap.run_checked(cmd, "bad step")
        self.assertEqual(ctx.exception.code, 3)
        self.assertIn("bad step failed with exit code 3", logs.output[0])
        self.assertNotIn("SECRET123", "".join(logs.output))

    def test_missing_program_stops(self):
        with self.assertLogs(level="ERROR"), self.assertRaises(SystemExit):
            bootstrap.run_checked(["no-such-program-xyz"], "missing step")
        with self.assertLogs(level="ERROR"), self.assertRaises(SystemExit):
            bootstrap.find_program("no-such-program-xyz")

    def test_success_returns_result(self):
        result = bootstrap.run_checked([sys.executable, "-c", "print('hi')"], "ok step", capture=True)
        self.assertEqual(result.stdout.strip(), "hi")


if __name__ == "__main__":
    unittest.main()
