import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { buf } from "../compat/png-crc/index.cjs";
import { removeDiagramImport } from "../compat/editor-transform.js";

test("PNG CRC matches the standard checksum and uses signed 32-bit values", () => {
  assert.equal(buf(Buffer.from("123456789")) >>> 0, 0xcbf43926);
  assert.equal(buf([73, 69, 78, 68]) >>> 0, 0xae426082);
  assert.equal(buf([]), 0);
});

test("production editor keeps ordinary paste and removes Mermaid commands", () => {
  const source = readFileSync(new URL("../node_modules/@excalidraw/excalidraw/dist/prod/index.js", import.meta.url), "utf8");
  const result = removeDiagramImport(source);
  assert.doesNotMatch(result, /toolBar\.mermaidToExcalidraw|import\("@excalidraw\/mermaid-to-excalidraw"\)/);
  assert.match(result, /this\.addTextFromPaste\(/);
});

test("upstream PNG chunk modules can read and write embedded scene data", async () => {
  const { default: encode } = await import("png-chunks-encode");
  const { default: extract } = await import("png-chunks-extract");
  const { default: text } = await import("png-chunk-text");
  const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==",
    "base64",
  );
  const chunks = extract(png);
  const scene = '{"type":"excalidraw","elements":[]}';
  chunks.splice(-1, 0, text.encode("scene", scene));
  const roundTrip = extract(encode(chunks));
  assert.equal(text.decode(roundTrip.find(({ name }) => name === "tEXt")).text, scene);
});
