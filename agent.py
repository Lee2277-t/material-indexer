"""Project-scoped CLI and MCP access to the local Material Indexer."""
import argparse
import base64
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from library import MAX_UPLOAD, file_format, file_identity, is_link
from server import AGENT_PLAN_SECONDS, APP_VERSION, BASE, active_url


PROTOCOLS = ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25')
IMAGE_TYPES = {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}
MAX_IMAGE = 2 * 1024 * 1024
MAX_IMPORT_FILES = 20
PLAN_SECONDS = AGENT_PLAN_SECONDS
PLAN_TOKEN = re.compile(r'p_[a-zA-Z0-9_-]{24}')
OPENER = build_opener(ProxyHandler({}))


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def existing_directory(raw):
    path = Path(raw).expanduser().resolve(strict=True)
    if not path.is_dir():
        raise ValueError('请指定已存在的目录。')
    return path


class LocalService:
    def __init__(self, data):
        self.data = data
        self.runtime = data / 'runtime.json'
        self.snapshot = None
        self.url = None
        self.token = None

    def ensure(self):
        try:
            snapshot = self.runtime.read_bytes()
        except FileNotFoundError:
            snapshot = None
        if snapshot is not None and snapshot == self.snapshot:
            return
        url = active_url(self.runtime)
        if not url:
            flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            subprocess.Popen([sys.executable, str(BASE / 'server.py'), '--no-browser', '--data-dir', str(self.data)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=flags, start_new_session=os.name != 'nt', cwd=BASE)
            deadline = time.monotonic() + 8
            while not url and time.monotonic() < deadline:
                time.sleep(0.1)
                url = active_url(self.runtime)
        if not url:
            raise ValueError('素材服务启动失败，请查看应用数据目录中的 tool.log。')
        snapshot = self.runtime.read_bytes()
        with OPENER.open(url, timeout=3) as response:
            health = json.loads(snapshot)
            if url != f"http://127.0.0.1:{int(health['port'])}":
                raise ValueError('素材服务地址已变化，请重试。')
            match = re.search(rb'<meta name="app-token" content="([A-Za-z0-9_-]+)">', response.read(65_536))
            if not match:
                raise ValueError('无法连接到当前版本的素材服务。')
            self.token = match[1].decode('ascii')
        self.url, self.snapshot = url, snapshot

    def request(self, path, *, query=None, data=None, stream=None, size=0, image=False):
        self.ensure()
        if image:
            path = f'/media/{self.token}/{path}'
        if query:
            path += '?' + urlencode(query)
        headers = {'X-App-Token': self.token}
        if data is not None:
            data = encode(data).encode('utf8')
            headers['Content-Type'] = 'application/json'
        if stream is not None:
            headers.update({'Content-Length': str(size), 'Content-Type': 'application/octet-stream'})
        try:
            with OPENER.open(Request(self.url + path, data=stream if stream is not None else data, headers=headers),
                             timeout=125 if stream is not None else 35) as response:
                if not image:
                    return json.load(response)
                mime = response.headers.get_content_type()
                size = int(response.headers.get('Content-Length', '0'))
                if mime not in IMAGE_TYPES or not 0 < size <= MAX_IMAGE:
                    raise ValueError('Agent 图像预览只支持 2 MiB 以内的 PNG、JPEG、WebP、GIF。可从素材详情取得文件路径。')
                return mime, response.read(MAX_IMAGE + 1)
        except HTTPError as error:
            try:
                detail = json.load(error).get('error', '')
            except (OSError, ValueError):
                detail = ''
            raise ValueError(detail or f'素材服务返回 HTTP {error.code}。') from None
        except OSError:
            self.snapshot = None
            if stream is not None:
                raise ValueError('导入连接中断，请先查询原名或命名记录核对结果。') from None
            raise ValueError('素材服务连接中断，请重试。') from None


class Catalog:
    def __init__(self, library_root, source_root, data):
        self.root = existing_directory(library_root)
        self.source = existing_directory(source_root) if source_root else None
        self.service = LocalService(data)
        self.plans = {}

    def initialize_library(self):
        return self.service.request('/api/root/init', data={'path': str(self.root)})

    def search(self, query='', kind='', limit=10, offset=0):
        result = self.service.request('/api/assets', query={'root': str(self.root), 'q': query, 'kind': kind,
                                                           'limit': limit, 'offset': offset})
        for item in result['items']:
            item.pop('note', None)
        next_offset = offset + len(result['items'])
        result['nextOffset'] = next_offset if result['items'] and next_offset < result['total'] else None
        return result

    def info(self, asset_id):
        return self.service.request(f'/api/assets/{asset_id}', query={'root': str(self.root)})

    def preview(self, asset_id):
        return self.service.request(str(asset_id), query={'root': str(self.root)}, image=True)

    def source_info(self, raw):
        if not self.source:
            raise ValueError('当前项目只有素材读取权限。')
        path = Path(raw)
        if not path.is_absolute():
            path = self.source / path
        try:
            relative = path.relative_to(self.source)
        except ValueError:
            raise ValueError('文件不在授权的来源目录内。') from None
        if not relative.parts or '..' in relative.parts or is_link(self.source.lstat()):
            raise ValueError('只能从授权的来源目录内导入普通文件。')
        current = self.source
        for part in relative.parts:
            current = current / part
            info = current.lstat()
            if is_link(info):
                raise ValueError('来源路径含有符号链接或目录联接。')
        if not stat.S_ISREG(info.st_mode) or not file_format(path.name) or not 0 < info.st_size <= MAX_UPLOAD:
            raise ValueError('源文件为空、超出大小限制，或素材格式不受支持。')
        return path, info

    def plan_import(self, paths, prefix=''):
        if not 1 <= len(paths) <= MAX_IMPORT_FILES:
            raise ValueError(f'每次请选择 1 至 {MAX_IMPORT_FILES} 个源文件。')
        files = [self.source_info(raw) for raw in paths]
        if len({path for path, _ in files}) != len(files):
            raise ValueError('同一个来源文件只能在一批中出现一次。')
        plan = self.service.request('/api/import/preview', data={'root': str(self.root), 'prefix': prefix, 'files': [
            {'name': path.name, 'size': info.st_size} for path, info in files
        ]})
        entries = []
        for (path, info), item in zip(files, plan['items']):
            if not item['target']:
                raise ValueError(f"{item['original']}：{item['error']}")
            entries.append({'source': str(path), 'original': item['original'], 'target': item['target'],
                            'size': info.st_size, 'identity': file_identity(info)})
        now = time.time()
        self.plans = {key: entry for key, entry in self.plans.items() if entry[0] > now}
        if len(self.plans) >= 20:
            self.plans.pop(next(iter(self.plans)))
        plan_id = secrets.token_urlsafe(18)
        self.plans[plan_id] = (now + PLAN_SECONDS, prefix, entries)
        return {'planId': plan_id, 'expiresInSeconds': PLAN_SECONDS, 'items': [
            {key: item[key] for key in ('source', 'original', 'target', 'size')} for item in entries
        ]}

    def apply_import(self, plan_id):
        plan = self.plans.pop(plan_id, None)
        if not plan or plan[0] <= time.time():
            raise ValueError('导入方案已使用、已过期，或属于其他会话。请重新预览。')
        _, prefix, entries = plan
        # Check the whole batch before the first copy, then check again on each opened file.
        for item in entries:
            _, info = self.source_info(item['source'])
            if file_identity(info) != item['identity']:
                raise ValueError(f"源文件 {item['original']} 已变化，请重新预览。")
        results = []
        for item in entries:
            outcome = {'source': item['source'], 'target': item['target']}
            try:
                path, _ = self.source_info(item['source'])
                with path.open('rb') as file:
                    if file_identity(os.fstat(file.fileno())) != item['identity']:
                        raise ValueError('源文件已变化，请重新预览。')
                    asset = self.service.request('/api/import', query={'root': str(self.root), 'name': item['original'],
                                                                       'target': item['target'], 'prefix': prefix},
                                                 stream=file, size=item['size'])
                outcome.update(status='imported', asset=asset)
            except (ValueError, OSError) as error:
                outcome.update(status='failed', error=str(error))
            results.append(outcome)
        count = sum(item['status'] == 'imported' for item in results)
        return {'imported': count, 'failed': len(results) - count, 'items': results}

    def save_cli_plan(self, plan_id):
        _, prefix, entries = self.plans.pop(plan_id)
        return self.service.request('/api/agent/plans', data={'root': str(self.root), 'source': str(self.source),
                                                            'plan': {'prefix': prefix, 'entries': entries}})

    def apply_cli_plan(self, plan_id):
        if not self.source or not PLAN_TOKEN.fullmatch(plan_id):
            raise ValueError('请使用导入预览返回的方案 ID，并保留同一个授权来源目录。')
        result = self.service.request(f'/api/agent/plans/{plan_id}/claim', data={'root': str(self.root), 'source': str(self.source)})
        prefix = result['plan'].get('prefix')
        entries = result['plan'].get('entries')
        if (not isinstance(prefix, str) or not isinstance(entries, list) or not 1 <= len(entries) <= MAX_IMPORT_FILES or
                any(not isinstance(item, dict) or type(item.get('size')) is not int or
                    any(not isinstance(item.get(key), str) for key in ('source', 'target', 'original', 'identity'))
                    for item in entries)):
            raise ValueError('导入方案已损坏，请重新预览。')
        self.plans[plan_id] = (time.time() + result['validFor'], prefix, entries)
        return self.apply_import(plan_id)


ASSET_ID = {'type': 'integer', 'minimum': 1, 'description': 'ID returned by search_assets.'}
TOOL_SPECS = (
    ('search_assets', 'Search the selected local media library by filename, original name, folder, tags or notes. Use short identifying keywords. An empty query lists recent items.', {
        'query': {'type': 'string', 'maxLength': 500},
        'kind': {'type': 'string', 'enum': ['', 'image', 'video', 'audio']},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 30},
        'offset': {'type': 'integer', 'minimum': 0, 'maximum': 10_000_000},
    }, (), True),
    ('get_asset', 'Verify that a search result still exists and return its local path, original name, tags and full note.', {'asset_id': ASSET_ID}, ('asset_id',), True),
    ('preview_image', 'View the actual pixels of a found PNG, JPEG, WebP or GIF up to 2 MiB. Select by asset ID.', {'asset_id': ASSET_ID}, ('asset_id',), True),
    ('plan_asset_import', 'Preview exact destination names for files inside the permitted source folder. This does not copy or change files.', {
        'paths': {'type': 'array', 'items': {'type': 'string', 'minLength': 1, 'maxLength': 1024},
                  'minItems': 1, 'maxItems': MAX_IMPORT_FILES},
        'prefix': {'type': 'string', 'maxLength': 120},
    }, ('paths',), True),
    ('apply_asset_import', 'Copy files using a plan from this session. Apply when the user requested actual import. Source files are preserved. The plan is single-use.', {
        'plan_id': {'type': 'string', 'minLength': 1, 'maxLength': 64},
    }, ('plan_id',), False),
)


