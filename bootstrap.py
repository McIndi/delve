"""
Delve Bootstrap Script
Modular, testable, and focused on the current platform only.
"""
import sys
import os
import re
import shlex
import shutil
import subprocess
import logging
import argparse
import pathlib
import hashlib
from typing import List, Optional, Sequence, Tuple

from delve import __version__ as DELVE_VERSION

__here__ = pathlib.Path(__file__).parent.resolve()


# Seconds a child command may run before the bootstrap stops it.
TIMEOUT_QUICK = 60
TIMEOUT_STEP = 600
TIMEOUT_LONG = 1800


def run_checked(cmd, label, timeout=TIMEOUT_STEP, cwd=None, capture=False):
    """Run cmd (an argument list, never a shell string) and stop the bootstrap if it fails.

    A non-zero exit, a timeout or a missing program ends the run with one short
    message: the step label and the reason. The command line and the environment
    are not printed by this function.
    """
    try:
        result = subprocess.run(
            [str(c) for c in cmd], cwd=None if cwd is None else str(cwd),
            timeout=timeout, capture_output=capture, text=capture,
        )
    except subprocess.TimeoutExpired:
        logging.error(f"{label} timed out after {timeout} seconds")
        sys.exit(1)
    except OSError as exc:
        logging.error(f"{label} could not start: {exc.strerror or type(exc).__name__}")
        sys.exit(1)
    if result.returncode != 0:
        logging.error(f"{label} failed with exit code {result.returncode}")
        sys.exit(result.returncode or 1)
    return result


def find_program(name):
    """Resolve a program name to a full path, so it runs without a shell (npm is npm.cmd on Windows)."""
    found = shutil.which(str(name))
    if found is None:
        logging.error(f"Program not found: {name}")
        sys.exit(1)
    return found


# --- Utility Functions ---
def setup_logging(log_level, log_file=None):
    """
    Set up logging to both stdout and a file.
    If log_file is None, defaults to 'bootstrap.log' in the script directory.
    """
    log_file = log_file or (__here__ / "bootstrap.log")
    log_level_value = getattr(logging, log_level)
    formatter = logging.Formatter("%(levelname)s: %(name)s: %(process)d: %(threadName)s: %(module)s: %(pathname)s: %(funcName)s: %(lineno)d: %(asctime)s: %(message)s")

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level_value)

    # StreamHandler (stdout)
    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(log_level_value)
    sh.setFormatter(formatter)
    root_logger.addHandler(sh)

    # FileHandler
    fh = logging.FileHandler(log_file, mode="a")
    fh.setLevel(log_level_value)
    fh.setFormatter(formatter)
    root_logger.addHandler(fh)

def get_platform():
    if sys.platform.startswith('linux'):
        return 'linux', 'unknown-linux-gnu'
    elif sys.platform.startswith('win'):
        return 'windows', 'windows-msvc'
    elif sys.platform.startswith('darwin'):
        return 'darwin', 'apple-darwin'
    else:
        raise RuntimeError(f"Unsupported platform: {sys.platform}")

def rglob_patterns(base: pathlib.Path, patterns: List[str]):
    for pattern in patterns:
        yield from base.rglob(pattern)

def get_file_sha256(p):
    sha256 = hashlib.sha256()
    with open(p, 'rb') as fp:
        while True:
            data = fp.read(65536)
            if not data:
                break
            sha256.update(data)
    return sha256.hexdigest()


RUNTIME_LOCK = __here__ / "python-runtime.lock.json"


def load_runtime_pin(plat: str, lock_path: pathlib.Path = RUNTIME_LOCK) -> dict:
    """Return {"release_tag", "name", "sha256", "url"} for a platform from the runtime lock."""
    import json
    from urllib.parse import quote

    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    entry = lock["files"].get(plat)
    if not entry:
        raise RuntimeError(f"No pinned Python runtime for platform {plat!r} in {lock_path.name}")
    tag = lock["release_tag"]
    return {
        "release_tag": tag,
        "top_level": list(entry.get("top_level", [])),
        # Entries of top_level that the pinned archive may lack. Empty today: every entry was read
        # from the pinned archive itself, so all are required. Add a name here only with a reason.
        "top_level_optional": list(entry.get("top_level_optional", [])),
        "name": entry["name"],
        "sha256": entry["sha256"].lower(),
        "url": f"https://github.com/astral-sh/python-build-standalone/releases/download/{tag}/{quote(entry['name'])}",
    }


def verify_sha256(path: pathlib.Path, expected: str) -> None:
    """Exit the build when the file hash differs from the pinned one. The bad file is deleted."""
    actual = get_file_sha256(path)
    if actual.lower() != expected.lower():
        path.unlink(missing_ok=True)
        logging.error(f"Checksum mismatch for {path.name}: pinned {expected}, got {actual}")
        sys.exit(1)


def runtime_python_exe(python_dir: pathlib.Path) -> pathlib.Path:
    """Path of the interpreter inside an extracted runtime (python.exe on Windows, bin/python3 elsewhere)."""
    return python_dir / ("python.exe" if os.name == "nt" else "bin/python3")


