import ctypes
import errno
import fcntl
import os
import secrets
import shutil
import stat
import sqlite3
import sys
from contextlib import ExitStack, contextmanager
from pathlib import PurePosixPath
from threading import Event, Lock
from time import monotonic

from workspace import WorkspaceState, fingerprint


class Bridge:
    def __init__(self, error):
        self.error = error
        self.lock = Lock()
        self.session = None
        self.last_poll = 0
        self.command = None

    def connect(self):
        with self.lock:
            if self.session and monotonic() - self.last_poll < 15:
                raise self.error(409, "Уже подключена другая вкладка")
            self.session = secrets.token_urlsafe(32)
            self.last_poll = monotonic()
            return self.session

    def check_session(self, session):
        if not self.session or session != self.session or monotonic() - self.last_poll >= 15:
            raise self.error(409, "Вкладка отключена. Подключите MCP в редакторе")

    def disconnect(self, session):
        with self.lock:
            self.check_session(session)
            self.session = None
            if self.command and self.command["session"] == session:
                self.command["done"].set()

    def call(self, tool, args):
        with self.lock:
            self.check_session(self.session)
            if self.command:
                raise self.error(409, "Редактор выполняет другую команду MCP")
            command = {"id": secrets.token_urlsafe(16), "tool": tool, "args": args,
                       "session": self.session, "deadline": monotonic() + 45,
                       "done": Event(), "delivered": False, "result": None}
            self.command = command
        try:
            if not command["done"].wait(45):
                raise self.error(504, "Время ожидания истекло. Перечитайте сцену или дерево перед повтором")
            if command["result"] is None:
                raise self.error(409, "Вкладка отключена")
            return command["result"]
        finally:
            with self.lock:
                self.command = None

    def poll(self, session):
        with self.lock:
            self.check_session(session)
            self.last_poll = monotonic()
            command = self.command
            if not command or monotonic() >= command["deadline"]:
                return None
            if command["session"] != session or command["delivered"]:
                return None
            command["delivered"] = True
            return {key: command[key] for key in ("id", "tool", "args")} | {
                "remainingMs": int((command["deadline"] - monotonic()) * 1000)}

    def check_command(self, session, command_id):
        self.check_session(session)
        command = self.command
        if (not command or command["session"] != session or command["id"] != command_id
                or not command["delivered"] or monotonic() >= command["deadline"]):
            raise self.error(409, "Команда истекла. Перечитайте сцену или дерево")
        return command

    def finish(self, session, command_id, result):
        with self.lock:
            command = self.check_command(session, command_id)
            command["result"] = result
            command["done"].set()


def rename_exclusive(source_fd, source, target_fd, target):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux"):
        function = libc.renameat2
        flag = 1  # RENAME_NOREPLACE
    elif sys.platform == "darwin":
        function = libc.renameatx_np
        flag = 4  # RENAME_EXCL
    else:
        raise OSError(errno.ENOTSUP, "Платформа не поддерживает безопасное переименование")
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    if function(source_fd, os.fsencode(source), target_fd, os.fsencode(target), flag):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


