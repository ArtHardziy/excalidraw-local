import tempfile
import concurrent.futures
import unittest
import sqlite3
import os
import subprocess
import sys
from unittest.mock import patch
from pathlib import Path

from server import RequestError, Store
from workspace import WorkspaceState


class WorkspaceStateTest(unittest.TestCase):
    def test_metadata_survives_reopen(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            Path(root, 'board.excalidraw').write_text('{}')
            state = WorkspaceState(store, RequestError)
            self.assertFalse(Path(root, '.excalidraw-workspace').exists())
            label = state.create_label('Review', '#123456')
            state.update_decoration(['board.excalidraw'], [label['id']], [], None)
            reopened = WorkspaceState(Store(root), RequestError)
            self.assertEqual(reopened.decoration('board.excalidraw'), {'labelIds': [label['id']], 'icon': None})
            self.assertEqual([path.name for path in Path(root, '.excalidraw-workspace').iterdir()], ['workspace.sqlite3'])

    def test_workspace_rejects_internal_paths_and_symlinks(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            store = Store(root)
            with self.assertRaises(RequestError):
                store.parts('.excalidraw-workspace/workspace.sqlite3')
            Path(root, '.excalidraw-workspace').symlink_to(outside, target_is_directory=True)
            self.assertEqual(store.entries(''), [])
            with self.assertRaises(RequestError):
                WorkspaceState(store, RequestError).create_label('Review', '#123456')
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_database_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            directory = Path(root, '.excalidraw-workspace')
            directory.mkdir()
            (directory / 'workspace.sqlite3').symlink_to(Path(outside, 'other.sqlite3'))
            with self.assertRaises(RequestError):
                WorkspaceState(Store(root), RequestError).create_label('Review', '#123456')
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_database_replacement_during_open_does_not_write_outside_workspace(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            state = WorkspaceState(Store(root), RequestError)
            state.create_label('Existing', '#123456')
            database = Path(root, '.excalidraw-workspace', 'workspace.sqlite3')
            external = Path(outside, 'other.sqlite3')
            sqlite3.connect(external).close()
            real_connect = sqlite3.connect

            def replace_during_open(*args, **kwargs):
                database.rename(database.with_suffix('.saved'))
                database.symlink_to(external)
                return real_connect(*args, **kwargs)

            with patch('workspace.sqlite3.connect', side_effect=replace_during_open):
                try:
                    state.create_label('New', '#abcdef')
                except (RequestError, sqlite3.Error, OSError):
                    pass
            connection = real_connect(external)
            try:
                self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [])
            finally:
                connection.close()

    def test_existing_sqlite_sidecars_are_rejected_without_touching_target(self):
        for suffix in ('-journal', '-wal', '-shm'):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
                state = WorkspaceState(Store(root), RequestError)
                state.create_label('Existing', '#123456')
                external = Path(outside, 'target')
                external.write_bytes(b'unchanged')
                sidecar = Path(root, '.excalidraw-workspace', 'workspace.sqlite3' + suffix)
                sidecar.symlink_to(external)
                with self.assertRaises(RequestError):
                    state.create_label('New', '#abcdef')
                self.assertEqual(external.read_bytes(), b'unchanged')

    def test_reads_without_database_create_no_files(self):
        with tempfile.TemporaryDirectory() as root:
            state = WorkspaceState(Store(root), RequestError)
            self.assertEqual(state.list_labels(), [])
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_concurrent_writers_keep_all_labels(self):
        with tempfile.TemporaryDirectory() as root:
            def create(index):
                WorkspaceState(Store(root), RequestError).create_label(str(index), '#123456')
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(create, range(30)))
            self.assertEqual(len(WorkspaceState(Store(root), RequestError).list_labels()), 30)

    def test_directory_replacement_during_open_does_not_write_outside(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            directory = Path(root, '.excalidraw-workspace')
            directory.mkdir()
            real_open = os.open
            swapped = False

            def replace_during_open(path, flags, *args, **kwargs):
                nonlocal swapped
                if path == '.excalidraw-workspace' and not swapped:
                    swapped = True
                    directory.rename(directory.with_name('.saved'))
                    directory.symlink_to(outside, target_is_directory=True)
                return real_open(path, flags, *args, **kwargs)

            with patch('workspace.os.open', side_effect=replace_during_open):
                with self.assertRaises(RequestError):
                    WorkspaceState(Store(root), RequestError).create_label('New', '#abcdef')
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_writers_in_separate_processes_keep_all_labels(self):
        with tempfile.TemporaryDirectory() as root:
            script = "from server import Store, RequestError; from workspace import WorkspaceState; import sys; WorkspaceState(Store(sys.argv[1]), RequestError).create_label(sys.argv[2], '#123456')"
            processes = [subprocess.Popen([sys.executable, '-c', script, root, str(i)], stderr=subprocess.PIPE) for i in range(8)]
            for process in processes:
                _, stderr = process.communicate(timeout=20)
                self.assertEqual(process.returncode, 0, stderr.decode())
            self.assertEqual(len(WorkspaceState(Store(root), RequestError).list_labels()), 8)

    def test_failed_transaction_preserves_database(self):
        with tempfile.TemporaryDirectory() as root:
            state = WorkspaceState(Store(root), RequestError)
            state.create_label('Existing', '#123456')
            with self.assertRaises(RuntimeError):
                with state.connection(write=True) as connection:
                    connection.execute("DELETE FROM labels")
                    raise RuntimeError('abort')
            self.assertEqual([label['name'] for label in state.list_labels()], ['Existing'])

    def test_label_names_are_case_insensitively_unique(self):
        with tempfile.TemporaryDirectory() as root:
            state = WorkspaceState(Store(root), RequestError)
            state.create_label('  Метка ', '#123456')
            with self.assertRaises(RequestError):
                state.create_label('метка', '#abcdef')

    def test_decoration_changes_preserve_other_labels_and_icon(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'a.excalidraw').write_text('{}')
            Path(root, 'b.excalidraw').write_text('{}')
            state = WorkspaceState(Store(root), RequestError)
            first = state.create_label('first', '#123456')['id']
            second = state.create_label('second', '#654321')['id']
            state.update_decoration(['a.excalidraw'], [first], [], 'done')
            state.update_decoration(['a.excalidraw', 'b.excalidraw'], [second], [])
            self.assertEqual(state.decoration('a.excalidraw'), {'labelIds': sorted([first, second]), 'icon': 'done'})
            self.assertEqual(state.decoration('b.excalidraw'), {'labelIds': [second], 'icon': None})
            state.update_decoration(['a.excalidraw'], [], [], None)
            self.assertEqual(state.decoration('a.excalidraw')['labelIds'], sorted([first, second]))
            self.assertIsNone(state.decoration('a.excalidraw')['icon'])

    def test_rejects_unknown_labels_without_partial_update(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'a.excalidraw').write_text('{}')
            state = WorkspaceState(Store(root), RequestError)
            with self.assertRaises(RequestError):
                state.update_decoration(['a.excalidraw'], ['unknown'], [], 'done')
            self.assertEqual(state.decoration('a.excalidraw'), {'labelIds': [], 'icon': None})

    def test_saved_filters_survive_reopen(self):
        with tempfile.TemporaryDirectory() as root:
            state = WorkspaceState(Store(root), RequestError)
            label = state.create_label('Review', '#123456')
            saved = state.save_filter(None, 'Review boards', {'query': 'board', 'labelIds': [label['id']], 'unlabeled': False})
            reopened = WorkspaceState(Store(root), RequestError)
            self.assertEqual(reopened.list_filters(), [saved])
            reopened.delete_filter(saved['id'])
            self.assertEqual(reopened.list_filters(), [])

    def test_reserved_directory_is_rejected_case_insensitively(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(RequestError):
                Store(root).parts('.EXCALIDRAW-WORKSPACE/secret.excalidraw')

class WorkspaceMoveTest(unittest.TestCase):
    def test_move_folder_remaps_descendant_metadata(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            Path(root, 'folder').mkdir()
            Path(root, 'folder/board.excalidraw').write_text('{}')
            state = WorkspaceState(store, RequestError)
            label = state.create_label('Review', '#123456')
            state.update_decoration(['folder/board.excalidraw'], [label['id']], [], 'done')
            Workspace(store, RequestError).execute('rename_folder', {'path': 'folder', 'name': 'renamed'})
            self.assertEqual(state.decoration('renamed/board.excalidraw'), {'labelIds': [label['id']], 'icon': 'done'})
            self.assertEqual(state.decoration('folder/board.excalidraw'), {'labelIds': [], 'icon': None})

    def test_recover_move_after_process_dies_before_progress(self):
        from mcp_bridge import Workspace, rename_exclusive
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            Path(root, 'board.excalidraw').write_text('{}')
            state = WorkspaceState(store, RequestError)
            label = state.create_label('Review', '#123456')
            state.update_decoration(['board.excalidraw'], [label['id']], [], 'done')
            def crash(*args):
                rename_exclusive(*args)
                raise SystemExit()
            with patch('mcp_bridge.rename_exclusive', side_effect=crash):
                with self.assertRaises(SystemExit):
                    Workspace(store, RequestError).execute('rename_board', {'path': 'board.excalidraw', 'name': 'new.excalidraw'})
            Path(root, 'board.excalidraw').write_text('replacement')
            Workspace(Store(root), RequestError)
            Workspace(Store(root), RequestError)
            self.assertEqual(state.decoration('new.excalidraw')['labelIds'], [label['id']])
            self.assertEqual(Path(root, 'board.excalidraw').read_text(), 'replacement')

class WorkspaceTrashTest(unittest.TestCase):
    def test_trash_and_restore_folder_preserves_hidden_files_and_metadata(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            folder = Path(root, 'folder')
            folder.mkdir()
            (folder / 'board.excalidraw').write_text('{}')
            (folder / 'hidden.txt').write_text('hidden')
            state = WorkspaceState(store, RequestError)
            label = state.create_label('Review', '#123456')
            state.update_decoration(['folder/board.excalidraw'], [label['id']], [], 'done')
            workspace = Workspace(store, RequestError)
            result = workspace.execute('trash_items', {'paths': ['folder']})
            self.assertFalse(folder.exists())
            self.assertEqual(result['trashed'], ['folder'])
            entry = workspace.execute('list_trash', {})[0]
            folder.mkdir()
            with self.assertRaises(RequestError):
                workspace.execute('restore_item', {'id': entry['id']})
            workspace.execute('restore_item', {'id': entry['id'], 'path': 'restored'})
            self.assertEqual(Path(root, 'restored/hidden.txt').read_text(), 'hidden')
            self.assertEqual(state.decoration('restored/board.excalidraw')['labelIds'], [label['id']])
            self.assertEqual(workspace.execute('list_trash', {}), [])

    def test_restore_rejects_replaced_trash_object(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            workspace = Workspace(Store(root), RequestError)
            workspace.execute('trash_items', {'paths': ['board.excalidraw']})
            entry = workspace.execute('list_trash', {})[0]
            stored = Path(root, '.excalidraw-workspace', 'trash', entry['id'])
            saved = stored.with_name('saved')
            stored.rename(saved)
            stored.write_text('replacement')
            with self.assertRaises(RequestError):
                workspace.execute('restore_item', {'id': entry['id']})
            self.assertEqual(stored.read_text(), 'replacement')
            self.assertFalse(Path(root, 'board.excalidraw').exists())

    def test_recovers_trash_and_restore_after_rename_before_journal_update(self):
        from mcp_bridge import Workspace, rename_exclusive
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            workspace = Workspace(Store(root), RequestError)
            def crash(*args):
                rename_exclusive(*args)
                raise SystemExit()
            with patch('mcp_bridge.rename_exclusive', side_effect=crash):
                with self.assertRaises(SystemExit):
                    workspace.execute('trash_items', {'paths': ['board.excalidraw']})
            workspace = Workspace(Store(root), RequestError)
            entry = workspace.execute('list_trash', {})[0]
            with patch('mcp_bridge.rename_exclusive', side_effect=crash):
                with self.assertRaises(SystemExit):
                    workspace.execute('restore_item', {'id': entry['id']})
            workspace = Workspace(Store(root), RequestError)
            self.assertEqual(workspace.execute('list_trash', {}), [])
            self.assertEqual(Path(root, 'board.excalidraw').read_text(), '{}')

    def test_restore_to_non_board_extension_is_rejected(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            workspace = Workspace(Store(root), RequestError)
            workspace.execute('trash_items', {'paths': ['board.excalidraw']})
            entry = workspace.execute('list_trash', {})[0]
            with self.assertRaises(RequestError):
                workspace.execute('restore_item', {'id': entry['id'], 'path': 'board.png'})
            self.assertFalse(Path(root, 'board.png').exists())
            self.assertEqual(len(workspace.execute('list_trash', {})), 1)

class WorkspaceUndoTest(unittest.TestCase):
    def test_undo_moves_only_completed_steps_and_rejects_replacement(self):
        from mcp_bridge import Workspace, rename_exclusive
        with tempfile.TemporaryDirectory() as root:
            for name in ('a.excalidraw', 'b.excalidraw'):
                Path(root, name).write_text('{}')
            Path(root, 'target').mkdir()
            workspace = Workspace(Store(root), RequestError)
            def fail_second(source_fd, source, target_fd, target):
                if source == 'b.excalidraw':
                    raise OSError('injected')
                rename_exclusive(source_fd, source, target_fd, target)
            with patch('mcp_bridge.rename_exclusive', side_effect=fail_second):
                workspace.execute('move_boards', {'paths': ['a.excalidraw', 'b.excalidraw'], 'folder': 'target'})
            moved = Path(root, 'target/a.excalidraw')
            moved.rename(Path(root, 'target/saved.excalidraw'))
            moved.write_text('replacement')
            with self.assertRaises(RequestError):
                workspace.execute('undo', {})
            self.assertEqual(moved.read_text(), 'replacement')
            moved.unlink()
            Path(root, 'target/saved.excalidraw').rename(moved)
            workspace.execute('undo', {})
            self.assertTrue(Path(root, 'a.excalidraw').exists())
            self.assertTrue(Path(root, 'b.excalidraw').exists())
            self.assertFalse(moved.exists())

    def test_undo_trash_restores_folder(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'folder').mkdir()
            Path(root, 'folder/hidden.txt').write_text('hidden')
            workspace = Workspace(Store(root), RequestError)
            workspace.execute('trash_items', {'paths': ['folder']})
            workspace.execute('undo', {})
            self.assertEqual(Path(root, 'folder/hidden.txt').read_text(), 'hidden')
            self.assertEqual(workspace.execute('list_trash', {}), [])

    def test_undo_recovers_after_rename_before_journal_update(self):
        from mcp_bridge import Workspace, rename_exclusive
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            workspace = Workspace(Store(root), RequestError)
            workspace.execute('rename_board', {'path': 'board.excalidraw', 'name': 'new.excalidraw'})
            def crash(*args):
                rename_exclusive(*args)
                raise SystemExit()
            with patch('mcp_bridge.rename_exclusive', side_effect=crash):
                with self.assertRaises(SystemExit):
                    workspace.execute('undo', {})
            workspace = Workspace(Store(root), RequestError)
            self.assertTrue(Path(root, 'board.excalidraw').exists())
            with self.assertRaises(RequestError):
                workspace.execute('undo', {})

    def test_sync_failure_after_move_is_recovered_as_completed(self):
        import errno
        import stat
        from mcp_bridge import Workspace, rename_exclusive
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            workspace = Workspace(Store(root), RequestError)
            moved = False
            real_sync = os.fsync
            def rename(*args):
                nonlocal moved
                rename_exclusive(*args)
                moved = True
            def sync(fd):
                if moved and stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError(errno.EIO, 'injected')
                real_sync(fd)
            with patch('mcp_bridge.rename_exclusive', side_effect=rename), patch('mcp_bridge.os.fsync', side_effect=sync):
                with self.assertRaises(RequestError):
                    workspace.execute('rename_board', {'path': 'board.excalidraw', 'name': 'new.excalidraw'})
            workspace = Workspace(Store(root), RequestError)
            workspace.execute('undo', {})
            self.assertTrue(Path(root, 'board.excalidraw').exists())

class WorkspaceCopyTest(unittest.TestCase):
    def test_copy_and_duplicate_keep_independent_content_and_decoration(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            Path(root, 'target').mkdir()
            store = Store(root)
            state = WorkspaceState(store, RequestError)
            label = state.create_label('Review', '#123456')
            state.update_decoration(['board.excalidraw'], [label['id']], [], 'done')
            workspace = Workspace(store, RequestError)
            workspace.execute('copy_items', {'paths': ['board.excalidraw'], 'folder': 'target'})
            workspace.execute('duplicate_board', {'path': 'board.excalidraw'})
            self.assertEqual(Path(root, 'target/board.excalidraw').read_text(), '{}')
            self.assertTrue(Path(root, 'board copy.excalidraw').exists())
            state.update_decoration(['target/board.excalidraw'], [], [label['id']], None)
            self.assertEqual(state.decoration('board.excalidraw')['labelIds'], [label['id']])
            self.assertEqual(state.decoration('board copy.excalidraw')['labelIds'], [label['id']])
            Path(root, 'target/board.excalidraw').write_text('changed')
            self.assertEqual(Path(root, 'board.excalidraw').read_text(), '{}')

    def test_copy_conflict_preflight_does_not_copy_anything(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            for name in ('a.excalidraw', 'b.excalidraw'):
                Path(root, name).write_text('{}')
            Path(root, 'target').mkdir()
            Path(root, 'target/b.excalidraw').write_text('existing')
            workspace = Workspace(Store(root), RequestError)
            with self.assertRaises(RequestError):
                workspace.execute('copy_items', {'paths': ['a.excalidraw', 'b.excalidraw'], 'folder': 'target'})
            self.assertFalse(Path(root, 'target/a.excalidraw').exists())
            self.assertEqual(Path(root, 'target/b.excalidraw').read_text(), 'existing')

    def test_copy_recovers_after_publication_before_journal_update(self):
        from mcp_bridge import Workspace, rename_exclusive
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            Path(root, 'target').mkdir()
            store = Store(root)
            state = WorkspaceState(store, RequestError)
            label = state.create_label('Review', '#123456')
            state.update_decoration(['board.excalidraw'], [label['id']], [], 'done')
            workspace = Workspace(store, RequestError)
            def crash(*args):
                rename_exclusive(*args)
                raise SystemExit()
            with patch('mcp_bridge.rename_exclusive', side_effect=crash):
                with self.assertRaises(SystemExit):
                    workspace.execute('copy_items', {'paths': ['board.excalidraw'], 'folder': 'target'})
            Workspace(Store(root), RequestError)
            self.assertEqual(state.decoration('target/board.excalidraw')['labelIds'], [label['id']])
            self.assertEqual(Path(root, 'board.excalidraw').read_text(), '{}')
            self.assertEqual(Path(root, 'target/board.excalidraw').read_text(), '{}')

    def test_copy_rejects_symlink_in_folder_without_publishing(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            Path(root, 'folder').mkdir()
            Path(root, 'folder/link').symlink_to(outside)
            Path(root, 'target').mkdir()
            workspace = Workspace(Store(root), RequestError)
            with self.assertRaises(RequestError):
                workspace.execute('copy_items', {'paths': ['folder'], 'folder': 'target'})
            self.assertFalse(Path(root, 'target/folder').exists())

    def test_recovery_reports_ambiguous_replacement(self):
        from mcp_bridge import Workspace, rename_exclusive
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            workspace = Workspace(Store(root), RequestError)
            def crash(*args):
                rename_exclusive(*args)
                raise SystemExit()
            with patch('mcp_bridge.rename_exclusive', side_effect=crash):
                with self.assertRaises(SystemExit):
                    workspace.execute('rename_board', {'path': 'board.excalidraw', 'name': 'new.excalidraw'})
            Path(root, 'new.excalidraw').rename(Path(root, 'saved.excalidraw'))
            Path(root, 'new.excalidraw').write_text('replacement')
            workspace = Workspace(Store(root), RequestError)
            conflicts = workspace.execute('list_recovery_conflicts', {})
            self.assertEqual([(c['from'], c['to']) for c in conflicts], [('board.excalidraw', 'new.excalidraw')])
            self.assertEqual(Path(root, 'new.excalidraw').read_text(), 'replacement')

class WorkspaceMixedMoveTest(unittest.TestCase):
    def test_moves_selected_parent_once_with_board_and_hidden_file(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'folder').mkdir()
            Path(root, 'folder/board.excalidraw').write_text('{}')
            Path(root, 'folder/hidden.txt').write_text('hidden')
            Path(root, 'other.excalidraw').write_text('{}')
            Path(root, 'target').mkdir()
            workspace = Workspace(Store(root), RequestError)
            result = workspace.execute('move_items', {'paths': ['folder/board.excalidraw', 'folder', 'other.excalidraw'], 'folder': 'target'})
            self.assertEqual(result['moved'], [{'from': 'folder', 'to': 'target/folder'}, {'from': 'other.excalidraw', 'to': 'target/other.excalidraw'}])
            self.assertEqual(Path(root, 'target/folder/hidden.txt').read_text(), 'hidden')

    def test_rename_board_preserves_extension_and_rejects_images(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            Path(root, 'image.png').write_text('image')
            workspace = Workspace(Store(root), RequestError)
            workspace.execute('rename_item', {'path': 'board.excalidraw', 'name': 'new'})
            self.assertTrue(Path(root, 'new.excalidraw').exists())
            with self.assertRaises(RequestError):
                workspace.execute('rename_item', {'path': 'image.png', 'name': 'new'})
            self.assertTrue(Path(root, 'image.png').exists())

    def test_undo_after_editor_save_keeps_saved_content(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            initial = b'{"type":"excalidraw","elements":[]}'
            changed = b'{"type":"excalidraw","elements":[{"id":"one"}]}'
            store.save('board.excalidraw', initial, None)
            workspace = Workspace(store, RequestError)
            workspace.execute('rename_item', {'path': 'board.excalidraw', 'name': 'new'})
            revision = store.read('new.excalidraw')[1]
            store.save('new.excalidraw', changed, revision)
            workspace.execute('undo', {})
            self.assertEqual(Path(root, 'board.excalidraw').read_bytes(), changed)

    def test_recovery_flags_hardlinked_original_and_destination(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            workspace = Workspace(Store(root), RequestError)
            def crash_with_link(source_fd, source, target_fd, target):
                os.link(source, target, src_dir_fd=source_fd, dst_dir_fd=target_fd)
                raise SystemExit()
            with patch('mcp_bridge.rename_exclusive', side_effect=crash_with_link):
                with self.assertRaises(SystemExit):
                    workspace.execute('rename_item', {'path': 'board.excalidraw', 'name': 'new'})
            workspace = Workspace(Store(root), RequestError)
            conflicts = workspace.execute('list_recovery_conflicts', {})
            self.assertEqual(len(conflicts), 1)
            self.assertTrue(Path(root, 'board.excalidraw').exists())
            self.assertTrue(Path(root, 'new.excalidraw').exists())

    def test_undo_recovers_editor_save_after_replacement_before_identity_update(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            original = b'{"type":"excalidraw","elements":[]}'
            changed = b'{"type":"excalidraw","elements":[{"id":"one"}]}'
            store.save('board.excalidraw', original, None)
            workspace = Workspace(store, RequestError)
            workspace.execute('rename_item', {'path': 'board.excalidraw', 'name': 'new'})
            revision = store.read('new.excalidraw')[1]
            with patch('workspace.WorkspaceState.reassign_identity', side_effect=SystemExit):
                with self.assertRaises(SystemExit):
                    store.save('new.excalidraw', changed, revision)
            workspace = Workspace(Store(root), RequestError)
            workspace.execute('undo', {})
            self.assertEqual(Path(root, 'board.excalidraw').read_bytes(), changed)

    def test_recovery_reports_replaced_file_after_interrupted_save(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            original = b'{"type":"excalidraw","elements":[]}'
            changed = b'{"type":"excalidraw","elements":[{"id":"one"}]}'
            store.save('board.excalidraw', original, None)
            workspace = Workspace(store, RequestError)
            workspace.execute('rename_item', {'path': 'board.excalidraw', 'name': 'new'})
            revision = store.read('new.excalidraw')[1]
            with patch('workspace.WorkspaceState.reassign_identity', side_effect=SystemExit):
                with self.assertRaises(SystemExit):
                    store.save('new.excalidraw', changed, revision)
            Path(root, 'new.excalidraw').rename(Path(root, 'saved.excalidraw'))
            Path(root, 'new.excalidraw').write_text('replacement')
            workspace = Workspace(Store(root), RequestError)
            conflicts = workspace.execute('list_recovery_conflicts', {})
            self.assertTrue(any(c.get('kind') == 'save' and c['path'] == 'new.excalidraw' for c in conflicts))
            self.assertEqual(Path(root, 'new.excalidraw').read_text(), 'replacement')

class WorkspaceStagingTest(unittest.TestCase):
    def test_interrupted_staging_file_is_cleaned_after_restart(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            Path(root, 'target').mkdir()
            workspace = Workspace(Store(root), RequestError)
            with patch('mcp_bridge.shutil.copyfileobj', side_effect=SystemExit):
                with self.assertRaises(SystemExit):
                    workspace.execute('copy_items', {'paths': ['board.excalidraw'], 'folder': 'target'})
            stage = Path(root, '.excalidraw-workspace/trash')
            files = [p for p in stage.iterdir() if len(p.name) == 32]
            self.assertEqual(len(files), 1)
            Workspace(Store(root), RequestError)
            self.assertFalse(files[0].exists())
            self.assertTrue(Path(root, 'board.excalidraw').exists())

    def test_replaced_staging_file_is_not_cleaned(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            Path(root, 'target').mkdir()
            workspace = Workspace(Store(root), RequestError)
            with patch('mcp_bridge.shutil.copyfileobj', side_effect=SystemExit):
                with self.assertRaises(SystemExit):
                    workspace.execute('copy_items', {'paths': ['board.excalidraw'], 'folder': 'target'})
            stage = Path(root, '.excalidraw-workspace/trash')
            file = next(p for p in stage.iterdir() if len(p.name) == 32)
            file.rename(file.with_name('saved'))
            file.write_text('replacement')
            Workspace(Store(root), RequestError)
            self.assertEqual(file.read_text(), 'replacement')

    def test_recovery_refuses_reused_inode_with_different_file_signature(self):
        from types import SimpleNamespace
        from mcp_bridge import Workspace, rename_exclusive
        with tempfile.TemporaryDirectory() as root:
            original = Path(root, 'board.excalidraw')
            original.write_text('{}')
            original_stat = original.stat()
            workspace = Workspace(Store(root), RequestError)
            def crash(*args):
                rename_exclusive(*args)
                raise SystemExit()
            with patch('mcp_bridge.rename_exclusive', side_effect=crash):
                with self.assertRaises(SystemExit):
                    workspace.execute('rename_item', {'path': 'board.excalidraw', 'name': 'new'})
            target = Path(root, 'new.excalidraw')
            target.rename(Path(root, 'saved.excalidraw'))
            target.write_text('different replacement')
            real_stat = os.stat
            def reused_inode(path, *args, **kwargs):
                result = real_stat(path, *args, **kwargs)
                if path == 'new.excalidraw' and kwargs.get('dir_fd') is not None:
                    return SimpleNamespace(st_dev=original_stat.st_dev, st_ino=original_stat.st_ino,
                                           st_mode=result.st_mode, st_size=result.st_size, st_mtime_ns=result.st_mtime_ns)
                return result
            with patch('mcp_bridge.os.stat', side_effect=reused_inode):
                recovered = Workspace(Store(root), RequestError)
            self.assertEqual(len(recovered.execute('list_recovery_conflicts', {})), 1)
            self.assertEqual(target.read_text(), 'different replacement')

    def test_staging_cleanup_skips_active_copy_lock(self):
        import fcntl
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            Path(root, 'target').mkdir()
            workspace = Workspace(Store(root), RequestError)
            with patch('mcp_bridge.shutil.copyfileobj', side_effect=SystemExit):
                with self.assertRaises(SystemExit):
                    workspace.execute('copy_items', {'paths': ['board.excalidraw'], 'folder': 'target'})
            stage = Path(root, '.excalidraw-workspace/trash')
            file = next(p for p in stage.iterdir() if len(p.name) == 32)
            with (stage / '.copy-lock').open('rb') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                Workspace(Store(root), RequestError)
                self.assertTrue(file.exists())
                fcntl.flock(lock, fcntl.LOCK_UN)
            Workspace(Store(root), RequestError)
            self.assertFalse(file.exists())

    def test_undo_rejects_same_inode_with_changed_signature(self):
        from types import SimpleNamespace
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Path(root, 'board.excalidraw').write_text('{}')
            workspace = Workspace(Store(root), RequestError)
            workspace.execute('rename_item', {'path': 'board.excalidraw', 'name': 'new'})
            target = Path(root, 'new.excalidraw')
            original_stat = target.stat()
            target.rename(Path(root, 'saved.excalidraw'))
            target.write_text('different replacement')
            real_stat = os.stat
            def reused_inode(path, *args, **kwargs):
                result = real_stat(path, *args, **kwargs)
                if path == 'new.excalidraw' and kwargs.get('dir_fd') is not None:
                    return SimpleNamespace(st_dev=original_stat.st_dev, st_ino=original_stat.st_ino,
                                           st_mode=result.st_mode, st_size=result.st_size, st_mtime_ns=result.st_mtime_ns)
                return result
            with patch('mcp_bridge.os.stat', side_effect=reused_inode):
                with self.assertRaises(RequestError):
                    workspace.execute('undo', {})
            self.assertEqual(target.read_text(), 'different replacement')

class WorkspaceMigrationTest(unittest.TestCase):
    def test_old_database_is_migrated_before_recovery_without_losing_records(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            internal = Path(root, '.excalidraw-workspace')
            internal.mkdir()
            database = sqlite3.connect(internal / 'workspace.sqlite3')
            try:
                database.executescript('''
                    CREATE TABLE labels (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE, color TEXT NOT NULL);
                    INSERT INTO labels VALUES ('label', 'Review', 'review', '#123456');
                    CREATE TABLE save_intents (path TEXT PRIMARY KEY, old_device INTEGER NOT NULL, old_inode INTEGER NOT NULL, new_device INTEGER NOT NULL, new_inode INTEGER NOT NULL, status TEXT NOT NULL);
                    INSERT INTO save_intents VALUES ('board.excalidraw', 1, 2, 1, 3, 'pending');
                ''')
                database.commit()
            finally:
                database.close()
            store = Store(root)
            workspace = Workspace(store, RequestError)
            self.assertEqual(WorkspaceState(store, RequestError).list_labels()[0]['name'], 'Review')
            self.assertEqual(workspace.execute('list_recovery_conflicts', {}), [{'kind': 'save', 'path': 'board.excalidraw'}])
            with WorkspaceState(store, RequestError).connection() as connection:
                tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertTrue({'save_fingerprints', 'move_fingerprints', 'copy_staging', 'copy_staging_fingerprints', 'move_steps', 'undo_links', 'trash_items'} <= tables)

    def test_open_without_database_does_not_create_metadata(self):
        from mcp_bridge import Workspace
        with tempfile.TemporaryDirectory() as root:
            Workspace(Store(root), RequestError)
            self.assertFalse(Path(root, '.excalidraw-workspace').exists())
