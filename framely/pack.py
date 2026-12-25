#!/usr/bin/python3
"""Build a Framely plugin package (.framely zip) per src/package.rs rules.

Usage: python3 pack.py [payload_dir] [output.framely]
Defaults: payload=framely/, output=dist/<id>-<version>.framely
"""
import hashlib
import json
import re
import struct
import sys
import zipfile
from pathlib import Path


SAFE_PATH = re.compile(r'^[A-Za-z0-9/._+-]+$')
EXCLUDE = {'pack.py', 'package.json', 'src/QuickPage.tsx', 'src/main.tsx'}
RUNTIME_STAGING = {
    'device/fht_qamd.py': 'device/fht_qamd.py',
    'device/fht_qam.js': 'device/fht_qam.js',
    'device/fht-qam.service.in': 'device/fht-qam.service.in',
    'device/patch/prebuilt/patch-index.json': 'device/patch/prebuilt/patch-index.json',
    'device/patch/prebuilt/diffs/minty-v1.2.0-arm64-fht-trackerd.bsdiff': 'device/patch/prebuilt/diffs/minty-v1.2.0-arm64-fht-trackerd.bsdiff',
    'device/patch/prebuilt/diffs/minty-v1.2.0-arm64-driver_fht.so.bsdiff': 'device/patch/prebuilt/diffs/minty-v1.2.0-arm64-driver_fht.so.bsdiff',
    'device/patch/prebuilt/diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-fht-trackerd.bsdiff': 'device/patch/prebuilt/diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-fht-trackerd.bsdiff',
    'device/patch/prebuilt/diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-driver_fht.so.bsdiff': 'device/patch/prebuilt/diffs/zymooll-1.2.0-cdsp_hmx.182f3b4-arm64-frame-native-driver_fht.so.bsdiff',
    'device/lang/zh/fht_settings': 'device/lang/zh/fht_settings',
    'device/lang/zh/settings.rml': 'device/lang/zh/settings.rml',
    'device/lang/zh/simhei.ttf': 'device/lang/zh/simhei.ttf',
    'device/lang/zh-Hant/fht_settings': 'device/lang/zh-Hant/fht_settings',
    'device/lang/zh-Hant/settings.rml': 'device/lang/zh-Hant/settings.rml',
    'device/lang/zh-Hant/simhei.ttf': 'device/lang/zh-Hant/simhei.ttf',
}
DEFAULT_REPO = 'wszyzs/umeframe-quick-panel'
DEFAULT_DOWNLOAD_BASE = 'https://github.com/%s/releases/download' % DEFAULT_REPO
DEFAULT_DOWNLOAD_URL = DEFAULT_DOWNLOAD_BASE + '/v0.7.0-beta.1/ume.umeframe-quick-panel-0.7.0-beta.1.framely'


def safe_path(path):
    if not path or len(path) > 512 or not SAFE_PATH.match(path):
        return False
    parts = path.split('/')
    return all(p and p != '.' and p != '..' for p in parts)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def png_dimensions(data):
    if len(data) < 24 or not data.startswith(b'\x89PNG\r\n\x1a\n') or data[12:16] != b'IHDR':
        return None
    w, h = struct.unpack('>II', data[16:24])
    return (w, h)


def collect_payload(payload_dir):
    files = {}
    payload_dir = payload_dir.resolve()
    manifest_path = payload_dir / 'manifest.json'
    if not manifest_path.is_file():
        raise ValueError('manifest.json not found in payload: %s' % payload_dir)
    for path in sorted(payload_dir.rglob('*')):
        if path.is_symlink():
            raise ValueError('Payload symlink rejected: %s' % path)
        if path.is_dir():
            continue
        rel = path.relative_to(payload_dir).as_posix()
        if rel == 'manifest.json' or rel in EXCLUDE:
            continue
        if not safe_path(rel):
            raise ValueError('Invalid package path: %s' % rel)
        files[rel] = path.read_bytes()
    return files


