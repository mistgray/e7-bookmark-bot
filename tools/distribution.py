"""第三方分发资料校验；构建离线运行，源码下载为单独命令。"""
import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import shutil
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_QT = {'qt6core.dll', 'qt6gui.dll', 'qt6widgets.dll'}
ALLOWED_QT = REQUIRED_QT | {'qt6network.dll', 'qt6opengl.dll', 'qt6svg.dll'}
EXCLUDED_PLUGINS = {'qtvirtualkeyboardplugin.dll', 'qpdf.dll'}
SOURCE_PACK = 'E7BookmarkBot-third-party-sources.zip'


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def catalog(source):
    return json.loads((Path(source) / 'third_party/manifest.json').read_text(encoding='utf-8'))


def checked_file(directory, name):
    base = Path(directory).resolve()
    path = base.joinpath(name)
    if path.is_symlink():
        raise ValueError('第三方资料不支持文件链接: ' + name)
    path.resolve().relative_to(base)
    if not path.is_file():
        raise ValueError('缺少第三方资料: ' + name)
    return path


def validate_notices(source):
    root = Path(source) / 'third_party'
    data = catalog(source)
    for name in ('README.md', 'SOURCES.md'):
        checked_file(root, name)
    if not data.get('licenses') or not data.get('source_archives'):
        raise ValueError('第三方资料清单为空')
    for name, expected in data['licenses'].items():
        if sha(checked_file(root, name)) != expected:
            raise ValueError('第三方许可文本哈希不符: ' + name)
    for package, expected in data['versions'].items():
        actual = ('.'.join(map(str, sys.version_info[:3])) if package == 'CPython' else
                  importlib.metadata.version(package))
        if actual != expected:
            raise ValueError('依赖版本变化，请重新核对第三方资料: %s %s != %s' %
                             (package, actual, expected))
    return data


def validate_bundle(bundle):
    root = Path(bundle) / '_internal/PySide6'
    qt = {path.name.lower() for path in root.rglob('Qt6*.dll')}
    if not REQUIRED_QT.issubset(qt):
        raise ValueError('缺少必要 Qt 界面库')
    unsupported = qt - ALLOWED_QT
    plugins = {p.name.lower() for p in root.rglob('*.dll')} & EXCLUDED_PLUGINS
    if unsupported or plugins:
        raise ValueError('打包中出现未核对的 Qt 组件: ' + ', '.join(sorted(unsupported | plugins)))
    return sorted(qt)


def verify_archives(data, cache):
    result = []
    for entry in data['source_archives']:
        path = checked_file(cache, entry['name'])
        if sha(path) != entry['sha256']:
            raise ValueError('对应源码哈希不符: ' + entry['name'])
        result.append(path)
    return result


def prepare(source, bundle, cache, output):
    """在新构建内附许可及独立源码包；失败不会把构建标为可交付。"""
    source, bundle, output = Path(source), Path(bundle), Path(output)
    data = validate_notices(source)
    qt = validate_bundle(bundle)
    try:
        archives = verify_archives(data, cache)
    except ValueError as error:
        raise ValueError(str(error) + '；请先运行 .venv\\Scripts\\python.exe tools/distribution.py fetch') from error
    shutil.copytree(source / 'third_party', bundle / 'third_party')
    destination = output / SOURCE_PACK
    with zipfile.ZipFile(destination, 'x', compression=zipfile.ZIP_STORED) as packed:
        for path in archives:
            packed.write(path, path.name)
        packed.write(source / 'third_party/SOURCES.md', 'README.md')
        packed.writestr('source-manifest.json', json.dumps(data['source_archives'],
                        ensure_ascii=False, indent=2) + '\n')
    with zipfile.ZipFile(destination) as packed:
        if packed.testzip() is not None:
            raise ValueError('对应源码压缩包完整性校验失败')
    return dict(license_files=len(data['licenses']), qt_libraries=qt,
                catalog_sha256=sha(source / 'third_party/manifest.json'),
                source_package=SOURCE_PACK, source_sha256=sha(destination),
                source_bytes=destination.stat().st_size, versions=data['versions'])


def fetch(source, cache):
    """按已核对清单下载，不执行、不安装，构建本身不联网。"""
    data = catalog(source)
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    for entry in data['source_archives']:
        target = cache / entry['name']
        if target.exists():
            if sha(target) != entry['sha256']:
                raise ValueError('缓存哈希不符，请先核对并移出该文件: ' + str(target))
        else:
            temporary = target.with_name(target.name + '.part')
            digest = hashlib.sha256()
            with urllib.request.urlopen(entry['url'], timeout=30) as response, temporary.open('xb') as stream:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    stream.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest() != entry['sha256']:
                raise ValueError('源码下载哈希不符，未启用: ' + entry['name'])
            temporary.rename(target)
        print('已核对: ' + entry['name'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('fetch',))
    parser.add_argument('--cache', type=Path, default=ROOT / 'builds/third-party-sources')
    args = parser.parse_args()
    fetch(ROOT, args.cache)


if __name__ == '__main__':
    main()
