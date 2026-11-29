import { CaptureUpdateAction, convertToExcalidrawElements, newElementWith, restoreElements } from "@excalidraw/excalidraw";

const shapes = new Set(["rectangle", "ellipse", "diamond"]);

export async function canvasCommand(editor, command, context, ensureCurrent) {
  const all = editor.getSceneElementsIncludingDeleted();
  const active = all.filter((element) => !element.isDeleted);
  const bytes = new TextEncoder().encode(JSON.stringify(active.map(({ id, version, versionNonce }) =>
    [id, version, versionNonce])));
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  const revision = Array.from(new Uint8Array(hash), (value) => value.toString(16).padStart(2, "0")).join("");
  ensureCurrent();
  if (editor.getSceneElementsIncludingDeleted() !== all) {
    throw new Error("Сцена изменилась. Вызовите read_canvas снова");
  }
  const { tool, args } = command;
  if (tool === "read_canvas") return {
    ...context, revision, elements: active, selectedIds: Object.keys(editor.getAppState().selectedElementIds),
  };
  if (args.session !== context.session || args.boardId !== context.boardId || args.revision !== revision) {
    throw new Error("Сцена изменилась. Вызовите read_canvas снова");
  }
  let elements;
  if (tool === "add_elements") elements = add(all, active, args.elements);
  else if (tool === "update_elements") elements = change(all, active, args.elements, false);
  else if (tool === "delete_elements") elements = change(all, active, args.ids.map((id) => ({ id })), true);
  else throw new Error("Неизвестная операция с холстом");
  editor.updateScene({ elements, captureUpdate: CaptureUpdateAction.IMMEDIATELY });
  return { count: (args.elements || args.ids).length };
}

function arrowGeometry(start, end) {
  const center = ({ x, y, width, height }) => [x + width / 2, y + height / 2];
  const boundary = (shape, towards) => {
    const [x, y] = center(shape);
    const dx = towards[0] - x || (towards[1] === y ? 1 : 0);
    const dy = towards[1] - y;
    const cos = Math.cos(shape.angle || 0);
    const sin = Math.sin(shape.angle || 0);
    const u = Math.abs(dx * cos + dy * sin) / Math.max(shape.width / 2, 1);
    const v = Math.abs(-dx * sin + dy * cos) / Math.max(shape.height / 2, 1);
    const scale = shape.type === "ellipse" ? Math.hypot(u, v)
      : shape.type === "diamond" ? u + v : Math.max(u, v);
    return [x + dx / scale, y + dy / scale];
  };
  const [x, y] = boundary(start, center(end));
  const [endX, endY] = boundary(end, center(start));
  return { x, y, points: [[0, 0], [endX - x, endY - y]] };
}

function add(all, active, input) {
  const ids = new Set(all.map(({ id }) => id));
  const available = new Map(active.map((element) => [element.id, element]));
  for (const element of input) {
    if (ids.has(element.id)) throw new Error("ID элемента уже используется");
    ids.add(element.id);
    available.set(element.id, element);
  }
  const external = new Map();
  for (const element of input.filter(({ type }) => type === "arrow")) {
    for (const { id } of [element.start, element.end]) {
      const target = available.get(id);
      if (!target || !shapes.has(target.type)) throw new Error("Стрелку нужно привязать к двум фигурам");
      if (active.includes(target)) external.set(id, target);
    }
  }
  const placeholders = [...external.values()].map(({ id, type, x, y, width, height, angle }) =>
    ({ id, type, x, y, width, height, angle }));
  const arrows = input.filter(({ type }) => type === "arrow").map((element) => ({
    ...element,
    ...arrowGeometry(available.get(element.start.id), available.get(element.end.id)),
  }));
  const ordered = [...input.filter(({ type }) => type !== "arrow"), ...arrows];
  const converted = convertToExcalidrawElements([...placeholders, ...ordered], { regenerateIds: false });
  const references = new Map(converted.filter(({ id }) => external.has(id)).map(({ id, boundElements }) => [id, boundElements]));
  const previous = all.map((element) => references.has(element.id)
    ? newElementWith(element, { boundElements: [...(element.boundElements || []), ...(references.get(element.id) || [])] })
    : element);
  // New elements receive indices after the existing scene.
  return [...previous, ...converted.filter(({ id }) => !external.has(id)).map((element) => ({ ...element, index: null }))];
}

