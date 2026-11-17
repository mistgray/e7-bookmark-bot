"""Isolated maintenance commands; never connect to a device or replace release/."""
import argparse
import ast
import ctypes
import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON_LINE = (3, 9)
LOCK_NAME = "requirements.txt"


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def locked_packages(root):
    return dict(line.strip().split("==", 1) for line in
                (root / LOCK_NAME).read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.lstrip().startswith("#"))


def check_python():
    if os.name != "nt" or struct.calcsize("P") != 8 or sys.version_info[:2] != PYTHON_LINE:
        raise RuntimeError("The recorded baseline requires Windows x64 / Python 3.9. "
                           "Use setup.ps1 -Python <path-to-python.exe> with that interpreter.")


def check_environment(root):
    check_python()
    versions, differences = {}, []
    for name, expected in locked_packages(root).items():
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
        if versions[name] != expected:
            differences.append("%s: expected %s, found %s" % (name, expected, versions[name]))
    if differences:
        raise RuntimeError("Run tools/setup.ps1 to restore the baseline:\n" + "\n".join(differences))
    return dict(python=sys.version, platform=platform.platform(), packages=versions)


def git(root, *arguments):
    result = subprocess.run(["git", "-C", str(root), *arguments], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=True)
    return result.stdout


def source_state(root):
    return dict(commit=git(root, "rev-parse", "HEAD").decode().strip(),
                branch=git(root, "rev-parse", "--abbrev-ref", "HEAD").decode().strip(),
                dirty=bool(git(root, "status", "--porcelain", "-z", "--untracked-files=all")))


def allow_build(state, allow_dirty):
    if state["dirty"] and not allow_dirty:
        raise RuntimeError("Uncommitted source changes found. Commit them before a release build, "
                           "or use build.ps1 -AllowDirty for a local development build.")


def snapshot_source(root, destination):
    """Copy Git-selected files, excluding ignored settings, logs and build outputs."""
    raw = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    selected = sorted(set(filter(None, raw.decode("utf-8").split("\0"))))
    hashes = {}
    for name in selected:
        source = root / name
        if not source.exists():  # A local deletion is represented by source_state.dirty.
            continue
        try:
            source.resolve().relative_to(root.resolve())
        except ValueError:
            raise RuntimeError("Source path leaves the workspace: " + name)
        if source.is_symlink() or not source.is_file():
            raise RuntimeError("Only regular source files are supported: " + name)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        hashes[name] = hashlib.sha256(target.read_bytes()).hexdigest()
    return hashes