def require_runtime_tree(python_dir: pathlib.Path) -> None:
    """Exit the build when the runtime tree is missing or has no interpreter."""
    if not python_dir.is_dir() or not runtime_python_exe(python_dir).is_file():
        logging.error(f"No Python runtime at {python_dir} (interpreter {runtime_python_exe(python_dir).name} not found)")
        sys.exit(1)


def strip_dbm(python_dir: pathlib.Path) -> list:
    """Remove the _dbm extension module from a Linux runtime and return what was removed.

    python-build-standalone links Berkeley DB (Sleepycat licence, clause 3) into _dbm.
    A closed build must not ship it. Delve imports neither dbm nor shelve. Windows
    runtimes have no _dbm. libdb is linked statically, so there is no separate file.
    Fails the build when the runtime tree is missing, so a wrong path cannot pass as "stripped".
    """
    require_runtime_tree(python_dir)
    removed = []
    for path in sorted(python_dir.glob("lib/python3*/lib-dynload/_dbm*")):
        path.unlink()
        removed.append(path)
    return removed


def runtime_has_dbm(python_dir: pathlib.Path) -> bool:
    """True when an _dbm extension module is in the runtime tree (it is not stripped)."""
    return any(python_dir.rglob("_dbm*"))


def verify_dbm_gone(python_dir: pathlib.Path) -> None:
    """Exit the build if any _dbm extension module is still in the runtime."""
    require_runtime_tree(python_dir)
    left = list(python_dir.rglob("_dbm*"))
    if left:
        logging.error(f"_dbm is still in the runtime: {[str(p) for p in left]}")
        sys.exit(1)


# --- Subcommand Implementations ---
def clean(args):
    """Clean up build artifacts and other specified files/directories."""
    patterns = []
    if args.all or not any([args.node, args.python, args.static, args.extra]):
        patterns = [
            "build",
            "dist",
            "staticfiles",
            "__pycache__",
            "*.log",
            "build.log",
            "node_modules",
        ]
    else:
        if args.node:
            patterns += ["node_modules"]
        if args.python:
            patterns += ["build", "dist", "__pycache__", "*.log", "build.log"]
        if args.static:
            patterns += ["staticfiles"]
        if args.extra:
            patterns += args.extra
    logging.info(f"Cleaning patterns: {patterns}")
    for match in rglob_patterns(args.path, patterns):
        if match.name == "bootstrap.log":
            continue
        # The pinned SBOM tools are installed before the build and used at its end.
        if {"sbom-npm", ".sbom-tools", ".sbom-tools-local"} & set(match.parts):
            continue
        if args.dry_run:
            logging.info(f"Dry run: Would remove {match}")
        else:
            if match.is_file():
                logging.info(f"Removing file: {match}")
                match.unlink()
            elif match.is_dir():
                logging.info(f"Removing directory: {match}")
                shutil.rmtree(match, ignore_errors=True)


def download_python(args):
    """Download the pinned python-build-standalone runtime (python-runtime.lock.json) and verify its SHA-256."""

    plat, _ = get_platform()
    target_dir = args.target_dir.resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    pin = load_runtime_pin(plat)
    if args.dry_run:
        logging.info(
            f"Dry run: Would download pinned {pin['name']} (release {pin['release_tag']}, "
            f"SHA-256 {pin['sha256']}) to {target_dir}"
        )
        return

    import requests

    release_file_path = target_dir / pin["name"]
    logging.debug(f"Downloading {pin['url']}")
    response = requests.get(pin["url"])
    response.raise_for_status()
    release_file_path.write_bytes(response.content)
    verify_sha256(release_file_path, pin["sha256"])
    logging.info(f"Downloaded {pin['name']} to {target_dir}; SHA-256 matches the pin")


def extract_python(args):
    """Extract the downloaded Python archive to the assemble directory."""
    plat, _ = get_platform()
    logging.info(f"Extracting Python for platform: {plat}")
    downloads_dir = args.downloads_dir.resolve()
    logging.debug(f"Downloads directory: {downloads_dir}")
    assemble_dir = args.assemble_dir.resolve()
    logging.debug(f"Assemble directory: {assemble_dir}")
    assemble_dir.mkdir(parents=True, exist_ok=True)
    logging.debug(f"Ensuring assemble directory exists: {assemble_dir}")
    # Only the pinned archive is accepted, whatever put it here. Name and SHA-256 are
    # checked again now, so a file that was already in the folder cannot slip through.
    pin = load_runtime_pin(plat)
    tarball = downloads_dir / pin["name"]
    if not tarball.is_file():
        logging.error(f"Pinned Python archive {pin['name']} not found in {downloads_dir}")
        sys.exit(1)
    if args.dry_run:
        logging.info(f"Dry run: Would verify SHA-256 and extract {tarball} to {assemble_dir}")
        return
    verify_sha256(tarball, pin["sha256"])
    shutil.unpack_archive(str(tarball), str(assemble_dir))
    logging.info(f"Extracted {tarball} to {assemble_dir}")


