import json
import os
import selectors
import signal
import subprocess
import tempfile
import time

MAX_BYTES = 1024 * 1024


def run_prompt(argv, prompt, timeout=120):
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="excalidraw-acp-") as cwd:
        with subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, start_new_session=True) as agent:
            try:
                return exchange(agent, cwd, prompt, deadline)
            finally:
                try:
                    os.killpg(agent.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def exchange(agent, cwd, prompt, deadline):
    buffer = bytearray()
    chunks = []
    received = 0
    session = None

    with selectors.DefaultSelector() as selector:
        selector.register(agent.stdout, selectors.EVENT_READ)
        os.set_blocking(agent.stdin.fileno(), False)

        def wait(events):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not events(remaining):
                raise TimeoutError()

        def send(data):
            payload = memoryview((json.dumps({"jsonrpc": "2.0", **data}) + "\n").encode())
            with selectors.DefaultSelector() as writer:
                writer.register(agent.stdin, selectors.EVENT_WRITE)
                while payload:
                    wait(writer.select)
                    payload = payload[os.write(agent.stdin.fileno(), payload):]

        def call(request_id, method, params):
            nonlocal received
            send({"id": request_id, "method": method, "params": params})
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError()
                line, separator, remainder = buffer.partition(b"\n")
                if not separator:
                    wait(selector.select)
                    data = os.read(agent.stdout.fileno(), 65536)
                    if not data:
                        raise ValueError("Агент завершился до ответа")
                    received += len(data)
                    if received > MAX_BYTES:
                        raise ValueError("Ответ агента слишком большой")
                    buffer.extend(data)
                    continue
                buffer[:] = remainder
                message = json.loads(line)
                if "method" in message and "id" in message:
                    if message["method"] == "session/request_permission":
                        send({"id": message["id"], "result": {"outcome": {"outcome": "cancelled"}}})
                    else:
                        send({"id": message["id"], "error": {"code": -32601, "message": "Unsupported method"}})
                elif message.get("method") == "session/update" and session:
                    params = message["params"]
                    update = params["update"]
                    content = update.get("content", {})
                    if (params["sessionId"] == session and update["sessionUpdate"] == "agent_message_chunk"
                            and content.get("type") == "text"):
                        chunks.append(content["text"])
                elif message.get("id") == request_id:
                    if "error" in message:
                        raise ValueError(f"Агент отклонил {method}")
                    return message["result"]

        initialization = call(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        if initialization["protocolVersion"] != 1:
            raise ValueError("Агент не поддерживает ACP v1")
        session = call(2, "session/new", {"cwd": cwd, "mcpServers": []})["sessionId"]
        result = call(3, "session/prompt", {
            "sessionId": session, "prompt": [{"type": "text", "text": prompt}],
        })
        if result["stopReason"] != "end_turn" or not chunks:
            raise ValueError("Агент не завершил ответ")
        return "".join(chunks)
