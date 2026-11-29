import tempfile
import unittest
from pathlib import Path

from server import Store, RequestError

SCENE = b'{"type":"excalidraw","version":2,"elements":[],"files":{}}'


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root)

    def test_round_trip_and_existing_name(self):
        (self.root / "Мои схемы").mkdir()
        path = "Мои схемы/Доска.excalidraw"
        revision = self.store.save(path, SCENE, None)
        self.assertEqual(self.store.read(path), (SCENE, revision))
        self.assertEqual(self.store.entries("Мои схемы")[0]["name"], "Доска.excalidraw")
        with self.assertRaises(RequestError) as conflict:
            self.store.save(path, SCENE, None)
        self.assertEqual(conflict.exception.status, 409)
        (self.root / path).write_bytes(b"external")
        with self.assertRaises(RequestError) as conflict:
            self.store.save(path, SCENE, revision)
        self.assertEqual(conflict.exception.status, 409)
        self.assertEqual((self.root / path).read_bytes(), b"external")

    def test_rejects_paths_and_symlinks(self):
        (self.root / "link").symlink_to(self.root)
        (self.root / "link.excalidraw").symlink_to("missing")
        for path in ("../x.excalidraw", "/x.excalidraw", "link/x.excalidraw", "link.excalidraw"):
            with self.subTest(path=path), self.assertRaises(RequestError):
                self.store.read(path)
        self.assertEqual(self.store.entries(""), [])
