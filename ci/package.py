"""Create deterministic, narrowly scoped release inputs. No signing material or account data."""
import hashlib
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / 'server'
sys.path.insert(0, str(SERVER / 'monitor'))
import strategy_registry as registry

MODULE = SERVER / 'strategy' / registry.BNB.strategy_id
DIST = ROOT / 'dist'
FILES = ('README.md', 'hedge.py', 'integrate.py', 'manifest.json',
         'plaza.css', 'plaza.js', 'simulate.py', 'test_hedge.py', 'runner.py')
ANDROID = '{http://schemas.android.com/apk/res/android}'


def check_module():
    if MODULE.is_symlink():
        raise ValueError('Refusing linked directory')
    for name in FILES:
        p = MODULE / name
        if p.is_symlink() or not p.is_file() or p.stat().st_size > 250_000:
            raise ValueError('Invalid strategy input ' + name)
    registry.ROOT = MODULE.parent
    registered = registry.bnb_registration()
    if registered is None or registered.folder != MODULE:
        raise ValueError('Strategy rejected by the host registry')
    meta = json.loads((MODULE / 'manifest.json').read_text(encoding='utf-8'))
    if (meta.get('strategy_id') != 'bnb_fee_hedge' or meta.get('live') is not True or meta.get('autoStart') is not False
            or meta.get('modes') != ['preview','paper','live'] or meta.get('entrypoint') != 'runner.py'):
        raise ValueError('Unexpected strategy or automatic start enabled')


    return registered.digest


def package_module():
    digest = check_module()
    DIST.mkdir(exist_ok=True)
    artifact = DIST / 'bnb_fee_hedge.zip'
    with ZipFile(artifact, 'w') as archive:
        for name in FILES:
            item = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            item.external_attr = 0o100644 << 16
            archive.writestr(item, (MODULE / name).read_bytes(), compress_type=ZIP_DEFLATED)
    with ZipFile(artifact) as archive:
        packed = hashlib.sha256(b'\0'.join(archive.read(n) for n in
            ('manifest.json', 'runner.py', 'hedge.py'))).hexdigest()
        if (packed != digest or archive.testzip() is not None or archive.namelist() != list(FILES)
                or any(archive.read(n)!=(MODULE/n).read_bytes() for n in FILES)):
            raise ValueError('Invalid module archive')
    return artifact


def main():
    artifact = package_module()
    print('Verified strategy package', artifact.name, artifact.stat().st_size)
    if sys.argv[1:] == ['--strategy-only']:
        return
    apk = DIST / 'QuantPulse-unsigned.apk'
    if not 1024 < apk.stat().st_size <= 291808:
        raise ValueError('Invalid unsigned APK size')
    root=ET.parse(ROOT / 'numeric/mobile/AndroidManifest.xml').getroot()
    info = dict(packageName=root.attrib['package'],
                versionCode=int(root.attrib[ANDROID + 'versionCode']),
                versionName=root.attrib[ANDROID + 'versionName'],signed=False, channel="offline",
                sha256={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in (artifact,apk)})
    (DIST / 'manifest.json').write_text(json.dumps(info,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    print('Generated manifest for unsigned build', info['versionName'])


if __name__ == '__main__':
    main()
