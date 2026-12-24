"""Exercise a trusted worker over the real framed socket without credentials or a venue."""
from ctypes.util import find_library
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
WORKER = r'''#!/usr/bin/python3
import json, os, resource, socket, time
from pathlib import Path
assert 'CREDENTIALS_DIRECTORY' not in os.environ
assert os.getpgrp() == os.getpid()
assert resource.getrlimit(resource.RLIMIT_AS) == (1 << 30, 1 << 30)
assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
try:
    socket.socket()
except PermissionError:
    pass
else:
    raise AssertionError('network socket not blocked')
channel = socket.socket(fileno=0)
while True:
    packet = channel.recv(65536)
    if not packet:
        break
    request = json.loads(packet)
    fields = {'abi', 'id', 'venue', 'engine', 'strategy_id', 'version', 'slot'}
    response = {key: request[key] for key in fields}
    response['ok'] = True
    if request['op'] == 'hello':
        assert set(request) == fields | {'op'}
        response['result'] = True
        channel.send(json.dumps(response).encode())
        continue
    assert request['op'] == 'decide' and set(request) == fields | {'op', 'snapshot'}
    op = request['snapshot']['op']
    if op == 'cancel':
        if not os.fork():
            time.sleep(15)
            os._exit(1)
        time.sleep(15)
    if op == 'late':
        time.sleep(1.5)
    if op == 'tamper':
        manifest = Path('manifest.json')
        manifest.write_bytes(manifest.read_bytes() + b'\n')
    result = dict(action='target', symbol='ZHIPUUSDT', side=1)
    if op in ('hold', 'flat'):
        result = dict(action=op)
    if op == 'xxx':
        result = dict(action='xxx')
    if op == 'flat_extra':
        result = dict(action='flat', side=1)
    if op == 'null':
        result = None
    if op == 'qty':
        result['quantity'] = '1'
    if op == 'side':
        result['side'] = True
    if op == 'market':
        result['symbol'] = 'BTCUSDT'
    if op == 'scope':
        result['symbol'] = 'AAPLUSDT'
    if op in ('slot', 'abi', 'id'):
        response[op] -= 1
    if op in ('engine', 'version', 'venue', 'strategy_id'):
        response[op] = 'wrong'
    if op == 'ok':
        response[op] = 1
    response['result'] = result
    output = json.dumps(response)
    if op == 'duplicate':
        output = output.replace('"side": 1', '"side": -1, "s\\u0069de": 1')
    if op == 'nul':
        output = output.replace('"side": 1', '"side\\u0000x": 1')
    if op == 'oversize':
        output += ' ' * 65536
    channel.send(output.encode())
'''


