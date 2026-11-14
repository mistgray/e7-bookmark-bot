"""安装便携包和迁移旧数据；不启动助手或操作模拟器。"""
import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
DATABASE_FILES = {'history.sqlite', 'history.sqlite-wal', 'history.sqlite-shm', 'history.sqlite-journal'}


def sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def within(path, parent):
    path, parent = Path(path).resolve(), Path(parent).resolve()
    path.relative_to(parent)
    if path == parent:
        raise ValueError('操作目标不能是整个根目录: ' + str(path))
    return path


def tree(path, exclude=()):
    """记录文件和空目录；在遍历前拒绝符号链接、Windows 目录联接。"""
    path = Path(path)
    if not path.exists():
        return None
    files, directories, pending = {}, [], [path]
    while pending:
        current = pending.pop()
        info = current.lstat()
        if current.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('不跟随目录链接: ' + str(current))
        if current.is_dir():
            directories.append(current.relative_to(path).as_posix())
            pending.extend(current.iterdir())
        elif current.relative_to(path).as_posix() not in exclude:
            files[current.relative_to(path).as_posix()] = sha(current)
    return dict(files=dict(sorted(files.items())), directories=sorted(directories))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def assert_idle():
    if os.name != 'nt':
        raise RuntimeError('维护入口需要 Windows')
    command = r'''$ErrorActionPreference='Stop';
$p=@(Get-CimInstance Win32_Process -Filter "Name='E7BookmarkBot.exe' OR Name='python.exe' OR Name='pythonw.exe'" | Where-Object {
    $_.Name -eq 'E7BookmarkBot.exe' -or $_.CommandLine -match '[\\/](gui_qt|run_bot|run_menu)\.py(?:"|\s|$)'
}); if($p.Count){exit 2}'''
    result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', command],
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError('助手仍在运行，请先停止并关闭助手' if result.returncode == 2
                           else '无法确认助手是否已关闭，未执行维护')


