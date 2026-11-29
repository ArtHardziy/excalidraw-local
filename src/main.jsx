import AgentChat from "./AgentChat.jsx";
import "./assets.js";
import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Excalidraw, MainMenu, loadFromBlob, serializeAsJSON } from "@excalidraw/excalidraw";
import "@excalidraw/excalidraw/index.css";
import "./style.css";
import { canvasCommand } from "./mcp-canvas.js";
import { mcpRequest, useMcpTab } from "./mcp-tab.js";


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

function Folder({ path, selected, select, openFile, active, refresh, report, busy }) {
  const [expanded, setExpanded] = useState(!path);
  const [entries, setEntries] = useState([]);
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
      <button className={selected === path ? "row selected" : "row"} aria-expanded={expanded}
        disabled={busy} onClick={() => { select(path); setExpanded(!expanded); }}>
        <span aria-hidden="true">{expanded ? "▾" : "▸"}</span> {path ? fileName(path) : "Рабочая папка"}
      </button>
      {expanded && <ul className="tree">{entries.map(({ name, directory }) => {
        const child = join(path, name);
        return directory
          ? <Folder key={child} {...{ path: child, selected, select, openFile, active, refresh, report, busy }} />
          : <li key={child}><button className={child === active ? "row selected" : "row"}
              title={child} disabled={busy} aria-current={child === active ? "true" : undefined}
              onClick={() => openFile(child)}>{name}</button></li>;
      })}</ul>}
    </li>
  );
}

async function decodeScene(blob, name) {
  try {
    return await loadFromBlob(new File([blob], name, { type: mimeTypes[extension(name)] }), null, null);
  } catch {
    throw new Error("Файл не содержит читаемой сцены Excalidraw");
  }
}

const emptyBoard = { path: "", revision: null, name: "" };

async function restoreBoard(storageKey) {
  const snapshot = JSON.parse(sessionStorage.getItem(storageKey));
  if (!snapshot) return {};
  const { board, folder, scene, attempt } = snapshot;
  let dirty = snapshot.dirty;
  let feedback = "";
  let data;
  const path = attempt?.path || board.path;
  if (path && (board.revision || attempt)) {
    try {
      const response = await request("file", path);
      const revision = response.headers.get("ETag").slice(1, -1);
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
  const active = useRef(restored.board ?? emptyBoard);
  const selected = useRef(folder);
  const api = useRef(null);
  const baseline = useRef(null);
  const latest = useRef(null);
  const changed = useRef(!!restored.dirty);
  const recoverable = useRef(!!restored.dirty);
  const pending = useRef(false);
  const attempt = useRef(null);
  const autoWrite = useRef(null);
  const timer = useRef(null);
  const autoBlocked = useRef(!!restored.feedback);
  const choice = useRef(null);
  const input = useRef(null);
  const mcp = useMcpTab(runMcp, report);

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
        dirty: changed.current, attempt: attempt.current,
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

  function askName(suggested) {
    const entered = window.prompt("Имя доски в выбранной папке", suggested)?.trim();
    if (!entered) return null;
    if (entered.includes("/") || entered === "." || entered === "..") {
      throw new Error("Введите имя файла без разделителей пути");
    }
    return join(folder, extension(entered) === "excalidraw" ? entered : entered + ".excalidraw");
  }

  async function write(path, data, revision) {
    const condition = revision ? { "If-Match": '"' + revision + '"' } : { "If-None-Match": "*" };
    const response = await request("file", path, {
      method: "PUT",
      headers: { "Content-Type": "application/json", ...condition },
      body: data,
    });
    return (await response.json()).revision;
  }

  async function save(forceCopy = false, automatic = false) {
    const current = active.current;
    let path = !forceCopy && current.revision ? current.path : askName(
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
    let revision;
    while (true) {
      attempt.current = { path, revision: targetRevision };
      remember();
      try {
        revision = await write(path, data, expected);
        break;
      } catch (error) {
        if (error.status) {
          attempt.current = null;
          remember();
        }
        if (error.status === 409 && expected) autoBlocked.current = true;
        if (automatic || error.status !== 409) throw error;
        report(error.message + ". Можно сохранить копию.");
        path = askName(fileName(path).replace(/\.excalidraw$/i, "") + " — копия.excalidraw");
        if (!path) return false;
        expected = null;
      }
    }
    const moved = path !== current.path || !current.revision;
    active.current = { path, name: path, revision };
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

  function replaceBoard(path, revision, data, name = path) {
    active.current = { path, revision, name };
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
    const revision = extension(path) === "excalidraw" ? response.headers.get("ETag").slice(1, -1) : null;
    ensureCurrent();
    select(parentPath(path));
    replaceBoard(path, revision, data);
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
      const result = await mcpRequest("workspace", connection.token, { id: command.id });
      if (tool === "list_workspace") return { ...result, openBoard: active.current.path || null };
      if (result.moved) {
        const remap = (path) => {
          const move = result.moved.find(({ from }) => path === from ||
            (tool === "rename_folder" && path.startsWith(from + "/")));
          return move ? move.to + path.slice(move.from.length) : path;
        };
        const path = remap(active.current.path);
        if (path !== active.current.path) {
          active.current = { ...active.current, path, name: path };
          setBoard((current) => ({ ...current, ...active.current }));
        }
        if (attempt.current) {
          attempt.current = { ...attempt.current, path: remap(attempt.current.path) };
        }
        select(remap(selected.current));
      }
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

  function newBoard() {
    return perform(async () => {
      if (!(await confirmTransition())) return;
      let path = askName("Новая доска.excalidraw");
      if (!path) return;
      const empty = serializeAsJSON([], {}, {}, "local");
      while (path) {
        try {
          const revision = await write(path, empty, null);
          replaceBoard(path, revision, null);
          setRefresh((value) => value + 1);
          report("Создано · " + path);
          return;
        } catch (error) {
          if (error.status !== 409) throw error;
          report(error.message);
          path = askName(fileName(path).replace(/\.excalidraw$/i, "") + " — копия.excalidraw");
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

  const menu = MainMenu.DefaultItems;
  return (
    <div className="app" data-theme={theme}>
      {foldersVisible && <aside aria-label="Локальные папки">
        <div className="folder-header"><strong>Локальные папки</strong>
          <button aria-label="Обновить папки" title="Обновить папки" disabled={busy}
            onClick={() => setRefresh((value) => value + 1)}>↻</button></div>
        <ul className="tree root-tree">
          <Folder path="" selected={folder} select={select} openFile={openFile}
            active={board.path} refresh={refresh} report={report} busy={busy} />
        </ul>
      </aside>}
      <main>
        <header>
          <button aria-label="Локальные папки" aria-expanded={foldersVisible}
            onClick={() => showFolders(!foldersVisible)}>☰</button>
          <strong title={board.name}>{board.name || "Без названия"}{dirty ? " *" : ""}</strong>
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
              <menu.SaveAsImage />
              <menu.CommandPalette />
              <menu.SearchMenu />
              <menu.Help />
              <menu.ClearCanvas />
              <menu.ToggleTheme />
              <menu.ChangeCanvasBackground />
            </MainMenu>
          </Excalidraw>
          <AgentChat key={`chat-${board.key}`} api={api} />
        </div>
        <div className="status" role="status">{feedback || "Папка сохранения · " + (folder || "/")}</div>
      </main>
      <input type="file" ref={input} accept=".excalidraw,.png,.svg" hidden
        onChange={(event) => { importFile(event.target.files[0]); event.target.value = ""; }} />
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
