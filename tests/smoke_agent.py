import base64
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener


APP = Path(__file__).resolve().parents[1]
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
OPENER = build_opener(ProxyHandler({}))


def png():
    def chunk(name, data):
        return struct.pack('!I', len(data)) + name + data + struct.pack('!I', zlib.crc32(name + data))

    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', 1, 1, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b'\0\x10\x60\x50')) + chunk(b'IEND', b''))


def command(app, catalog, state, source=None):
    cmd = [sys.executable, str(app / 'agent.py'), '--library-root', str(catalog), '--data-dir', str(state)]
    if source:
        cmd += ['--source-root', str(source)]
    return cmd


def cli(cmd, *options, code=0):
    result = subprocess.run(cmd + list(options), capture_output=True, timeout=30, creationflags=HIDDEN)
    assert result.returncode == code, (result.returncode, result.stderr, result.stdout)
    return json.loads(result.stdout)


def http(state, path, payload=None):
    import re
    url = f"http://127.0.0.1:{json.loads((state / 'runtime.json').read_bytes())['port']}"
    with OPENER.open(url, timeout=5) as page:
        token = re.search(rb'<meta name="app-token" content="([A-Za-z0-9_-]+)">', page.read())[1].decode()
    body = json.dumps(payload).encode('utf-8') if payload is not None else None
    with OPENER.open(Request(url + path, data=body, headers={'X-App-Token': token}), timeout=5) as response:
        return json.load(response)