def database_signature(connection):
    digest = hashlib.sha256()
    for line in connection.iterdump():
        digest.update((line + '\n').encode('utf-8'))
    tables = [row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    counts = {name:connection.execute('SELECT COUNT(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
              for name in tables}
    return dict(sha256=digest.hexdigest(), rows=counts)


def database_copy(source, destination):
    started = time.monotonic()
    def progress(status, remaining, total):
        if time.monotonic() - started > 30:
            raise TimeoutError('历史数据库仍被占用，未完成迁移')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original, \
         closing(sqlite3.connect(str(destination))) as copied:
        original.execute('BEGIN')
        original.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()
        expected = database_signature(original)
        original.backup(copied, pages=256, progress=progress, sleep=.05)
        if copied.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise RuntimeError('历史数据库完整性检查未通过')
        if database_signature(copied) != expected:
            raise RuntimeError('历史记录核对不一致，未启用新目录')
    return expected


def migrate(source, destination, workspace=ROOT, archive=False, before_commit=lambda:None):
    workspace, source = Path(workspace).resolve(), Path(source).resolve()
    destination = within(destination, workspace)
    if source == Path(source.anchor) or not (source / 'history.sqlite').is_file():
        raise ValueError('源目录必须包含原有 history.sqlite，未执行迁移')
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError('迁移源和目标不能相互包含')
    if destination.exists():
        raise FileExistsError('目标数据目录已存在，未覆盖: ' + str(destination))
    expected_files = tree(source, DATABASE_FILES)
    run = workspace / 'builds' / ('data-migration-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6])
    run = within(run, workspace)
    if source == run or source in run.parents:
        raise ValueError('迁移暂存目录不能位于源目录中')
    stage = run / 'data'
    run.mkdir(parents=True)
    shutil.copytree(source, stage, ignore=lambda directory, names:
        [name for name in names if Path(directory) == source and name in DATABASE_FILES])
    expected_database = database_copy(source / 'history.sqlite', stage / 'history.sqlite')
    if tree(stage, DATABASE_FILES) != expected_files or tree(source, DATABASE_FILES) != expected_files:
        raise RuntimeError('迁移期间旧文件发生变化，原目录保持不变，请关闭助手后重试')
    with closing(sqlite3.connect((source / 'history.sqlite').as_uri() + '?mode=ro', uri=True)) as current:
        if database_signature(current) != expected_database:
            raise RuntimeError('迁移期间历史发生变化，原目录保持不变')
    original_tree = tree(source)
    before_commit()
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage.rename(destination)
    receipt = dict(status='copied', source=str(source), destination=str(destination),
                   database=expected_database, files=expected_files, report=str(run / 'migration.json'))
    write_json(run / 'migration.json', receipt)
    if archive:
        backup = within(workspace / 'backups' / run.name / source.name, workspace / 'backups')
        if source == backup or source in backup.parents or backup in source.parents:
            raise ValueError('备份目录与原数据目录不能相互包含；新数据已校验，原目录未归档')
        if backup.exists() or tree(source) != original_tree:
            raise RuntimeError('旧目录发生变化或备份目标已存在；新数据已校验，原目录未归档')
        backup.parent.mkdir(parents=True)
        # 两端均为已核对的绝对目录；跨磁盘由同一 Python 文件操作流程完成。
        shutil.move(str(source), str(backup))
        if tree(backup) != original_tree:
            raise RuntimeError('旧目录备份校验未通过，新目录和备份均保留')
        receipt.update(status='migrated', backup=str(backup))
        write_json(run / 'migration.json', receipt)
    return receipt


def install(build, workspace=ROOT, before_commit=lambda:None):
    workspace = Path(workspace).resolve()
    build = within(build, workspace / 'builds')
    manifest = json.loads((build / 'manifest.json').read_text(encoding='utf-8'))
    if (manifest['status'] != 'passed' or manifest['git']['dirty'] or
            not manifest['tests']['success'] or manifest['tests']['tests'] < 1):
        raise ValueError('只安装通过回归和自检的干净构建')
    version = manifest['app_version']
    source = build / 'dist/E7BookmarkBot'
    if not (source / 'selftest_ok.txt').read_text(encoding='utf-8').startswith('ok ' + version + ' '):
        raise ValueError('程序自检版本与构建不一致')
    package = tree(source)
    if ('data' in package['directories'] or
            any(name == 'data' or name.startswith('data/') or name == 'config.json' for name in package['files'])):
        raise ValueError('构建包中混入了运行数据或个人配置')
    if sha(source / 'E7BookmarkBot.exe') != manifest['exe_sha256']:
        raise ValueError('构建程序哈希不符')
    release = within(workspace / 'release/E7BookmarkBot', workspace)
    tree(release)  # 拒绝既有目录及其子目录中的联接。
    config = release / 'config.json'
    config_hash = sha(config) if config.is_file() else None
    data = tree(release / 'data')
    stage = within(build / 'install-stage/E7BookmarkBot', workspace)
    if stage.exists():
        raise FileExistsError('安装暂存目录已存在，未覆盖')
    shutil.copytree(source, stage)
    if tree(stage) != package:
        raise RuntimeError('安装包复制核对失败')
    if config_hash is not None:
        shutil.copy2(config, stage / 'config.json')
    if (sha(config) if config.is_file() else None) != config_hash or tree(release / 'data') != data:
        raise RuntimeError('配置或数据在准备过程中变化，未替换程序')
    before_commit()
    backup = within(workspace / 'trash' / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]) /
                    'release/E7BookmarkBot', workspace)
    backup.parent.mkdir(parents=True)
    data_moved = old_moved = False
    release.parent.mkdir(parents=True, exist_ok=True)
    try:
        if data is not None:
            (release / 'data').rename(stage / 'data')
            data_moved = True
        if release.exists():
            release.rename(backup)
            old_moved = True
        stage.rename(release)
    except Exception:
        if old_moved and not release.exists():
            backup.rename(release)
        if data_moved and (stage / 'data').exists() and not (release / 'data').exists():
            (stage / 'data').rename(release / 'data')
        raise
    if tree(release, ['config.json', *['data/' + name for name in (data or {}).get('files', {})]])['files'] != package['files']:
        raise RuntimeError('安装文件核对失败；旧包已保留')
    if (sha(release / 'config.json') if config_hash else None) != config_hash or tree(release / 'data') != data:
        raise RuntimeError('安装后配置或数据核对失败；旧包已保留')
    receipt = dict(status='passed', app_version=version, commit=manifest['git']['commit'],
        release=str(release), backup=str(backup) if old_moved else None,
        config_sha256=config_hash, data=data, verified_package_files=len(package['files']),
        program_sha256=sha(release / 'E7BookmarkBot.exe'), dirty=False,
        report=str(build / 'installation.json'))
    write_json(build / 'installation.json', receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('install').add_argument('build', type=Path)
    migration = sub.add_parser('migrate')
    migration.add_argument('source', type=Path)
    migration.add_argument('destination', type=Path)
    migration.add_argument('--archive', action='store_true')
    args = parser.parse_args()
    assert_idle()
    result = install(args.build, before_commit=assert_idle) if args.action == 'install' else migrate(
        args.source, args.destination, archive=args.archive, before_commit=assert_idle)
    print(json.dumps({key:value for key, value in result.items() if key not in ('files', 'data')},
                     ensure_ascii=True, indent=2))


if __name__ == '__main__':
    main()
