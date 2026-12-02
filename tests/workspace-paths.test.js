import test from 'node:test';
import assert from 'node:assert/strict';
import { remapWorkspacePath, workspacePathAfterChanges } from '../src/workspace-paths.js';

test('remaps a board in a moved folder but not a sibling prefix', () => {
  const moved = [{ from: 'a', to: 'b' }];
  assert.equal(remapWorkspacePath('a/board.excalidraw', moved), 'b/board.excalidraw');
  assert.equal(remapWorkspacePath('ab/board.excalidraw', moved), 'ab/board.excalidraw');
  assert.equal(remapWorkspacePath('a', moved), 'b');
});

test('restores an unconfirmed rename as an independent dirty draft', async () => {
  const { restoreUnconfirmedRename } = await import('../src/workspace-paths.js');
  const snapshot = { board: { path: 'old.excalidraw', name: 'old.excalidraw', revision: 'abc' }, dirty: false, renamePending: true };
  assert.deepEqual(restoreUnconfirmedRename(snapshot), {
    board: { path: '', name: 'old.excalidraw', revision: null }, dirty: true, renamePending: false, attempt: null,
  });
});

test('board renaming preserves the extension', async () => {
  const { boardRename } = await import('../src/workspace-paths.js');
  assert.equal(boardRename('Схема'), 'Схема.excalidraw');
  assert.equal(boardRename('Схема.excalidraw'), 'Схема.excalidraw');
  assert.equal(boardRename('Схема.EXCALIDRAW'), 'Схема.EXCALIDRAW');
});

test('MCP moves protect the open board and its parent folder only', async () => {
  const { mcpAffectsBoard } = await import('../src/workspace-paths.js');
  assert.equal(mcpAffectsBoard('rename_board', { path: 'a/board.excalidraw' }, 'a/board.excalidraw'), true);
  assert.equal(mcpAffectsBoard('rename_folder', { path: 'a' }, 'a/board.excalidraw'), true);
  assert.equal(mcpAffectsBoard('rename_folder', { path: 'a' }, 'ab/board.excalidraw'), false);
  assert.equal(mcpAffectsBoard('move_boards', { paths: ['a/board.excalidraw'] }, 'a/board.excalidraw'), true);
  assert.equal(mcpAffectsBoard('move_boards', { paths: ['other.excalidraw'] }, 'a/board.excalidraw'), false);
});

test('replays moves in order and never reattaches a trashed board by name', () => {
  const changes = [
    { from: 'source', to: 'target' },
    { from: 'target/Draft.excalidraw', to: 'target/Final.excalidraw' },
    { from: 'target/Final.excalidraw', to: null },
    { from: 'target', to: 'elsewhere' },
  ];
  assert.equal(workspacePathAfterChanges('source/Draft.excalidraw', changes.slice(0, 2)), 'target/Final.excalidraw');
  assert.equal(workspacePathAfterChanges('source/Draft.excalidraw', changes), null);
  assert.equal(workspacePathAfterChanges('source/Other.excalidraw', changes), 'elsewhere/Other.excalidraw');
});
