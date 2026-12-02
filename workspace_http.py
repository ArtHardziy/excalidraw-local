"""Workspace views used by the local HTTP API."""
import json
import re


class WorkspaceViews:
    def __init__(self, store, state, error, workspace=None):
        self.store = store
        self.state = state
        self.error = error
        self.workspace = workspace
        self.operation_lock = store.write_lock

    def tree(self, folder):
        with self.store.write_lock:
            entries = self.store.entries(folder)
            paths = [f"{folder}/{item['name']}" if folder else item['name'] for item in entries]
            decorations = self.state.decorations(paths)
        for item, path in zip(entries, paths):
            item['decoration'] = decorations.get(path, {'labelIds': [], 'icon': None})
        return entries

    def walk(self):
        pending = ['']
        while pending:
            folder = pending.pop()
            for entry in self.store.entries(folder):
                path = f"{folder}/{entry['name']}" if folder else entry['name']
                if entry['directory']:
                    pending.append(path)
                yield {**entry, 'path': path}

    def changes(self, cursor=None):
        with self.store.write_lock, self.state.connection() as connection:
            if connection is None:
                return {'cursor': 0, 'changes': [], 'version': self.store.workspace_version}
            latest, pending = connection.execute(
                "SELECT COALESCE(MAX(rowid), 0), MIN(CASE WHEN status='pending' THEN rowid END) FROM move_steps"
            ).fetchone()
            if pending is not None:
                latest = min(latest, pending - 1)
            rows = [] if cursor is None else connection.execute(
                """SELECT source, target, status FROM move_steps WHERE rowid > ?
                   AND ((status='done' AND rowid <= ?) OR status IN ('conflict', 'pending')) ORDER BY rowid""",
                (cursor, latest)).fetchall()
            prefix = '.excalidraw-workspace/trash/'
            changes = [{'from': source, 'to': None if status != 'done' or target.startswith(prefix) else target}
                       for source, target, status in rows if not source.startswith(prefix)]
            return {'cursor': latest, 'changes': changes, 'version': self.store.workspace_version}

    def check_write_path(self, path, cursor):
        snapshot = self.changes(cursor)
        if cursor > snapshot['cursor'] or any(
            path == item['from'] or path.startswith(item['from'] + '/') for item in snapshot['changes']
        ):
            raise self.error(409, 'Путь доски изменился. Обновите рабочую папку')

    def execute(self, action, args, operation_id=None):
        if operation_id is not None:
            if not isinstance(operation_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}', operation_id):
                raise self.error(400, 'Некорректный идентификатор операции')
            if action not in ('rename_item', 'move_items', 'trash_items', 'restore_item', 'undo'):
                raise self.error(400, 'Идентификатор не поддерживается для этого действия')
            return self.run_operation(action, args, operation_id)
        if not isinstance(action, str) or not isinstance(args, dict):
            raise self.error(400, 'Некорректный запрос')
        if action == 'operation_status':
            if set(args) != {'operationId'} or not isinstance(args['operationId'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}', args['operationId']):
                raise self.error(400, 'Некорректный идентификатор операции')
            with self.operation_lock:
                return self.operation_status(args['operationId'])
        if action == 'workspace_changes':
            if set(args) != {'cursor'} or type(args['cursor']) is not int or not 0 <= args['cursor'] < 2**63:
                raise self.error(400, 'Некорректная позиция журнала')
            return self.changes(args['cursor'])
        if action == 'list_folders':
            if args:
                raise self.error(400, 'Некорректные аргументы')
            with self.store.write_lock:
                return {'folders': sorted(item['path'] for item in self.walk() if item['directory'])}
        if action == 'read_decorations':
            if set(args) != {'paths'} or not isinstance(args['paths'], list) or not all(isinstance(path, str) for path in args['paths']):
                raise self.error(400, 'Некорректные пути')
            for path in args['paths']:
                self.store.parts(path)
            return {'decorations': self.state.decorations(list(dict.fromkeys(args['paths'])))}
        if action in ('list_labels', 'list_filters', 'list_trash'):
            if args:
                raise self.error(400, 'Некорректные аргументы')
            if action == 'list_labels':
                return {'labels': self.state.list_labels()}
            if action == 'list_filters':
                return {'filters': self.state.list_filters()}
            return {'items': self.workspace.execute('list_trash', {})}
        if action != 'search':
            return self.mutate(action, args)
        if action != 'search' or set(args) != {'query', 'labelIds', 'unlabeled'}:
            raise self.error(400, 'Неизвестное действие или аргументы')
        query, labels, unlabeled = args['query'], args['labelIds'], args['unlabeled']
        if (not isinstance(query, str) or not isinstance(labels, list)
                or not all(isinstance(label, str) for label in labels)
                or not isinstance(unlabeled, bool) or (unlabeled and labels)):
            raise self.error(400, 'Некорректные критерии поиска')
        selected = set(labels)
        results = []
        with self.store.write_lock:
            decorations = self.state.decorations()
            for entry in self.walk():
                path = entry['path']
                decoration = decorations.get(path, {'labelIds': [], 'icon': None})
                item_labels = set(decoration['labelIds'])
                if (query.casefold() in entry['name'].casefold() and selected <= item_labels
                        and (not unlabeled or not item_labels)):
                    results.append({**entry, 'decoration': decoration})
        return {'entries': results}

    def mutate(self, action, args, operation_id=None):
        required = {
            'create_folder': {'path'}, 'rename_item': {'path', 'name'},
            'move_items': {'paths', 'folder'}, 'copy_items': {'paths', 'folder'},
            'duplicate_board': {'path'}, 'trash_items': {'paths'},
            'restore_item': {'id'}, 'undo': set(),
            'create_label': {'name', 'color'}, 'update_decoration': {'paths', 'add', 'remove'},
            'save_filter': {'name', 'criteria'}, 'delete_filter': {'id'},
        }
        optional = {'create_label': {'paths'}, 'restore_item': {'path'}, 'update_decoration': {'icon'}, 'save_filter': {'id'}}
        if action not in required or not required[action] <= set(args) or set(args) - required[action] - optional.get(action, set()):
            raise self.error(400, 'Неизвестное действие или аргументы')
        for key in ('path', 'folder', 'name', 'id', 'color'):
            if key in args and not isinstance(args[key], str):
                raise self.error(400, 'Некорректные аргументы')
        for key in ('paths', 'add', 'remove'):
            if key in args and (not isinstance(args[key], list) or not all(isinstance(value, str) for value in args[key])):
                raise self.error(400, 'Некорректные аргументы')
        if 'paths' in args and not args['paths']:
            raise self.error(400, 'Выберите элементы')
        for path in ([args['path']] if 'path' in args else []) + args.get('paths', []):
            self.store.parts(path)
        if args.get('folder'):
            self.store.parts(args['folder'])
        if action == 'create_label':
            paths = args.get('paths')
            label = self.state.create_label(args['name'], args['color'], paths or ())
            if paths is not None:
                return {**label, 'decorations': self.state.decorations(paths)}
            return label
        if action == 'update_decoration':
            keywords = {'icon': args['icon']} if 'icon' in args else {}
            self.state.update_decoration(args['paths'], args['add'], args['remove'], **keywords)
            return {'decorations': self.state.decorations(args['paths'])}
        if action == 'save_filter':
            return self.state.save_filter(args.get('id'), args['name'], args['criteria'])
        if action == 'delete_filter':
            self.state.delete_filter(args['id'])
            return {}
        return self.workspace.execute(action, args, operation_id=operation_id)

    def run_operation(self, action, args, operation_id):
        if not isinstance(args, dict):
            raise self.error(400, 'Некорректный запрос')
        request = json.dumps({'action': action, 'args': args}, sort_keys=True, ensure_ascii=True, separators=(',', ':'))
        with self.operation_lock:
            with self.state.connection(write=True) as connection:
                connection.execute('CREATE TABLE IF NOT EXISTS http_operations (id TEXT PRIMARY KEY, request TEXT NOT NULL, result TEXT)')
                row = connection.execute('SELECT request FROM http_operations WHERE id=?', (operation_id,)).fetchone()
                if row and row[0] != request:
                    raise self.error(409, 'Идентификатор уже используется')
                if not row:
                    connection.execute('INSERT INTO http_operations VALUES (?, ?, NULL)', (operation_id, request))
            if row:
                status = self.operation_status(operation_id)
                if status['status'] == 'complete':
                    return status['result']
                if status['status'] == 'rejected':
                    raise self.error(status['code'], status['error'])
                raise self.error(409, 'Результат операции неизвестен')
            try:
                result = self.mutate(action, args, operation_id)
            except self.error as failure:
                with self.state.connection(write=True) as connection:
                    if not connection.execute('SELECT 1 FROM move_steps WHERE operation=?', (operation_id,)).fetchone():
                        rejected = {'status': 'rejected', 'error': str(failure), 'code': failure.status}
                        connection.execute('UPDATE http_operations SET result=? WHERE id=?', (json.dumps(rejected), operation_id))
                raise
            with self.state.connection(write=True) as connection:
                connection.execute('UPDATE http_operations SET result=? WHERE id=?', (json.dumps(result), operation_id))
            return result

    def operation_status(self, operation_id):
        with self.state.connection() as connection:
            if connection is None or not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='http_operations'").fetchone():
                return {'status': 'unknown'}
            row = connection.execute('SELECT request, result FROM http_operations WHERE id=?', (operation_id,)).fetchone()
        if not row:
            return {'status': 'unknown'}
        if row[1] is not None:
            result = json.loads(row[1])
            return result if result.get('status') == 'rejected' else {'status': 'complete', 'result': result}
        with self.state.connection() as connection:
            steps = connection.execute('SELECT source, target, status FROM move_steps WHERE operation=? ORDER BY step', (operation_id,)).fetchall()
        if not steps or any(step[2] not in ('done', 'remaining') for step in steps):
            return {'status': 'unknown'}
        moved = [{'from': source, 'to': target} for source, target, status in steps if status == 'done']
        remaining = [{'from': source, 'to': target} for source, target, status in steps if status == 'remaining']
        action = json.loads(row[0])['action']
        result = {'trashed': [step['from'] for step in moved], 'remaining': remaining} if action == 'trash_items' else {'moved': moved, 'remaining': remaining}
        if remaining:
            result['error'] = 'Операция прервана; проверьте остаток'
        return {'status': 'complete', 'result': result}