def stage_runtime_files(repo_root, files):
    repo_root = repo_root.resolve()
    for rel, source_rel in RUNTIME_STAGING.items():
        src = repo_root / source_rel
        if not src.is_file():
            raise ValueError('Runtime staging source missing: %s' % src)
        data = src.read_bytes()
        files[rel] = data
    version = repo_root / 'VERSION'
    if version.is_file():
        files['VERSION'] = version.read_bytes()


def validate_manifest(manifest, files):
    for field in ('schemaVersion', 'apiVersion', 'id', 'name', 'version', 'author', 'files'):
        if field not in manifest:
            raise ValueError('Missing required field: %s' % field)
    if manifest['schemaVersion'] != 1 or manifest['apiVersion'] != 1:
        raise ValueError('schemaVersion/apiVersion must be 1')
    if not re.match(r'^[a-z0-9][a-z0-9._-]{0,79}$', manifest['id']) or '..' in manifest['id']:
        raise ValueError('Invalid plugin id')
    if not manifest['version'] or len(manifest['version']) > 64 or \
            not re.match(r'^[A-Za-z0-9.-]+$', manifest['version']):
        raise ValueError('Invalid version')
    download = manifest.get('downloadUrl')
    if not isinstance(download, str) or not download.startswith('https://'):
        raise ValueError('Invalid downloadUrl')
    if not files:
        raise ValueError('Invalid file count: payload is empty')
    if len(manifest['files']) > 2048:
        raise ValueError('Invalid file count: >2048 files')
    for path, digest in manifest['files'].items():
        if not safe_path(path):
            raise ValueError('Invalid package path: %s' % path)
        if len(digest) != 64:
            raise ValueError('Invalid SHA256 for %s' % path)
    entries = []
    backend = manifest.get('backend') or {}
    if backend.get('entry'):
        entries.append(backend['entry'])
    lifecycle = manifest.get('lifecycle') or {}
    for hook in ('onInstall', 'onUpdate', 'onUninstall', 'onCrashCleanup'):
        spec = lifecycle.get(hook)
        if isinstance(spec, dict) and spec.get('entry'):
            entries.append(spec['entry'])
    for entry in entries:
        if entry not in files:
            raise ValueError('Entry is not hashed: %s' % entry)
        data = files[entry]
        if not data.startswith(b'#!'):
            raise ValueError('Executable entry missing shebang: %s' % entry)
    icon = manifest.get('icon')
    if icon:
        if icon not in files:
            raise ValueError('Icon is not hashed: %s' % icon)
        if not icon.endswith('.png'):
            raise ValueError('Plugin icon must be PNG')
        dims = png_dimensions(files[icon])
        if not dims or dims[0] > 1024 or dims[1] > 1024 or dims[0] == 0 or dims[1] == 0:
            raise ValueError('Invalid PNG icon')
        if len(files[icon]) > 1024 * 1024:
            raise ValueError('Icon exceeds 1 MiB')
    ui = manifest.get('ui') or {}
    if ui.get('quickPage') and ui['quickPage'] not in files:
        raise ValueError('quickPage entry is not hashed: %s' % ui['quickPage'])
    timeout = lifecycle.get('timeoutSeconds')
    if timeout is not None and not (1 <= timeout <= 15):
        raise ValueError('Lifecycle timeout must be 1–15 seconds')
    if (lifecycle.get('onStart') or lifecycle.get('onStop')) and not backend:
        raise ValueError('Start/stop hooks require a backend')


def pack(payload_dir, out_path):
    payload_dir = Path(payload_dir)
    manifest_path = payload_dir / 'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    manifest.pop('downloadSha256', None)
    if not manifest.get('downloadUrl'):
        version = manifest.get('version', '')
        manifest['downloadUrl'] = '%s/v%s/%s-%s.framely' % (
            DEFAULT_DOWNLOAD_BASE, version, manifest.get('id', ''), version,
        )
    files = collect_payload(payload_dir)
    repo_root = payload_dir.parent
    stage_runtime_files(repo_root, files)
    manifest['files'] = {rel: sha256(data) for rel, data in sorted(files.items())}
    validate_manifest(manifest, files)
    raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode('utf-8')
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('manifest.json', raw)
        for rel, data in sorted(files.items()):
            zf.writestr(rel, data)
    return out_path, sha256(out_path.read_bytes())