def verify(base, venue, single):
    root = base / ('single' if single else venue)
    root.mkdir()
    slot = 'zhipu' if single else 'rotation'
    package = root / 'first' / 'strategy' / slot
    package.mkdir(mode=0o755, parents=True)
    release = root / 'current'
    release.symlink_to(root / 'first')
    route = release / 'strategy' / slot
    manifest = package / 'manifest.json'
    worker = package / ('worker-' + venue)
    doc = dict(abi=2, engine_id='ZHIPUUSDT' if single else 'ROTATE236',
               strategy_id='outside-1', version='v1.0', name='独立 · 测试（1）', cadence_sec=1)
    raw = json.dumps(doc).encode() + b'\n'
    manifest.write_bytes(raw)
    worker.write_text(WORKER)
    worker.chmod(0o755)
    binary = root / 'port'
    args = ['g++', '-std=c++17', '-O0', '-g0', '-DQP_FIXTURE', '-DHH_OFFLINE_TEST', '-pthread']
    if venue == 'live':
        args += ['-DHH_CONTROL', '-DHH_LIVE']
    if single:
        args.append('-DQP_SINGLE')
    args += ['-I' + str(ROOT / name) for name in ('execution', 'storage', 'risk', 'monitor', 'strategy')]
    args += [str(ROOT / 'tests/port_v2.cpp'), '-o', str(binary)]
    args += ['-l:' + find_library(lib) for lib in ('json-c', 'sqlite3', 'crypto')]
    subprocess.run(args, check=True)
    prior = sha256(binary.read_bytes()).digest()
    env = dict(os.environ, CREDENTIALS_DIRECTORY='not-inherited')

    def run(op, error=None):
        p = subprocess.run([binary, route, op], timeout=8, capture_output=True, text=True, env=env)
        if error:
            assert p.returncode == 2 and error in p.stderr, (op, p.returncode, p.stdout, p.stderr)
        else:
            assert p.returncode == 0, (op, p.returncode, p.stdout, p.stderr)
        return p.stdout.strip()

    # A legacy restart needs the same content pin even without an ABI 2
    # manifest or hello. The mounted worker is intentionally never started.
    legacy = (ROOT / 'strategy' / slot / 'manifest.json').read_bytes()
    manifest.write_bytes(legacy)
    pin = sha256(legacy + b'\0' + worker.read_bytes()).hexdigest()
    assert run('inspect') == pin
    worker.write_text(WORKER + '\n')
    assert run('inspect') != pin
    worker.write_text(WORKER)
    manifest.write_bytes(raw)
    expected = sha256(raw + b'\0' + worker.read_bytes()).hexdigest()
    assert run('inspect') == expected
    # The registry accepts both native Chinese text and JSON escapes, but an
    # authorization covers the exact original bytes, including the encoding.
    utf8 = json.dumps(doc, ensure_ascii=False).encode() + b'\n'
    manifest.write_bytes(utf8)
    native = sha256(utf8 + b'\0' + worker.read_bytes()).hexdigest()
    assert run('inspect') == native != expected
    assert json.loads(run('hold')) == dict(action='hold')
    for invalid in (b'\xc0\xaf', b'\xe0\x80\xaf', b'\xed\xa0\x80', b'\xc2', b'\xff', b'\\\xc2\xb7'):
        manifest.write_bytes(utf8.replace(doc['name'].encode(), invalid))
        run('inspect', 'STRATEGY_JSON')
    manifest.write_bytes(raw)
    run('stale', 'STRATEGY_CHANGED')
    run('tamper', 'STRATEGY_CHANGED')
    manifest.write_bytes(raw)
    worker.write_text(WORKER.replace("response['result'] = True", "response['result'] = 1"))
    run('hold', 'STRATEGY_HELLO')
    worker.write_text(WORKER)
    run('alignment', 'STRATEGY_SLOT')
    run('zero', 'STRATEGY_SLOT')
    assert run('idle') == 'recovered'
    run('overflow', 'STRATEGY_SEND')
    assert json.loads(run('target')) == dict(action='target', side=1, symbol='ZHIPUUSDT')
    for action in ('hold', 'flat'):
        assert json.loads(run(action)) == dict(action=action)
    for op in ('engine', 'version', 'venue', 'strategy_id', 'ok', 'slot', 'abi', 'id'):
        run(op, 'STRATEGY_RESPONSE')
    for op in ('flat_extra', 'xxx', 'null'):
        run(op, 'STRATEGY_ACTION')
    for op in ('market', 'qty', 'side'):
        run(op, 'STRATEGY_TARGET')
    if single:
        run('scope', 'STRATEGY_TARGET')
    else:
        assert json.loads(run('scope'))['symbol'] == 'AAPLUSDT'
    for op in ('nul', 'duplicate'):
        run(op, 'STRATEGY_JSON')
    run('oversize', 'STRATEGY_FRAME')
    run('late', 'STRATEGY_TIMEOUT')
    assert run('cancel') == 'cancelled'
    for bad in (dict(strategy_id='Bad'), dict(version='?'), dict(name=' '),
                dict(cadence_sec=True), dict(cadence_sec=0), dict(cadence_sec=86401),
                dict(params={})):
        manifest.write_text(json.dumps({**doc, **bad}))
        run('inspect', 'STRATEGY_MANIFEST')
    manifest.write_bytes(b'{"abi":2,' + raw[1:])
    run('inspect', 'STRATEGY_JSON')
    manifest.write_bytes(raw.ljust(4097, b' '))
    run('inspect', 'STRATEGY_INSTALL')
    manifest.write_bytes(raw)
    for size in (0, 64 * 1024 * 1024 + 1):
        with worker.open('wb') as file:
            file.truncate(size)
        run('inspect', 'STRATEGY_SIZE')
    worker.write_text(WORKER)
    for mode in (0o777, 0o4755, 0o2755, 0o644):
        worker.chmod(mode)
        run('inspect', 'STRATEGY_INSTALL')
    worker.chmod(0o755)
    for child in (worker, manifest, package, package.parent):
        real = child.with_name(child.name + '.original')
        child.rename(real)
        child.symlink_to(real)
        run('inspect', 'STRATEGY_INSTALL')
        child.unlink()
        real.rename(child)
    for folder in (package, package.parent):
        folder.chmod(0o775)
        run('inspect', 'STRATEGY_INSTALL')
        folder.chmod(0o755)
    for change in ('worker', 'manifest', 'link'):
        with subprocess.Popen([binary, route, 'reload'], text=True, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as p:
            assert p.stdout.readline().strip() == 'ready'
            if change == 'worker':
                worker.write_text(WORKER + '\n')
            if change == 'manifest':
                manifest.write_bytes(raw + b'\n')
            if change == 'link':
                other = root / 'other' / 'strategy' / slot
                other.mkdir(parents=True)
                (other / worker.name).write_text(WORKER)
                (other / worker.name).chmod(0o755)
                (other / manifest.name).write_bytes(raw)
                release.unlink()
                release.symlink_to(root / 'other')
            _, stderr = p.communicate(input='go\n', timeout=5)
            assert p.returncode == 2 and 'STRATEGY_CHANGED' in stderr, (change, stderr)
        if change == 'worker':
            assert run('inspect') != expected
    assert run('inspect') == expected
    assert json.loads(run('hold')) == dict(action='hold')
    assert sha256(binary.read_bytes()).digest() == prior
    print('PASS ABI 2', doc['engine_id'], venue, 'identity, authority, framing, cancellation, timeout, package changes', flush=True)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('assertions required')
    os.umask(0o022)
    with TemporaryDirectory() as tmp:
        for mode, one in (('demo', False), ('live', False), ('live', True)):
            verify(Path(tmp), mode, one)
