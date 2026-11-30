import os
import re
import sqlite3
import stat
import tempfile
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from windows_files import hold_against_writes


FORMATS = {
    'jpg': ('image', 'image/jpeg'), 'jpeg': ('image', 'image/jpeg'),
    'png': ('image', 'image/png'), 'gif': ('image', 'image/gif'),
    'webp': ('image', 'image/webp'), 'bmp': ('image', 'image/bmp'),
    'avif': ('image', 'image/avif'), 'tif': ('image', None), 'tiff': ('image', None),
    'psd': ('image', None), 'svg': ('image', None), 'heic': ('image', None),
    'mp4': ('video', 'video/mp4'), 'webm': ('video', 'video/webm'),
    'mov': ('video', 'video/quicktime'), 'm4v': ('video', 'video/mp4'),
    'mkv': ('video', None), 'avi': ('video', None),
    'mp3': ('audio', 'audio/mpeg'), 'wav': ('audio', 'audio/wav'),
    'ogg': ('audio', 'audio/ogg'), 'opus': ('audio', 'audio/ogg'),
    'm4a': ('audio', 'audio/mp4'), 'aac': ('audio', 'audio/aac'),
    'flac': ('audio', 'audio/flac'), 'aiff': ('audio', None),
}
LABELS = {'image': '图片', 'video': '视频', 'audio': '音频'}
INBOX = '收件箱'
STABLE_SECONDS = 3
MAX_UPLOAD = 4 * 1024**3
HISTORY_PAGE = 40
INDEX_CHECK_INTERVAL = 0.4
INDEX_RESCAN_INTERVAL = 120

ASSET_SCHEMA = '''CREATE TABLE IF NOT EXISTS assets(
    id INTEGER PRIMARY KEY, root TEXT NOT NULL, path TEXT NOT NULL,
    kind TEXT NOT NULL, bytes INTEGER NOT NULL, updated INTEGER NOT NULL,
    original TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '', visible INTEGER NOT NULL DEFAULT 1,
    file_key TEXT NOT NULL DEFAULT ''
)'''


