## Why

Reduce the editor's installation dependencies while keeping the supported scene exchange formats.

## What Changes

- Remove direct import of Mermaid definitions from the editor.
- Treat pasted Mermaid text as ordinary canvas text.

## Capabilities

### Modified Capabilities

- `scene-exchange`: define how the editor handles pasted diagram source.

## Impact

Editor menu, command palette, clipboard and build dependencies.
