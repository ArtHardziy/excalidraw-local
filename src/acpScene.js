const validators = {
  x: Number.isFinite,
  y: Number.isFinite,
  strokeColor: (value) => typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value),
  backgroundColor: (value) => value === "transparent" || validators.strokeColor(value),
  strokeWidth: (value) => [1, 2, 4].includes(value),
  roughness: (value) => [0, 1, 2].includes(value),
  opacity: (value) => Number.isInteger(value) && value >= 0 && value <= 100,
};

export function buildPrompt(message, elements, selectedIds) {
  return [
    "Edit this Excalidraw scene. Return only JSON: {\"message\":\"summary\",\"updates\":[{\"id\":\"existing id\",\"fields\":{}}]}.",
    "Use finite x/y, hex RGB strokeColor/backgroundColor (background can be transparent), strokeWidth 1/2/4, roughness 0/1/2, opacity 0..100.",
    "Only update selected IDs if any are supplied. Preserve labels and connections.",
    "For position changes to connected elements, translate the entire connected set by the same offset. Omit moves you cannot make within the allowed IDs.",
    JSON.stringify({ message, elements, selectedIds }),
  ].join("\n");
}

export function validateEdits(text, elements, selectedIds) {
  const json = text.trim().match(/^```(?:json)?\s*([\s\S]+?)\s*```$/i)?.[1] ?? text;
  const result = JSON.parse(json);
  if (typeof result?.message !== "string" || !Array.isArray(result.updates)) {
    throw new Error("Ответ агента не содержит набора правок");
  }
  const originals = new Map(elements.map((element) => [element.id, element]));
  const selected = new Set(selectedIds);
  const changes = new Map();
  for (const update of result.updates) {
    const { id, fields } = update ?? {};
    if (!originals.has(id) || changes.has(id) || (selected.size && !selected.has(id))) {
      throw new Error("Ответ содержит повторный ID или элемент за пределами запроса");
    }
    if (!fields || typeof fields !== "object" || Array.isArray(fields) ||
        !Object.keys(fields).length ||
        Object.entries(fields).some(([key, value]) => !Object.hasOwn(validators, key) || !validators[key](value))) {
      throw new Error("Ответ содержит недопустимые свойства элемента");
    }
    changes.set(id, fields);
  }

  const offset = (element) => {
    const fields = changes.get(element.id);
    return [fields?.x === undefined ? 0 : fields.x - element.x,
      fields?.y === undefined ? 0 : fields.y - element.y];
  };
  for (const element of elements) {
    const relatedIds = [element.containerId, element.startBinding?.elementId, element.endBinding?.elementId,
      element.frameId, ...element.boundElements?.map(({ id }) => id) ?? []];
    const [dx, dy] = offset(element);
    for (const relatedId of relatedIds) {
      const related = originals.get(relatedId);
      if (!related) continue;
      const [otherX, otherY] = offset(related);
      if (Math.abs(dx - otherX) > 1e-6 || Math.abs(dy - otherY) > 1e-6) {
        throw new Error("Правки нарушают положение связанных элементов");
      }
    }
  }
  return { message: result.message, changes };
}
