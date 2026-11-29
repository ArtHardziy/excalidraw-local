import tempfile
import unittest
from pathlib import Path
from time import monotonic
from threading import Event

from mcp_bridge import Bridge, Workspace
from server import RequestError, Store


class McpTest(unittest.TestCase):
    def test_expired_command_is_not_delivered(self):
        bridge = Bridge(RequestError)
        session = bridge.connect()
        bridge.command = {"deadline": monotonic() - 1, "session": session, "done": Event()}
        self.assertIsNone(bridge.poll(session))
        bridge.disconnect(session)
        with self.assertRaises(RequestError):
            bridge.poll(session)

    def test_move_preflights_all_destinations_and_renames_folder(self):
        with tempfile.TemporaryDirectory() as root:
            workspace = Workspace(Store(root), RequestError)
            workspace.execute("create_folder", {"path": "group"})
            for path in ("a.excalidraw", "b.excalidraw", "group/b.excalidraw"):
                workspace.execute("create_board", {"path": path})
            args = {"paths": ["a.excalidraw", "b.excalidraw"], "folder": "group"}
            with self.assertRaises(RequestError):
                workspace.execute("move_boards", args)
            self.assertTrue(Path(root, "a.excalidraw").is_file())
            result = workspace.execute("rename_folder", {"path": "group", "name": "renamed"})
            self.assertEqual(result["moved"], [{"from": "group", "to": "renamed"}])
            self.assertTrue(Path(root, "renamed", "b.excalidraw").is_file())

    def test_late_collision_preserves_destination_and_reports_partial_move(self):
        from unittest.mock import patch
        from mcp_bridge import rename_exclusive

        with tempfile.TemporaryDirectory() as root:
            workspace = Workspace(Store(root), RequestError)
            workspace.execute("create_folder", {"path": "group"})
            for path in ("a.excalidraw", "b.excalidraw"):
                workspace.execute("create_board", {"path": path})

            def collide(source_fd, source, target_fd, target):
                if source == "b.excalidraw":
                    Path(root, "group", target).write_text("existing")
                rename_exclusive(source_fd, source, target_fd, target)

            with patch("mcp_bridge.rename_exclusive", side_effect=collide):
                result = workspace.execute("move_boards", {
                    "paths": ["a.excalidraw", "b.excalidraw"], "folder": "group",
                })
            self.assertEqual(result["moved"], [{"from": "a.excalidraw", "to": "group/a.excalidraw"}])
            self.assertEqual(result["remaining"], [{"from": "b.excalidraw", "to": "group/b.excalidraw"}])
            self.assertEqual(Path(root, "group/b.excalidraw").read_text(), "existing")
            self.assertTrue(Path(root, "b.excalidraw").is_file())

    def test_rejects_outside_paths_and_symlink_destinations(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            workspace = Workspace(Store(root), RequestError)
            Path(root, "link").symlink_to(outside, target_is_directory=True)
            for path in ("../new", "link/new"):
                with self.assertRaises(RequestError):
                    workspace.execute("create_folder", {"path": path})
            self.assertFalse(Path(outside, "new").exists())

    def test_previous_session_cannot_complete_command(self):
        bridge = Bridge(RequestError)
        session = bridge.connect()
        bridge.disconnect(session)
        next_session = bridge.connect()
        with self.assertRaises(RequestError):
            bridge.finish(session, "command", {})
        self.assertIsNone(bridge.poll(next_session))
