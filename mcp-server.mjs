import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { tools } from "./src/mcp-tools.js";

const url = new URL(process.env.EXCALIDRAW_MCP_URL || "http://127.0.0.1:8765");
const secret = process.env.EXCALIDRAW_MCP_SECRET;
if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || url.username || url.password || !secret) {
  console.error("Укажите локальный EXCALIDRAW_MCP_URL и EXCALIDRAW_MCP_SECRET");
  process.exit(1);
}

const server = new McpServer({ name: "excalidraw-local", version: "0.1.0" });
for (const [tool, config] of Object.entries(tools)) {
  server.registerTool(tool, config, async (args) => {
    try {
      const response = await fetch(new URL("/api/mcp/call", url), {
        method: "POST",
        redirect: "error",
        signal: AbortSignal.timeout(47000),
        headers: { "Content-Type": "application/json", Authorization: "Bearer " + secret },
        body: JSON.stringify({ tool, args }),
      });
      const result = await response.json();
      return {
        content: [{ type: "text", text: JSON.stringify(result) }],
        isError: !response.ok || Boolean(result.error),
      };
    } catch (error) {
      const message = error.name === "TimeoutError"
        ? "Время ожидания истекло. Перечитайте сцену или дерево перед повтором"
        : "Локальный редактор недоступен";
      return { isError: true, content: [{ type: "text", text: message }] };
    }
  });
}
await server.connect(new StdioServerTransport());