def verify_source(source, hashes):
    for name, expected in hashes.items():
        if hashlib.sha256((source / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError("Source changed during validation: " + name)


def app_version(source):
    tree = ast.parse((source / "bot/records.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(n, ast.Name) and n.id == "APP_VERSION"
                                               for n in node.targets):
            return ast.literal_eval(node.value)
    raise RuntimeError("APP_VERSION was not found")


def isolated_environment(directory):
    env = dict(os.environ)
    env.update(QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
               PYTHONDONTWRITEBYTECODE="1", E7_HELPER_DATA_DIR=str(directory / "test-data"))
    env.pop("PYTHONPATH", None)
    return env


def run_logged(arguments, cwd, log_file, env=None, timeout=None):
    print("Running: %s\nLog: %s" % (" ".join(map(str, arguments)), log_file), flush=True)
    with log_file.open("w", encoding="utf-8") as output:
        try:
            result = subprocess.run(list(map(str, arguments)), cwd=str(cwd), env=env,
                                    stdout=output, stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError("Command timed out; its own test process was stopped. Log: " + str(log_file))
    if result.returncode:
        print(log_file.read_text(encoding="utf-8", errors="replace")[-6000:], flush=True)
        raise RuntimeError("Command failed (%s). Log: %s" % (result.returncode, log_file))


def setup(root, wheelhouse=None):
    check_python()
    index_arguments = []
    if wheelhouse is not None:
        if not wheelhouse.is_dir():
            raise RuntimeError("The offline wheel folder was not found: " + str(wheelhouse))
        index_arguments = ["--no-index", "--find-links", str(wheelhouse.resolve())]
    folder = root / ".venv"
    if folder.resolve().parent != root.resolve():
        raise RuntimeError("The project environment must stay inside this workspace")
    python = folder / "Scripts/python.exe"
    if not folder.exists():
        subprocess.run([sys.executable, "-m", "venv", str(folder)], check=True)
    elif not python.is_file():
        raise RuntimeError("An incomplete .venv already exists; inspect it before retrying")
    probe = subprocess.check_output([str(python), "-c", "import sys,struct; print('%s.%s-%s' % "
                                    "(sys.version_info.major,sys.version_info.minor,struct.calcsize('P')*8))"])
    if probe.decode().strip() != "3.9-64":
        raise RuntimeError("The existing .venv uses a different Python; it has been preserved")
    expected_pip = locked_packages(root)["pip"]
    subprocess.run([str(python), "-m", "pip", "install", *index_arguments, "pip==" + expected_pip], check=True)
    subprocess.run([str(python), "-m", "pip", "install", *index_arguments,
                    "--only-binary=:all:", "-r", str(root / LOCK_NAME)], check=True)
    subprocess.run([str(python), "-m", "pip", "check"], check=True)
    print("Project environment ready: " + str(python))


def test_worker(root, report):
    sys.path.insert(0, str(root))
    suite = unittest.defaultTestLoader.discover(str(root / "tests"), top_level_dir=None)
    started = time.monotonic()
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    write_json(report, dict(success=result.wasSuccessful(), tests=result.testsRun,
                            failures=len(result.failures), errors=len(result.errors),
                            skipped=len(result.skipped), seconds=round(time.monotonic() - started, 3)))
    return 0 if result.wasSuccessful() else 1


def validate(root, action, allow_dirty=False):
    environment = check_environment(root)
    state = source_state(root)
    if action == "build":
        allow_build(state, allow_dirty)
    directory = root / "builds" / (action + "-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ") +
                                  "-" + uuid.uuid4().hex[:6])
    directory.mkdir(parents=True, exist_ok=False)
    print("Output: " + str(directory), flush=True)
    manifest = dict(status="running", action=action, started_at=stamp(), git=state, environment=environment)
    report = directory / "manifest.json"
    try:
        source = directory / "source"
        hashes = snapshot_source(root, source)
        if source_state(root) != state:
            raise RuntimeError("Workspace changed while creating the snapshot; retry validation")
        manifest.update(app_version=app_version(source), source_sha256=hashes)
        write_json(report, manifest)
        env = isolated_environment(directory)
        test_report = directory / "tests.json"
        run_logged([sys.executable, "-B", source / "tools/maintenance.py", "_test", "--report", test_report],
                   source, directory / "tests.log", env, 120)
        manifest["tests"] = json.loads(test_report.read_text(encoding="utf-8"))
        if not manifest["tests"]["success"] or manifest["tests"]["tests"] == 0:
            raise RuntimeError("The regression test suite did not complete successfully")
        verify_source(source, hashes)
        if action == "build":
            run_logged([sys.executable, "-B", "-m", "PyInstaller", "E7BookmarkBot.spec", "--noconfirm",
                        "--distpath", directory / "dist", "--workpath", directory / "pyinstaller"],
                       source / "gui", directory / "build.log", env)
            bundle = directory / "dist/E7BookmarkBot"
            run_logged([bundle / "E7BookmarkBot.exe", "--selftest"], bundle,
                       directory / "selftest.log", env, 25)
            marker = (bundle / "selftest_ok.txt").read_text(encoding="utf-8")
            if not marker.startswith("ok " + manifest["app_version"] + " "):
                raise RuntimeError("The built program did not report the expected version")
            manifest["selftest"] = marker
            verify_source(source, hashes)
            for name in ("LICENSE", "NOTICE.md"):
                shutil.copyfile(source / name, bundle / name)
            # 使用包必须同时具备许可资料与对应源码伴随包；缓存准备独立于离线构建。
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            from tools.distribution import prepare
            manifest["third_party"] = prepare(source, bundle, root / "builds/third-party-sources", directory)
            manifest["exe_sha256"] = hashlib.sha256((bundle / "E7BookmarkBot.exe").read_bytes()).hexdigest()
        manifest.update(status="passed", finished_at=stamp())
        write_json(report, manifest)
        if action == "build":
            write_json(bundle / "build-manifest.json", manifest)
            print("Validated program: " + str(bundle / "E7BookmarkBot.exe"), flush=True)
        print("PASSED: %d tests. Report: %s" % (manifest["tests"]["tests"], report), flush=True)
        return directory
    except Exception as error:
        manifest.update(status="failed", finished_at=stamp(), error=str(error))
        write_json(report, manifest)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "test", "build", "_test"))
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--wheelhouse", type=Path)
    args = parser.parse_args()
    if os.name == "nt":
        ctypes.windll.kernel32.SetErrorMode(3)
    if args.action == "_test":
        if args.report is None:
            parser.error("_test requires --report")
        return test_worker(ROOT, args.report)
    try:
        if args.action == "setup":
            setup(ROOT, args.wheelhouse)
        else:
            validate(ROOT, args.action, args.allow_dirty)
        return 0
    except (RuntimeError, subprocess.CalledProcessError, OSError) as error:
        print("ERROR: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
