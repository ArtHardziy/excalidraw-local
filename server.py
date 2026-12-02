import argparse
import errno
import hashlib
import json
import mimetypes
import os
import secrets
import stat
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import RLock
from urllib.parse import parse_qs, unquote, urlsplit

from acp import MAX_BYTES, run_prompt
from mcp_bridge import Bridge, Workspace
from workspace import WorkspaceState
from workspace_http import WorkspaceViews

DIST = Path(__file__).resolve().with_name("dist")
LIMIT = 64 * 1024 * 1024
EXTENSIONS = {".excalidraw", ".png", ".svg"}
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def revision(data):
    return hashlib.sha256(data).hexdigest()


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        self.workspace = revision(os.fsencode(self.root))
        self.write_lock = RLock()
        self.workspace_version = secrets.token_hex(8)
        if not self.root.is_dir():
            raise NotADirectoryError(self.root)

    @staticmethod
    def parts(path):
        parts = path.split("/")
        if any(part in {"", ".", ".."} or part.casefold() == ".excalidraw-workspace" or "\x00" in part for part in parts):
            raise RequestError(400, "Недопустимый путь")
        return parts

    @contextmanager
    def directory(self, parts):
        fd = os.open(self.root, DIRECTORY)
        try:
            for part in parts:
                child = os.open(part, DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        except FileNotFoundError as error:
            raise RequestError(404, "Путь не найден") from error
        except OSError as error:
            raise RequestError(403, "Нет доступа к пути или это символическая ссылка") from error
        finally:
            os.close(fd)

    def entries(self, path):
        with self.directory(self.parts(path) if path else []) as fd, os.scandir(fd) as items:
            entries = []
            for item in items:
                if item.name.casefold() == ".excalidraw-workspace":
                    continue
                if item.is_dir(follow_symlinks=False):
                    entries.append({"name": item.name, "directory": True})
                elif item.is_file(follow_symlinks=False) and Path(item.name).suffix.lower() in EXTENSIONS:
                    entries.append({"name": item.name, "directory": False})
        return sorted(entries, key=lambda item: (not item["directory"], item["name"].casefold()))

    @staticmethod
    def read_at(fd, name):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise RequestError(400, "Поддерживаются только обычные файлы")
            data = file.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise RequestError(413, "Размер файла превышает 64 МиБ")
        return data

    def read(self, path):
        *parent, name = self.parts(path)
        if Path(name).suffix.lower() not in EXTENSIONS:
            raise RequestError(400, "Формат файла не поддерживается")
        with self.directory(parent) as fd:
            data = self.read_at(fd, name)
        return data, revision(data)

    def save(self, path, data, expected):
        *parent, name = self.parts(path)
        if Path(name).suffix.lower() != ".excalidraw":
            raise RequestError(400, "Для сохранения требуется расширение .excalidraw")
        if len(data) > LIMIT:
            raise RequestError(413, "Размер файла превышает 64 МиБ")
        try:
            scene = json.loads(data)
            if scene.get("type") != "excalidraw" or not isinstance(scene.get("elements"), list):
                raise ValueError()
        except (ValueError, AttributeError, RecursionError) as error:
            raise RequestError(400, "Некорректная сцена Excalidraw") from error

        with self.write_lock, self.directory(parent) as fd:
            scratch = f".excalidraw-{secrets.token_hex(16)}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            with os.fdopen(os.open(scratch, flags, 0o600, dir_fd=fd), "wb") as file:
                try:
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
                    if expected is None:
                        try:
                            os.link(scratch, name, src_dir_fd=fd, dst_dir_fd=fd)
                        except FileExistsError as error:
                            raise RequestError(409, "Такое имя уже занято") from error
                    else:
                        try:
                            current = self.read_at(fd, name)
                        except FileNotFoundError:
                            current = None
                        if current is None or revision(current) != expected:
                            raise RequestError(409, "Файл изменился на диске")
                        old_info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        new_info = os.fstat(file.fileno())
                        from workspace import WorkspaceState, fingerprint
                        state = WorkspaceState(self, RequestError)
                        old_identity = (old_info.st_dev, old_info.st_ino)
                        new_identity = (new_info.st_dev, new_info.st_ino)
                        state.prepare_identity(path, old_identity, new_identity, fingerprint(old_info), fingerprint(new_info))
                        os.replace(scratch, name, src_dir_fd=fd, dst_dir_fd=fd)
                        try:
                            os.fsync(fd)
                        except OSError as error:
                            if error.errno not in (errno.EINVAL, errno.ENOTSUP):
                                raise
                        state.reassign_identity(path, old_identity, new_identity)
                finally:
                    try:
                        os.unlink(scratch, dir_fd=fd)
                    except FileNotFoundError:
                        pass
        return revision(data)


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data, content_type="application/json", etag=None, workspace_cursor=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                         "font-src 'self' data:; worker-src 'self' blob:; frame-src 'none'; "
                         "frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        if etag:
            self.send_header("ETag", f'"{etag}"')
        if workspace_cursor is not None:
            self.send_header("X-Workspace-Cursor", str(workspace_cursor))
        self.end_headers()
        self.wfile.write(data)

    def json_reply(self, status, data, workspace_cursor=None):
        self.reply(status, json.dumps(data, ensure_ascii=True).encode(), workspace_cursor=workspace_cursor)

    def handle_request(self, write=False, prompt=False):
        host = f"127.0.0.1:{self.server.server_port}"
        try:
            if self.headers.get("Host") != host:
                raise RequestError(403, "Откройте приложение по адресу 127.0.0.1")
            origin = self.headers.get("Origin")
            if (write or prompt or origin is not None) and origin != f"http://{host}":
                raise RequestError(403, "Недопустимый источник запроса")
            url = urlsplit(self.path)
            path = parse_qs(url.query).get("path", [""])[0]
            if prompt:
                if url.path != "/api/acp/prompt":
                    raise RequestError(404, "Адрес не найден")
                if self.headers.get_content_type() != "application/json":
                    raise RequestError(415, "Ожидается application/json")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BYTES:
                    raise RequestError(413, "Недопустимый размер запроса")
                body = json.loads(self.rfile.read(size))
                if (not isinstance(body, dict) or set(body) != {"profileId", "prompt"}
                        or not isinstance(body["profileId"], str)
                        or not isinstance(body["prompt"], str) or not body["prompt"].strip()):
                    raise RequestError(400, "Некорректный запрос агента")
                profile = getattr(self.server, "profiles", {}).get(body["profileId"])
                if profile is None:
                    raise RequestError(404, "Профиль агента не настроен")
                try:
                    answer = run_prompt(profile["argv"], body["prompt"])
                except TimeoutError as error:
                    raise RequestError(504, "Агент не ответил вовремя") from error
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                    raise RequestError(502, "Не удалось получить ответ ACP-агента") from error
                self.json_reply(200, {"text": answer})
            elif write:
                if url.path != "/api/file":
                    raise RequestError(404, "Адрес не найден")
                if self.headers.get_content_type() != "application/json":
                    raise RequestError(415, "Ожидается application/json")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= LIMIT:
                    raise RequestError(413, "Недопустимый размер запроса")
                match = self.headers.get("If-Match")
                if match is None and self.headers.get("If-None-Match") != "*":
                    raise RequestError(428, "Укажите версию файла или режим создания")
                data = self.rfile.read(size)
                store, views = self.server.store, self.server.workspace_views
                with store.write_lock:
                    cursor = self.headers.get("X-Workspace-Cursor")
                    if match and cursor is not None:
                        cursor = int(cursor)
                        if not 0 <= cursor < 2**63:
                            raise RequestError(400, "Некорректная позиция журнала")
                        views.check_write_path(path, cursor)
                    new_revision = store.save(path, data, match.strip('"') if match else None)
                    if not match:
                        store.workspace_version = secrets.token_hex(8)
                    current_cursor = views.changes()['cursor']
                self.json_reply(200, {"revision": new_revision, "cursor": current_cursor})
            elif url.path == "/api/acp/profiles":
                profiles = getattr(self.server, "profiles", {})
                self.json_reply(200, [{"id": key, "label": item["label"]} for key, item in profiles.items()])
            elif url.path == "/api/mcp/status":
                self.json_reply(200, {"enabled": bool(getattr(self.server, "mcp_secret", None))})
            elif url.path == "/api/workspace":
                self.json_reply(200, {"id": self.server.store.workspace})
            elif url.path == "/api/tree":
                self.json_reply(200, self.server.workspace_views.tree(path))
            elif url.path == "/api/file":
                with self.server.store.write_lock:
                    data, etag = self.server.store.read(path)
                    cursor = self.server.workspace_views.changes()['cursor']
                self.reply(200, data, "application/octet-stream", etag, workspace_cursor=cursor)
            else:
                relative = "index.html" if url.path == "/" else url.path.lstrip("/")
                target = DIST.joinpath(*Store.parts(relative)).resolve()
                if not target.is_relative_to(DIST) or not target.is_file():
                    raise RequestError(404, "Адрес не найден")
                self.reply(200, target.read_bytes(),
                           mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        except RequestError as error:
            self.json_reply(error.status, {"error": str(error)})
        except ValueError:
            self.json_reply(400, {"error": "Некорректный запрос"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError:
            self.json_reply(500, {"error": "Не удалось выполнить файловую операцию"})

    def log_request(self, code="-", size="-"):
        if self.path != "/api/mcp/poll" or code != 200:
            super().log_request(code, size)

    def do_POST(self):
        if urlsplit(self.path).path == "/api/acp/prompt":
            self.handle_request(prompt=True)
            return
        host = f"127.0.0.1:{self.server.server_port}"
        try:
            if urlsplit(self.path).path == "/api/workspace/actions":
                if self.headers.get("Host") != host or self.headers.get("Origin") != f"http://{host}":
                    raise RequestError(403, "Недопустимый источник запроса")
                if self.headers.get_content_type() != "application/json":
                    raise RequestError(415, "Ожидается application/json")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= LIMIT:
                    raise RequestError(413, "Недопустимый размер запроса")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict) or not {"action", "args"} <= set(body) or set(body) - {"action", "args", "operationId"}:
                    raise ValueError()
                action = body["action"]
                views = self.server.workspace_views
                current_cursor = None
                if action in ("workspace_changes", "operation_status", "list_folders", "read_decorations",
                              "list_labels", "list_filters", "list_trash", "search"):
                    result = views.execute(action, body["args"], body.get("operationId"))
                else:
                    with self.server.store.write_lock:
                        board = self.headers.get("X-Workspace-Board")
                        if board is not None:
                            cursor = int(self.headers.get("X-Workspace-Cursor", "-1"))
                            board = unquote(board)
                            self.server.store.parts(board)
                            if not 0 <= cursor < 2**63:
                                raise RequestError(400, "Некорректная позиция журнала")
                            try:
                                views.check_write_path(board, cursor)
                            except RequestError as error:
                                raise RequestError(412, str(error)) from error
                        result = views.execute(action, body["args"], body.get("operationId"))
                        self.server.store.workspace_version = secrets.token_hex(8)
                        if result.get("moved"):
                            current_cursor = views.changes()['cursor']
                self.json_reply(200, result, workspace_cursor=current_cursor)
                return
            if not getattr(self.server, "mcp_secret", None):
                raise RequestError(404, "MCP выключен")
            if self.headers.get("Host") != host:
                raise RequestError(403, "Недопустимый адрес")
            route = self.path
            if route == "/api/mcp/call":
                expected = f"Bearer {self.server.mcp_secret}".encode()
                if self.headers.get("Origin") is not None or not secrets.compare_digest(
                    self.headers.get("Authorization", "").encode(), expected
                ):
                    raise RequestError(403, "Неверный секрет MCP")
            elif self.headers.get("Origin") != f"http://{host}":
                raise RequestError(403, "Недопустимый источник запроса")
            if self.headers.get_content_type() != "application/json":
                raise RequestError(415, "Ожидается application/json")
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= LIMIT:
                raise RequestError(413, "Недопустимый размер запроса")
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError()
            bridge = self.server.bridge
            current_cursor = None
            session = self.headers.get("X-MCP-Session")
            if route == "/api/mcp/call":
                response = bridge.call(body["tool"], body["args"])
            elif route == "/api/mcp/connect":
                response = {"session": bridge.connect()}
            elif route == "/api/mcp/disconnect":
                bridge.disconnect(session)
                response = {}
            elif route == "/api/mcp/poll":
                response = {"command": bridge.poll(session)}
            elif route == "/api/mcp/result":
                bridge.finish(session, body["id"], body["result"])
                response = {}
            elif route == "/api/mcp/workspace":
                with bridge.lock:
                    command = bridge.check_command(session, body["id"])
                    if "workspace_result" not in command:
                        with self.server.store.write_lock:
                            command["workspace_result"] = self.server.workspace.execute(command["tool"], command["args"])
                            if command["tool"] != "list_workspace":
                                self.server.store.workspace_version = secrets.token_hex(8)
                            if command["workspace_result"].get("moved"):
                                command["workspace_cursor"] = self.server.workspace_views.changes()['cursor']
                    response = command["workspace_result"]
                    current_cursor = command.get("workspace_cursor")
            else:
                raise RequestError(404, "Адрес не найден")
            self.json_reply(200, response, workspace_cursor=current_cursor)
        except RequestError as error:
            self.json_reply(error.status, {"error": str(error)})
        except (ValueError, KeyError, TypeError, RecursionError):
            self.json_reply(400, {"error": "Некорректный запрос"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as error:
            self.json_reply(409, {"error": error.strerror or "Ошибка файловой операции"})

    def do_GET(self):
        self.handle_request()

    def do_PUT(self):
        self.handle_request(write=True)

    def setup(self):
        self.request.settimeout(15)
        super().setup()


def main():
    parser = argparse.ArgumentParser(description="Локальный Excalidraw")
    parser.add_argument("root", type=Path, help="папка с досками")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--acp-config", type=Path, help="локальный JSON с профилями ACP")
    args = parser.parse_args()
    profiles = {}
    if args.acp_config:
        try:
            profiles = json.loads(args.acp_config.read_text(encoding="utf-8"))
            if not isinstance(profiles, dict) or any(
                not key or not isinstance(item, dict)
                or not isinstance(item.get("label"), str) or not item["label"].strip()
                or not isinstance(item.get("argv"), list) or not item["argv"]
                or any(not isinstance(arg, str) or not arg or "\0" in arg for arg in item["argv"])
                for key, item in profiles.items()
            ):
                raise ValueError()
        except (OSError, ValueError):
            parser.error("Не удалось прочитать профили ACP")

    if not (DIST / "index.html").is_file():
        parser.error("Интерфейс не собран. Выполните bash ./build.sh")
    if not 1 <= args.port <= 65535:
        parser.error("Порт должен быть от 1 до 65535")
    try:
        store = Store(args.root)
        if not os.access(store.root, os.R_OK | os.X_OK):
            raise PermissionError(store.root)
    except OSError as error:
        parser.error(f"Папка недоступна: {error}")
    try:
        with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
            server.store = store
            server.profiles = profiles
            server.mcp_secret = os.environ.get("EXCALIDRAW_MCP_SECRET")
            server.bridge = Bridge(RequestError)
            server.workspace = Workspace(store, RequestError)
            server.workspace_state = WorkspaceState(store, RequestError)
            server.workspace_views = WorkspaceViews(store, server.workspace_state, RequestError, server.workspace)
            print(f"http://127.0.0.1:{args.port} — {store.root}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except OSError as error:
        parser.error(f"Не удалось открыть порт {args.port}: {error}")


if __name__ == "__main__":
    main()