class MCP:
    def __init__(self, cmd):
        self.cmd = cmd
        self.session = None
        self.sequence = 0

    def __enter__(self):
        self.session = subprocess.Popen(self.cmd + ['mcp'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, creationflags=HIDDEN)
        result = self.request('initialize', {'protocolVersion': '2025-11-25'}, byte_prefix=b'\xef\xbb\xbf')
        assert result['serverInfo']['name'] == 'material-indexer' and result['protocolVersion'] == '2025-11-25'
        self.session.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.session.stdin.flush()
        return self

    def request(self, method, params=None, byte_prefix=b''):
        self.sequence += 1
        message = {'jsonrpc': '2.0', 'id': self.sequence, 'method': method, 'params': params or {}}
        self.session.stdin.write(byte_prefix + json.dumps(message, ensure_ascii=False).encode() + b'\n')
        self.session.stdin.flush()
        line = self.session.stdout.readline()
        assert line, self.session.stderr.read().decode(errors='replace')
        response = json.loads(line)
        assert response['id'] == self.sequence, response
        return response['result']

    def call(self, name, **arguments):
        return self.request('tools/call', {'name': name, 'arguments': arguments})

    def __exit__(self, *_):
        self.session.stdin.close()
        assert self.session.wait(timeout=6) == 0
        assert not self.session.stderr.read()
        self.session.stderr.close()
        self.session.stdout.close()


def test(app, work):
    root = work / '素材 目录'
    other = work / '其他项目'
    source = work / '生成区'
    state = work / 'state'
    project = work / '新项目'
    for folder in [root, other, source, project]:
        folder.mkdir()
    original = root / '短片 冬夜片头.png'
    original.write_bytes(png())
    (root / '短片 春季片头.png').write_bytes(png())
    outsider = work / '临时区外.png'
    outsider.write_bytes(png())
    fresh = source / '新镜头.png'
    fresh.write_bytes(png())
    # Setting file timestamps can separate Windows change time from creation time.
    stamps = fresh.stat()
    os.utime(fresh, ns=(stamps.st_atime_ns, stamps.st_mtime_ns - 10_000_000_000))
    unstable = source / '改过.png'
    unstable.write_bytes(png())
    read = command(app, root, state)
    write = command(app, root, state, source)
    try:
        binding = cli(read, 'connect', '--project', str(project))
        assert binding['readOnly'] and Path(binding['skill']).is_file()
        assert Path(binding['skill']).read_text(encoding='utf8').count('__COMMAND__') == 0
        assert cli(read, 'connect', '--project', str(project)) == binding
        native = cli(read, 'connect', '--project', str(project), '--codex')
        assert native['codexConfig']['status'] == 'created'
        config = Path(native['codexConfig']['path'])
        assert config.read_text(encoding='utf8') == native['codexToml']
        assert cli(read, 'connect', '--project', str(project), '--codex')['codexConfig']['status'] == 'matches'
        config.write_bytes(b'[features]\nexample = true\n')
        assert cli(read, 'connect', '--project', str(project), '--codex')['codexConfig']['status'] == 'present'
        assert config.read_bytes() == b'[features]\nexample = true\n'
        assert cli(write, 'connect', '--project', str(project), code=2)['error']
        assert cli(command(app, other, state), 'init', code=2)['error']
        (other / '仅他项目.png').write_bytes(png())
        results = cli(read, 'search', '短片 片头', '--kind', 'image', '--limit', '1')
        assert results['total'] == 2 and results['nextOffset'] == 1 and len(results['items']) == 1
        candidate = cli(read, 'search', '冬夜')['items'][0]
        assert cli(read, 'info', str(candidate['id']))['fullPath'] == str(original)
        assert cli(read, 'import', '--file', '新镜头.png', code=2)['error']
        assert not (root / '收件箱').exists()
        with MCP(read) as mcp:
            tools = mcp.request('tools/list')['tools']
            assert {tool['name'] for tool in tools} == {'search_assets', 'get_asset', 'preview_image'}
            assert all(tool['annotations']['readOnlyHint'] for tool in tools)
            assert mcp.call('search_assets', query='无此素材')['structuredContent']['items'] == []
            assert mcp.call('apply_asset_import', plan_id='anything')['isError']
            assert mcp.call('get_asset', asset_id=999999)['isError']
            image = mcp.call('preview_image', asset_id=candidate['id'])['content'][0]
            assert image['mimeType'] == 'image/png' and base64.b64decode(image['data']) == png()
            http(state, '/api/root', {'path': str(other)})
            assert mcp.call('search_assets', query='仅他项目')['isError']
            assert mcp.call('get_asset', asset_id=candidate['id'])['isError']
            assert mcp.call('preview_image', asset_id=candidate['id'])['isError']
            http(state, '/api/root', {'path': str(root)})
        with MCP(write) as mcp:
            tools = {tool['name']: tool for tool in mcp.request('tools/list')['tools']}
            assert tools['plan_asset_import']['annotations']['readOnlyHint']
            assert not tools['apply_asset_import']['annotations']['readOnlyHint']
            assert mcp.call('plan_asset_import', paths=['../临时区外.png'])['isError']
            assert mcp.call('plan_asset_import', paths=[str(outsider)])['isError']
            if os.name == 'nt':
                junction = source / '测试联接'
                subprocess.run(f'mklink /J "{junction}" "{work}"', check=True, shell=True, capture_output=True,
                               creationflags=HIDDEN)
                try:
                    assert mcp.call('plan_asset_import', paths=['测试联接/临时区外.png'])['isError']
                finally:
                    os.rmdir(junction)
            plan = mcp.call('plan_asset_import', paths=['改过.png'])['structuredContent']
            unstable.write_bytes(png() + b'edited')
            assert mcp.call('apply_asset_import', plan_id=plan['planId'])['isError']
            assert not (root / '收件箱').exists()
            plan = mcp.call('plan_asset_import', paths=['新镜头.png'], prefix='短片-第三幕')['structuredContent']
            assert not (root / '收件箱').exists()
            result = mcp.call('apply_asset_import', plan_id=plan['planId'])['structuredContent']
            assert result['imported'] == 1, result
            final = root / '收件箱' / plan['items'][0]['target']
            assert final.read_bytes() == fresh.read_bytes() == png()
            assert mcp.call('apply_asset_import', plan_id=plan['planId'])['isError']
            plan = mcp.call('plan_asset_import', paths=['新镜头.png'], prefix='新目标')['structuredContent']
            collision = root / '收件箱' / plan['items'][0]['target']
            collision.write_bytes(b'occupied after preview')
            rejected = mcp.call('apply_asset_import', plan_id=plan['planId'])
            assert rejected['isError'] and rejected['structuredContent']['failed'] == 1
            assert collision.read_bytes() == b'occupied after preview' and fresh.read_bytes() == png()
            collision.unlink()
        preview = cli(write, 'import', '--file', '新镜头.png', '--prefix', '命令预览')
        assert not (root / '收件箱' / preview['items'][0]['target']).exists()
        assert not (state / 'agent-plans').exists()
        assert cli(read, 'apply-import', preview['planId'], code=2)['error']
        time.sleep(1.1)
        applied = cli(write, 'apply-import', preview['planId'])
        assert applied['imported'] == 1 and applied['items'][0]['target'] == preview['items'][0]['target']
        assert cli(write, 'apply-import', preview['planId'], code=2)['error']
        result = cli(write, 'import', '--file', '新镜头.png', '--prefix', '命令提交', '--apply')
        assert result['imported'] == 1
        assert cli(read, 'search', '新镜头')['total'] == 3
        print('PASS CLI/MCP: scoped project setup, headless startup, search, details, image bytes, exact naming, stale and traversal guards, no-overwrite, and opt-in writes')
    finally:
        stop_service(state)


def stop_service(state):
    if not (state / 'runtime.json').exists():
        return
    http(state, '/api/shutdown', {})
    for _ in range(60):
        if not (state / 'runtime.json').exists():
            return
        time.sleep(.1)
    raise AssertionError('Fixture service did not stop')


def test_identity(app, base):
    library = base / '素材身份'
    library.mkdir()
    state = base / 'identity-state'
    read = command(app, library, state)
    original = library / '角色镜头.png'
    original.write_bytes(png())
    try:
        cli(read, 'init')
        first = cli(read, 'search', '角色镜头')['items'][0]
        http(state, f"/api/assets/{first['id']}", {'tags': '保留标签', 'note': '跟随同一文件。'})
        later = library / '刚新增.png'
        later.write_bytes(png())
        assert cli(read, 'search', '刚新增')['total'] == 1
        folder = library / '另外的位置'
        folder.mkdir()
        moved = folder / '原资产改名.png'
        original.rename(moved)
        original.write_bytes(png() + b'new unrelated data')
        record = cli(read, 'info', str(first['id']))
        assert record['note'] == '跟随同一文件。' and record['fullPath'] == str(moved)
        assert cli(read, 'search', '保留标签')['items'][0]['id'] == first['id']
        replacement = cli(read, 'search', '角色镜头')['items'][0]
        assert replacement['id'] != first['id'] and not replacement['tags']
        assert not cli(read, 'info', str(replacement['id']))['note']
        moved.unlink()
        assert cli(read, 'search', '保留标签')['total'] == 0
        assert cli(read, 'info', str(first['id']), code=2)['error']
        print('PASS identity: fresh additions, external moves preserve ID and metadata, replacements never inherit tags')
    finally:
        stop_service(state)


def test_windows(app, base):
    if os.name != 'nt':
        return
    library, state, project = base / '慢写入素材', base / 'watch-state', base / '中文项目'
    library.mkdir()
    project.mkdir()
    read = command(app, library, state)
    writer = None
    try:
        fixture = base / 'binding.json'
        fixture.write_text(json.dumps({'command': read, 'project': str(project)}, ensure_ascii=False), encoding='utf8')
        console = base / 'binding.ps1'
        console.write_text('''param([string]$InputPath)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::GetEncoding(936)
$fixture = Get-Content -LiteralPath $InputPath -Raw -Encoding UTF8 | ConvertFrom-Json
$program = $fixture.command[0]
$arguments = @($fixture.command[1..($fixture.command.Length-1)]) + @('connect', '--project', $fixture.project, '--codex')
$value = & $program @arguments | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $value.skill -cne (Join-Path $fixture.project '.agents\\skills\\material-indexer\\SKILL.md')) { exit 1 }
if (-not $value.codexToml.Contains($fixture.command[3].Replace('\\','\\\\'))) { exit 2 }
''', encoding='ascii')
        execution = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File']
        subprocess.run(execution + [str(console), str(fixture)], check=True, capture_output=True, timeout=20)
        print('PASS Windows PowerShell 5.1: CP936 decodes Chinese paths and Codex TOML')

        http(state, '/api/watch', {'enabled': True, 'prefix': '慢速测试'})
        waiting = library / '收件箱' / '先写一部分.png'
        payload = base / '完整.png'
        payload.write_bytes(png())
        script = base / 'write.ps1'
        script.write_text('''param([string]$Target, [string]$Payload)
$ErrorActionPreference = 'Stop'
$bytes = [IO.File]::ReadAllBytes($Payload)
$share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
$stream = [IO.File]::Open($Target, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, $share)
try {
    $stream.Write($bytes, 0, 20)
    $stream.Flush($true)
    Start-Sleep -Seconds 8
    $stream.Write($bytes, 20, $bytes.Length - 20)
    $stream.Flush($true)
} finally { $stream.Dispose() }
''', encoding='ascii')
        writer = subprocess.Popen(execution + [str(script), str(waiting), str(payload)], creationflags=HIDDEN,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.monotonic() + 20
        while writer.poll() is None and time.monotonic() < deadline:
            history = http(state, '/api/history')['items']
            if writer.poll() is None:
                assert not history, 'Watch renamed an open source before it was complete'
            time.sleep(.2)
        _, errors = writer.communicate(timeout=8)
        assert writer.returncode == 0, errors
        for _ in range(55):
            history = http(state, '/api/history')['items']
            if history:
                break
            time.sleep(.2)
        assert len(history) == 1 and not waiting.exists()
        assert (library / history[0]['destination']).read_bytes() == png()
        undone = http(state, f"/api/history/{history[0]['id']}/undo", {})
        assert undone['restored'] == '收件箱/先写一部分.png' and waiting.read_bytes() == png()
        print('PASS Windows watcher: deferred slow writer, exact bytes, safe undo')
    finally:
        if writer and writer.poll() is None:
            writer.kill()
            writer.communicate(timeout=5)
        stop_service(state)


if __name__ == '__main__':
    work = APP / 'work'
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='agent-smoke-', dir=work) as folder:
        base = Path(folder)
        test(APP, base)
        test_identity(APP, base)
        test_windows(APP, base)
