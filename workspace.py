"""Persistent workspace metadata, kept alongside the user's boards."""
import errno
import fcntl
import json
import os
import re
import secrets
import sqlite3
import stat
from contextlib import contextmanager


_UNCHANGED = object()


def fingerprint(info):
    return f"{info.st_size}:{info.st_mtime_ns}" if stat.S_ISREG(info.st_mode) else None


class WorkspaceState:
    def __init__(self, store, error):
        self.store = store
        self.error = error

    @contextmanager
    def connection(self, write=False):
        name = 'workspace.sqlite3'
        with self.store.directory([]) as root_fd:
            if write:
                try:
                    os.mkdir('.excalidraw-workspace', 0o700, dir_fd=root_fd)
                except FileExistsError:
                    pass
            try:
                directory_fd = os.open('.excalidraw-workspace', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            except FileNotFoundError:
                if write:
                    raise
                yield None
                return
            except OSError as exc:
                raise self.error(403, 'Недопустимая служебная папка') from exc
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            for suffix in ('-journal', '-wal', '-shm'):
                try:
                    os.stat(name + suffix, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise self.error(409, 'Обнаружены служебные файлы SQLite; требуется восстановление')
            try:
                database_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
            except FileNotFoundError:
                if not write:
                    yield None
                    return
                data = None
            except OSError as exc:
                raise self.error(403, 'Недопустимая служебная база') from exc
            else:
                with os.fdopen(database_fd, 'rb') as database:
                    info = os.fstat(database.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise self.error(403, 'Недопустимая служебная база')
                    data = database.read()
            connection = sqlite3.connect(':memory:')
            try:
                if data is not None:
                    connection.deserialize(data)
                if write:
                    connection.executescript('''
                        CREATE TABLE IF NOT EXISTS labels (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE, color TEXT NOT NULL);
                        CREATE TABLE IF NOT EXISTS filters (id TEXT PRIMARY KEY, name TEXT NOT NULL, criteria TEXT NOT NULL);
                        CREATE TABLE IF NOT EXISTS decorations (path TEXT PRIMARY KEY, icon TEXT);
                        CREATE TABLE IF NOT EXISTS item_labels (path TEXT NOT NULL, label_id TEXT NOT NULL, PRIMARY KEY(path, label_id));
                        CREATE TABLE IF NOT EXISTS copy_staging (path TEXT PRIMARY KEY, device INTEGER NOT NULL, inode INTEGER NOT NULL);
                        CREATE TABLE IF NOT EXISTS copy_staging_fingerprints (path TEXT PRIMARY KEY, fingerprint TEXT);
                        CREATE TABLE IF NOT EXISTS move_fingerprints (operation TEXT NOT NULL, step INTEGER NOT NULL, fingerprint TEXT, PRIMARY KEY(operation, step));
                        CREATE TABLE IF NOT EXISTS save_fingerprints (path TEXT PRIMARY KEY, old TEXT, new TEXT);
                        CREATE TABLE IF NOT EXISTS save_intents (path TEXT PRIMARY KEY, old_device INTEGER NOT NULL, old_inode INTEGER NOT NULL, new_device INTEGER NOT NULL, new_inode INTEGER NOT NULL, status TEXT NOT NULL);
                        CREATE TABLE IF NOT EXISTS undo_links (undo_operation TEXT NOT NULL, undo_step INTEGER NOT NULL, original_operation TEXT NOT NULL, original_step INTEGER NOT NULL, PRIMARY KEY(undo_operation, undo_step));
                        CREATE TABLE IF NOT EXISTS trash_items (id TEXT PRIMARY KEY, original TEXT NOT NULL, device INTEGER NOT NULL, inode INTEGER NOT NULL, state TEXT NOT NULL);
                        CREATE TABLE IF NOT EXISTS move_steps (operation TEXT NOT NULL, step INTEGER NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL, device INTEGER NOT NULL, inode INTEGER NOT NULL, status TEXT NOT NULL, PRIMARY KEY(operation, step));
                    ''')
                yield connection
                connection.commit()
                if write:
                    data = connection.serialize()
                    scratch = '.workspace-' + secrets.token_hex(16) + '.tmp'
                    fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
                    try:
                        with os.fdopen(fd, 'wb') as file:
                            file.write(data)
                            file.flush()
                            os.fsync(file.fileno())
                        os.replace(scratch, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
                        try:
                            os.fsync(directory_fd)
                        except OSError as exc:
                            if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                                raise
                    finally:
                        try:
                            os.unlink(scratch, dir_fd=directory_fd)
                        except FileNotFoundError:
                            pass
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.close()
        finally:
            os.close(directory_fd)

    def ensure_schema(self):
        required = {'labels', 'filters', 'decorations', 'item_labels', 'copy_staging',
                    'copy_staging_fingerprints', 'move_fingerprints', 'save_fingerprints',
                    'save_intents', 'undo_links', 'trash_items', 'move_steps'}
        with self.connection() as connection:
            if connection is None:
                return
            existing = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not required <= existing:
            with self.connection(write=True):
                pass

    def prepare_identity(self, path, old, new, old_fingerprint=None, new_fingerprint=None):
        with self.connection() as connection:
            if connection is None or not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='move_steps'").fetchone():
                return
            tracked = connection.execute("SELECT 1 FROM move_steps WHERE target=? AND device=? AND inode=? AND status='done'", (path, *old)).fetchone()
        if tracked:
            with self.connection(write=True) as connection:
                connection.execute("INSERT OR REPLACE INTO save_intents VALUES (?, ?, ?, ?, ?, 'pending')", (path, *old, *new))
                connection.execute("INSERT OR REPLACE INTO save_fingerprints VALUES (?, ?, ?)", (path, old_fingerprint, new_fingerprint))

    def reassign_identity(self, path, old, new):
        with self.connection() as connection:
            if connection is None or not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='save_intents'").fetchone():
                return
            intent = connection.execute("SELECT 1 FROM save_intents WHERE path=? AND old_device=? AND old_inode=? AND new_device=? AND new_inode=? AND status='pending'", (path, *old, *new)).fetchone()
        if intent:
            with self.connection(write=True) as connection:
                value = connection.execute("SELECT new FROM save_fingerprints WHERE path=?", (path,)).fetchone()
                connection.execute("UPDATE move_fingerprints SET fingerprint=? WHERE (operation, step) IN (SELECT operation, step FROM move_steps WHERE target=? AND device=? AND inode=? AND status='done')", (value[0] if value else None, path, *old))
                connection.execute("UPDATE move_steps SET device=?, inode=? WHERE target=? AND device=? AND inode=? AND status='done'", (*new, path, *old))
                connection.execute("DELETE FROM save_intents WHERE path=?", (path,))
                connection.execute("DELETE FROM save_fingerprints WHERE path=?", (path,))

    def recover_save_identities(self):
        with self.connection() as connection:
            if connection is None or not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='save_intents'").fetchone():
                return
            intents = connection.execute("SELECT s.path, old_device, old_inode, new_device, new_inode, f.old, f.new FROM save_intents s LEFT JOIN save_fingerprints f ON f.path=s.path WHERE status='pending'").fetchall()
        for path, old_device, old_inode, new_device, new_inode, old_fingerprint, new_fingerprint in intents:
            old, new = (old_device, old_inode), (new_device, new_inode)
            try:
                *parent, name = self.store.parts(path)
                with self.store.directory(parent) as fd:
                    item = os.stat(name, dir_fd=fd, follow_symlinks=False)
                current = (item.st_dev, item.st_ino)
                current_fingerprint = fingerprint(item)
            except (OSError, self.error):
                current = None
                current_fingerprint = None
            if current == new and new_fingerprint is not None and current_fingerprint == new_fingerprint:
                self.reassign_identity(path, old, new)
            else:
                with self.connection(write=True) as connection:
                    if current == old and old_fingerprint is not None and current_fingerprint == old_fingerprint:
                        connection.execute("DELETE FROM save_intents WHERE path=?", (path,))
                        connection.execute("DELETE FROM save_fingerprints WHERE path=?", (path,))
                    else:
                        connection.execute("UPDATE save_intents SET status='conflict' WHERE path=?", (path,))

    def validate_decoration_targets(self, paths):
        for path in paths:
            *parent, name = self.store.parts(path)
            with self.store.directory(parent) as fd:
                mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
                if not (stat.S_ISDIR(mode) or (stat.S_ISREG(mode) and name.lower().endswith('.excalidraw'))):
                    raise self.error(400, 'Недопустимый элемент')

    def create_label(self, name, color, paths=()):
        if not isinstance(name, str) or not name.strip() or not isinstance(color, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
            raise self.error(400, 'Некорректная метка')
        label = {'id': secrets.token_hex(16), 'name': name.strip(), 'color': color}
        with self.store.write_lock:
            self.validate_decoration_targets(paths)
            try:
                with self.connection(write=True) as connection:
                    connection.execute('INSERT INTO labels VALUES (?, ?, ?, ?)',
                                       (label['id'], label['name'], label['name'].casefold(), label['color']))
                    connection.executemany('INSERT INTO item_labels VALUES (?, ?)',
                                           [(path, label['id']) for path in dict.fromkeys(paths)])
            except sqlite3.IntegrityError as exc:
                raise self.error(409, 'Метка с таким именем уже существует') from exc
        return label

    def update_decoration(self, paths, add, remove, icon=_UNCHANGED):
        if icon is not _UNCHANGED and icon not in (None, 'in-progress', 'done'):
            raise self.error(400, 'Недопустимый значок')
        with self.store.write_lock:
            self.validate_decoration_targets(paths)
            with self.connection(write=True) as connection:
                known = {row[0] for row in connection.execute('SELECT id FROM labels')}
                if not set(add + remove) <= known:
                    raise self.error(400, 'Неизвестная метка')
                for path in paths:
                    if icon is not _UNCHANGED:
                        connection.execute('INSERT INTO decorations VALUES (?, ?) ON CONFLICT(path) DO UPDATE SET icon=excluded.icon', (path, icon))
                    connection.executemany('INSERT OR IGNORE INTO item_labels VALUES (?, ?)', [(path, label) for label in add])
                    connection.executemany('DELETE FROM item_labels WHERE path=? AND label_id=?', [(path, label) for label in remove])

    def decorations(self, paths=None):
        result = {}
        if paths == []:
            return result
        with self.connection() as connection:
            if connection is None:
                return result
            batches = [()] if paths is None else [paths[i:i + 900] for i in range(0, len(paths), 900)]
            for batch in batches:
                where = ' WHERE path IN (' + ','.join('?' for _ in batch) + ')' if batch else ''
                for path, icon in connection.execute('SELECT path, icon FROM decorations' + where, batch):
                    result[path] = {'labelIds': [], 'icon': icon}
                for path, label in connection.execute('SELECT path, label_id FROM item_labels' + where + ' ORDER BY label_id', batch):
                    result.setdefault(path, {'labelIds': [], 'icon': None})['labelIds'].append(label)
        return result

    def decoration(self, path):
        return self.decorations([path]).get(path, {'labelIds': [], 'icon': None})

    def list_labels(self):
        with self.connection() as connection:
            if connection is None:
                return []
            return [{'id': row[0], 'name': row[1], 'color': row[2]}
                    for row in connection.execute('SELECT id, name, color FROM labels ORDER BY name_key')]

    def save_filter(self, filter_id, name, criteria):
        if (not isinstance(name, str) or not name.strip() or not isinstance(criteria, dict)
                or set(criteria) != {'query', 'labelIds', 'unlabeled'}
                or not isinstance(criteria['query'], str) or not isinstance(criteria['labelIds'], list)
                or not all(isinstance(item, str) for item in criteria['labelIds'])
                or not isinstance(criteria['unlabeled'], bool)
                or (criteria['unlabeled'] and criteria['labelIds'])):
            raise self.error(400, 'Некорректный фильтр')
        with self.connection(write=True) as connection:
            known = {row[0] for row in connection.execute('SELECT id FROM labels')}
            if not set(criteria['labelIds']) <= known:
                raise self.error(400, 'Неизвестная метка')
            if filter_id is not None and not connection.execute('SELECT 1 FROM filters WHERE id=?', (filter_id,)).fetchone():
                raise self.error(404, 'Фильтр не найден')
            result = {'id': filter_id or secrets.token_hex(16), 'name': name.strip(), 'criteria': criteria}
            connection.execute('INSERT INTO filters VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, criteria=excluded.criteria',
                               (result['id'], result['name'], json.dumps(criteria)))
            return result

    def list_filters(self):
        with self.connection() as connection:
            if connection is None:
                return []
            return [{'id': row[0], 'name': row[1], 'criteria': json.loads(row[2])}
                    for row in connection.execute('SELECT id, name, criteria FROM filters ORDER BY name')]

    def delete_filter(self, filter_id):
        with self.connection(write=True) as connection:
            if connection.execute('DELETE FROM filters WHERE id=?', (filter_id,)).rowcount == 0:
                raise self.error(404, 'Фильтр не найден')
