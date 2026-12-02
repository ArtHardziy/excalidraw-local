import AgentChat from "./AgentChat.jsx";
import "./assets.js";
import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Excalidraw, MainMenu, loadFromBlob, serializeAsJSON } from "@excalidraw/excalidraw";
import "@excalidraw/excalidraw/index.css";
import "./style.css";
import { canvasCommand } from "./mcp-canvas.js";
import { mcpRequest, useMcpTab } from "./mcp-tab.js";
import { boardRename, mcpAffectsBoard, remapWorkspacePath, restoreUnconfirmedRename, workspacePathAfterChanges } from "./workspace-paths.js";
import { DecorationBadges, DecorationEditor, WorkspaceSearch } from "./WorkspaceDecoration.jsx";
import { WorkspaceDialog, WorkspaceMenu } from "./WorkspaceControls.jsx";


const mimeTypes = { png: "image/png", svg: "image/svg+xml", excalidraw: "application/json" };
const fileName = (path) => path.split("/").at(-1);
const extension = (path) => path.split(".").at(-1).toLowerCase();
const parentPath = (path) => path.split("/").slice(0, -1).join("/");
const apiUrl = (route, path) => "/api/" + route + "?" + new URLSearchParams({ path });
const join = (folder, name) => folder ? folder + "/" + name : name;

async function request(route, path, options) {
  const response = await fetch(apiUrl(route, path), options);
  if (!response.ok) {
    const { error } = await response.json();
    throw Object.assign(new Error(error), { status: response.status });
  }
  return response;
}

function Folder({ path, selected, select, openFile, active, refresh, report, busy, selection, selectItem, contextMenu, dragStart, dragEnd, dropItems, revealPath, labels, decoration, canDrop }) {
  const [expanded, setExpanded] = useState(!path);
  const [entries, setEntries] = useState([]);
  useEffect(() => {
    if (revealPath && (revealPath.path === path || revealPath.path.startsWith(path ? path + "/" : ""))) setExpanded(true);
  }, [revealPath, path]);
  useEffect(() => {
    if (!expanded) return;
    let current = true;
    request("tree", path).then((response) => response.json()).then((next) => {
      if (current) setEntries(next);
    }).catch((error) => { if (current) report(error.message); });
    return () => { current = false; };
  }, [path, expanded, refresh]);

  return (
    <li>
      <div className="workspace-row">
      <button className={selected === path || selection.includes(path) ? "row selected" : "row"} aria-expanded={expanded}
        data-workspace-path={path || undefined} data-editable={!!path} disabled={busy} draggable={!!path && !busy}
        onContextMenu={(event) => path && contextMenu(event, path, true)}
        onDragStart={(event) => dragStart(event, path)} onDragEnd={dragEnd} onDragOver={(event) => { if (canDrop(path)) { event.preventDefault(); event.currentTarget.classList.add("drop-target"); } }}
        onDragLeave={(event) => event.currentTarget.classList.remove("drop-target")}
        onDrop={(event) => { event.currentTarget.classList.remove("drop-target"); dropItems(event, path); }}
        onClick={(event) => { if (path) selectItem(event, path); select(path); if (!event.shiftKey && !event.metaKey && !event.ctrlKey) setExpanded(!expanded); }}>
        <span aria-hidden="true">{expanded ? "▾" : "▸"}</span> {path ? fileName(path) : "Рабочая папка"}
        <DecorationBadges decoration={decoration} labels={labels} />
      </button>
      {path && <RowActions name={fileName(path)} busy={busy} open={(event) => contextMenu(event, path, true, true)} />}
      </div>
      {expanded && <ul className="tree">{entries.map(({ name, directory, decoration }) => {
        const child = join(path, name);
        const editable = extension(child) === "excalidraw";
        return directory
          ? <Folder key={child} {...{ path: child, selected, select, openFile, active, refresh, report, busy, selection, selectItem, contextMenu, dragStart, dragEnd, dropItems, revealPath, labels, decoration, canDrop }} />
          : <li key={child} className="workspace-row">
              <button className={child === active || selection.includes(child) ? "row selected" : "row"}
                data-workspace-path={child} data-editable={editable} draggable={editable && !busy}
                onDragStart={(event) => dragStart(event, child)} onDragEnd={dragEnd}
                onContextMenu={editable ? (event) => contextMenu(event, child, false) : undefined}
                title={child} disabled={busy} aria-current={child === active ? "true" : undefined}
                onClick={(event) => { selectItem(event, child); if (!event.shiftKey && !event.metaKey && !event.ctrlKey) openFile(child); }}>
                {name}<DecorationBadges decoration={decoration} labels={labels} />
              </button>
              {editable && <RowActions name={name} busy={busy} open={(event) => contextMenu(event, child, false, true)} />}
            </li>;
      })}</ul>}
    </li>
  );
}

function RowActions({ name, busy, open }) {
  return <button type="button" className="workspace-icon-button row-actions" aria-label={`Действия: ${name}`}
    aria-haspopup="menu" title="Действия" disabled={busy} onClick={open}>⋯</button>;
}

async function decodeScene(blob, name) {
  try {
    return await loadFromBlob(new File([blob], name, { type: mimeTypes[extension(name)] }), null, null);
  } catch {
    throw new Error("Файл не содержит читаемой сцены Excalidraw");
  }
}

const emptyBoard = { path: "", revision: null, name: "" };
const fileRevision = (response) => response.headers.get("ETag")?.slice(1, -1);
function fileCursor(response) {
  const value = response.headers.get("X-Workspace-Cursor");
  return value === null ? undefined : Number(value);
}

async function workspaceAction(action, args, operationId, board) {
  const headers = { "Content-Type": "application/json" };
  if (board?.revision && board.cursor != null) {
    headers["X-Workspace-Cursor"] = String(board.cursor);
    headers["X-Workspace-Board"] = encodeURIComponent(board.path);
  }
  const response = await request("workspace/actions", "", {
    method: "POST", headers, signal: AbortSignal.timeout(10000),
    body: JSON.stringify({ action, args, ...(operationId ? { operationId } : {}) }),
  });
  const result = await response.json();
  const cursor = fileCursor(response);
  return cursor === undefined ? result : { ...result, cursor };
}

