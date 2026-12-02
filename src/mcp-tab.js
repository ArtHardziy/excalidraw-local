import { useEffect, useRef, useState } from "react";

export async function mcpRequest(route, session, body = {}) {
  const response = await fetch("/api/mcp/" + route, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-MCP-Session": session || "" },
    body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  const cursor = response.headers.get("X-Workspace-Cursor");
  return cursor === null ? result : { ...result, cursor: Number(cursor) };
}

export function useMcpTab(execute, report) {
  const [enabled, setEnabled] = useState(false);
  const [connected, setConnected] = useState(false);
  const executeRef = useRef(execute);
  const connection = useRef(null);
  const connecting = useRef(false);
  executeRef.current = execute;

  useEffect(() => {
    fetch("/api/mcp/status").then((response) => response.json())
      .then(({ enabled }) => setEnabled(enabled)).catch(() => {});
    const disconnect = () => {
      const current = connection.current;
      connection.current = null;
      if (current) mcpRequest("disconnect", current.token).catch(() => {});
    };
    window.addEventListener("pagehide", disconnect);
    return () => {
      window.removeEventListener("pagehide", disconnect);
      disconnect();
    };
  }, []);

  async function toggle() {
    if (connecting.current) return;
    connecting.current = true;
    try {
      if (connection.current) {
        const { token } = connection.current;
        connection.current = null;
        setConnected(false);
        await mcpRequest("disconnect", token);
        return;
      }
      const { session: token } = await mcpRequest("connect");
      const current = { token, session: crypto.randomUUID() };
      connection.current = current;
      setConnected(true);
      poll(current);
    } catch (error) {
      report(error.message);
    } finally {
      connecting.current = false;
    }
  }

  async function poll(current) {
    if (connection.current !== current) return;
    const started = performance.now();
    try {
      const { command } = await mcpRequest("poll", current.token);
      if (command && connection.current === current) {
        const deadline = started + command.remainingMs;
        const ensureCurrent = () => {
          if (connection.current !== current || performance.now() >= deadline) {
            throw new Error("Команда MCP истекла");
          }
        };
        Promise.resolve().then(() => {
          ensureCurrent();
          return executeRef.current(command, current, ensureCurrent);
        }).catch((error) => ({ error: error.message }))
          .then((result) => mcpRequest("result", current.token, { id: command.id, result }))
          .catch((error) => { if (connection.current === current) report(error.message); });
      }
      setTimeout(() => poll(current), 350);
    } catch (error) {
      if (connection.current !== current) return;
      connection.current = null;
      setConnected(false);
      report(error.message);
    }
  }

  return { enabled, connected, toggle };
}
