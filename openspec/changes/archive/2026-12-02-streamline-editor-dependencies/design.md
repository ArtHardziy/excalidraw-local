## Context

The editor embeds Excalidraw. Its Mermaid integration exposes commands and intercepts clipboard text independently.

## Goals / Non-Goals

Keep normal clipboard text, existing scenes, and PNG and SVG scene exchange working.

## Decisions

Remove Mermaid menu and command palette entry points and let clipboard text follow the normal paste path.

Keep two local npm modules for the upstream package declarations. The PNG module supplies the signed CRC-32 API used by the PNG chunk packages. The editor transform removes the diagram converter calls from the production bundle. The local diagram module supplies a clear error if invoked directly.

## Risks / Trade-offs

The integration targets a pinned editor version. Check the upstream entry points when upgrading it.