class Workspace:
    def __init__(self, store, error):
        self.store = store
        self.error = error
        self.state = WorkspaceState(store, error)
        self.recover()

    def board_path(self, path):
        self.store.parts(path)
        if PurePosixPath(path).suffix.lower() != ".excalidraw":
            raise self.error(400, "Ожидается путь к доске .excalidraw")
        return path

    def execute(self, tool, args, operation_id=None):
        if tool == "list_workspace":
            return {"entries": self.store.entries(args.get("folder", ""))}
        if tool == "create_board":
            path = self.board_path(args["path"])
            self.store.save(path, b'{"type":"excalidraw","version":2,"elements":[]}', None)
            return {"path": path}
        if tool == "create_folder":
            path = args["path"]
            *parent, name = self.store.parts(path)
            with self.store.write_lock, self.store.directory(parent) as fd:
                try:
                    os.mkdir(name, dir_fd=fd)
                except FileExistsError as error:
                    raise self.error(409, "Такое имя уже занято") from error
            return {"path": path}
        if tool in ("copy_items", "duplicate_board"):
            if tool == "duplicate_board":
                path = self.board_path(args['path'])
                *parent, name = self.store.parts(path)
                stem = name[:-len('.excalidraw')]
                with self.store.write_lock, self.store.directory(parent) as fd:
                    number = 1
                    while True:
                        candidate = stem + (' copy' if number == 1 else f' copy {number}') + name[-len('.excalidraw'):]
                        try:
                            os.stat(candidate, dir_fd=fd, follow_symlinks=False)
                        except FileNotFoundError:
                            break
                        number += 1
                    target = '/'.join([*parent, candidate])
                    return self.copy([(path, target)])
            folder = args['folder']
            if folder:
                self.store.parts(folder)
            paths = args['paths']
            if not isinstance(paths, list) or not paths:
                raise self.error(400, "Выберите элементы")
            for path in paths:
                self.store.parts(path)
            paths = list(dict.fromkeys(paths))
            paths = [path for path in paths if not any(path.startswith(other + '/') for other in paths if other != path)]
            return self.copy([(path, '/'.join(filter(None, (folder, PurePosixPath(path).name)))) for path in paths])
        if tool == "undo":
            with self.state.connection(write=True) as connection:
                operation = connection.execute("""SELECT operation FROM move_steps
                    WHERE status='done' AND source NOT LIKE '.excalidraw-workspace/trash/%'
                    AND operation NOT IN (SELECT undo_operation FROM undo_links)
                    ORDER BY rowid DESC LIMIT 1""").fetchone()
                if operation is None:
                    raise self.error(404, "Нет операции для отмены")
                rows = connection.execute("SELECT m.step, source, target, device, inode, f.fingerprint FROM move_steps m LEFT JOIN move_fingerprints f ON f.operation=m.operation AND f.step=m.step WHERE m.operation=? AND status='done' ORDER BY m.step DESC", operation).fetchall()
            return self.move([(row[2], row[1]) for row in rows], directory=None, trash=True,
                             expected=[(row[3], row[4], row[5]) for row in rows], undo=(operation[0], [row[0] for row in rows]), operation_id=operation_id)
        if tool == "list_recovery_conflicts":
            with self.state.connection(write=True) as connection:
                rows = connection.execute("SELECT operation, step, source, target FROM move_steps WHERE status='conflict' ORDER BY rowid").fetchall()
                saves = connection.execute("SELECT path FROM save_intents WHERE status='conflict' ORDER BY rowid").fetchall()
            return ([{'operationId': row[0], 'step': row[1], 'from': row[2], 'to': row[3]} for row in rows]
                    + [{'kind': 'save', 'path': row[0]} for row in saves])
        if tool == "list_trash":
            with self.state.connection() as connection:
                if connection is None:
                    return []
                try:
                    rows = connection.execute("SELECT id, original FROM trash_items WHERE state='active' ORDER BY rowid").fetchall()
                except sqlite3.OperationalError as exc:
                    if 'no such table' not in str(exc):
                        raise
                    return []
                return [{'id': row[0], 'path': row[1]} for row in rows]
        if tool == "trash_items":
            paths = args['paths']
            if not isinstance(paths, list) or not paths:
                raise self.error(400, "Выберите элементы")
            for path in paths:
                self.store.parts(path)
            paths = list(dict.fromkeys(paths))
            paths = [path for path in paths if not any(path.startswith(other + '/') for other in paths if other != path)]
            pairs = [(path, '.excalidraw-workspace/trash/' + secrets.token_hex(16)) for path in paths]
            result = self.move(pairs, directory=None, trash=True, operation_id=operation_id)
            return {'trashed': [pair['from'] for pair in result['moved']], 'remaining': result['remaining'], **({'error': result['error']} if 'error' in result else {})}
        if tool == "restore_item":
            item_id = args['id']
            with self.state.connection() as connection:
                row = connection.execute("SELECT t.original, t.device, t.inode, f.fingerprint FROM trash_items t LEFT JOIN move_steps m ON m.target=('.excalidraw-workspace/trash/' || t.id) AND m.status='done' LEFT JOIN move_fingerprints f ON f.operation=m.operation AND f.step=m.step WHERE t.id=? AND t.state='active' ORDER BY m.rowid DESC LIMIT 1", (item_id,)).fetchone() if connection else None
            if row is None:
                raise self.error(404, "Элемент корзины не найден")
            target = args.get('path') or row[0]
            self.store.parts(target)
            return self.move([('.excalidraw-workspace/trash/' + item_id, target)], directory=None, trash=True, expected=(row[1], row[2], row[3]), operation_id=operation_id)
        if tool == "move_items":
            folder = args['folder']
            if folder:
                self.store.parts(folder)
            paths = args['paths']
            if not isinstance(paths, list) or not paths:
                raise self.error(400, "Выберите элементы")
            for path in paths:
                self.store.parts(path)
            paths = list(dict.fromkeys(paths))
            paths = [path for path in paths if not any(path.startswith(other + '/') for other in paths if other != path)]
            return self.move([(path, '/'.join(filter(None, (folder, PurePosixPath(path).name)))) for path in paths], directory=None, operation_id=operation_id)
        if tool == "rename_item":
            path, name = args['path'], args['name']
            *parent, old_name = self.store.parts(path)
            if len(self.store.parts(name)) != 1:
                raise self.error(400, "Укажите имя без разделителей пути")
            with self.store.write_lock, self.store.directory(parent) as fd:
                item = os.stat(old_name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(item.st_mode):
                    self.board_path(path)
                    if not name.lower().endswith('.excalidraw'):
                        name += old_name[-len('.excalidraw'):]
                elif not stat.S_ISDIR(item.st_mode):
                    raise self.error(400, "Недопустимый исходный файл или папка")
                return self.move([(path, '/'.join([*parent, name]))], directory=None, operation_id=operation_id)
        if tool == "move_boards":
            folder = args["folder"]
            if folder:
                self.store.parts(folder)
            pairs = [(self.board_path(path), f"{folder}/{name}" if folder else name)
                     for path in args["paths"] for name in [PurePosixPath(path).name]]
            return self.move(pairs, directory=False)
        if tool in ("rename_board", "rename_folder"):
            path, name = args["path"], args["name"]
            *parent, _ = self.store.parts(path)
            if len(self.store.parts(name)) != 1:
                raise self.error(400, "Укажите имя без разделителей пути")
            target = "/".join([*parent, name])
            if tool == "rename_board":
                self.board_path(path)
                self.board_path(target)
            return self.move([(path, target)], directory=tool == "rename_folder")
        raise self.error(400, "Неизвестная файловая операция")

    def copy_tree(self, source_fd, source, target_fd, target, on_create=None):
        info = os.stat(source, dir_fd=source_fd, follow_symlinks=False)
        if stat.S_ISREG(info.st_mode):
            src = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source_fd)
            try:
                if not stat.S_ISREG(os.fstat(src).st_mode):
                    raise self.error(400, "Недопустимый файл")
                dst = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=target_fd)
                with os.fdopen(dst, 'wb') as output, os.fdopen(src, 'rb', closefd=False) as input_file:
                    if on_create:
                        on_create(os.fstat(output.fileno()))
                    shutil.copyfileobj(input_file, output)
                    output.flush()
                    os.fsync(output.fileno())
            finally:
                os.close(src)
        elif stat.S_ISDIR(info.st_mode):
            src = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=source_fd)
            try:
                os.mkdir(target, 0o700, dir_fd=target_fd)
                dst = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=target_fd)
                try:
                    if on_create:
                        on_create(os.fstat(dst))
                    with os.scandir(src) as entries:
                        for entry in entries:
                            self.copy_tree(src, entry.name, dst, entry.name)
                    try:
                        os.fsync(dst)
                    except OSError as exc:
                        if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                            raise
                finally:
                    os.close(dst)
            finally:
                os.close(src)
        else:
            raise self.error(400, "Копирование ссылок и специальных файлов не поддерживается")

    def copy(self, pairs):
        with self.store.write_lock, ExitStack() as stack:
            descriptors = {}
            if len({target for _, target in pairs}) != len(pairs):
                raise self.error(409, "Пути в пакете повторяются")
            for source, target in pairs:
                *source_parent, source_name = self.store.parts(source)
                *target_parent, target_name = self.store.parts(target)
                if target.startswith(source + '/'):
                    raise self.error(400, "Нельзя копировать папку в её потомка")
                for parent in (tuple(source_parent), tuple(target_parent)):
                    if parent not in descriptors:
                        descriptors[parent] = stack.enter_context(self.store.directory(parent))
                source_fd = descriptors[tuple(source_parent)]
                target_fd = descriptors[tuple(target_parent)]
                item = os.stat(source_name, dir_fd=source_fd, follow_symlinks=False)
                if not (stat.S_ISDIR(item.st_mode) or (stat.S_ISREG(item.st_mode) and source_name.lower().endswith('.excalidraw'))):
                    raise self.error(400, "Недопустимый исходный файл или папка")
                try:
                    os.stat(target_name, dir_fd=target_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise self.error(409, "Имя назначения уже занято")
            trash_fd = stack.enter_context(self.item_directory(['.excalidraw-workspace', 'trash'], create=True))
            locked = stack.enter_context(self.staging_lock(trash_fd))
            if not locked:
                raise self.error(409, "Копирование уже выполняется")
            staged = []
            for source, target in pairs:
                *parent, name = self.store.parts(source)
                stage_name = secrets.token_hex(16)
                stage = '.excalidraw-workspace/trash/' + stage_name
                def register(info):
                    with self.state.connection(write=True) as connection:
                        connection.execute("INSERT INTO copy_staging VALUES (?, ?, ?)", (stage, info.st_dev, info.st_ino))
                        connection.execute("INSERT INTO copy_staging_fingerprints VALUES (?, ?)", (stage, fingerprint(info)))
                self.copy_tree(descriptors[tuple(parent)], name, trash_fd, stage_name, register)
                staged.append((stage, target))
                with self.state.connection(write=True) as connection:
                    for table in ('decorations', 'item_labels'):
                        for row in connection.execute(f'SELECT * FROM {table}').fetchall():
                            if row[0] == source or row[0].startswith(source + '/'):
                                values = (stage + row[0][len(source):], *row[1:])
                                connection.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in values)})", values)
            try:
                os.fsync(trash_fd)
            except OSError as exc:
                if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                    raise
            result = self.move(staged, directory=None, trash=True)
            return {'copied': [{'from': pairs[i][0], 'to': pair['to']} for i, pair in enumerate(result['moved'])],
                    'remaining': [{'from': pairs[i][0], 'to': pairs[i][1]} for i in range(len(result['moved']), len(pairs))],
                    **({'error': result['error']} if 'error' in result else {})}

    @contextmanager
    def staging_lock(self, fd, blocking=True):
        lock = os.open('.copy-lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd)
        try:
            info = os.fstat(lock)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise self.error(403, "Недопустимая блокировка копирования")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
            else:
                try:
                    yield True
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
        finally:
            os.close(lock)

    def cleanup_staging(self):
        with self.state.connection() as connection:
            if connection is None or not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='copy_staging'").fetchone():
                return
        try:
            with self.item_directory(['.excalidraw-workspace', 'trash']) as fd, self.staging_lock(fd, blocking=False) as locked:
                if not locked:
                    return
                with self.state.connection() as connection:
                    rows = connection.execute("""SELECT c.path, device, inode, f.fingerprint FROM copy_staging c LEFT JOIN copy_staging_fingerprints f ON f.path=c.path
                        WHERE c.path NOT IN (SELECT source FROM move_steps WHERE status IN ('pending', 'remaining', 'conflict'))""").fetchall()
                for path, device, inode, recorded_fingerprint in rows:
                    name = self.item_parts(path, allow_trash=True)[-1]
                    try:
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        removed = True
                    else:
                        if (info.st_dev, info.st_ino) != (device, inode):
                            continue
                        if stat.S_ISREG(info.st_mode) and (recorded_fingerprint is None or fingerprint(info) != recorded_fingerprint):
                            continue
                        try:
                            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                                os.unlink(name, dir_fd=fd)
                            elif stat.S_ISDIR(info.st_mode):
                                os.rmdir(name, dir_fd=fd)
                            else:
                                continue
                            removed = True
                        except OSError:
                            continue
                    if removed:
                        with self.state.connection(write=True) as connection:
                            connection.execute("DELETE FROM copy_staging WHERE path=? AND device=? AND inode=?", (path, device, inode))
                            connection.execute("DELETE FROM copy_staging_fingerprints WHERE path=?", (path,))
                            for table in ('decorations', 'item_labels'):
                                for (item_path,) in connection.execute(f"SELECT DISTINCT path FROM {table}").fetchall():
                                    if item_path == path or item_path.startswith(path + '/'):
                                        connection.execute(f"DELETE FROM {table} WHERE path=?", (item_path,))
        except (OSError, self.error):
            return

    @contextmanager
    def item_directory(self, parent, create=False):
        if len(parent) == 2 and parent == ['.excalidraw-workspace', 'trash']:
            with self.store.directory([]) as root:
                if create:
                    try:
                        os.mkdir(parent[0], 0o700, dir_fd=root)
                    except FileExistsError:
                        pass
                try:
                    internal = os.open(parent[0], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
                except OSError as exc:
                    raise self.error(403, "Недопустимая служебная папка") from exc
                try:
                    if create:
                        try:
                            os.mkdir('trash', 0o700, dir_fd=internal)
                        except FileExistsError:
                            pass
                    try:
                        trash = os.open('trash', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=internal)
                    except OSError as exc:
                        raise self.error(403, "Недопустимая корзина") from exc
                    try:
                        yield trash
                    finally:
                        os.close(trash)
                finally:
                    os.close(internal)
        else:
            with self.store.directory(parent) as fd:
                yield fd

    def item_parts(self, path, allow_trash=False):
        prefix = '.excalidraw-workspace/trash/'
        if allow_trash and path.startswith(prefix):
            name = path[len(prefix):]
            if len(name) == 32 and all(c in '0123456789abcdef' for c in name):
                return ['.excalidraw-workspace', 'trash', name]
            raise self.error(400, "Недопустимый путь корзины")
        return self.store.parts(path)

    @staticmethod
    def complete_step(connection, source, target, operation, step):
        link = connection.execute("SELECT original_operation, original_step FROM undo_links WHERE undo_operation=? AND undo_step=?", (operation, step)).fetchone()
        if link:
            connection.execute("UPDATE move_steps SET status='undone' WHERE operation=? AND step=?", link)
        prefix = '.excalidraw-workspace/trash/'
        if target.startswith(prefix):
            connection.execute("UPDATE trash_items SET state='active' WHERE id=?", (target[len(prefix):],))
        if source.startswith(prefix):
            connection.execute("DELETE FROM copy_staging WHERE path=?", (source,))
            connection.execute("DELETE FROM copy_staging_fingerprints WHERE path=?", (source,))
            connection.execute("UPDATE trash_items SET state='restored' WHERE id=?", (source[len(prefix):],))

    @staticmethod
    def remap_metadata(connection, source, target):
        for table in ("decorations", "item_labels"):
            rows = connection.execute(f"SELECT * FROM {table}").fetchall()
            for row in rows:
                path = row[0]
                if path == source or path.startswith(source + "/"):
                    new_path = target + path[len(source):]
                    connection.execute(f"UPDATE {table} SET path=? WHERE path=?", (new_path, path))

    def recover(self):
        with self.store.write_lock:
            self.state.ensure_schema()
            self.state.recover_save_identities()
            with self.state.connection() as connection:
                if connection is None:
                    return
                try:
                    has_fingerprints = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='move_fingerprints'").fetchone()
                    if has_fingerprints:
                        query = "SELECT m.operation, m.step, source, target, device, inode, f.fingerprint FROM move_steps m LEFT JOIN move_fingerprints f ON f.operation=m.operation AND f.step=m.step WHERE status='pending' ORDER BY m.operation, m.step"
                    else:
                        query = "SELECT operation, step, source, target, device, inode, NULL FROM move_steps WHERE status='pending' ORDER BY operation, step"
                    steps = connection.execute(query).fetchall()
                except Exception as exc:
                    if isinstance(exc, sqlite3.OperationalError) and 'no such table' in str(exc):
                        return
                    raise
            for operation, step, source, target, device, inode, expected_fingerprint in steps:
                unknown = object()
                def identity(path):
                    try:
                        *parent, name = self.item_parts(path, allow_trash=True)
                        with self.item_directory(parent) as fd:
                            item = os.stat(name, dir_fd=fd, follow_symlinks=False)
                            return item.st_dev, item.st_ino, fingerprint(item)
                    except FileNotFoundError:
                        return None
                    except self.error as exc:
                        return None if exc.status == 404 else unknown
                    except OSError:
                        return unknown
                destination = identity(target)
                original = identity(source)
                expected_identity = (device, inode, expected_fingerprint)
                if destination == expected_identity and original is not unknown and original != expected_identity:
                    status = 'done'
                elif original == expected_identity and destination is None:
                    status = 'remaining'
                else:
                    status = 'conflict'
                with self.state.connection(write=True) as connection:
                    if status == 'done':
                        self.remap_metadata(connection, source, target)
                        self.complete_step(connection, source, target, operation, step)
                    connection.execute("UPDATE move_steps SET status=? WHERE operation=? AND step=?", (status, operation, step))
            self.cleanup_staging()

    def move(self, pairs, directory, trash=False, expected=None, undo=None, operation_id=None):
        if len({target for _, target in pairs}) != len(pairs) or len({source for source, _ in pairs}) != len(pairs):
            raise self.error(409, "Пути в пакете повторяются")
        with self.store.write_lock, ExitStack() as stack:
            descriptors = {}
            operations = []
            identities = []
            fingerprints = []
            for index, (source, target) in enumerate(pairs):
                *source_parent, source_name = self.item_parts(source, allow_trash=trash)
                *target_parent, target_name = self.item_parts(target, allow_trash=trash)
                if target.startswith(source + "/"):
                    raise self.error(400, "Нельзя переместить папку в её потомка")
                for parent in (tuple(source_parent), tuple(target_parent)):
                    if parent not in descriptors:
                        descriptors[parent] = stack.enter_context(self.item_directory(list(parent), create=trash))
                source_fd = descriptors[tuple(source_parent)]
                target_fd = descriptors[tuple(target_parent)]
                item = os.stat(source_name, dir_fd=source_fd, follow_symlinks=False)
                if expected is not None:
                    identity = expected[index] if isinstance(expected, list) else expected
                    if (item.st_dev, item.st_ino, fingerprint(item)) != identity:
                        raise self.error(409, "Элемент был заменён или изменён извне")
                allowed = stat.S_ISDIR(item.st_mode) if directory else stat.S_ISREG(item.st_mode)
                if directory is None:
                    allowed = stat.S_ISDIR(item.st_mode) or (stat.S_ISREG(item.st_mode) and (source_name.lower().endswith('.excalidraw') or source_parent == ['.excalidraw-workspace', 'trash']))
                if trash and source_parent == ['.excalidraw-workspace', 'trash'] and stat.S_ISREG(item.st_mode) and not target_name.lower().endswith('.excalidraw'):
                    raise self.error(400, "Ожидается путь к доске .excalidraw")
                if not allowed:
                    raise self.error(400, "Недопустимый исходный файл или папка")
                try:
                    os.stat(target_name, dir_fd=target_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise self.error(409, "Имя назначения уже занято")
                operations.append((source_fd, source_name, target_fd, target_name))
                identities.append((item.st_dev, item.st_ino))
                fingerprints.append(fingerprint(item))
            operation_id = operation_id or secrets.token_hex(16)
            with self.state.connection(write=True) as connection:
                if undo:
                    connection.executemany("INSERT INTO undo_links VALUES (?, ?, ?, ?)", [(operation_id, i, undo[0], step) for i, step in enumerate(undo[1])])
                if trash and not undo:
                    for i, (source, target) in enumerate(pairs):
                        if target.startswith('.excalidraw-workspace/trash/'):
                            connection.execute("INSERT INTO trash_items VALUES (?, ?, ?, ?, 'planned')", (target.rsplit('/', 1)[1], source, *identities[i]))
                connection.executemany("INSERT INTO move_steps VALUES (?, ?, ?, ?, ?, ?, 'pending')",
                                       [(operation_id, i, source, target, *identities[i]) for i, (source, target) in enumerate(pairs)])
                connection.executemany("INSERT INTO move_fingerprints VALUES (?, ?, ?)", [(operation_id, i, value) for i, value in enumerate(fingerprints)])
            moved = []
            for index, operation in enumerate(operations):
                try:
                    rename_exclusive(*operation)
                except (OSError, AttributeError) as error:
                    with self.state.connection(write=True) as connection:
                        connection.execute("UPDATE move_steps SET status='remaining' WHERE operation=? AND step>=?", (operation_id, index))
                    return {"moved": moved, "remaining": [{"from": a, "to": b} for a, b in pairs[index:]],
                            "error": f"Перенос прерван: {error}"}
                for fd in {operation[0], operation[2]}:
                    try:
                        os.fsync(fd)
                    except OSError as exc:
                        if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                            raise
                source, target = pairs[index]
                with self.state.connection(write=True) as connection:
                    self.remap_metadata(connection, source, target)
                    self.complete_step(connection, source, target, operation_id, index)
                    connection.execute("UPDATE move_steps SET status='done' WHERE operation=? AND step=?", (operation_id, index))
                moved.append({"from": source, "to": target})
            return {"moved": moved, "remaining": []}
