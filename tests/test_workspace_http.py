import io
import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from server import Handler, RequestError, Store
from mcp_bridge import Workspace
from workspace import WorkspaceState
from workspace_http import WorkspaceViews


class WorkspaceHttpTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'group').mkdir()
        (self.root / 'group' / 'Board.excalidraw').write_text('{}')
        (self.root / 'group' / 'Other.png').write_bytes(b'png')
        (self.root / 'hidden.txt').write_text('hidden')
        (self.root / 'link').symlink_to(self.root / 'group', target_is_directory=True)
        self.server = SimpleNamespace(server_port=8765, store=Store(self.root))
        self.server.workspace_state = WorkspaceState(self.server.store, RequestError)
        self.server.workspace_views = WorkspaceViews(self.server.store, self.server.workspace_state, RequestError, Workspace(self.server.store, RequestError))

    def request(self, path, body=None, origin=True, method=None, extra_headers=()):
        class Socket:
            def __init__(self, request):
                self.input = io.BytesIO(request)
                self.output = io.BytesIO()
            def makefile(self, mode, buffering=None):
                return self.input if mode == 'rb' else self.output
            def sendall(self, data):
                self.output.write(data)
            def settimeout(self, timeout):
                pass

        method = method or ('POST' if body is not None else 'GET')
        headers = [f'{method} {path} HTTP/1.0', 'Host: 127.0.0.1:8765']
        if origin:
            headers.append('Origin: http://127.0.0.1:8765')
        if body is not None:
            headers.extend(['Content-Type: application/json', f'Content-Length: {len(body.encode())}'])
        headers.extend(extra_headers)
        request = ('\r\n'.join(headers) + '\r\n\r\n' + (body or '')).encode()
        socket = Socket(request)
        Handler(socket, ('127.0.0.1', 12345), self.server)
        header, payload = socket.output.getvalue().split(b'\r\n\r\n', 1)
        return int(header.split(b' ', 2)[1]), json.loads(payload)

    def action(self, action, args):
        return self.request('/api/workspace/actions', json.dumps({'action': action, 'args': args}))

    def test_tree_and_search_without_creating_database(self):
        status, tree = self.request('/api/tree?path=group')
        self.assertEqual(status, 200)
        self.assertEqual(tree[0]['name'], 'Board.excalidraw')
        self.assertEqual(tree[0]['decoration'], {'labelIds': [], 'icon': None})
        status, result = self.action('search', {'query': 'BOARD', 'labelIds': [], 'unlabeled': False})
        self.assertEqual(status, 200)
        self.assertEqual([entry['path'] for entry in result['entries']], ['group/Board.excalidraw'])
        self.assertFalse((self.root / '.excalidraw-workspace').exists())

    def test_filter_intersection_and_unlabeled(self):
        state = self.server.workspace_state
        first = state.create_label('First', '#123456')
        second = state.create_label('Second', '#abcdef')
        state.update_decoration(['group/Board.excalidraw'], [first['id'], second['id']], [], 'done')
        status, result = self.action('search', {'query': 'board', 'labelIds': [first['id'], second['id']], 'unlabeled': False})
        self.assertEqual(status, 200)
        self.assertEqual([entry['path'] for entry in result['entries']], ['group/Board.excalidraw'])
        status, result = self.action('search', {'query': 'board', 'labelIds': [], 'unlabeled': True})
        self.assertEqual((status, result['entries']), (200, []))
        self.assertEqual(self.action('list_labels', {})[1]['labels'], [first, second])

    def test_bad_requests_and_origin_are_rejected(self):
        self.assertEqual(self.request('/api/workspace/actions', '{')[0], 400)
        self.assertEqual(self.action('search', {'query': 1})[0], 400)
        self.assertEqual(self.action('search', {'query': '', 'labelIds': ['x'], 'unlabeled': True})[0], 400)
        self.assertEqual(self.request('/api/workspace/actions', '{}', origin=False)[0], 403)

    def test_workspace_actions_validate_and_execute(self):
        self.assertEqual(self.action('create_folder', {'path': 'new'})[0], 200)
        self.assertTrue((self.root / 'new').is_dir())
        self.assertEqual(self.action('create_folder', {'path': 'new'})[0], 409)
        self.assertEqual(self.action('create_folder', {'path': 42})[0], 400)
        self.assertEqual(self.action('copy_items', {'paths': 'group', 'folder': ''})[0], 400)
        self.assertEqual(self.action('trash_items', {'paths': ['../bad']})[0], 400)
        self.assertEqual(self.action('list_trash', {}), (200, {'items': []}))

    def test_labels_and_filters_http(self):
        status, label = self.action('create_label', {'name': 'Review', 'color': '#123456'})
        self.assertEqual(status, 200)
        status, _ = self.action('update_decoration', {'paths': ['group/Board.excalidraw'], 'add': [label['id']], 'remove': []})
        self.assertEqual(status, 200)
        criteria = {'query': 'board', 'labelIds': [label['id']], 'unlabeled': False}
        status, saved = self.action('save_filter', {'name': 'Review', 'criteria': criteria})
        self.assertEqual(status, 200)
        self.assertEqual(self.action('list_filters', {}), (200, {'filters': [saved]}))
        self.assertEqual(self.action('delete_filter', {'id': saved['id']})[0], 200)

    def test_file_action_results_and_trash_listing(self):
        status, result = self.action('rename_item', {'path': 'group/Board.excalidraw', 'name': 'Renamed'})
        self.assertEqual(status, 200)
        self.assertEqual(result['moved'], [{'from': 'group/Board.excalidraw', 'to': 'group/Renamed.excalidraw'}])
        status, result = self.action('trash_items', {'paths': ['group/Renamed.excalidraw']})
        self.assertEqual(status, 200)
        self.assertEqual(result['trashed'], ['group/Renamed.excalidraw'])
        status, listing = self.action('list_trash', {})
        self.assertEqual(status, 200)
        self.assertEqual(listing['items'][0]['path'], 'group/Renamed.excalidraw')
        status, result = self.action('restore_item', {'id': listing['items'][0]['id']})
        self.assertEqual(status, 200)
        self.assertTrue((self.root / 'group' / 'Renamed.excalidraw').exists())

    def test_operation_id_retry_and_restart(self):
        operation_id = 'operation-test-00000001'
        request = {'action': 'rename_item', 'args': {'path': 'group/Board.excalidraw', 'name': 'Renamed'}, 'operationId': operation_id}
        status, result = self.request('/api/workspace/actions', json.dumps(request))
        self.assertEqual(status, 200)
        self.assertEqual(self.request('/api/workspace/actions', json.dumps(request)), (200, result))
        state = WorkspaceState(self.server.store, RequestError)
        workspace = Workspace(self.server.store, RequestError)
        self.server.workspace_views = WorkspaceViews(self.server.store, state, RequestError, workspace)
        status, record = self.action('operation_status', {'operationId': operation_id})
        self.assertEqual((status, record), (200, {'status': 'complete', 'result': result}))
        request['args']['name'] = 'Different'
        self.assertEqual(self.request('/api/workspace/actions', json.dumps(request))[0], 409)

    def test_operation_recovery_after_losing_http_result(self):
        from unittest.mock import patch
        views = self.server.workspace_views
        original = views.mutate
        def lost_result(*args):
            original(*args)
            raise OSError('injected failure')
        operation_id = 'operation-test-00000002'
        with patch.object(views, 'mutate', side_effect=lost_result):
            status, _ = self.request('/api/workspace/actions', json.dumps({'action': 'rename_item', 'args': {'path': 'group/Board.excalidraw', 'name': 'Renamed'}, 'operationId': operation_id}))
        self.assertEqual(status, 409)
        state = WorkspaceState(self.server.store, RequestError)
        self.server.workspace_views = WorkspaceViews(self.server.store, state, RequestError, Workspace(self.server.store, RequestError))
        status, record = self.action('operation_status', {'operationId': operation_id})
        self.assertEqual(status, 200)
        self.assertEqual(record['status'], 'complete')
        self.assertEqual(record['result']['moved'], [{'from': 'group/Board.excalidraw', 'to': 'group/Renamed.excalidraw'}])

    def test_operation_rejected_if_failure_before_journal(self):
        operation_id = 'operation-test-00000003'
        status, _ = self.request('/api/workspace/actions', json.dumps({'action': 'rename_item', 'args': {'path': 'missing.excalidraw', 'name': 'Renamed'}, 'operationId': operation_id}))
        self.assertEqual(status, 404)
        self.assertEqual(self.action('operation_status', {'operationId': operation_id}),
                         (200, {'status': 'rejected', 'error': 'Путь не найден', 'code': 404}))

    def test_workspace_changes_include_moves_and_hide_internal_trash_path(self):
        self.assertEqual(self.action('workspace_changes', {'cursor': 0})[1]['changes'], [])
        self.action('rename_item', {'path': 'group', 'name': 'next'})
        self.action('trash_items', {'paths': ['next/Board.excalidraw']})
        status, snapshot = self.action('workspace_changes', {'cursor': 0})
        self.assertEqual(status, 200)
        self.assertEqual(snapshot['changes'], [
            {'from': 'group', 'to': 'next'},
            {'from': 'next/Board.excalidraw', 'to': None},
        ])
        self.assertEqual(self.action('workspace_changes', {'cursor': snapshot['cursor']})[1]['changes'], [])

    def test_stale_autosave_rejects_a_reused_path_with_identical_content(self):
        from server import revision
        path = 'group/Board.excalidraw'
        data = b'{"type":"excalidraw","elements":[]}'
        (self.root / path).write_bytes(data)
        self.action('rename_item', {'path': path, 'name': 'Renamed'})
        (self.root / path).write_bytes(data)
        edited = '{"type":"excalidraw","elements":[{"id":"edit"}]}'
        status, _ = self.request('/api/file?path=' + path, edited, method='PUT',
                                 extra_headers=(f'If-Match: "{revision(data)}"', 'X-Workspace-Cursor: 0'))
        self.assertEqual(status, 409)
        self.assertEqual((self.root / path).read_bytes(), data)

    def test_decoration_write_and_rename_share_a_critical_section(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from unittest.mock import patch

        path = 'group/Board.excalidraw'
        state = self.server.workspace_state
        workspace = self.server.workspace_views.workspace
        label = state.create_label('Review', '#123456')
        checked, proceed, rename_started = Event(), Event(), Event()
        validate = state.validate_decoration_targets

        def pause_after_check(paths):
            validate(paths)
            checked.set()
            if not proceed.wait(2):
                raise TimeoutError()

        def rename():
            rename_started.set()
            return workspace.execute('rename_item', {'path': path, 'name': 'Renamed'})

        with patch.object(state, 'validate_decoration_targets', side_effect=pause_after_check), ThreadPoolExecutor() as threads:
            write = threads.submit(state.update_decoration, [path], [label['id']], [], 'done')
            try:
                self.assertTrue(checked.wait(2))
                move = threads.submit(rename)
                self.assertTrue(rename_started.wait(2))
                # The metadata writer must still hold the same lock as rename uses.
                acquired = self.server.store.write_lock.acquire(blocking=False)
                if acquired:
                    self.server.store.write_lock.release()
                self.assertFalse(acquired)
            finally:
                proceed.set()
            write.result(timeout=2)
            move.result(timeout=2)

        self.assertEqual(state.decoration('group/Renamed.excalidraw'), {'labelIds': [label['id']], 'icon': 'done'})

    def test_create_and_assign_label_is_atomic(self):
        args = {'name': 'Review', 'color': '#123456', 'paths': ['group/Board.excalidraw', 'group/Other.png']}
        self.assertEqual(self.action('create_label', args)[0], 400)
        self.assertEqual(self.action('list_labels', {}), (200, {'labels': []}))
        args['paths'].pop()
        status, label = self.action('create_label', args)
        self.assertEqual(status, 200)
        self.assertEqual(self.server.workspace_state.decoration(args['paths'][0])['labelIds'], [label['id']])

    def test_operation_recovers_rename_before_step_checkpoint(self):
        from unittest.mock import patch
        from mcp_bridge import rename_exclusive
        operation_id = 'operation-test-00000004'
        def crash(*args):
            rename_exclusive(*args)
            raise RuntimeError('injected crash')
        with patch('mcp_bridge.rename_exclusive', side_effect=crash):
            with self.assertRaises(RuntimeError):
                self.server.workspace_views.execute('rename_item', {'path': 'group/Board.excalidraw', 'name': 'Renamed'}, operation_id)
        state = WorkspaceState(self.server.store, RequestError)
        self.server.workspace_views = WorkspaceViews(self.server.store, state, RequestError, Workspace(self.server.store, RequestError))
        status, record = self.action('operation_status', {'operationId': operation_id})
        self.assertEqual(status, 200)
        self.assertEqual(record['status'], 'complete')
        self.assertEqual(record['result']['moved'], [{'from': 'group/Board.excalidraw', 'to': 'group/Renamed.excalidraw'}])

    def test_operation_recovery_refuses_replaced_target(self):
        from unittest.mock import patch
        from mcp_bridge import rename_exclusive
        operation_id = 'operation-test-00000005'
        def crash(*args):
            rename_exclusive(*args)
            raise RuntimeError('injected crash')
        with patch('mcp_bridge.rename_exclusive', side_effect=crash):
            with self.assertRaises(RuntimeError):
                self.server.workspace_views.execute('rename_item', {'path': 'group/Board.excalidraw', 'name': 'Renamed'}, operation_id)
        renamed = self.root / 'group' / 'Renamed.excalidraw'
        renamed.unlink()
        renamed.write_text('replacement')
        state = WorkspaceState(self.server.store, RequestError)
        self.server.workspace_views = WorkspaceViews(self.server.store, state, RequestError, Workspace(self.server.store, RequestError))
        self.assertEqual(self.action('operation_status', {'operationId': operation_id}), (200, {'status': 'unknown'}))
        self.assertEqual(renamed.read_text(), 'replacement')

    def test_partial_operation_result_survives_lost_response(self):
        from unittest.mock import patch
        from mcp_bridge import rename_exclusive
        (self.root / 'group' / 'Two.excalidraw').write_text('{}')
        (self.root / 'target').mkdir()
        operation_id = 'operation-test-00000006'
        count = 0
        def fail_second(*args):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError('injected second step failure')
            rename_exclusive(*args)
        views = self.server.workspace_views
        original = views.mutate
        def lost_result(*args):
            original(*args)
            raise OSError('injected response failure')
        with patch('mcp_bridge.rename_exclusive', side_effect=fail_second), patch.object(views, 'mutate', side_effect=lost_result):
            status, _ = self.request('/api/workspace/actions', json.dumps({'action': 'move_items', 'args': {'paths': ['group/Board.excalidraw', 'group/Two.excalidraw'], 'folder': 'target'}, 'operationId': operation_id}))
        self.assertEqual(status, 409)
        state = WorkspaceState(self.server.store, RequestError)
        self.server.workspace_views = WorkspaceViews(self.server.store, state, RequestError, Workspace(self.server.store, RequestError))
        status, record = self.action('operation_status', {'operationId': operation_id})
        self.assertEqual(status, 200)
        self.assertEqual(record['result']['moved'], [{'from': 'group/Board.excalidraw', 'to': 'target/Board.excalidraw'}])
        self.assertEqual(record['result']['remaining'], [{'from': 'group/Two.excalidraw', 'to': 'target/Two.excalidraw'}])
