import argparse
import hashlib
import json
import mimetypes
import os
import secrets
import stat
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from acp import MAX_BYTES, run_prompt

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
        self.write_lock = Lock()
        if not self.root.is_dir():
            raise NotADirectoryError(self.root)

    @staticmethod
    def parts(path):
        parts = path.split("/")
        if any(part in {"", ".", ".."} or "\x00" in part for part in parts):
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
                        os.replace(scratch, name, src_dir_fd=fd, dst_dir_fd=fd)
                finally:
                    try:
                        os.unlink(scratch, dir_fd=fd)
                    except FileNotFoundError:
                        pass
        return revision(data)


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data, content_type="application/json", etag=None):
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
        self.end_headers()
        self.wfile.write(data)

    def json_reply(self, status, data):
        self.reply(status, json.dumps(data, ensure_ascii=True).encode())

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
                new_revision = self.server.store.save(path, data, match.strip('"') if match else None)
                self.json_reply(200, {"revision": new_revision})
            elif url.path == "/api/acp/profiles":
                profiles = getattr(self.server, "profiles", {})
                self.json_reply(200, [{"id": key, "label": item["label"]} for key, item in profiles.items()])
            elif url.path == "/api/tree":
                self.json_reply(200, self.server.store.entries(path))
            elif url.path == "/api/file":
                data, etag = self.server.store.read(path)
                self.reply(200, data, "application/octet-stream", etag)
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

    def do_GET(self):
        self.handle_request()

    def do_PUT(self):
        self.handle_request(write=True)

    def do_POST(self):
        self.handle_request(prompt=True)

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
            print(f"http://127.0.0.1:{args.port} — {store.root}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except OSError as error:
        parser.error(f"Не удалось открыть порт {args.port}: {error}")


if __name__ == "__main__":
    main()