def file_format(name):
    return FORMATS.get(Path(name).suffix[1:].lower())


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def clean_prefix(value):
    return re.sub(r'\s+', ' ', re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', value)).strip(' .-')[:32].rstrip(' .-')


def base_name(value):
    return value.rsplit('/', 1)[-1].rsplit('\\', 1)[-1]


def volume_id(info):
    # Older Windows Python builds expose only the low 32 bits of this value.
    return info.st_dev & 0xffffffff if os.name == 'nt' else info.st_dev


def file_identity(info):
    # Windows stat(path) and fstat(handle) can report different ctime semantics.
    created = getattr(info, 'st_birthtime_ns', info.st_ctime_ns) if os.name == 'nt' else info.st_ctime_ns
    return ':'.join(str(value) for value in (volume_id(info), info.st_ino, info.st_size, info.st_mtime_ns, created))


def matches_history_identity(info, recorded):
    actual = file_identity(info)
    return actual == recorded or (os.name == 'nt' and recorded == f"{info.st_dev}:{actual.split(':', 1)[1]}")


def file_key(info):
    if not info.st_dev or not info.st_ino:
        return ''
    birth = getattr(info, 'st_birthtime_ns', info.st_ctime_ns if os.name == 'nt' else 0)
    return f'{volume_id(info)}:{info.st_ino}:{birth}'


def folder_signature(info):
    return info.st_mtime_ns, file_key(info)


def available_name(directory, prefix, extension, date, occupied):
    stem = f'{prefix}_{date:%Y%m%d_%H%M%S}'
    for index in range(1, 10000):
        serial = '' if index == 1 else f'-{index:02d}'
        name = f'{stem}{serial}.{extension}'
        if name.casefold() not in occupied and not os.path.lexists(directory / name):
            return name
    raise ValueError('同一秒产生的文件过多，请稍后重试。')


def move_new_file(source, destination):
    if os.name == 'nt':
        os.rename(source, destination)
    else:
        os.link(source, destination)
        try:
            source.unlink()
        except OSError:
            destination.unlink()
            raise


class Library:
    def __init__(self, database):
        database.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.create_function('fold', 1, str.casefold, deterministic=True)
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS naming_history(
                id INTEGER PRIMARY KEY, root TEXT NOT NULL, original TEXT NOT NULL,
                destination TEXT NOT NULL, mode TEXT NOT NULL, identity TEXT NOT NULL,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, undone INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS history_by_root ON naming_history(root, id DESC);
        ''')
        self.db.execute(ASSET_SCHEMA)
        self.migrate_assets()
        self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS assets_live_path ON assets(root, path) WHERE visible=1')
        self.db.execute('CREATE INDEX IF NOT EXISTS assets_root ON assets(root)')
        self.lock = threading.RLock()
        self.root = self.get('root')
        self.scan_root = None
        self.folders = {}
        self.last_scan = 0
        self.last_index_check = 0
        self.monitoring = False
        self.known = set()
        self.pending = {}
        self.watch_error = ''

    def migrate_assets(self):
        if any(row['name'] == 'file_key' for row in self.db.execute('PRAGMA table_info(assets)')):
            return
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute('ALTER TABLE assets RENAME TO assets_v03')
            self.db.execute(ASSET_SCHEMA)
            columns = 'id,root,path,kind,bytes,updated,original,tags,note,visible'
            self.db.execute(f'INSERT INTO assets({columns}) SELECT {columns} FROM assets_v03')
            self.db.execute('DROP TABLE assets_v03')

    def get(self, key):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return row[0] if row else ''

    def save(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)', (key, value))

    def settings(self):
        with self.lock:
            return {'root': self.root, 'prefix': self.get('prefix'), 'watch': self.monitoring,
                    'inbox': str(Path(self.root) / INBOX) if self.root else '', 'error': self.watch_error}

    def use_root(self, value):
        path = Path(value.strip().strip('"')).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError('请输入存在的素材文件夹完整路径。')
        root = str(path.resolve(strict=True))
        with self.lock:
            previous = self.root
            try:
                with self.db:
                    self.root = root
                    self.save('root', root)
                    result = self.scan()
            except Exception:
                self.root = previous
                raise
            if root != previous:
                self.stop_watching()
            return result

    def initialize_root(self, value):
        with self.lock:
            if self.root:
                if Path(value) != Path(self.root):
                    raise ValueError('这个数据目录已经绑定其他素材库。请为新项目指定其他 --data-dir。')
                return self.list('', '', 0, 1, value)
            self.use_root(value)
            return self.list('', '', 0, 1, value)

    def checked_path(self, path):
        root = Path(self.root)
        if not self.root or not root.is_dir() or is_link(root.lstat()):
            raise ValueError('素材库已不可用，请重新选择目录。')
        for part in path.relative_to(root).parts:
            root = root / part
            if is_link(root.lstat()):
                raise ValueError('无法通过目录联接或符号链接读取素材。')
        return root

    def scan(self):
        with self.lock:
            root = self.checked_path(Path(self.root))
            folders, files, unreadable = self.inventory(root)
            with self.db:
                self.reconcile(files)
            self.scan_root = self.root
            self.folders = folders
            self.last_scan = self.last_index_check = time.monotonic()
            return {'total': len(files), 'skipped': unreadable}

    def inventory(self, root):
        folders = {}
        files = {}
        unreadable = 0
        pending = [root]
        while pending:
            folder = pending.pop()
            try:
                info = folder.lstat()
                if is_link(info) or not stat.S_ISDIR(info.st_mode):
                    continue
                folders[folder] = folder_signature(info)
                with os.scandir(folder) as entries:
                    for entry in entries:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                pending.append(Path(entry.path))
                                continue
                            media = file_format(entry.name)
                            if not media:
                                continue
                            path = Path(entry.path)
                            info = path.lstat()
                            if stat.S_ISREG(info.st_mode) and not is_link(info):
                                files[path.relative_to(root).as_posix()] = (media[0], info.st_size, info.st_mtime_ns, file_key(info))
                        except OSError:
                            unreadable += 1
            except OSError:
                unreadable += 1
        return folders, files, unreadable

    def reconcile(self, files):
        by_path = defaultdict(list)
        by_key = defaultdict(list)
        rows = self.db.execute('SELECT id,path,file_key,bytes,updated FROM assets WHERE root=? ORDER BY visible DESC,id DESC', (self.root,))
        for row in rows:
            by_path[row['path']].append(row)
            if row['file_key']:
                by_key[row['file_key']].append(row['id'])
        matches = {}
        claimed = set()
        counts = Counter(data[3] for data in files.values())
        for relative, (_, size, updated, key) in files.items():
            rows = by_path.get(relative, ())
            match = next((row['id'] for row in rows if key and row['file_key'] == key), None)
            if match is None:
                match = next((row['id'] for row in rows if not row['file_key'] and
                              (row['bytes'], row['updated']) == (size, updated)), None)
            if match is not None:
                matches[relative] = match
                claimed.add(match)
        for relative, (_, _, _, key) in files.items():
            if relative in matches or not key or counts[key] != 1:
                continue
            candidates = [asset_id for asset_id in by_key.get(key, ()) if asset_id not in claimed]
            if len(candidates) == 1:
                matches[relative] = candidates[0]
                claimed.add(candidates[0])
        self.db.execute('UPDATE assets SET visible=0 WHERE root=? AND visible=1', (self.root,))
        self.db.executemany('UPDATE assets SET path=?,kind=?,bytes=?,updated=?,file_key=?,visible=1 WHERE id=?',
                            ((relative, *files[relative], asset_id) for relative, asset_id in matches.items()))
        self.db.executemany('INSERT INTO assets(root,path,kind,bytes,updated,file_key) VALUES (?,?,?,?,?,?)',
                            ((self.root, relative, *data) for relative, data in files.items() if relative not in matches))

    def refresh_index(self, force=False, immediate=False):
        if not self.root:
            return
        now = time.monotonic()
        if force or self.scan_root != self.root or now - self.last_scan >= INDEX_RESCAN_INTERVAL:
            self.scan()
            return
        if not immediate and now - self.last_index_check < INDEX_CHECK_INTERVAL:
            return
        self.last_index_check = now
        for folder, signature in self.folders.items():
            try:
                info = folder.lstat()
                if not is_link(info) and folder_signature(info) == signature:
                    continue
            except OSError:
                pass
            self.scan()
            return

    def require_root(self, expected):
        if expected is not None and (not isinstance(expected, str) or not self.root or Path(expected) != Path(self.root)):
            raise ValueError('当前索引与 Agent 授权的素材库不一致。请在素材索引器中选择指定目录。')

    def list(self, query, kind, offset, limit=60, expected_root=None):
        with self.lock:
            self.require_root(expected_root)
            self.refresh_index(immediate=expected_root is not None)
            where = 'root=? AND visible=1'
            parameters = [self.root]
            if kind in LABELS:
                where += ' AND kind=?'
                parameters.append(kind)
            for word in query.casefold().split()[:12]:
                where += " AND instr(fold(path||' '||original||' '||tags||' '||note),?)>0"
                parameters.append(word)
            count = self.db.execute(f'SELECT count(*) FROM assets WHERE {where}', parameters).fetchone()[0]
            rows = self.db.execute(f'SELECT * FROM assets WHERE {where} ORDER BY updated DESC,id DESC LIMIT ? OFFSET ?',
                                   [*parameters, limit, offset]).fetchall()
            return {'total': count, 'items': [self.public(row) for row in rows]}

    def public(self, row):
        return {key: row[key] for key in ('id', 'path', 'kind', 'bytes', 'updated', 'original', 'tags', 'note')} | {
            'preview': bool(file_format(row['path'])[1]),
            'fullPath': str(Path(self.root) / row['path'])}

    def asset(self, asset_id):
        row = self.db.execute('SELECT * FROM assets WHERE id=? AND root=? AND visible=1',
                              (asset_id, self.root)).fetchone()
        if not row:
            raise FileNotFoundError()
        return row

    def edit(self, asset_id, tags, note):
        with self.lock, self.db:
            self.get_asset_path(asset_id)
            tags = '，'.join(dict.fromkeys(tag.strip() for tag in re.split(r'[,，\n]', tags[:500]) if tag.strip()))
            self.db.execute('UPDATE assets SET tags=?,note=? WHERE id=?', (tags, note.strip()[:4000], asset_id))
            return self.public(self.asset(asset_id))

    def asset_info(self, asset_id, expected_root):
        with self.lock:
            self.require_root(expected_root)
            row, _, info = self.get_asset_path(asset_id)
            result = self.public(row)
            result.update(bytes=info.st_size, updated=info.st_mtime_ns)
            return result

    def get_asset_path(self, asset_id):
        self.refresh_index()
        for attempt in range(2):
            row = self.asset(asset_id)
            try:
                path = self.checked_path(Path(self.root) / row['path'])
                info = path.lstat()
                key = row['file_key']
                matches = key == file_key(info) if key else (row['bytes'], row['updated']) == (info.st_size, info.st_mtime_ns)
                if stat.S_ISREG(info.st_mode) and matches:
                    return row, path, info
            except (OSError, ValueError):
                pass
            if not attempt:
                self.refresh_index(force=True)
        raise FileNotFoundError()

    def preview(self, asset_id, expected_root=None):
        with self.lock:
            self.require_root(expected_root)
            row, path, _ = self.get_asset_path(asset_id)
            mime = file_format(row['path'])[1]
            if not mime:
                raise FileNotFoundError()
            return path.open('rb'), mime

    def inbox(self, create=True):
        root = self.checked_path(Path(self.root))
        path = root / INBOX
        if create:
            path.mkdir(exist_ok=True)
        if os.path.lexists(path):
            self.checked_path(path)
            if not path.is_dir():
                raise ValueError('收件箱位置已经被文件占用。')
        return path

    def naming_parts(self, name, prefix):
        kind, _ = file_format(name)
        prefix = clean_prefix(prefix) or clean_prefix(self.get('prefix')) or LABELS[kind]
        return prefix, Path(name).suffix[1:].lower()

    def occupied_names(self, directory):
        names = {file.name.casefold() for file in directory.iterdir()} if directory.is_dir() else set()
        rows = self.db.execute("SELECT path FROM assets WHERE root=? AND path LIKE ?", (self.root, INBOX + '/%'))
        for row in rows:
            folder, name = row['path'].rsplit('/', 1)
            if folder == INBOX:
                names.add(name.casefold())
        return names

    def plan_import(self, files, prefix, expected_root=None):
        if not isinstance(files, list):
            raise ValueError('请选择要导入的素材。')
        with self.lock:
            self.require_root(expected_root)
            directory = self.inbox(create=False)
            occupied = self.occupied_names(directory)
            stamp = datetime.now()
            planned = []
            for spec in files:
                if not isinstance(spec, dict) or not isinstance(spec.get('size'), int):
                    raise ValueError('请求中的素材清单格式不正确。')
                name = base_name(str(spec.get('name', '')))
                entry = {'original': name, 'target': '', 'error': ''}
                if not file_format(name):
                    entry['error'] = '该格式无法导入。'
                elif not 0 < spec['size'] <= MAX_UPLOAD:
                    entry['error'] = '文件为空或超过 4 GiB。'
                else:
                    label, extension = self.naming_parts(name, prefix)
                    entry['target'] = available_name(directory, label, extension, stamp, occupied)
                    occupied.add(entry['target'].casefold())
                planned.append(entry)
            return {'root': self.root, 'items': planned}

    def import_file(self, name, prefix, stream, size, target='', expected_root=''):
        name = base_name(name)
        if not file_format(name) or not 0 < size <= MAX_UPLOAD:
            raise ValueError('请选择受支持的素材文件，单个文件最大 4 GiB。')
        with self.lock:
            root = self.root
            if target and expected_root != root:
                raise ValueError('素材库已切换，请重新预览后导入。')
            directory = self.inbox(create=False)
            if target:
                self.check_import_target(directory, name, prefix, target)
            self.inbox()
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.upload-', suffix='.part', delete=False) as tmp:
            temporary = Path(tmp.name)
            try:
                while size:
                    chunk = stream.read(min(size, 1024 * 1024))
                    if not chunk:
                        raise ValueError('文件未传完，请重试。')
                    tmp.write(chunk)
                    size -= len(chunk)
                tmp.close()
                with self.lock, self.db:
                    if self.root != root or self.checked_path(directory) != directory:
                        raise ValueError('素材库已切换，请重新导入。')
                    return self.name_file(temporary, directory, name, prefix, mode='import', target=target)
            finally:
                tmp.close()
                temporary.unlink(missing_ok=True)

    def check_import_target(self, directory, original, prefix, target, occupied=None):
        label, extension = self.naming_parts(original, prefix)
        if not re.fullmatch(re.escape(label) + r'_\d{8}_\d{6}(?:-\d{2,4})?\.' + re.escape(extension), target):
            raise ValueError('命名规则已变化，请重新预览后导入。')
        if occupied is None:
            occupied = self.occupied_names(directory)
        if target.casefold() in occupied or os.path.lexists(directory / target):
            raise ValueError('预览中的目标文件名已被占用，请重新预览。')

    def move_index_entry(self, old_path, new_path, info, original):
        key = file_key(info)
        entry = self.db.execute('''SELECT id, original FROM assets WHERE root=? AND path=? AND visible=1 AND
                                  ((file_key<>'' AND file_key=?) OR (file_key='' AND bytes=? AND updated=?))''',
                                (self.root, old_path, key, info.st_size, info.st_mtime_ns)).fetchone()
        self.db.execute('UPDATE assets SET visible=0 WHERE root=? AND path IN (?,?) AND visible=1',
                        (self.root, old_path, new_path))
        if entry:
            self.db.execute('''UPDATE assets SET path=?,bytes=?,updated=?,file_key=?,visible=1,original=? WHERE id=?''',
                            (new_path, info.st_size, info.st_mtime_ns, key, entry['original'] or original, entry['id']))
        else:
            self.db.execute('''INSERT INTO assets(root,path,kind,bytes,updated,original,file_key) VALUES (?,?,?,?,?,?,?)''',
                            (self.root, new_path, file_format(new_path)[0], info.st_size, info.st_mtime_ns, original, key))

    def name_file(self, source, parent, original, prefix, mode, target=''):
        prefix, extension = self.naming_parts(original, prefix)
        occupied = self.occupied_names(parent)
        stamp = datetime.now()
        if target:
            self.check_import_target(parent, original, prefix, target, occupied)
        while True:
            name = target or available_name(parent, prefix, extension, stamp, occupied)
            destination = parent / name
            try:
                move_new_file(source, destination)
                break
            except FileExistsError:
                if target:
                    raise ValueError('预览中的目标文件名已被占用，请重新预览。') from None
                occupied.add(name.casefold())
        relative = destination.relative_to(Path(self.root)).as_posix()
        old_relative = source.relative_to(Path(self.root)).as_posix()
        try:
            info = destination.stat()
            self.move_index_entry(old_relative, relative, info, original)
            self.db.execute('INSERT INTO naming_history(root,original,destination,mode,identity) VALUES (?,?,?,?,?)',
                            (self.root, original, relative, mode, file_identity(info)))
            row = self.db.execute('SELECT * FROM assets WHERE root=? AND path=?', (self.root, relative)).fetchone()
            self.db.commit()
        except Exception:
            self.db.rollback()
            move_new_file(destination, source)
            raise
        self.known.add(name)
        return self.public(row)

    def naming_history(self, offset):
        with self.lock:
            total = self.db.execute('SELECT count(*) FROM naming_history WHERE root=?', (self.root,)).fetchone()[0]
            rows = self.db.execute('''SELECT id, original, destination, mode, created, undone
                                      FROM naming_history WHERE root=? ORDER BY id DESC LIMIT ? OFFSET ?''',
                                   (self.root, HISTORY_PAGE, offset)).fetchall()
            return {'total': total, 'limit': HISTORY_PAGE, 'items': [dict(row) for row in rows]}

    def undo_rename(self, history_id):
        with self.lock:
            row = self.db.execute('SELECT * FROM naming_history WHERE root=? AND id=?', (self.root, history_id)).fetchone()
            if not row:
                raise ValueError('当前素材库没有这条命名记录。')
            if row['mode'] != 'watch' or row['undone']:
                raise ValueError('这条记录无法撤回。')
            root = Path(self.root)
            folder = self.inbox(create=False)
            path = root / row['destination']
            if path.parent != folder or base_name(row['original']) != row['original']:
                raise ValueError('命名记录中的文件路径无效。')
            try:
                info = self.checked_path(path).lstat()
            except FileNotFoundError:
                raise ValueError('改名后的文件已被移动或删除。') from None
            if not stat.S_ISREG(info.st_mode) or not info.st_ino or not matches_history_identity(info, row['identity']):
                raise ValueError('改名后的文件已经变化，无法安全撤回。')
            original = folder / row['original']
            restored = original.relative_to(root).as_posix()
            with hold_against_writes(path):
                if not matches_history_identity(self.checked_path(path).lstat(), row['identity']):
                    raise ValueError('改名后的文件已经变化，无法安全撤回。')
                try:
                    move_new_file(path, original)
                except FileExistsError:
                    raise ValueError('原文件名已被其他文件占用，无法撤回。') from None
                try:
                    self.move_index_entry(row['destination'], restored, original.stat(), row['original'])
                    self.db.execute('UPDATE naming_history SET undone=1 WHERE id=?', (row['id'],))
                    self.db.commit()
                except Exception:
                    self.db.rollback()
                    move_new_file(original, path)
                    raise
            self.pending.pop(row['original'], None)
            self.known.add(row['original'])
            return {'restored': restored}

    def stop_watching(self):
        self.monitoring = False
        self.known.clear()
        self.pending.clear()
        self.watch_error = ''

    def watch_settings(self, enabled, prefix):
        with self.lock, self.db:
            if enabled and not self.monitoring:
                directory = self.inbox()
                self.known = {entry.name for entry in directory.iterdir()}
            if not enabled:
                self.stop_watching()
            self.save('prefix', clean_prefix(prefix))
            self.monitoring = enabled
            return self.settings()

    def watch_once(self):
        with self.lock:
            if not self.monitoring:
                return
            directory = self.checked_path(Path(self.root) / INBOX)
            existing = {item.name: item for item in directory.iterdir()}
            self.known.intersection_update(existing)
            self.pending = {name: state for name, state in self.pending.items() if name in existing}
            self.watch_error = ''
            for name, path in existing.items():
                if name in self.known or not file_format(name):
                    continue
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode) or is_link(info) or not info.st_size:
                        continue
                    signature = file_identity(info)
                    now = time.monotonic()
                    previous = self.pending.get(name)
                    if not previous or previous[0] != signature:
                        self.pending[name] = (signature, now)
                    elif now - previous[1] >= STABLE_SECONDS:
                        with hold_against_writes(path):
                            current = self.checked_path(path).lstat()
                            if file_identity(current) != signature:
                                self.pending[name] = (file_identity(current), now)
                                continue
                            self.name_file(path, directory, name, '', mode='watch')
                            self.pending.pop(name, None)
                except OSError:
                    self.watch_error = f'暂时无法处理「{name}」，稍后会重试。'

    def watch_loop(self, stopped):
        while not stopped.wait(1):
            try:
                self.watch_once()
            except (ValueError, OSError, sqlite3.Error) as error:
                with self.lock:
                    self.watch_error = str(error)