def strip_dbm_step(args):
    """Subcommand: remove _dbm from the extracted runtime and prove it is gone (closed builds)."""
    python_dir = args.assemble_dir.resolve() / "python"
    if args.dry_run:
        logging.info(f"Dry run: Would remove _dbm from {python_dir} and verify")
        return
    removed = strip_dbm(python_dir)
    verify_dbm_gone(python_dir)
    logging.info(f"Stripped _dbm: removed {[p.name for p in removed] or 'nothing (no _dbm in this runtime)'}")


def run_pip_install(args):
    """Run pip install -r requirements.lock.txt (pinned versions) using the downloaded Python."""
    python_exe = args.python_executable or (args.assemble_dir / ("bin/python3" if os.name != "nt" else "python.exe"))
    requirements = args.requirements or "requirements.lock.txt"
    cmd = [str(python_exe), "-m", "pip", "install", "-r", str(requirements)]
    if args.dry_run:
        logging.info(f"Dry run: Would run: {' '.join(cmd)}")
        return
    run_checked(cmd, "pip install", TIMEOUT_LONG)


def run_npm_install(args):
    """Run npm ci (exact versions from package-lock.json) in the specified directory."""
    npm_exe = args.npm_executable or "npm"
    logging.debug(f"Using npm executable: {npm_exe}")
    cwd = args.directory or __here__
    logging.debug(f"Using working directory: {cwd}")
    cmd = [str(npm_exe), "ci", "--fetch-retries=5"]
    logging.debug(f"Running command: {' '.join(cmd)} in {cwd}")
    if args.dry_run:
        logging.info(f"Dry run: Would run: {' '.join(cmd)} in {cwd}")
        return
    cmd[0] = find_program(npm_exe)
    run_checked(cmd, "npm ci", TIMEOUT_LONG, cwd=cwd)


def build_frontend(args):
    """Run npx webpack build."""
    npx_exe = args.npx_executable or "npx"
    logging.debug(f"Using npx executable: {npx_exe}")
    config = args.webpack_config or __here__ / "webpack.config.js"
    logging.debug(f"Using webpack config: {config}")
    cmd = [str(npx_exe), "webpack", "--config", str(config)]
    logging.debug(f"Running command: {' '.join(cmd)}")
    if args.dry_run:
        logging.info(f"Dry run: Would run: {' '.join(cmd)}")
        return
    cmd[0] = find_program(npx_exe)
    run_checked(cmd, "webpack build", TIMEOUT_LONG)


def collectstatic(args):
    """Run manage.py collectstatic using the downloaded Python."""
    python_exe = args.python_executable or (args.assemble_dir / ("bin/python3" if os.name != "nt" else "python.exe"))
    manage_py = args.manage_py or __here__ / "manage.py"
    cmd = [str(python_exe), str(manage_py), "collectstatic", "--no-input"]
    if args.dry_run:
        logging.info(f"Dry run: Would run: {' '.join(cmd)}")
        return
    run_checked(cmd, "collectstatic", TIMEOUT_STEP)


# What a release archive may contain from the source tree. Everything else in the
# tree (.env, .sbom-tools, .venv, local data, editor files, new top-level files) is
# left out. To ship something new, add it here.
STAGE_DIRS = (
    "delve", "docs", "docs_overrides", "events", "frontend", "release-notes", "sbom",
    "static", "staticfiles", "templates", "tools", "users", "utilities",
)
STAGE_FILES = (
    "LICENSE", "MILESTONES.md", "PROJECT_STATUS.md", "README.md", "THIRD_PARTY_NOTICES.md",
    "bootstrap.py", "docker-compose.yaml", "Dockerfile", "manage.py", "mkdocs.yml",
    "package.json", "pyproject.toml", "python-runtime.lock.json", "requirements.txt",
    "requirements.lock.txt", "requirements-docs.txt", "service.py", "test-bootstrap.py",
    "webpack.config.js", ".env.example",
)
STAGE_EMPTY_DIRS = ("log", "uploads")  # runtime folders, created empty: local contents never ship
# Skipped inside the allowed folders as well.
STAGE_IGNORE = ("node_modules", "__pycache__", "*.log", "*.pyc", ".env", ".env.*", ".sbom-tools*", ".venv*", ".git")
STAGE_KEEP = {".env.example"}
# A finished tree must not hold any of these, in any folder.
FORBIDDEN_IN_ARCHIVE = (".env", ".env.*", ".sbom-tools*", ".venv*", ".git")


def _stage_ignore(directory, names):
    import fnmatch
    skip = set()
    for name in names:
        if name in STAGE_KEEP:
            continue
        if any(fnmatch.fnmatch(name, pat) for pat in STAGE_IGNORE):
            skip.add(name)
    return skip