async function restoreBoard(storageKey) {
  const saved = JSON.parse(sessionStorage.getItem(storageKey));
  if (!saved) return {};
  if (saved.renamePending?.operationId) {
    try {
      const status = await workspaceAction("operation_status", { operationId: saved.renamePending.operationId });
      if (status.status === "complete" || status.status === "rejected") {
        const moved = status.result?.moved ?? [];
        const trashed = status.result?.trashed ?? [];
        const path = workspacePathAfterChanges(saved.board.path, [
          ...moved, ...trashed.map((from) => ({ from, to: null })),
        ]);
        if (path) {
          const file = await request("file", path);
          if (fileRevision(file) === saved.board.revision) {
            saved.board = { ...saved.board, path, name: path, cursor: fileCursor(file) };
            if (saved.attempt) saved.attempt.path = remapWorkspacePath(saved.attempt.path, moved);
            saved.renamePending = false;
            sessionStorage.setItem(storageKey, JSON.stringify(saved));
          }
        }
      }
    } catch { /* Preserve an independent draft if confirmation is unavailable. */ }
  }
  if (!saved.renamePending && saved.board.revision && saved.board.cursor != null) {
    try {
      const snapshot = await workspaceAction("workspace_changes", { cursor: saved.board.cursor });
      const path = workspacePathAfterChanges(saved.board.path, snapshot.changes);
      if (snapshot.cursor < saved.board.cursor || !path) saved.renamePending = true;
      else if (path !== saved.board.path) {
        const file = await request("file", path);
        if (fileRevision(file) === saved.board.revision) {
          saved.board = { ...saved.board, path, name: path, cursor: snapshot.cursor };
          saved.folder = workspacePathAfterChanges(saved.folder, snapshot.changes) || "";
          if (saved.attempt) saved.attempt.path = path;
        } else saved.renamePending = true;
      }
    } catch { /* An unavailable journal must preserve the saved scene. */ }
  }
  const wasUnconfirmed = !!saved.renamePending;
  const snapshot = restoreUnconfirmedRename(saved);
  const { board, folder, scene, attempt } = snapshot;
  let dirty = snapshot.dirty;
  let feedback = wasUnconfirmed ? "Результат переименования неизвестен; черновик отсоединён от файла" : "";
  let data;
  const path = attempt?.path || board.path;
  if (path && (board.revision || attempt)) {
    try {
      const response = await request("file", path);
      const revision = fileRevision(response);
      board.cursor ??= fileCursor(response);
      if (attempt && revision === attempt.revision) {
        Object.assign(board, { path, name: path, revision });
        dirty = scene !== await response.text();
      } else if (!dirty) {
        data = await decodeScene(await response.blob(), fileName(path));
        board.revision = revision;
      } else if (revision !== board.revision || path !== board.path) {
        feedback = "Файл изменился на диске";
      }
    } catch (error) {
      dirty = true;
      feedback = error.message;
    }
  }
  return { board, folder, data: data ?? JSON.parse(scene), dirty, feedback };
}

