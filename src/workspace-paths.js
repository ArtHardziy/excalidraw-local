export function remapWorkspacePath(path, moved) {
  if (!path) return path;
  const match = moved.find(({ from }) => path === from || path.startsWith(`${from}/`));
  return match ? match.to + path.slice(match.from.length) : path;
}

export function restoreUnconfirmedRename(snapshot) {
  if (!snapshot.renamePending) return snapshot;
  return { ...snapshot, board: { ...snapshot.board, path: '', revision: null }, dirty: true, renamePending: false, attempt: null };
}

export function boardRename(name) {
  return /\.excalidraw$/i.test(name) ? name : name + '.excalidraw';
}

export function mcpAffectsBoard(tool, args, path) {
  if (!path) return false;
  if (tool === 'rename_board') return args.path === path;
  if (tool === 'rename_folder') return path.startsWith(args.path + '/');
  if (tool === 'move_boards') return args.paths.includes(path);
  return false;
}

export function workspacePathAfterChanges(path, changes) {
  for (const { from, to } of changes) {
    if (path === from || path?.startsWith(from + '/')) {
      if (to === null) return null;
      path = to + path.slice(from.length);
    }
  }
  return path;
}