function change(all, active, patches, remove) {
  const live = new Map(active.map((element) => [element.id, element]));
  const byId = new Map(patches.map(({ id, ...patch }) => [id, patch]));
  if (byId.size !== patches.length || patches.some(({ id }) => !live.has(id))) {
    throw new Error("Элементы отсутствуют или их ID повторяются");
  }
  if (remove) {
    for (const element of active) {
      if (element.containerId && byId.has(element.containerId)) byId.set(element.id, {});
    }
  }
  const changed = all.map((element) => {
    if (!byId.has(element.id)) return element;
    if (remove) return newElementWith(element, { isDeleted: true });
    const { text, ...patch } = byId.get(element.id);
    if (text !== undefined && element.type !== "text") throw new Error("Укажите ID текстового элемента");
    if (text !== undefined) Object.assign(patch, { text, originalText: text });
    if (element.type === "arrow" && (element.startBinding || element.endBinding) &&
        ["x", "y", "width", "height"].some((key) => key in patch)) {
      throw new Error("Чтобы переместить связанную стрелку, переместите её фигуры");
    }
    if (element.points && (patch.width || patch.height)) {
      patch.points = element.points.map(([x, y]) => [
        patch.width && element.width ? x * patch.width / element.width : x,
        patch.height && element.height ? y * patch.height / element.height : y,
      ]);
    }
    return newElementWith(element, patch);
  });
  const next = new Map(changed.map((element) => [element.id, element]));
  const repaired = changed.map((element) => {
    if (element.isDeleted) return element;
    const patch = {};
    if (remove) {
      for (const key of ["startBinding", "endBinding"]) {
        if (next.get(element[key]?.elementId)?.isDeleted) patch[key] = null;
      }
      const bounds = element.boundElements?.filter(({ id }) => !next.get(id)?.isDeleted);
      if (bounds && bounds.length !== element.boundElements.length) patch.boundElements = bounds;
    }
    if (element.type === "arrow" && element.points.length >= 2 && !remove) {
      const points = element.points.map(([x, y]) => [element.x + x, element.y + y]);
      for (const [key, index] of [["startBinding", 0], ["endBinding", points.length - 1]]) {
        const target = element[key]?.elementId;
        if (!byId.has(target)) continue;
        const old = live.get(target);
        const current = next.get(target);
        const [x, y] = points[index];
        points[index] = [
          current.x + (old.width ? (x - old.x) * current.width / old.width : x - old.x),
          current.y + (old.height ? (y - old.y) * current.height / old.height : y - old.y),
        ];
      }
      if (byId.has(element.startBinding?.elementId) || byId.has(element.endBinding?.elementId)) {
        const [x, y] = points[0];
        Object.assign(patch, { x, y, points: points.map(([px, py]) => [px - x, py - y]),
          width: Math.max(...points.map(([px]) => px)) - Math.min(...points.map(([px]) => px)),
          height: Math.max(...points.map(([, py]) => py)) - Math.min(...points.map(([, py]) => py)) });
      }
    }
    const result = Object.keys(patch).length ? newElementWith(element, patch) : element;
    if (result.type === "text" && (byId.has(result.id) || byId.has(result.containerId))) {
      const container = next.get(result.containerId);
      if (container && container.type !== "arrow") {
        const old = live.get(container.id);
        if (old) return newElementWith(result, { x: result.x + container.x - old.x, y: result.y + container.y - old.y });
      }
    }
    return result;
  });
  if (remove) return repaired;
  const needsRefresh = (element) => !element.isDeleted && element.type === "text" &&
    (byId.has(element.id) || byId.has(element.containerId));
  if (!repaired.some(needsRefresh)) return repaired;
  const refreshed = new Map(restoreElements(repaired.filter((element) => !element.isDeleted), null,
    { refreshDimensions: true }).map((element) => [element.id, element]));
  return repaired.map((element) => needsRefresh(element) ? refreshed.get(element.id) || element : element);
}
