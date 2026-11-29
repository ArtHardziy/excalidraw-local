import assert from "node:assert/strict";
import test from "node:test";
import { validateEdits } from "../src/acpScene.js";

const elements = [{ id: "a", type: "rectangle", x: 0, y: 0 }, { id: "b", type: "rectangle", x: 0, y: 0 }];
const reply = (updates) => JSON.stringify({ message: "Готово", updates });

test("accepts two updates without selection", () => {
  const { changes } = validateEdits(reply([
    { id: "a", fields: { x: 20 } }, { id: "b", fields: { x: 40 } },
  ]), elements, []);
  assert.deepEqual([...changes], [["a", { x: 20 }], ["b", { x: 40 }]]);
});

test("rejects an entire update outside selection", () => {
  assert.throws(() => validateEdits(reply([
    { id: "a", fields: { x: 20 } }, { id: "b", fields: { x: 40 } },
  ]), elements, ["a"]));
});

test("rejects moving a container without its bound label", () => {
  const scene = [{ ...elements[0], boundElements: [{ id: "label", type: "text" }] },
    { id: "label", type: "text", x: 0, y: 0, containerId: "a" }];
  assert.throws(() => validateEdits(reply([{ id: "a", fields: { x: 20 } }]), scene, ["a"]));
});

test("rejects unknown ids, duplicate ids and invalid values", () => {
  const move = { id: "a", fields: { x: 20 } };
  for (const updates of [
    [{ ...move, id: "missing" }], [move, move],
    [{ ...move, fields: { x: "20" } }], [{ ...move, fields: { text: "replaced" } }],
  ]) {
    assert.throws(() => validateEdits(reply(updates), elements, []));
  }
  assert.equal(elements[0].x, 0);
});

test("allows translating a connected set together", () => {
  const scene = [{ ...elements[0], boundElements: [{ id: "label", type: "text" }] },
    { id: "label", type: "text", x: 10, y: 0, containerId: "a" }];
  const { changes } = validateEdits(reply([
    { id: "a", fields: { x: 20 } }, { id: "label", fields: { x: 30 } },
  ]), scene, ["a", "label"]);
  assert.equal(changes.size, 2);
});