# Names that must never be inside the runtime folder (python/) of an archive.
RUNTIME_FORBIDDEN = (".env", ".env.*", ".venv*", ".sbom-tools*", ".git", "*.log", "*.sqlite3",
                     ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache")


def runtime_tree_problems(python_dir: pathlib.Path, plat: str | None = None, pin: dict | None = None) -> list:
    """List what does not belong in an extracted runtime folder.

    Two rules. Nothing named in RUNTIME_FORBIDDEN may be anywhere under python/ (a package's own
    .gitignore is fine, a .env or .venv is not). The entries at the top of python/ must be exactly
    those of the pinned archive (top_level in python-runtime.lock.json). A stray entry is refused,
    and so is a missing one, unless the lock lists it in top_level_optional.
    """
    import fnmatch
    plat = plat or get_platform()[0]
    problems = []
    pin = pin or load_runtime_pin(plat)
    allowed = set(pin["top_level"])
    present = {item.name for item in python_dir.iterdir()}
    for name in sorted(present - allowed):
        problems.append(f"python/{name} is not in the pinned runtime layout")
    for name in sorted(allowed - present - set(pin.get("top_level_optional", []))):
        problems.append(f"python/{name} is required by the pinned runtime layout and is missing")
    for path in python_dir.rglob("*"):
        if any(fnmatch.fnmatch(path.name, pat) for pat in RUNTIME_FORBIDDEN):
            problems.append(str(path.relative_to(python_dir.parent)).replace("\\", "/"))
    return problems


def assert_clean_tree(root: pathlib.Path, plat: str | None = None) -> None:
    """Exit the build when a secret, build environment or stray file is anywhere in the archive tree.

    The runtime folder python/ is checked by its own rules (runtime_tree_problems): it is no longer skipped.
    """
    import fnmatch
    bad = []
    for path in root.rglob("*"):
        rel = str(path.relative_to(root)).replace("\\", "/")
        if rel == "python" or rel.startswith("python/"):
            continue
        if path.name in STAGE_KEEP:
            continue
        if any(fnmatch.fnmatch(path.name, pat) for pat in FORBIDDEN_IN_ARCHIVE):
            bad.append(rel)
    python_dir = root / "python"
    if python_dir.is_dir():
        bad += runtime_tree_problems(python_dir, plat)
    if bad:
        logging.error(f"Forbidden or unexpected files in the archive tree {root}: {bad[:10]}")
        sys.exit(1)


def stage_for_package(args):
    """Copy an explicit allow-list of paths from the repo root to the assemble dir. Optionally rename settings.py and urls.py."""
    src_root = args.src_root.resolve()
    dest_root = args.dest_root.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    for item in sorted(src_root.iterdir()):
        if item.name not in STAGE_DIRS + STAGE_FILES + STAGE_EMPTY_DIRS:
            logging.info(f"Not staged (not on the allow-list): {item.name}")
    for name in STAGE_DIRS:
        item = src_root / name
        if item.is_dir():
            if args.dry_run:
                logging.info(f"Dry run: Would copy directory {item} to {dest_root / name}")
            else:
                logging.info(f"Copying directory {item} to {dest_root / name}")
                shutil.copytree(item, dest_root / name, dirs_exist_ok=True, ignore=_stage_ignore)
    for name in STAGE_FILES:
        item = src_root / name
        if item.is_file():
            if args.dry_run:
                logging.info(f"Dry run: Would copy file {item} to {dest_root / name}")
            else:
                logging.info(f"Copying file {item} to {dest_root / name}")
                shutil.copy2(item, dest_root / name)
    for name in STAGE_EMPTY_DIRS:
        if args.dry_run:
            logging.info(f"Dry run: Would create empty directory {dest_root / name}")
        else:
            (dest_root / name).mkdir(exist_ok=True)

    # Optionally rename settings.py and urls.py
    if args.rename_settings:
        settings_file = dest_root / "delve" / "settings.py"
        urls_file = dest_root / "delve" / "urls.py"
        if args.dry_run:
            logging.info(f"Dry run: Would rename {settings_file} to {settings_file.parent / 'example-settings.py'}")
            logging.info(f"Dry run: Would rename {urls_file} to {urls_file.parent / 'example-urls.py'}")
        else:
            settings_file.rename(settings_file.parent / "example-settings.py")
            urls_file.rename(urls_file.parent / "example-urls.py")

def package(args):
    """Create a zip file containing everything needed to run an instance of delve."""
    plat, plat_str = get_platform()
    assemble_dir = args.assemble_dir.resolve()
    dist_dir = args.dist_dir.resolve()
    dist_dir.mkdir(parents=True, exist_ok=True)
    packaged_python = assemble_dir / "python"
    if plat == "windows":
        # Windows
        packaged_python = packaged_python / "python.exe"
    else:
        # Linux and MacOS
        packaged_python = packaged_python / "bin" / "python3"
    python_version = "unknown"
    if not args.dry_run:
        version_run = run_checked([packaged_python, "--version"], "Packaged python version check", TIMEOUT_QUICK, capture=True)
        python_version = (version_run.stdout or version_run.stderr).strip().split()[1]

    zip_name = args.output or dist_dir / f"DELVE_v{DELVE_VERSION}_cpython-{python_version}_{plat}.zip"
    exclude_patterns = ["node_modules", ".git", "*.log", "__pycache__", "build", "dist"]
    def exclude_func(dir, files):
        excluded = set()
        for pat in exclude_patterns:
            excluded.update({f for f in files if re.fullmatch(pat.replace("*", ".*"), f)})
        return excluded
    if args.dry_run:
        logging.info(f"Dry run: Would create zip {zip_name} from {assemble_dir}, excluding {exclude_patterns}")
        return
    assert_clean_tree(assemble_dir)
    assert_inventories_match(assemble_dir)
    shutil.make_archive(
        str(zip_name).replace('.zip',''),
        'zip',
        root_dir=assemble_dir,
        base_dir='.',
        logger=logging.getLogger(),
    )
    logging.info(f"Created package: {zip_name}")

    # Remove the python directory and create a second package without the interpreter
    python_dir = assemble_dir / "python"
    if python_dir.exists():
        if python_dir.is_dir():
            shutil.rmtree(python_dir)
        else:
            raise ValueError(f"Unexpected file type for python directory: {python_dir}")
        logging.info(f"Deleted python directory: {python_dir}")

    if use_update_sbom(assemble_dir, dist_dir):
        logging.info("Update archive: sbom/ and THIRD_PARTY_NOTICES.md now list only what it contains")
    assert_clean_tree(assemble_dir)
    assert_inventories_match(assemble_dir)

    # Create second package filename (without python version)
    zip_name_no_python = args.output or (dist_dir / f"DELVE_v{DELVE_VERSION}_{plat}_update.zip")
    shutil.make_archive(
        str(zip_name_no_python).replace('.zip',''),
        'zip',
        root_dir=assemble_dir,
        base_dir='.',
        logger=logging.getLogger(),
    )
    logging.info(f"Created package without python: {zip_name_no_python}")


def build_sbom(args):
    """Check licences, then build the SBOMs and notices from what the archives really contain.

    Two SBOMs go to dist/sbom/: the full one (runtime and everything) and the update one
    (no python/ folder, so no runtime and no Python packages). The full SBOM and its notices go into
    the assemble dir, next to LICENSE. package() swaps in the update pair for the update zip.
    The Berkeley DB entry is dropped exactly when no _dbm module is left in the runtime.
    """
    plat, _ = get_platform()
    assemble_dir = args.assemble_dir.resolve()
    python_dir = assemble_dir / "python"
    python_exe = runtime_python_exe(python_dir)
    sbom_dir = args.dist_dir.resolve() / "sbom"
    full = sbom_dir / f"delve-{DELVE_VERSION}-{plat}.cdx.json"
    update = sbom_dir / f"delve-{DELVE_VERSION}-{plat}-update.cdx.json"
    notices_full = sbom_dir / "_notices-full.md"
    notices_update = sbom_dir / "_notices-update.md"
    sbom_py = [sys.executable, str(__here__ / "tools" / "sbom.py")]
    check = [str(python_exe), str(__here__ / "tools" / "check_licenses.py"), "--root", str(__here__)]
    common = ["--platform", plat]
    if args.dry_run:
        logging.info(f"Dry run: Would run: {' '.join(check)}")
        logging.info(f"Dry run: Would build {full.name} and {update.name} and their notices")
        return
    require_runtime_tree(python_dir)
    without = [] if runtime_has_dbm(python_dir) else ["--without", "berkeley-db"]
    commands = [
        check,
        sbom_py + ["build", "--python", str(python_exe), "--cyclonedx-py", str(args.cyclonedx_py), "--out", str(full)] + common + without,
        sbom_py + ["build", "--no-runtime", "--out", str(update)] + common + without,
        sbom_py + ["notices", "--sbom", str(full), "--write", "--out", str(notices_full)],
        sbom_py + ["notices", "--sbom", str(update), "--write", "--out", str(notices_update)],
    ]
    for cmd in commands:
        run_checked(cmd, f"SBOM step ({pathlib.Path(str(cmd[1])).name})", TIMEOUT_LONG)
    dest = assemble_dir / "sbom"
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(full, dest / full.name)
    shutil.copy2(notices_full, assemble_dir / "THIRD_PARTY_NOTICES.md")
    if "--without" in without:
        # The runtime was stripped: the shipped vendored.cdx.json must not list Berkeley DB either.
        dropped = drop_from_vendored(dest / "vendored.cdx.json", ["berkeley-db"])
        logging.info(f"Stripped archive: removed {dropped} from the shipped vendored.cdx.json")
    logging.info(f"SBOM written to {full} and {dest / full.name}; update SBOM {update.name}")


def drop_from_vendored(path: pathlib.Path, names) -> list:
    """Remove the named components from a shipped vendored.cdx.json. Returns the names removed."""
    import json
    drop = {n.casefold() for n in names}
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    kept, removed = [], []
    for comp in data.get("components", []):
        (removed if comp.get("name", "").casefold() in drop else kept).append(comp)
    if removed:
        data["components"] = kept
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return [c["name"] for c in removed]


def inventory_problems(assemble_dir: pathlib.Path) -> list:
    """Compare the inventories shipped in a tree with what the tree holds.

    Inventories are sbom/*.cdx.json (the SBOMs and the vendored file) and THIRD_PARTY_NOTICES.md.
    A component is not held when the tree has no python/ folder (every runtime entry, every
    Python package) or when python/ has no _dbm module (berkeley-db). Any inventory that still
    lists such a component is a problem.
    """
    import json
    has_python = (assemble_dir / "python").is_dir()
    has_dbm = has_python and runtime_has_dbm(assemble_dir / "python")
    vendored = json.loads((__here__ / "sbom" / "vendored.cdx.json").read_text(encoding="utf-8"))
    absent = set()
    if not has_dbm:
        absent.add("berkeley-db")
    if not has_python:
        absent |= {c["name"].casefold() for c in vendored["components"]
                   if any(p.get("name") == "delve:part" and p.get("value") == "runtime" for p in c.get("properties", []))}
    problems = []
    for path in sorted((assemble_dir / "sbom").glob("*.cdx.json")):
        try:
            comps = json.loads(path.read_text(encoding="utf-8")).get("components", [])
        except ValueError:
            problems.append(f"{path.name} is not valid JSON")
            continue
        for comp in comps:
            if comp.get("name", "").casefold() in absent:
                problems.append(f"sbom/{path.name} lists {comp['name']}, which this archive does not hold")
            if not has_python and str(comp.get("purl", "")).startswith("pkg:pypi/"):
                problems.append(f"sbom/{path.name} lists the Python package {comp['name']}, but the archive has no python/")
    notices = assemble_dir / "THIRD_PARTY_NOTICES.md"
    if notices.is_file():
        for line in notices.read_text(encoding="utf-8").splitlines():
            low = line.casefold()
            first = low.strip("| ").split(" | ")[0].strip() if line.startswith("| ") else ""
            for name in absent:
                if first == name or low.startswith(f"* open: vendored {name}"):
                    problems.append(f"THIRD_PARTY_NOTICES.md lists {name}, which this archive does not hold")
    return problems


def assert_inventories_match(assemble_dir: pathlib.Path) -> None:
    """Exit the build when a shipped inventory lists a component the archive does not hold."""
    problems = inventory_problems(assemble_dir)
    if problems:
        logging.error("Shipped inventories do not match the archive: " + "; ".join(problems[:10]))
        sys.exit(1)


def use_update_sbom(assemble_dir: pathlib.Path, dist_dir: pathlib.Path) -> bool:
    """After python/ is removed: make sbom/ and THIRD_PARTY_NOTICES.md describe the update archive only.

    Does nothing (returns False) when build_sbom did not run. The vendored.cdx.json
    input is dropped too: it lists the runtime, which this archive does not have.
    """
    sbom_dir = dist_dir / "sbom"
    updates = sorted(sbom_dir.glob("delve-*-update.cdx.json"))
    notices = sbom_dir / "_notices-update.md"
    if not updates or not notices.is_file():
        return False
    dest = assemble_dir / "sbom"
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob("delve-*.cdx.json"):
        old.unlink()
    (dest / "vendored.cdx.json").unlink(missing_ok=True)
    shutil.copy2(updates[0], dest / updates[0].name)
    shutil.copy2(notices, assemble_dir / "THIRD_PARTY_NOTICES.md")
    return True


# --- Run All Steps ---
def run_all(args):
    """Run all steps in order: clean, download_python, extract_python, run_pip_install, run_npm_install, build_frontend, collectstatic, stage, sbom, package."""
    logging.info("Starting clean step")
    clean_args = argparse.Namespace(
        all=args.clean_all,
        node=args.clean_node,
        python=args.clean_python,
        static=args.clean_static,
        extra=args.clean_extra,
        path=args.clean_path,
        dry_run=args.dry_run,
    )
    clean(clean_args)

    logging.info("Starting download step")
    download_args = argparse.Namespace(
        target_dir=args.download_target_dir,
        dry_run=args.dry_run,
    )
    download_python(download_args)

    logging.info("Starting extract step")
    extract_args = argparse.Namespace(
        downloads_dir=args.extract_downloads_dir,
        assemble_dir=args.extract_assemble_dir,
        dry_run=args.dry_run,
    )
    extract_python(extract_args)

    if args.strip_dbm:
        logging.info("Starting strip _dbm step (closed build)")
        strip_dbm_step(argparse.Namespace(assemble_dir=args.extract_assemble_dir, dry_run=args.dry_run))

    logging.info("Starting pip install step")
    pip_args = argparse.Namespace(
        python_executable=args.pip_python_executable,
        requirements=args.pip_requirements,
        assemble_dir=args.pip_assemble_dir,
        dry_run=args.dry_run,
    )
    run_pip_install(pip_args)

    logging.info("Starting npm install step")
    npm_args = argparse.Namespace(
        npm_executable=args.npm_npm_executable,
        directory=args.npm_directory,
        dry_run=args.dry_run,
    )
    run_npm_install(npm_args)

    logging.info("Starting frontend build step")
    frontend_args = argparse.Namespace(
        npx_executable=args.frontend_npx_executable,
        webpack_config=args.frontend_webpack_config,
        dry_run=args.dry_run,
    )
    build_frontend(frontend_args)

    logging.info("Starting collectstatic step")
    static_args = argparse.Namespace(
        python_executable=args.static_python_executable,
        manage_py=args.static_manage_py,
        assemble_dir=args.static_assemble_dir,
        dry_run=args.dry_run,
    )
    collectstatic(static_args)

    logging.info("Starting stage for package step")
    stage_args = argparse.Namespace(
        src_root=args.stage_src_root,
        dest_root=args.stage_dest_root,
        rename_settings=args.stage_rename_settings,
        dry_run=args.dry_run,
    )
    stage_for_package(stage_args)

    logging.info("Starting SBOM step")
    sbom_args = argparse.Namespace(
        assemble_dir=args.package_assemble_dir,
        dist_dir=args.package_dist_dir,
        cyclonedx_py=args.sbom_cyclonedx_py,
        dry_run=args.dry_run,
    )
    build_sbom(sbom_args)

    logging.info("Starting package step")
    package_args = argparse.Namespace(
        assemble_dir=args.package_assemble_dir,
        dist_dir=args.package_dist_dir,
        output=args.package_output,
        dry_run=args.dry_run,
    )
    package(package_args)

# --- Argument Parsing ---
def main():
    parser = argparse.ArgumentParser(description="Delve Bootstrap Script")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], help="Set the logging level")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be done, but don't make changes")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # clean
    clean_parser = subparsers.add_parser("clean", help="Clean up build artifacts and other files")
    clean_parser.add_argument("--all", action="store_true", help="Clean all typical build artifacts")
    clean_parser.add_argument("--node", action="store_true", help="Clean node-related files")
    clean_parser.add_argument("--python", action="store_true", help="Clean python-related files")
    clean_parser.add_argument("--static", action="store_true", help="Clean staticfiles")
    clean_parser.add_argument("--extra", nargs="*", help="Extra patterns to clean")
    clean_parser.add_argument("--path", type=pathlib.Path, default=__here__, help="Base path to clean from")
    clean_parser.set_defaults(func=clean)

    # download_python
    dl_parser = subparsers.add_parser("download_python", help="Download Python standalone for this platform")
    dl_parser.add_argument("--target-dir", type=pathlib.Path, default=__here__/"build"/"downloads", help="Where to download Python")
    dl_parser.set_defaults(func=download_python)

    # extract_python
    extract_parser = subparsers.add_parser("extract_python", help="Extract downloaded Python to assemble dir")
    extract_parser.add_argument("--downloads-dir", type=pathlib.Path, default=__here__/"build"/"downloads", help="Where Python tarball is")
    extract_parser.add_argument("--assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble", help="Where to extract Python")
    extract_parser.set_defaults(func=extract_python)

    # run_pip_install
    pip_parser = subparsers.add_parser("run_pip_install", help="Run pip install -r requirements.lock.txt using downloaded Python")
    pip_parser.add_argument("--python-executable", type=pathlib.Path, help="Python executable to use")
    pip_parser.add_argument("--requirements", type=pathlib.Path, help="Requirements file to use")
    pip_parser.add_argument("--assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble"/"python", help="Where Python is extracted")
    pip_parser.set_defaults(func=run_pip_install)

    # run_npm_install
    npm_parser = subparsers.add_parser("run_npm_install", help="Run npm ci in the specified directory")
    npm_parser.add_argument("--npm-executable", default="npm", help="npm executable to use")
    npm_parser.add_argument("--directory", type=pathlib.Path, default=__here__, help="Directory to run npm install in")
    npm_parser.set_defaults(func=run_npm_install)

    # build_frontend
    frontend_parser = subparsers.add_parser("build_frontend", help="Run npx webpack build")
    frontend_parser.add_argument("--npx-executable", default="npx", help="npx executable to use")
    frontend_parser.add_argument("--webpack-config", type=pathlib.Path, default=__here__/"webpack.config.js", help="Webpack config file")
    frontend_parser.set_defaults(func=build_frontend)

    # collectstatic
    static_parser = subparsers.add_parser("collectstatic", help="Run manage.py collectstatic using downloaded Python")
    static_parser.add_argument("--python-executable", type=pathlib.Path, help="Python executable to use")
    static_parser.add_argument("--manage-py", type=pathlib.Path, default=__here__/"manage.py", help="manage.py location")
    static_parser.add_argument("--assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble"/"python", help="Where Python is extracted")
    static_parser.set_defaults(func=collectstatic)

    # Stage
    stage_parser = subparsers.add_parser("stage_for_package", help="Copy code/assets to assemble dir for packaging, excluding build artifacts and sensitive files.")
    stage_parser.add_argument("--src-root", type=pathlib.Path, default=__here__, help="Repo root to copy from")
    stage_parser.add_argument("--dest-root", type=pathlib.Path, default=__here__/"build"/"assemble", help="Destination assemble dir")
    stage_parser.add_argument("--rename-settings", action="store_true", default=True, help="Rename settings.py and urls.py to example-*.py (default: True)")
    stage_parser.add_argument("--no-rename-settings", dest="rename_settings", action="store_false", help="Do not rename settings.py and urls.py")
    stage_parser.set_defaults(func=stage_for_package)

    # package
    # strip_dbm
    strip_parser = subparsers.add_parser("strip_dbm", help="Remove _dbm (Berkeley DB) from the extracted Python runtime and verify")
    strip_parser.add_argument("--assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble", help="Where Python was extracted")
    strip_parser.set_defaults(func=strip_dbm_step)

    # sbom
    sbom_parser = subparsers.add_parser("sbom", help="Check licences and build the SBOM from the assembled Python")
    sbom_parser.add_argument("--assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble", help="Assembled release tree")
    sbom_parser.add_argument("--dist-dir", type=pathlib.Path, default=__here__/"dist", help="Where dist/sbom goes")
    sbom_parser.add_argument("--cyclonedx-py", type=pathlib.Path, required=True, help="Path to the pinned cyclonedx-py")
    sbom_parser.set_defaults(func=build_sbom)

    package_parser = subparsers.add_parser("package", help="Create a zip file for deployment")
    package_parser.add_argument("--assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble", help="Directory to package")
    package_parser.add_argument("--dist-dir", type=pathlib.Path, default=__here__/"dist", help="Where to put the zip")
    package_parser.add_argument("--output", type=pathlib.Path, help="Output zip file name")
    package_parser.set_defaults(func=package)

    # all
    all_parser = subparsers.add_parser("all", help="Run all steps in order")
    # Clean args
    all_parser.add_argument("--clean-all", action="store_true", help="Clean all typical build artifacts")
    all_parser.add_argument("--clean-node", action="store_true", help="Clean node-related files")
    all_parser.add_argument("--clean-python", action="store_true", help="Clean python-related files")
    all_parser.add_argument("--clean-static", action="store_true", help="Clean staticfiles")
    all_parser.add_argument("--clean-extra", nargs="*", help="Extra patterns to clean")
    all_parser.add_argument("--clean-path", type=pathlib.Path, default=__here__, help="Base path to clean from")
    # Download Python args
    all_parser.add_argument("--download-target-dir", type=pathlib.Path, default=__here__/"build"/"downloads", help="Where to download Python")
    # Extract Python args
    all_parser.add_argument("--extract-downloads-dir", type=pathlib.Path, default=__here__/"build"/"downloads", help="Where Python tarball is")
    all_parser.add_argument("--extract-assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble", help="Where to extract Python")
    # pip install args
    all_parser.add_argument("--pip-python-executable", type=pathlib.Path, help="Python executable to use for pip install")
    all_parser.add_argument("--pip-requirements", type=pathlib.Path, help="Requirements file to use for pip install")
    all_parser.add_argument("--pip-assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble"/"python", help="Where Python is extracted for pip install")
    # npm install args
    all_parser.add_argument("--npm-npm-executable", default="npm", help="npm executable to use for npm install")
    all_parser.add_argument("--npm-directory", type=pathlib.Path, default=__here__, help="Directory to run npm install in")
    # build_frontend args
    all_parser.add_argument("--frontend-npx-executable", default="npx", help="npx executable to use for webpack build")
    all_parser.add_argument("--frontend-webpack-config", type=pathlib.Path, default=__here__/"webpack.config.js", help="Webpack config file for frontend build")
    # collectstatic args
    all_parser.add_argument("--static-python-executable", type=pathlib.Path, help="Python executable to use for collectstatic")
    all_parser.add_argument("--static-manage-py", type=pathlib.Path, default=__here__/"manage.py", help="manage.py location for collectstatic")
    all_parser.add_argument("--static-assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble"/"python", help="Where Python is extracted for collectstatic")
    # stage_for_package args
    all_parser.add_argument("--stage-src-root", type=pathlib.Path, default=__here__, help="Source root for staging")
    all_parser.add_argument("--stage-dest-root", type=pathlib.Path, default=__here__/"build"/"assemble", help="Destination root for staging")
    all_parser.add_argument("--stage-rename-settings", action="store_true", default=True, help="Rename settings.py and urls.py to example-*.py (default: True)")
    all_parser.add_argument("--stage-no-rename-settings", dest="stage_rename_settings", action="store_false", help="Do not rename settings.py and urls.py")
    # package args
    all_parser.add_argument("--package-assemble-dir", type=pathlib.Path, default=__here__/"build"/"assemble", help="Directory to package")
    all_parser.add_argument("--package-dist-dir", type=pathlib.Path, default=__here__/"dist", help="Where to put the zip")
    all_parser.add_argument("--package-output", type=pathlib.Path, help="Output zip file name")
    all_parser.add_argument("--strip-dbm", action="store_true", help="Closed build: remove the _dbm extension module (Berkeley DB, Sleepycat licence) from the Python runtime and verify")
    # sbom args
    all_parser.add_argument("--sbom-cyclonedx-py", type=pathlib.Path, required=True, help="Path to the pinned cyclonedx-py (see docs/licences-and-sbom.md)")
    all_parser.set_defaults(func=run_all)

    args = parser.parse_args()
    setup_logging(args.log_level)
    args.func(args)

if __name__ == "__main__":
    main()
