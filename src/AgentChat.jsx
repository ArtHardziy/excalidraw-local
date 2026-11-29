import React, { useEffect, useState } from "react";
import { CaptureUpdateAction, newElementWith } from "@excalidraw/excalidraw";
import { buildPrompt, validateEdits } from "./acpScene.js";

async function acpRequest(path, options) {
  const response = await fetch("/api/acp/" + path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

const signature = (editor) => JSON.stringify(editor.getSceneElements());

export default function AgentChat({ api }) {
  const [open, setOpen] = useState(false);
  const [profiles, setProfiles] = useState([]);
  const [profile, setProfile] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [messages, setMessages] = useState([]);

  useEffect(() => {
    if (!open) return;
    acpRequest("profiles").then((items) => {
      setProfiles(items);
      setProfile((current) => items.some(({ id }) => id === current) ? current : items[0]?.id ?? "");
    }).catch((error) => setFeedback(error.message));
  }, [open]);

  async function submit(event) {
    event.preventDefault();
    const editor = api.current;
    if (!editor || !profile || !message.trim() || busy) return;
    const snapshot = signature(editor);
    const elements = JSON.parse(snapshot);
    const selectedIds = Object.entries(editor.getAppState().selectedElementIds)
      .filter(([, selected]) => selected).map(([id]) => id);
    setBusy(true);
    setFeedback("Агент работает…");
    setMessages((items) => [...items, { role: "Вы", text: message }]);
    setMessage("");
    try {
      const { text } = await acpRequest("prompt", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profileId: profile, prompt: buildPrompt(message, elements, selectedIds) }),
      });
      if (api.current !== editor || signature(editor) !== snapshot) {
        throw new Error("Сцена изменилась. Отправьте запрос ещё раз.");
      }
      const { message: summary, changes } = validateEdits(text, elements, selectedIds);
      if (changes.size) {
        editor.updateScene({
          elements: editor.getSceneElementsIncludingDeleted().map((element) => {
            const fields = changes.get(element.id);
            return fields ? newElementWith(element, fields) : element;
          }),
          captureUpdate: CaptureUpdateAction.IMMEDIATELY,
        });
      }
      setMessages((items) => [...items, { role: "Агент", text: summary }]);
      setFeedback(changes.size ? "Ответ обработан" : "Агент не предложил правок");
    } catch (error) {
      setFeedback(error instanceof SyntaxError ? "Агент вернул некорректный JSON" : error.message);
    } finally {
      setBusy(false);
    }
  }

  return <div className="agent-chat">
    <button aria-expanded={open} onClick={() => setOpen(!open)}>Агент</button>
    {open && <section aria-label="Чат с агентом">
      <form onSubmit={submit}>
        <label>Агент <select value={profile} disabled={busy || !profiles.length}
          onChange={(event) => setProfile(event.target.value)}>
          {!profiles.length && <option value="">Нет настроенных профилей</option>}
          {profiles.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
        </select></label>
        {messages.length > 0 && <div role="log" className="agent-chat-log">
          {messages.map(({ role, text }, index) => <p key={index}><strong>{role}</strong> {text}</p>)}
        </div>}
        <textarea aria-label="Задача для агента" placeholder="Например, выровняй блоки"
          value={message} onChange={(event) => setMessage(event.target.value)} />
        <button disabled={busy || !profile || !message.trim()}>Отправить</button>
        <div role="status">{feedback}</div>
      </form>
    </section>}
  </div>;
}
