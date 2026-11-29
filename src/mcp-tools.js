import { z } from "zod";

const path = z.string().min(1).max(4096);
const id = z.string().min(1).max(128);
const text = z.string().max(10000);
const coordinate = z.number().min(-1000000).max(1000000);
const dimension = z.number().positive().max(1000000);
const color = z.string().regex(/^(#[0-9a-fA-F]{3}(?:[0-9a-fA-F]|[0-9a-fA-F]{3}(?:[0-9a-fA-F]{2})?)?|transparent)$/);
const style = {
  strokeColor: color.optional(), backgroundColor: color.optional(),
  opacity: z.number().min(0).max(100).optional(),
};
const shape = z.strictObject({
  id, type: z.enum(["rectangle", "ellipse", "diamond"]), x: coordinate, y: coordinate,
  width: dimension, height: dimension, label: z.strictObject({ text }).optional(), ...style,
});
const arrow = z.strictObject({
  id, type: z.literal("arrow"),
  start: z.strictObject({ id }), end: z.strictObject({ id }),
  label: z.strictObject({ text }).optional(), ...style,
});
const standaloneText = z.strictObject({
  id, type: z.literal("text"), x: coordinate, y: coordinate, text, ...style,
});
const version = { session: id, boardId: id, revision: id };
const update = z.strictObject({
  id, x: coordinate.optional(), y: coordinate.optional(), width: dimension.optional(),
  height: dimension.optional(), text: text.optional(), ...style,
});
const define = (description, input) => ({ description, inputSchema: z.strictObject(input) });

export const tools = {
  read_canvas: define("Read live elements and selection, including unsaved edits. Use the returned session, boardId and revision for each mutation.", {}),
  add_elements: define("Add shapes, text and arrows as one undoable batch. An arrow's start/end IDs refer to shapes on the canvas or in this batch.", {
    ...version, elements: z.array(z.discriminatedUnion("type", [shape, arrow, standaloneText])).min(1).max(200),
  }),
  update_elements: define("Patch elements by ID. For a label, use its text element ID. Move a bound arrow by moving its shapes. Read the canvas before each batch.", {
    ...version, elements: z.array(update).min(1).max(200),
  }),
  delete_elements: define("Delete a batch of elements by ID. Read the canvas before each batch.", {
    ...version, ids: z.array(id).min(1).max(200),
  }),
  list_workspace: define("List direct children of a folder and the open board path. Empty folder means the workspace root.", { folder: z.string().max(4096).optional() }),
  open_board: define("Open an existing workspace board. Unsaved changes require a decision in the editor.", { path }),
  create_board: define("Create a blank .excalidraw file. Optionally open it in the editor.", { path, open: z.boolean().optional() }),
  create_folder: define("Create a folder under an existing parent. Supply a relative path.", { path }),
  move_boards: define("Move .excalidraw files to an existing folder without overwriting. Empty folder means the workspace root.", {
    paths: z.array(path).min(1).max(100), folder: z.string().max(4096),
  }),
  rename_board: define("Rename a board in its folder. Include the .excalidraw extension in the new name.", { path, name: path }),
  rename_folder: define("Rename a group folder within its parent.", { path, name: path }),
};