def release_json(archive_path, output_path):
    archive_path = Path(archive_path)
    output_path = Path(output_path)
    data = archive_path.read_bytes()
    with zipfile.ZipFile(archive_path) as zf:
        manifest = json.loads(zf.read('manifest.json'))
        payload = {name: zf.read(name) for name in zf.namelist() if name != 'manifest.json'}
        if set(payload) != set(manifest.get('files', {})):
            raise ValueError('Release archive payload differs from manifest')
        for rel, digest in manifest['files'].items():
            if sha256(payload[rel]) != digest:
                raise ValueError('Payload hash mismatch: %s' % rel)
        fields = {
            key: value for key, value in manifest.items()
            if key not in {
                'schemaVersion', 'backend', 'ui', 'files', 'publish',
                'downloadUrl', 'lifecycle', 'icon', 'screenshots', 'downloadSha256',
            }
        }
        backend = manifest.get('backend')
        lifecycle = manifest.get('lifecycle')
        if backend or lifecycle:
            run_as = (backend or {}).get('runAs') if backend else None
            if run_as is None:
                run_as = (lifecycle or {}).get('runAs') or 'steamos'
        else:
            run_as = None
        fields['asset'] = archive_path.name
        fields['size'] = len(data)
        fields['sha256'] = sha256(data)
        fields['runAs'] = run_as
        publish = manifest.get('publish') or {}
        icon = publish.get('icon')
        if not icon and manifest.get('icon'):
            icon_rel = manifest['icon']
            icon_data = payload[icon_rel]
            icon_name = '%s-%s-icon%s' % (
                manifest['id'], manifest['version'], Path(icon_rel).suffix.lower() or '.png',
            )
            target = output_path.parent / icon_name
            output_path.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and target.read_bytes() != icon_data:
                raise ValueError('Refusing to replace a different release icon')
            target.write_bytes(icon_data)
            icon = icon_name
        if icon:
            fields['icon'] = icon
        screenshots = publish.get('screenshots') or []
        if not screenshots and manifest.get('screenshots'):
            exported = []
            for index, rel in enumerate(manifest['screenshots']):
                image = payload[rel]
                name = '%s-%s-screen-%d%s' % (
                    manifest['id'], manifest['version'], index,
                    Path(rel).suffix.lower() or '.img',
                )
                target = output_path.parent / name
                output_path.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and target.read_bytes() != image:
                    raise ValueError('Refusing to replace a different release screenshot')
                target.write_bytes(image)
                exported.append(name)
            screenshots = exported
        fields['screenshots'] = screenshots
        for required in ('id', 'name', 'version', 'apiVersion', 'author',
                         'description', 'asset', 'size', 'sha256', 'runAs'):
            if required not in fields or (required != 'runAs' and fields[required] is None):
                raise ValueError('Missing release.json field: %s' % required)
        document = {'schemaVersion': 1, 'plugins': [fields]}
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )
        return document


def main():
    args = list(sys.argv[1:])
    release_out = None
    if '--release-json' in args:
        index = args.index('--release-json')
        if index + 1 >= len(args):
            raise SystemExit('missing path after --release-json')
        release_out = Path(args[index + 1])
        del args[index:index + 2]
    if len(args) > 2:
        raise SystemExit('Usage: pack.py [payload_dir] [output.framely] [--release-json PATH]')
    payload = Path(args[0]) if args else Path(__file__).resolve().parent
    if len(args) > 1:
        out = Path(args[1])
    else:
        manifest = json.loads((payload / 'manifest.json').read_text(encoding='utf-8'))
        out = payload.parent / 'dist' / ('%s-%s.framely' % (manifest['id'], manifest['version']))
    path, digest = pack(payload, out)
    print('%s %s' % (digest, path))
    if release_out is not None:
        release_json(path, release_out)
        print('release-json %s' % release_out)


if __name__ == '__main__':
    main()