def schema(properties, required):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


def tool_result(value, failed=False):
    return {'content': [{'type': 'text', 'text': encode(value)}], 'structuredContent': value, 'isError': failed}


def call_tool(catalog, name, arguments):
    if not isinstance(arguments, dict):
        raise ValueError('工具参数必须是 JSON 对象。')
    if name in ('get_asset', 'preview_image'):
        asset_id = arguments.get('asset_id')
        if set(arguments) != {'asset_id'} or type(asset_id) is not int or asset_id < 1:
            raise ValueError('请使用搜索结果中的素材 ID。')
        if name == 'get_asset':
            return tool_result(catalog.info(asset_id))
        mime, content = catalog.preview(asset_id)
        return {'content': [{'type': 'image', 'mimeType': mime, 'data': base64.b64encode(content).decode('ascii')}]}
    if name == 'search_assets':
        query = arguments.get('query', '')
        kind = arguments.get('kind', '')
        limit = arguments.get('limit', 10)
        offset = arguments.get('offset', 0)
        if set(arguments) - {'query', 'kind', 'limit', 'offset'} or not isinstance(query, str) or len(query) > 500:
            raise ValueError('检索词必须是 500 字符以内的文本。')
        if kind not in ('', 'image', 'video', 'audio') or type(limit) is not int or not 1 <= limit <= 30:
            raise ValueError('请指定正确的素材类型和结果上限。')
        if type(offset) is not int or not 0 <= offset <= 10_000_000:
            raise ValueError('检索偏移量无效。')
        return tool_result(catalog.search(query, kind, limit, offset))
    if name == 'plan_asset_import' and catalog.source:
        paths = arguments.get('paths')
        prefix = arguments.get('prefix', '')
        if (set(arguments) - {'paths', 'prefix'} or not isinstance(paths, list) or
                any(not isinstance(path, str) or not 0 < len(path) <= 1024 for path in paths) or
                not isinstance(prefix, str) or len(prefix) > 120):
            raise ValueError('请选择授权目录内的源文件，并填写有效的名称前缀。')
        return tool_result(catalog.plan_import(paths, prefix))
    if name == 'apply_asset_import' and catalog.source:
        plan_id = arguments.get('plan_id')
        if set(arguments) != {'plan_id'} or not isinstance(plan_id, str) or not 0 < len(plan_id) <= 64:
            raise ValueError('请使用预览工具返回的 plan_id。')
        result = catalog.apply_import(plan_id)
        return tool_result(result, failed=result['imported'] == 0)
    raise ValueError('该工具不可用。')


