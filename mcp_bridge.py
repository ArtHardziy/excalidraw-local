import ctypes
import errno
import os
import secrets
import stat
import sys
from contextlib import ExitStack
from pathlib import PurePosixPath
from threading import Event, Lock
from time import monotonic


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

    def board_path(self, path):
        self.store.parts(path)
        if PurePosixPath(path).suffix.lower() != ".excalidraw":
            raise self.error(400, "Ожидается путь к доске .excalidraw")
        return path

    def execute(self, tool, args):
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

    def move(self, pairs, directory):
        if len({target for _, target in pairs}) != len(pairs) or len({source for source, _ in pairs}) != len(pairs):
            raise self.error(409, "Пути в пакете повторяются")
        with self.store.write_lock, ExitStack() as stack:
            descriptors = {}
            operations = []
            for source, target in pairs:
                *source_parent, source_name = self.store.parts(source)
                *target_parent, target_name = self.store.parts(target)
                for parent in (tuple(source_parent), tuple(target_parent)):
                    if parent not in descriptors:
                        descriptors[parent] = stack.enter_context(self.store.directory(parent))
                source_fd = descriptors[tuple(source_parent)]
                target_fd = descriptors[tuple(target_parent)]
                mode = os.stat(source_name, dir_fd=source_fd, follow_symlinks=False).st_mode
                if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
                    raise self.error(400, "Недопустимый исходный файл или папка")
                try:
                    os.stat(target_name, dir_fd=target_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise self.error(409, "Имя назначения уже занято")
                operations.append((source_fd, source_name, target_fd, target_name))
            moved = []
            for index, operation in enumerate(operations):
                try:
                    rename_exclusive(*operation)
                except (OSError, AttributeError) as error:
                    return {"moved": moved, "remaining": [{"from": a, "to": b} for a, b in pairs[index:]],
                            "error": f"Перенос прерван: {error}"}
                source, target = pairs[index]
                moved.append({"from": source, "to": target})
            return {"moved": moved, "remaining": []}