function App({ storageKey, restored }) {
  const [theme, setTheme] = useState(() => {
    try {
      return localStorage.getItem("excalidraw-local-theme") === "dark" ? "dark" : "light";
    } catch {
      return "light";
    }
  });
  const [board, setBoard] = useState({ ...emptyBoard, ...restored.board, key: 0, data: restored.data });
  const [folder, setFolder] = useState(restored.folder ?? "");
  const [refresh, setRefresh] = useState(0);
  const [dirty, setDirty] = useState(!!restored.dirty);
  const [busy, setBusy] = useState(false);
  const [feedback, report] = useState(restored.feedback ?
    "Восстановлен черновик · " + restored.feedback : "");
  const [foldersVisible, showFolders] = useState(true);
  const [rename, setRename] = useState(null);
  const [selection, setSelection] = useState([]);
  const [menu, setMenu] = useState(null);
  const [moveChoices, setMoveChoices] = useState(null);
  const [clipboard, setClipboard] = useState(null);
  const [trash, setTrash] = useState(null);
  const trashOpen = trash !== null;
  const [searchOpen, setSearchOpen] = useState(false);
  const [workspaceDialog, setWorkspaceDialog] = useState(null);
  const [revealPath, setRevealPath] = useState(null);
  const [decorationData, setDecorationData] = useState({ values: {}, paths: [] });
  const decorations = decorationData.values;
  const [labelCatalog, setLabelCatalog] = useState({});
  const [decorationPaths, setDecorationPaths] = useState(null);
  const workspaceVersion = useRef(null);
  const syncInFlight = useRef(null);
  const selectionAnchor = useRef(null);
  const dragging = useRef([]);
  const active = useRef(restored.board ?? emptyBoard);
  const selected = useRef(folder);
  const api = useRef(null);
  const baseline = useRef(null);
  const latest = useRef(null);
  const changed = useRef(!!restored.dirty);
  const recoverable = useRef(!!restored.dirty);
  const pending = useRef(false);
  const attempt = useRef(null);
  const renamePending = useRef(false);
  const autoWrite = useRef(null);
  const timer = useRef(null);
  const autoBlocked = useRef(!!restored.feedback);
  const choice = useRef(null);
  const trashChoice = useRef(null);
  const workspaceDialogRef = useRef(null);
  const workspaceDialogInput = useRef(null);
  const input = useRef(null);
  const mcp = useMcpTab(runMcp, report);

  useEffect(() => {
    if (workspaceDialog && !workspaceDialogRef.current.open) workspaceDialogRef.current.showModal();
  }, [workspaceDialog]);

  function askWorkspace(title, initial = null, description = "") {
    return new Promise((resolve) => setWorkspaceDialog({ title, initial, description, resolve }));
  }

  useEffect(() => {
    let current = true;
    const paths = [...new Set([...(decorationPaths || []), ...(board.revision ? [board.path] : [])])];
    workspaceAction("read_decorations", { paths }).then(({ decorations }) => {
      if (current) setDecorationData({ values: decorations, paths });
    }).catch((error) => { if (current) setDecorationData((previous) => ({ ...previous, paths, error: error.message })); });
    return () => { current = false; };
  }, [decorationPaths, board.path, refresh]);

  useEffect(() => {
    let current = true;
    workspaceAction("list_labels", {}).then(({ labels }) => {
      if (current) setLabelCatalog(Object.fromEntries(labels.map((label) => [label.id, label])));
    }).catch((error) => { if (current) report(error.message); });
    return () => { current = false; };
  }, [refresh]);

  useEffect(() => {
    if (!trashOpen) return;
    let current = true;
    workspaceAction("list_trash", {}).then(({ items }) => {
      if (current) setTrash({ items });
    }).catch((error) => { if (current) setTrash({ error: error.message }); });
    return () => { current = false; };
  }, [trashOpen, refresh]);

  useEffect(() => {
    const sync = () => { if (document.visibilityState === "visible") syncWorkspace().catch(() => {}); };
    sync();
    window.addEventListener("focus", sync);
    document.addEventListener("visibilitychange", sync);
    const interval = setInterval(sync, 2000);
    return () => {
      window.removeEventListener("focus", sync);
      document.removeEventListener("visibilitychange", sync);
      clearInterval(interval);
    };
  }, []);

  function syncWorkspace(manual = false) {
    if (syncInFlight.current) {
      return manual ? syncInFlight.current.catch(() => {}).then(() => syncWorkspace(true)) : syncInFlight.current;
    }
    const current = active.current;
    const run = async () => {
      const snapshot = await workspaceAction("workspace_changes", { cursor: current.cursor ?? 0 });
      if (active.current !== current || pending.current || autoWrite.current) {
        if (manual) setRefresh((value) => value + 1);
        return;
      }
      const version = workspaceVersion.current;
      workspaceVersion.current = snapshot.version;
      if (manual || (version !== null && version !== snapshot.version)) setRefresh((value) => value + 1);
      if (!current.revision || current.cursor == null) return;
      const path = workspacePathAfterChanges(current.path, snapshot.changes);
      if (!path || snapshot.cursor < current.cursor) {
        detachOpenBoard(current, "Доска удалена или её путь больше не подтверждается. Правки доступны как черновик.");
        return;
      }
      if (path === current.path && !snapshot.changes.some(({ from }) => current.path === from || current.path.startsWith(from + "/"))) {
        if (snapshot.cursor !== current.cursor) {
          active.current = { ...current, cursor: snapshot.cursor };
          remember();
        }
        return;
      }
      let file;
      try {
        file = await request("file", path, { signal: AbortSignal.timeout(10000) });
      } catch (error) {
        if (error.status !== 404) throw error;
        // A second move may have committed since the snapshot. Replay both on the next check.
        if ((await workspaceAction("workspace_changes", { cursor: snapshot.cursor })).cursor !== snapshot.cursor) return;
      }
      if (active.current !== current || pending.current || autoWrite.current) return;
      if (!file || fileRevision(file) !== current.revision) {
        detachOpenBoard(current, "Доска перемещена и изменилась на диске. Правки доступны как черновик.");
        return;
      }
      active.current = { ...current, path, name: path, cursor: snapshot.cursor };
      setBoard((previous) => ({ ...previous, ...active.current }));
      const folder = workspacePathAfterChanges(selected.current, snapshot.changes);
      select(folder || "");
      const remap = (paths) => [...new Set(paths.map((path) => workspacePathAfterChanges(path, snapshot.changes)).filter(Boolean))];
      setSelection(remap);
      setDecorationPaths((paths) => {
        const next = paths && remap(paths);
        return next?.length ? next : null;
      });
      setMenu(null);
      setRename(null);
      autoBlocked.current = false;
      scheduleSave();
      report("Путь доски обновлён · " + path);
      if (version === snapshot.version && !manual) setRefresh((value) => value + 1);
    };
    syncInFlight.current = run().finally(() => { syncInFlight.current = null; });
    return syncInFlight.current;
  }

  function reveal(path) {
    showFolders(true);
    setRevealPath({ path });
    setSelection([path]);
    select(parentPath(path));
  }

  function markDirty(value) {
    changed.current = value;
    setDirty(value);
  }

  function remember(scene = latest.current) {
    if (scene === null) return;
    try {
      if (!storageKey) throw new Error();
      sessionStorage.setItem(storageKey, JSON.stringify({
        board: active.current, folder: selected.current, scene,
        dirty: changed.current, attempt: attempt.current, renamePending: renamePending.current,
      }));
      recoverable.current = true;
    } catch {
      recoverable.current = false;
      if (changed.current) report("Не удалось сохранить черновик в браузере");
    }
  }

  function select(path) {
    selected.current = path;
    setFolder(path);
    remember();
  }

  function scheduleSave() {
    clearTimeout(timer.current);
    if (!changed.current || !active.current.revision || autoBlocked.current ||
        pending.current || autoWrite.current) return;
    timer.current = setTimeout(() => {
      autoWrite.current = save(false, true).catch((error) => {
        autoBlocked.current = true;
        report("Не удалось сохранить файл · " + error.message);
      }).finally(() => {
        autoWrite.current = null;
        scheduleSave();
      });
    }, 450);
  }

  function onChange(elements, state, files) {
    if (state.isLoading) return;
    if (state.theme !== theme) {
      setTheme(state.theme);
      try {
        localStorage.setItem("excalidraw-local-theme", state.theme);
      } catch {
        // The editor can still change theme when browser storage is disabled.
      }
    }
    const scene = serializeAsJSON(elements, state, files, "local");
    if (latest.current === scene) return;
    if (latest.current === null && !changed.current) baseline.current = scene;
    latest.current = scene;
    if (!changed.current && scene !== baseline.current) {
      report((message) => message.startsWith("Сохранено · ") ? "Есть несохранённые правки" : message);
    }
    markDirty(scene !== baseline.current);
    remember();
    scheduleSave();
  }

  useEffect(() => {
    const warn = (event) => {
      if (changed.current && !recoverable.current) {
        event.preventDefault();
        event.returnValue = true;
      }
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, []);

  async function askName(suggested) {
    const entered = (await askWorkspace("Имя доски в выбранной папке", suggested))?.trim();
    if (!entered) return null;
    if (entered.includes("/") || entered === "." || entered === "..") {
      throw new Error("Введите имя файла без разделителей пути");
    }
    return join(folder, extension(entered) === "excalidraw" ? entered : entered + ".excalidraw");
  }

  async function write(path, data, revision, cursor) {
    const condition = revision ? { "If-Match": '"' + revision + '"' } : { "If-None-Match": "*" };
    const response = await request("file", path, {
      method: "PUT",
      headers: { "Content-Type": "application/json", ...condition,
        ...(revision && cursor != null ? { "X-Workspace-Cursor": String(cursor) } : {}) },
      body: data,
    });
    return response.json();
  }

  async function save(forceCopy = false, automatic = false) {
    const current = active.current;
    let path = !forceCopy && current.revision ? current.path : await askName(
      (current.name ? fileName(current.name).replace(/\.[^.]+$/, "") : "Новая доска") +
      (forceCopy ? " — копия.excalidraw" : ".excalidraw"));
    if (!path) return false;

    const editor = api.current;
    const data = serializeAsJSON(editor.getSceneElements(), editor.getAppState(), editor.getFiles(), "local");
    if (latest.current !== data) {
      latest.current = data;
      markDirty(data !== baseline.current);
      remember();
    }
    let expected = !forceCopy && path === current.path ? current.revision : null;
    const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(data));
    const targetRevision = Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, "0")).join("");
    let saved;
    while (true) {
      attempt.current = { path, revision: targetRevision };
      remember();
      try {
        saved = await write(path, data, expected, current.cursor);
        break;
      } catch (error) {
        if (error.status) {
          attempt.current = null;
          remember();
        }
        if (error.status === 409 && expected) autoBlocked.current = true;
        if (automatic || error.status !== 409) throw error;
        report(error.message + ". Можно сохранить копию.");
        path = await askName(fileName(path).replace(/\.excalidraw$/i, "") + " — копия.excalidraw");
        if (!path) return false;
        expected = null;
      }
    }
    const moved = path !== current.path || !current.revision;
    active.current = { path, name: path, ...saved };
    baseline.current = data;
    attempt.current = null;
    autoBlocked.current = false;
    if (latest.current === null) latest.current = data;
    markDirty(latest.current !== data);
    remember();
    setBoard((previous) => ({ ...previous, ...active.current }));
    if (moved) setRefresh((value) => value + 1);
    report(changed.current ? "Есть правки после записи · " + path : "Сохранено · " + path);
    return !changed.current;
  }

  async function confirmTransition(ensureCurrent = () => {}) {
    if (!changed.current) return true;
    const dialog = choice.current;
    const decision = await new Promise((resolve) => {
      dialog.returnValue = "cancel";
      dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true });
      dialog.showModal();
    });
    ensureCurrent();
    if (decision === "save") return save();
    return decision === "discard";
  }

  function replaceBoard(path, revision, data, name = path, cursor) {
    active.current = { path, revision, name, cursor };
    setRename(null);
    attempt.current = null;
    autoBlocked.current = false;
    baseline.current = null;
    latest.current = null;
    recoverable.current = false;
    markDirty(false);
    remember(serializeAsJSON(data?.elements ?? [], data?.appState ?? {}, data?.files ?? {}, "local"));
    setBoard((current) => ({ key: current.key + 1, path, revision, data, name }));
  }

  async function perform(action, propagate = false) {
    if (pending.current || !api.current) {
      if (propagate) throw new Error("Редактор занят");
      return;
    }
    pending.current = true;
    clearTimeout(timer.current);
    setBusy(true);
    try {
      if (autoWrite.current) await autoWrite.current;
      return await action();
    } catch (error) {
      if (propagate) throw error;
      report(error.message);
    } finally {
      pending.current = false;
      setBusy(false);
      scheduleSave();
    }
  }

  async function loadBoard(path, ensureCurrent = () => {}) {
    if (!(await confirmTransition(ensureCurrent))) return { opened: false };
    ensureCurrent();
    const response = await request("file", path);
    const data = await decodeScene(await response.blob(), fileName(path));
    const revision = extension(path) === "excalidraw" ? fileRevision(response) : null;
    ensureCurrent();
    select(parentPath(path));
    replaceBoard(path, revision, data, path, fileCursor(response));
    report("Открыто · " + path);
    return { opened: true, path };
  }

  function openFile(path) {
    return perform(() => loadBoard(path));
  }

  function runMcp(command, connection, ensureCurrent) {
    return perform(async () => {
      const { tool, args } = command;
      if (["read_canvas", "add_elements", "update_elements", "delete_elements"].includes(tool)) {
        const editor = api.current;
        const context = { session: connection.session, boardId: String(board.key), path: active.current.path || null };
        return canvasCommand(editor, command, context, ensureCurrent);
      }
      if (tool === "open_board") return loadBoard(args.path, ensureCurrent);
      const current = active.current;
      const guarded = !!current.revision && mcpAffectsBoard(tool, args, current.path);
      if (guarded) beginFileGuard(true);
      let result;
      try {
        result = await mcpRequest("workspace", connection.token, { id: command.id });
        let cursor;
        if (guarded) {
          const path = remapWorkspacePath(current.path, result.moved || []);
          const response = await request("file", path);
          if (fileRevision(response) !== current.revision) throw new Error("Файл изменился после операции MCP");
          if (path !== current.path) cursor = result.cursor ?? fileCursor(response);
        }
        if (result.moved) applyMoved(result.moved, cursor);
        if (guarded) { renamePending.current = false; remember(); }
      } catch (error) {
        if (guarded) detachFileGuard(current, error);
        throw error;
      }
      if (tool === "list_workspace") return { ...result, openBoard: active.current.path || null };
      setRefresh((value) => value + 1);
      if (tool === "create_board" && args.open) {
        try {
          return { ...result, ...(await loadBoard(result.path, ensureCurrent)) };
        } catch (error) {
          return { ...result, opened: false, error: error.message };
        }
      }
      return result;
    }, true);
  }

  function applyMoved(moved, cursor) {
    const path = remapWorkspacePath(active.current.path, moved);
    if (path !== active.current.path) {
      active.current = { ...active.current, path, name: path, cursor: cursor ?? active.current.cursor };
      setBoard((current) => ({ ...current, ...active.current }));
    }
    if (attempt.current) attempt.current = { ...attempt.current, path: remapWorkspacePath(attempt.current.path, moved) };
    select(remapWorkspacePath(selected.current, moved));
  }

  function createFolder() {
    return perform(async () => {
      const name = (await askWorkspace("Имя новой папки", ""))?.trim();
      if (!name) return;
      if (name.includes("/") || name === "." || name === "..") throw new Error("Введите имя папки без разделителей пути");
      const path = join(selected.current, name);
      const result = await workspaceAction("create_folder", { path });
      if (result.error) throw new Error(result.error);
      setRefresh((value) => value + 1);
      report("Создана папка · " + path);
    });
  }

  function beginFileGuard(marker) {
    if (latest.current === null) {
      const editor = api.current;
      latest.current = serializeAsJSON(editor.getSceneElements(), editor.getAppState(), editor.getFiles(), "local");
    }
    renamePending.current = marker;
    remember();
    if (!recoverable.current) {
      renamePending.current = false;
      throw new Error("Не удалось сохранить черновик перед операцией");
    }
  }

  function detachOpenBoard(current, message) {
    if (latest.current === null && api.current) {
      const editor = api.current;
      latest.current = serializeAsJSON(editor.getSceneElements(), editor.getAppState(), editor.getFiles(), "local");
    }
    active.current = { ...current, path: "", revision: null, cursor: undefined };
    attempt.current = null;
    autoBlocked.current = true;
    renamePending.current = false;
    markDirty(true);
    remember();
    setBoard((previous) => ({ ...previous, ...active.current }));
    setRefresh((value) => value + 1);
    setRename(null);
    report(message);
  }

  function detachFileGuard(current, error) {
    const message = "Результат операции не подтверждён; черновик отсоединён от файла · " + error.message;
    detachOpenBoard(current, message);
    throw new Error(message);
  }

  async function fileAction(action, args, affected = []) {
    const current = active.current;
    const affectsOpen = !!current.revision && affected.some((path) => current.path === path || current.path.startsWith(path + "/"));
    const operationId = crypto.randomUUID();
    if (affectsOpen) beginFileGuard({ operationId });
    try {
      let result;
      try {
        result = await workspaceAction(action, args, operationId, affectsOpen ? current : null);
      } catch (error) {
        if (error.status === 412) {
          renamePending.current = false;
          autoBlocked.current = true;
          remember();
          report(error.message);
          setTimeout(() => syncWorkspace().catch(() => {}), 0);
          return { error: error.message };
        }
        const status = await workspaceAction("operation_status", { operationId });
        if (status.status === "rejected") {
          renamePending.current = false;
          remember();
          report(status.error || error.message);
          return { error: status.error || error.message };
        }
        if (status.status !== "complete") throw error;
        result = status.result;
      }
      const openTrashed = affectsOpen && result.trashed?.some((path) => current.path === path || current.path.startsWith(path + "/"));
      let cursor;
      if (affectsOpen && !openTrashed) {
        const path = remapWorkspacePath(current.path, result.moved || []);
        const response = await request("file", path);
        if (fileRevision(response) !== current.revision) throw new Error("Файл изменился после переноса");
        if (path !== current.path) cursor = result.cursor ?? fileCursor(response);
      }
      if (result.moved) applyMoved(result.moved, cursor);
      renamePending.current = false;
      if (openTrashed) replaceBoard("", null, null);
      else remember();
      setRefresh((value) => value + 1);
      if (result.error) report(result.error);
      return result;
    } catch (error) {
      if (affectsOpen) detachFileGuard(current, error);
      throw error;
    }
  }

  function renameBoard() {
    return perform(async () => {
      const path = active.current.path;
      if (rename?.path !== path || rename.key !== board.key) return;
      const entered = rename.value.trim();
      if (!entered || entered.includes("/") || entered === "." || entered === "..") {
        throw new Error("Введите имя доски без разделителей пути");
      }
      const name = boardRename(entered);
      if (name === fileName(path)) { setRename(null); return; }
      const result = await fileAction("rename_item", { path, name }, [path]);
      if (result.error) return;
      setRename(null);
      report("Переименовано · " + join(parentPath(path), name));
    });
  }

  function finishSelection(result) {
    const remaining = (result.remaining || []).map((item) => typeof item === "string" ? item : item.from);
    setSelection(remaining);
    if (remaining.length) report(`Выполнено: ${(result.moved || result.copied || result.trashed || []).length}; осталось: ${remaining.length}. ${result.error || "Повторите оставшиеся элементы."}`);
  }

  function selectItem(event, path) {
    if (event.shiftKey && selectionAnchor.current) {
      const paths = Array.from(document.querySelectorAll("[data-workspace-path]"), (node) => node.dataset.workspacePath);
      const first = paths.indexOf(selectionAnchor.current), last = paths.indexOf(path);
      if (first >= 0 && last >= 0) setSelection(paths.slice(Math.min(first, last), Math.max(first, last) + 1));
    } else if (event.metaKey || event.ctrlKey) {
      setSelection((previous) => previous.includes(path) ? previous.filter((item) => item !== path) : [...previous, path]);
      selectionAnchor.current = path;
    } else {
      setSelection([path]);
      selectionAnchor.current = path;
    }
  }

  function contextMenu(event, path, directory, anchored = false) {
    event.preventDefault();
    if (busy) return;
    const anchor = event.currentTarget;
    const box = anchor.getBoundingClientRect();
    if (!selection.includes(path)) setSelection([path]);
    setMenu({
      path, directory, anchor,
      x: anchored ? box.left : event.clientX,
      y: anchored ? box.bottom + 4 : event.clientY,
      paths: selection.includes(path) ? selection : [path],
    });
  }

  function dragEnd() {
    dragging.current = [];
    document.querySelectorAll(".drop-target").forEach((row) => row.classList.remove("drop-target"));
  }

  function dragStart(event, path) {
    const paths = selection.includes(path) ? selection : [path];
    setSelection(paths);
    dragging.current = paths;
    event.dataTransfer.setData("application/x-excalidraw-paths", JSON.stringify(paths));
    event.dataTransfer.effectAllowed = "move";
  }

  function canDrop(folder) {
    return dragging.current.length > 0 && !dragging.current.some((path) => folder === path || folder.startsWith(path + "/"));
  }

  function dropItems(event, folder) {
    event.preventDefault();
    event.stopPropagation();
    dragEnd();
    let paths;
    try { paths = JSON.parse(event.dataTransfer.getData("application/x-excalidraw-paths")); } catch { return; }
    if (!Array.isArray(paths) || !paths.length || paths.some((path) => folder === path || folder.startsWith(path + "/"))) return;
    perform(async () => { finishSelection(await fileAction("move_items", { paths, folder }, paths)); });
  }

  function chooseMove(paths) {
    setMoveChoices({ paths, folder: "", folders: null });
    workspaceAction("list_folders", {}).then(({ folders }) => {
      setMoveChoices((current) => current?.paths === paths ? {
        ...current,
        folders: ["", ...folders].filter((folder) => !paths.some((path) => folder === path || folder.startsWith(path + "/"))),
      } : current);
    }).catch((error) => setMoveChoices((current) => current?.paths === paths ? { ...current, error: error.message } : current));
  }

  function startRename(path) {
    setRename({ path, key: board.key, value: fileName(path).replace(/\.excalidraw$/i, "") });
  }

  function renameTreeItem(item) {
    setMenu(null);
    if (item.path === active.current.path) { startRename(item.path); return; }
    return perform(async () => {
      const name = (await askWorkspace("Новое имя", fileName(item.path)))?.trim();
      if (!name || name === fileName(item.path)) return;
      finishSelection(await fileAction("rename_item", { path: item.path, name }, [item.path]));
    });
  }

  function duplicateTreeItem(item) {
    setMenu(null);
    perform(async () => {
      const result = await workspaceAction("duplicate_board", { path: item.path });
      setRefresh((value) => value + 1);
      if (result.error) throw new Error(result.error);
      report("Создана копия");
    });
  }

  function openTrash() {
    setTrash({});
  }

  function restoreTrash(item) {
    return perform(async () => {
      const path = (await askWorkspace("Восстановить по пути", item.path))?.trim();
      if (!path) return;
      const result = await fileAction("restore_item", { id: item.id, path });
      if (!result.error) {
        setTrash((current) => current?.items ? { items: current.items.filter((entry) => entry.id !== item.id) } : current);
        report("Восстановлено · " + path);
      }
    });
  }

  function pasteItems() {
    if (!clipboard) return;
    const { paths, cut } = clipboard;
    return perform(async () => {
      let result;
      if (cut) result = await fileAction("move_items", { paths, folder: selected.current }, paths);
      else result = await workspaceAction("copy_items", { paths, folder: selected.current });
      setRefresh((value) => value + 1);
      if (!result.error && !result.remaining?.length) {
        if (cut) setClipboard(null);
        setSelection([]);
        report(cut ? "Перемещено" : "Скопировано");
      } else {
        finishSelection(result);
        if (cut && result.remaining?.length) setClipboard({ paths: result.remaining.map((item) => typeof item === "string" ? item : item.from), cut: true });
        if (!result.remaining?.length) report(result.error || "Не все элементы обработаны");
      }
    });
  }

  function trashItems(paths) {
    setMenu(null);
    return perform(async () => {
      if (paths.some((path) => active.current.path === path || active.current.path.startsWith(path + "/"))) {
        const dialog = trashChoice.current;
        const decision = await new Promise((resolve) => {
          dialog.returnValue = "cancel";
          dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true });
          dialog.showModal();
        });
        if (decision === "cancel") return;
        if (decision === "save" && !(await save())) return;
      } else if (!(await askWorkspace("Переместить в корзину?", null, "Папки будут перенесены со всем содержимым."))) return;
      const result = await fileAction("trash_items", { paths }, paths);
      if (!result.error) report("Перемещено в корзину");
      finishSelection(result);
    });
  }

  function undoWorkspace() {
    return perform(async () => {
      const result = await fileAction("undo", {}, active.current.path ? [active.current.path] : []);
      if (!result.error) report("Последняя операция отменена");
    });
  }

  function treeKeys(event) {
    if (busy || event.target.closest("input, textarea, select")) return;
    const row = event.target.closest(".workspace-row")?.querySelector("[data-workspace-path]");
    if (event.key === "F2" && row && row.dataset.editable === "true") {
      event.preventDefault();
      renameTreeItem({ path: row.dataset.workspacePath });
      return;
    }
    if (!(event.metaKey || event.ctrlKey)) return;
    if (event.key.toLowerCase() === "v" && clipboard) { event.preventDefault(); pasteItems(); }
    if (["c", "x"].includes(event.key.toLowerCase()) && selection.length) {
      event.preventDefault();
      setClipboard({ paths: selection, cut: event.key.toLowerCase() === "x" });
      report(event.key.toLowerCase() === "x" ? "Элементы вырезаны" : "Элементы скопированы");
    }
  }

  function newBoard() {
    return perform(async () => {
      if (!(await confirmTransition())) return;
      let path = await askName("Новая доска.excalidraw");
      if (!path) return;
      const empty = serializeAsJSON([], {}, {}, "local");
      while (path) {
        try {
          const { revision, cursor } = await write(path, empty, null);
          replaceBoard(path, revision, null, path, cursor);
          setRefresh((value) => value + 1);
          report("Создано · " + path);
          return;
        } catch (error) {
          if (error.status !== 409) throw error;
          report(error.message);
          path = await askName(fileName(path).replace(/\.excalidraw$/i, "") + " — копия.excalidraw");
        }
      }
    });
  }

  function importFile(file) {
    if (!file) return;
    return perform(async () => {
      if (!(await confirmTransition())) return;
      const data = await decodeScene(file, file.name);
      replaceBoard("", null, data, file.name);
      report("Импортировано · " + file.name);
    });
  }

  useEffect(() => {
    function keys(event) {
      if (!(event.ctrlKey || event.metaKey) || choice.current.open) return;
      if (event.code === "KeyS") {
        event.preventDefault();
        event.stopImmediatePropagation();
        perform(() => save(event.shiftKey));
      }
      if (event.code === "KeyO") {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (!pending.current) input.current.click();
      }
    }
    window.addEventListener("keydown", keys, true);
    return () => window.removeEventListener("keydown", keys, true);
  });

  const editorMenu = MainMenu.DefaultItems;
  const menuPathsEditable = menu?.paths.every((path) =>
    document.querySelector(`[data-workspace-path="${CSS.escape(path)}"]`)?.dataset.editable === "true"
  );
  return (
    <div className="app" data-theme={theme}>
      {foldersVisible && <aside aria-label="Локальные папки" onKeyDown={treeKeys}>
        <div className="folder-header"><strong>Локальные папки</strong>
          <button aria-label="Новая папка" title="Новая папка" disabled={busy} onClick={createFolder}>＋</button>
          <button aria-label="Обновить папки" title="Обновить папки" disabled={busy}
            onClick={() => syncWorkspace(true).catch((error) => report(error.message))}>↻</button></div>
        <div className="workspace-actions"><button disabled={busy || !clipboard} onClick={pasteItems}>Вставить</button>
          <button aria-label="Отменить операцию" title="Отменить операцию" disabled={busy} onClick={undoWorkspace}>Отменить</button>
          <button disabled={busy} onClick={openTrash}>Корзина</button></div>
        {selection.length > 0 && <div className="selection-count">Выбрано: {selection.length}</div>}
        <details className="workspace-search" open={searchOpen} onToggle={(event) => setSearchOpen(event.currentTarget.open)}>
          <summary>Поиск и подборки</summary>
          <WorkspaceSearch visible={searchOpen} labels={labelCatalog} action={workspaceAction} refresh={refresh}
            onOpen={(path, directory) => directory ? (reveal(path), select(path)) : openFile(path)} onReveal={reveal} />
        </details>
        <ul className="tree root-tree">
          <Folder path="" selected={folder} select={select} openFile={openFile}
            active={board.path} refresh={refresh} report={report} busy={busy}
            {...{ selection, selectItem, contextMenu, dragStart, dragEnd, dropItems, revealPath, canDrop }} labels={labelCatalog} />
        </ul>
      </aside>}
      <main>
        <header>
          <button aria-label="Локальные папки" aria-expanded={foldersVisible}
            onClick={() => showFolders(!foldersVisible)}>☰</button>
          {rename !== null ? <form className="board-title" onSubmit={(event) => { event.preventDefault(); renameBoard(); }}>
            <input aria-label="Имя доски" value={rename.value} autoFocus readOnly={busy} onChange={(event) => setRename({ ...rename, value: event.target.value })}
              onKeyDown={(event) => { if (event.key === "Escape") { event.preventDefault(); setRename(null); } }} />
          </form> : board.revision && extension(board.path) === "excalidraw" ?
            <button className="board-title" title="Переименовать доску" disabled={busy}
              onClick={() => startRename(board.path)}>{board.name}{dirty ? " *" : ""}</button> :
            <strong className="board-title" title={board.name}>{board.name || "Без названия"}{dirty ? " *" : ""}</strong>}
          {board.revision && <div className="board-decoration">
            <DecorationBadges decoration={decorations[board.path]} labels={labelCatalog} />
            <button type="button" className="workspace-icon-button" aria-label="Оформление" title="Метки и значок"
              aria-haspopup="dialog" disabled={busy} onClick={() => setDecorationPaths([board.path])}>⋯</button>
          </div>}
          {mcp.enabled && <button disabled={busy} onClick={mcp.toggle}>
            {mcp.connected ? "Отключить MCP" : "Подключить MCP"}
          </button>}
          <button disabled={busy} onClick={newBoard}>Новая доска</button>
          <button disabled={busy} onClick={() => perform(() => save())}>Сохранить</button>
          <button disabled={busy} onClick={() => perform(() => save(true))}>Сохранить копию</button>
        </header>
        <div className="editor" inert={busy}>
          <Excalidraw key={board.key} excalidrawAPI={(editor) => { api.current = editor; }}
            initialData={board.data ? { ...board.data, scrollToContent: true } : undefined}
            langCode="ru-RU" theme={theme} onChange={onChange}
            UIOptions={{ canvasActions: { loadScene: false, saveToActiveFile: false, export: false, toggleTheme: true } }}>
            <MainMenu>
              <MainMenu.Item onSelect={() => input.current.click()}>Импортировать сцену</MainMenu.Item>
              <editorMenu.SaveAsImage />
              <editorMenu.CommandPalette />
              <editorMenu.SearchMenu />
              <editorMenu.Help />
              <editorMenu.ClearCanvas />
              <editorMenu.ToggleTheme />
              <editorMenu.ChangeCanvasBackground />
            </MainMenu>
          </Excalidraw>
          <AgentChat key={`chat-${board.key}`} api={api} />
        </div>
        <div className="status" role="status">{feedback || "Папка сохранения · " + (folder || "/")}</div>
      </main>
      {menu && <WorkspaceMenu menu={menu} onClose={() => setMenu(null)}>
        {menu.paths.length === 1 && <button role="menuitem" onClick={() => renameTreeItem(menu)}>Переименовать</button>}
        {menu.paths.length === 1 && !menu.directory && <button role="menuitem" onClick={() => duplicateTreeItem(menu)}>Создать копию</button>}
        {menuPathsEditable && <>
          <button role="menuitem" onClick={() => chooseMove(menu.paths)}>Переместить…</button>
          <button role="menuitem" onClick={() => setClipboard({ paths: menu.paths, cut: true })}>Вырезать</button>
          <button role="menuitem" onClick={() => setClipboard({ paths: menu.paths, cut: false })}>Копировать</button>
          <button role="menuitem" onClick={() => setDecorationPaths(menu.paths)}>Метки и значок…</button>
          <button role="menuitem" className="workspace-danger" onClick={() => trashItems(menu.paths)}>В корзину</button>
        </>}
        {!menuPathsEditable && menu.paths.length > 1 && <button role="menuitem">Закрыть</button>}
      </WorkspaceMenu>}
      {decorationPaths && <WorkspaceDialog title="Метки и значок" onClose={() => setDecorationPaths(null)}>
        {decorationPaths.every((path) => decorationData.paths.includes(path)) ?
          decorationData.error ? <p role="alert">{decorationData.error}</p> :
            <DecorationEditor paths={decorationPaths} decorations={decorations} labels={labelCatalog}
              action={workspaceAction} onChanged={({ decorations, ...label }) => {
                if (label.id) setLabelCatalog((current) => ({ ...current, [label.id]: label }));
                setDecorationData((current) => ({ ...current, values: { ...current.values, ...decorations } }));
                setRefresh((value) => value + 1);
              }} /> :
          <p role="status">Загрузка оформления…</p>}
        <div className="dialog-actions"><button type="button" onClick={() => setDecorationPaths(null)}>Готово</button></div>
      </WorkspaceDialog>}
      {trash && <WorkspaceDialog title="Корзина" onClose={() => setTrash(null)}>
        {trash.error ? <p role="alert">{trash.error}</p> : !trash.items ? <p role="status">Загрузка корзины…</p> :
          trash.items.length ? <ul className="trash-list">{trash.items.map((item) => <li key={item.id}><span>{item.path}</span>
            <button type="button" disabled={busy} onClick={() => restoreTrash(item)}>Восстановить</button></li>)}</ul> : <p>Корзина пуста</p>}
        <div className="dialog-actions"><button type="button" onClick={() => setTrash(null)}>Закрыть</button></div>
      </WorkspaceDialog>}
      {moveChoices && <WorkspaceDialog title="Переместить в папку" onClose={() => setMoveChoices(null)}>
        <form onSubmit={(event) => {
          event.preventDefault();
          const { paths, folder } = moveChoices;
          setMoveChoices(null);
          perform(async () => { finishSelection(await fileAction("move_items", { paths, folder }, paths)); });
        }}>
          {moveChoices.error ? <p role="alert">{moveChoices.error}</p> : moveChoices.folders ?
            <select aria-label="Папка назначения" value={moveChoices.folder} onChange={(event) => setMoveChoices({ ...moveChoices, folder: event.target.value })}>
              {moveChoices.folders.map((path) => <option key={path} value={path}>{path || "/"}</option>)}
            </select> : <p role="status">Загрузка папок…</p>}
          <div className="dialog-actions">
            <button type="button" onClick={() => setMoveChoices(null)}>Отмена</button>
            <button disabled={!moveChoices.folders?.length}>Переместить</button>
          </div>
        </form>
      </WorkspaceDialog>}
      <input type="file" ref={input} accept=".excalidraw,.png,.svg" hidden
        onChange={(event) => { importFile(event.target.files[0]); event.target.value = ""; }} />
      <dialog ref={workspaceDialogRef} onClose={() => {
        const confirmed = workspaceDialogRef.current.returnValue === "confirm";
        workspaceDialog?.resolve(confirmed ? (workspaceDialog.initial === null ? true : workspaceDialogInput.current.value) : null);
        setWorkspaceDialog(null);
      }}><form onSubmit={(event) => { event.preventDefault(); workspaceDialogRef.current.close("confirm"); }}>
        <h2>{workspaceDialog?.title}</h2>
        {workspaceDialog?.description && <p>{workspaceDialog.description}</p>}
        {workspaceDialog && workspaceDialog.initial !== null && <input ref={workspaceDialogInput} aria-label={workspaceDialog.title} defaultValue={workspaceDialog.initial} autoFocus />}
        <div className="dialog-actions"><button type="button" onClick={() => workspaceDialogRef.current.close("cancel")}>Отмена</button><button>Подтвердить</button></div>
      </form></dialog>
      <dialog ref={trashChoice}><form method="dialog">
        <h2>Отправить открытую доску в корзину?</h2>
        <p>Папки переносятся со всем содержимым. Что сделать с правками открытой доски?</p>
        <div className="dialog-actions"><button value="cancel" autoFocus>Отмена</button>
          <button value="discard">Отбросить</button><button value="save">Сохранить</button></div>
      </form></dialog>
      <dialog ref={choice}>
        <form method="dialog">
          <h2>Несохранённые изменения</h2>
          <p>Сохранить текущую доску перед переходом?</p>
          <div className="dialog-actions">
            <button value="cancel" autoFocus>Отмена</button>
            <button value="discard">Не сохранять</button>
            <button value="save">Сохранить</button>
          </div>
        </form>
      </dialog>
    </div>
  );
}

async function start() {
  let storageKey;
  let restored = {};
  try {
    const response = await request("workspace", "");
    const { id } = await response.json();
    storageKey = "excalidraw-local-scene:" + id;
    restored = await restoreBoard(storageKey);
  } catch (error) {
    restored.feedback = error.message;
  }
  createRoot(document.getElementById("root")).render(<App {...{ storageKey, restored }} />);
}

start();