def serve_stdio(catalog):
    tools = []
    for name, description, properties, required, read_only in TOOL_SPECS:
        if not catalog.source and name in ('plan_asset_import', 'apply_asset_import'):
            continue
        tools.append({'name': name, 'description': description, 'inputSchema': schema(properties, required),
                      'annotations': {'readOnlyHint': read_only, 'destructiveHint': False,
                                      'idempotentHint': name in ('search_assets', 'get_asset', 'preview_image'),
                                      'openWorldHint': False}})

    def send(message):
        sys.stdout.buffer.write(encode(message).encode('utf8') + b'\n')
        sys.stdout.buffer.flush()

    for line in sys.stdin.buffer:
        try:
            request = json.loads(line.decode('utf-8-sig'))
        except (UnicodeError, ValueError):
            send({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}})
            continue
        if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or not isinstance(request.get('method'), str):
            send({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid request'}})
            continue
        if 'id' not in request:
            continue
        response = {'jsonrpc': '2.0', 'id': request['id']}
        method = request['method']
        params = request.get('params', {})
        if not isinstance(params, dict):
            response['error'] = {'code': -32602, 'message': 'Invalid params'}
        elif method == 'initialize':
            version = params.get('protocolVersion')
            response['result'] = {'protocolVersion': version if version in PROTOCOLS else PROTOCOLS[-1],
                                  'serverInfo': {'name': 'material-indexer', 'version': APP_VERSION},
                                  'capabilities': {'tools': {}},
                                  'instructions': 'Search the local media catalog before choosing an existing project asset. Verify promising results with get_asset and use preview_image when the image matters. If the user asks to archive a finished file and import tools are available, use plan_asset_import followed by apply_asset_import.'}
        elif method == 'ping':
            response['result'] = {}
        elif method == 'tools/list':
            response['result'] = {'tools': tools}
        elif method == 'tools/call':
            try:
                response['result'] = call_tool(catalog, params.get('name'), params.get('arguments', {}))
            except (ValueError, OSError) as error:
                response['result'] = tool_result({'error': str(error)}, failed=True)
        else:
            response['error'] = {'code': -32601, 'message': 'Method not found'}
        send(response)


def shell_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def project_folder(project, *parts):
    folder = project
    for part in parts:
        folder = folder / part
        if os.path.lexists(folder) and (is_link(folder.lstat()) or not folder.is_dir()):
            raise ValueError(f'项目目录 {part} 必须是普通目录。')
    return folder


def connect_project(catalog, project, configure_codex=False):
    project = existing_directory(project)
    command = [sys.executable, str(Path(__file__).resolve()), '--library-root', str(catalog.root),
               '--data-dir', str(catalog.service.data)]
    if catalog.source:
        command += ['--source-root', str(catalog.source)]
    powershell = '& ' + ' '.join(shell_quote(part) for part in command)
    template = BASE / 'integrations' / 'material-indexer' / 'SKILL.md'
    scope = '本项目开启了导入权限。' if catalog.source else '本项目只开放检索和查看。'
    body = template.read_text(encoding='utf8').replace('__COMMAND__', powershell).replace('__SCOPE__', scope)
    folder = project_folder(project, '.agents', 'skills', 'material-indexer')
    skill = folder / 'SKILL.md'
    if os.path.lexists(skill) and (is_link(skill.lstat()) or skill.read_text(encoding='utf8') != body):
        raise ValueError('这个项目已有不同的 material-indexer 技能，请先保留并核对原文件。')
    mcp_args = command[1:] + ['mcp']
    codex_toml = f'[mcp_servers.material_indexer]\ncommand = {encode(command[0])}\nargs = {encode(mcp_args)}\n'
    config = project_folder(project, '.codex') / 'config.toml' if configure_codex else None
    if config and os.path.lexists(config) and (is_link(config.lstat()) or not config.is_file()):
        raise ValueError('项目的 .codex/config.toml 必须是普通文件。')
    catalog.initialize_library()
    folder.mkdir(parents=True, exist_ok=True)
    if not skill.exists():
        try:
            with skill.open('x', encoding='utf8', newline='\n') as file:
                file.write(body)
        except FileExistsError:
            raise ValueError('项目技能刚刚被其他进程写入，请重新核对。') from None
    result = {'skill': str(skill), 'readOnly': catalog.source is None, 'codexToml': codex_toml,
              'mcpStdio': {'command': command[0], 'args': mcp_args}}
    if config:
        config.parent.mkdir(parents=True, exist_ok=True)
        try:
            with config.open('x', encoding='utf8', newline='\n') as file:
                file.write(codex_toml)
            status = 'created'
        except FileExistsError:
            status = 'present'
            if not is_link(config.lstat()) and config.is_file() and config.read_bytes() == codex_toml.encode('utf8'):
                status = 'matches'
        result['codexConfig'] = {'path': str(config), 'status': status}
    return result


def write_cli(output, result):
    # ASCII JSON also survives traditional Windows PowerShell consoles using CP936.
    output.buffer.write(json.dumps(result, ensure_ascii=True, separators=(',', ':')).encode('ascii') + b'\n')


def main():
    parser = argparse.ArgumentParser(description='素材索引器的 Agent 接口')
    parser.add_argument('--library-root', required=True)
    parser.add_argument('--data-dir', type=Path, default=BASE / 'work')
    parser.add_argument('--source-root')
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('mcp')
    actions.add_parser('init', help='初始化素材索引，供用户明确设置目录时使用')
    search = actions.add_parser('search')
    search.add_argument('query', nargs='?', default='')
    search.add_argument('--kind', choices=['', 'image', 'video', 'audio'], default='')
    search.add_argument('--limit', type=int, default=10)
    search.add_argument('--offset', type=int, default=0)
    info = actions.add_parser('info')
    info.add_argument('id', type=int)
    imports = actions.add_parser('import')
    imports.add_argument('--file', dest='files', required=True, action='append')
    imports.add_argument('--prefix', default='')
    imports.add_argument('--apply', action='store_true')
    apply = actions.add_parser('apply-import', help='提交之前预览出的文件名')
    apply.add_argument('plan_id')
    connect = actions.add_parser('connect')
    connect.add_argument('--project', required=True)
    connect.add_argument('--codex', action='store_true', help='仅在项目没有 .codex/config.toml 时创建原生接入')
    args = parser.parse_args()
    try:
        catalog = Catalog(args.library_root, args.source_root, args.data_dir.expanduser().resolve())
        if args.action == 'mcp':
            serve_stdio(catalog)
            return 0
        if args.action == 'connect':
            result = connect_project(catalog, args.project, args.codex)
        elif args.action == 'init':
            result = catalog.initialize_library()
        elif args.action == 'search':
            result = call_tool(catalog, 'search_assets', {
                'query': args.query, 'kind': args.kind, 'limit': args.limit, 'offset': args.offset,
            })['structuredContent']
        elif args.action == 'info':
            result = call_tool(catalog, 'get_asset', {'asset_id': args.id})['structuredContent']
        elif args.action == 'apply-import':
            result = catalog.apply_cli_plan(args.plan_id)
        else:
            result = call_tool(catalog, 'plan_asset_import', {'paths': args.files, 'prefix': args.prefix})['structuredContent']
            if args.apply:
                result = catalog.apply_import(result['planId'])
            else:
                result.update(catalog.save_cli_plan(result['planId']))
        write_cli(sys.stdout, result)
        return 2 if result.get('failed') else 0
    except (ValueError, OSError) as error:
        output = sys.stderr if args.action == 'mcp' else sys.stdout
        write_cli(output, {'error': str(error)})
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
