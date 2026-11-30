import argparse
import json
import os
import platform
import re
import secrets
import shutil
import sqlite3
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, build_opener

from library import Library


BASE = Path(__file__).resolve().parent
WEB = BASE / 'web'
APP_ID = 'material-indexer'
APP_VERSION = '0.4.2'
AGENT_PLAN_SECONDS = 600
STATIC = {'/style.css': ('style.css', 'text/css; charset=utf-8'),
          '/app.js': ('app.js', 'text/javascript; charset=utf-8')}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, data, mime='application/json; charset=utf-8', extra=None):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode('utf8')
        self.headers_for(status, len(data), mime, extra)
        if self.command != 'HEAD':
            self.wfile.write(data)

    def headers_for(self, status, size, mime, extra=None):
        self.send_response(status)
        self.send_header('Content-Length', str(size))
        self.send_header('Content-Type', mime)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def do_GET(self):
        self.dispatch()

    def do_HEAD(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def payload(self):
        size = int(self.headers.get('Content-Length', 0))
        if not 0 < size <= 64 * 1024:
            raise ValueError('请求内容长度不正确。')
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError('请求内容格式不正确。')
        return data

    def dispatch(self):
        if self.headers.get('Host') != self.server.address:
            self.reply(403, {'error': '请通过启动器打开本地地址。'})
            return
        url = urlsplit(self.path)
        path = url.path
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        token = self.server.token
        library = self.server.library
        try:
            if self.command in ('GET', 'HEAD'):
                if path == '/api/health':
                    return self.reply(200, {'app': APP_ID, 'instance': self.server.instance,
                                            'version': APP_VERSION, 'python': platform.python_version()})
                if path == '/':
                    page = (WEB / 'index.html').read_text(encoding='utf8').replace('__APP_TOKEN__', token)
                    return self.reply(200, page.encode('utf8'), 'text/html; charset=utf-8')
                if path in STATIC:
                    file, mime = STATIC[path]
                    return self.reply(200, (WEB / file).read_bytes(), mime)
                if path == '/favicon.ico':
                    return self.reply(204, b'', 'image/x-icon')
                media = re.fullmatch(r'/media/([a-zA-Z0-9_-]+)/([0-9]+)', path)
                if media and secrets.compare_digest(media[1], token):
                    return self.send_media(int(media[2]), query.get('root'))

            supplied = self.headers.get('X-App-Token', '')
            if not supplied.isascii() or not secrets.compare_digest(supplied, token):
                return self.reply(403, {'error': '页面校验失败，请刷新后重试。'})
            if self.command == 'GET':
                if path == '/api/settings':
                    return self.reply(200, library.settings())
                if path == '/api/assets':
                    offset = max(0, min(10_000_000, int(query.get('offset', '0'))))
                    limit = max(1, min(60, int(query.get('limit', '60'))))
                    return self.reply(200, library.list(query.get('q', '')[:500], query.get('kind', ''), offset,
                                                        limit, query.get('root')))
                info = re.fullmatch(r'/api/assets/([0-9]+)', path)
                if info:
                    return self.reply(200, library.asset_info(int(info[1]), query.get('root')))
                if path == '/api/history':
                    offset = max(0, int(query.get('offset', '0')))
                    return self.reply(200, library.naming_history(offset))
            if self.command == 'POST':
                if path == '/api/root':
                    return self.reply(200, library.use_root(str(self.payload().get('path', ''))))
                if path == '/api/root/init':
                    return self.reply(200, library.initialize_root(str(self.payload().get('path', ''))))
                if path == '/api/scan':
                    return self.reply(200, library.scan())
                if path == '/api/watch':
                    data = self.payload()
                    return self.reply(200, library.watch_settings(data.get('enabled') is True, str(data.get('prefix', ''))))
                if path == '/api/import/preview':
                    data = self.payload()
                    return self.reply(200, library.plan_import(data.get('files'), str(data.get('prefix', '')), data.get('root')))
                if path == '/api/agent/plans':
                    return self.reply(201, self.store_agent_plan(self.payload()))
                plan = re.fullmatch(r'/api/agent/plans/(p_[a-zA-Z0-9_-]{24})/claim', path)
                if plan:
                    return self.reply(200, self.claim_agent_plan(plan[1], self.payload()))
                if path == '/api/import':
                    with self.server.jobs_lock:
                        if self.server.stopping:
                            return self.reply(409, {'error': '应用正在退出。'})
                        self.server.uploads += 1
                    try:
                        self.connection.settimeout(120)
                        asset = library.import_file(query.get('name', ''), query.get('prefix', ''), self.rfile,
                                                    int(self.headers.get('Content-Length', 0)),
                                                    query.get('target', ''), query.get('root', ''))
                        return self.reply(201, asset)
                    finally:
                        with self.server.jobs_lock:
                            self.server.uploads -= 1
                if path == '/api/shutdown':
                    with self.server.jobs_lock:
                        if self.server.uploads:
                            return self.reply(409, {'error': '还有素材正在导入，请稍后退出。'})
                        self.server.stopping = True
                    self.reply(200, {'ok': True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                metadata = re.fullmatch(r'/api/assets/([0-9]+)', path)
                if metadata:
                    data = self.payload()
                    asset = library.edit(int(metadata[1]), str(data.get('tags', '')), str(data.get('note', '')))
                    return self.reply(200, asset)
                undo = re.fullmatch(r'/api/history/([0-9]+)/undo', path)
                if undo:
                    return self.reply(200, library.undo_rename(int(undo[1])))
            self.reply(404, {'error': '找不到该功能。'})
        except FileNotFoundError:
            self.reply(404, {'error': '找不到文件或文件夹，请刷新索引。'})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, OSError) as error:
            self.reply(400, {'error': str(error)})
        except sqlite3.Error:
            self.reply(500, {'error': '无法更新索引数据库，请关闭其他正在使用它的程序后重试。'})

    def store_agent_plan(self, details):
        root, source, plan = details.get('root'), details.get('source'), details.get('plan')
        if not isinstance(root, str) or not root or not isinstance(source, str) or not source or not isinstance(plan, dict):
            raise ValueError('导入方案无效，请重新预览。')
        with self.server.library.lock:
            self.server.library.require_root(root)
            plans = self.server.agent_plans
            now = time.monotonic()
            for key in list(plans):
                if plans[key][0] <= now:
                    plans.pop(key)
            if len(plans) >= 128:
                plans.pop(next(iter(plans)))
            plan_id = 'p_' + secrets.token_urlsafe(18)
            plans[plan_id] = (now + AGENT_PLAN_SECONDS, root, source, plan)
        return {'planId': plan_id, 'expiresInSeconds': AGENT_PLAN_SECONDS}

    def claim_agent_plan(self, plan_id, details):
        with self.server.library.lock:
            plan = self.server.agent_plans.get(plan_id)
            if not plan or plan[0] <= time.monotonic():
                self.server.agent_plans.pop(plan_id, None)
                raise ValueError('导入方案已使用或过期，请重新预览。')
            expiry, root, source, contents = plan
            if details.get('root') != root or details.get('source') != source:
                raise ValueError('这个方案属于其他素材库或来源目录。')
            self.server.library.require_root(root)
            self.server.agent_plans.pop(plan_id)
            return {'plan': contents, 'validFor': max(1, expiry - time.monotonic())}

    def send_media(self, asset_id, expected_root):
        file, mime = self.server.library.preview(asset_id, expected_root)
        with file:
            size = os.fstat(file.fileno()).st_size
            content_range = {'Accept-Ranges': 'bytes'}
            interval = self.headers.get('Range')
            if not interval:
                self.headers_for(200, size, mime, content_range)
                if self.command != 'HEAD':
                    shutil.copyfileobj(file, self.wfile, 1024 * 256)
                return
            match = re.fullmatch(r'bytes=(\d*)-(\d*)', interval)
            start, end = 0, -1
            if size and match and (match[1] or match[2]):
                if match[1]:
                    start = int(match[1])
                    end = min(int(match[2]), size - 1) if match[2] else size - 1
                elif int(match[2]) > 0:
                    start, end = max(0, size - int(match[2])), size - 1
            if start > end:
                content_range['Content-Range'] = f'bytes */{size}'
                return self.reply(416, b'', mime, content_range)
            remaining = end - start + 1
            content_range['Content-Range'] = f'bytes {start}-{end}/{size}'
            self.headers_for(206, remaining, mime, content_range)
            if self.command != 'HEAD':
                file.seek(start)
                while remaining:
                    chunk = file.read(min(remaining, 1024 * 256))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)


def lock_instance(file):
    try:
        file.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def active_url(runtime):
    try:
        data = json.loads(runtime.read_text(encoding='utf8'))
        port = int(data['port'])
        url = f'http://127.0.0.1:{port}'
        with build_opener(ProxyHandler({})).open(url + '/api/health', timeout=0.6) as response:
            health = json.load(response)
        if health['app'] == APP_ID and health['instance'] == data['instance']:
            return url
    except (ValueError, OSError, KeyError):
        return None


def serve(data, open_browser):
    data.mkdir(parents=True, exist_ok=True)
    runtime = data / 'runtime.json'
    with (data / 'instance.lock').open('a+b') as lock:
        if not lock_instance(lock):
            for _ in range(15):
                url = active_url(runtime)
                if url:
                    if open_browser:
                        webbrowser.open(url)
                    return
                time.sleep(0.15)
            raise RuntimeError('已有实例正在启动或关闭，请稍后重试。')
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            server.token = secrets.token_urlsafe(32)
            server.instance = secrets.token_hex(12)
            server.address = f'127.0.0.1:{server.server_port}'
            server.library = Library(data / 'library.sqlite3')
            server.agent_plans = {}
            server.jobs_lock = threading.Lock()
            server.uploads = 0
            server.stopping = False
            stopped = threading.Event()
            monitor = threading.Thread(target=server.library.watch_loop, args=(stopped,), daemon=True)
            temporary = runtime.with_suffix('.tmp')
            temporary.write_text(json.dumps({'port': server.server_port, 'instance': server.instance}), encoding='utf8')
            temporary.replace(runtime)
            monitor.start()
            try:
                if open_browser:
                    threading.Thread(target=webbrowser.open, args=('http://' + server.address,), daemon=True).start()
                server.serve_forever()
            finally:
                stopped.set()
                monitor.join()
                runtime.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description='本地素材索引器')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--data-dir', type=Path, default=BASE / 'work')
    args = parser.parse_args()
    try:
        serve(args.data_dir.resolve(), not args.no_browser and os.environ.get('MATERIAL_NO_BROWSER') != '1')
    except Exception:
        args.data_dir.mkdir(parents=True, exist_ok=True)
        with (args.data_dir / 'tool.log').open('a', encoding='utf8') as log:
            traceback.print_exc(file=log)
        raise


if __name__ == '__main__':
    main()
