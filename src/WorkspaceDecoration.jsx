import React, { useEffect, useRef, useState } from "react";
import "./workspace-decoration.css";

const emptyDecoration = { labelIds: [], icon: null };

export function DecorationBadges({ decoration, labels }) {
  if (!decoration) return null;
  const names = decoration.labelIds.map((id) => labels[id]).filter(Boolean);
  if (!names.length && !decoration.icon) return null;
  return <span className="decoration-badges">
    {names.map((label) => <span className="workspace-tag" key={label.id} title={label.name}>
      <span className="workspace-label-color" style={{ backgroundColor: label.color }} />{label.name}
    </span>)}
    {decoration.icon && <span className="workspace-board-icon" role="img" aria-label={decoration.icon === "done" ? "Готово" : "В работе"}
      title={decoration.icon === "done" ? "Готово" : "В работе"}>{decoration.icon === "done" ? "✓" : "◷"}</span>}
  </span>;
}

export function DecorationEditor({ paths, decorations, labels, action, onChanged }) {
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [color, setColor] = useState("#5786d7");
  const [busy, setBusy] = useState(false);
  const nameInput = useRef(null);
  const selected = paths.map((path) => Object.hasOwn(decorations, path) ? decorations[path] : emptyDecoration);

  async function commit(request, args) {
    if (busy) return false;
    setBusy(true);
    setError("");
    try {
      onChanged(await action(request, args));
      return true;
    } catch (failure) {
      setError(failure.message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  function change(args) {
    return commit("update_decoration", { paths, add: [], remove: [], ...args });
  }

  async function create(event) {
    event.preventDefault();
    if (await commit("create_label", { name, color, paths })) {
      setName("");
      nameInput.current?.focus();
    }
  }
  const allIds = [...new Set(selected.flatMap((item) => item.labelIds))];
  const icon = selected.every((item) => item.icon === selected[0]?.icon) ? selected[0]?.icon || "" : "mixed";
  return <section className="workspace-decoration">
    {paths.length > 1 && <p className="muted">Выбрано элементов: {paths.length}</p>}
    <fieldset aria-busy={busy}>
      <legend>Метки</legend>
      <div className="label-options">
        {Object.values(labels).map((label) => {
          const count = selected.filter((item) => item.labelIds.includes(label.id)).length;
          const all = count === paths.length;
          return <button key={label.id} type="button" aria-disabled={busy} aria-pressed={count && !all ? "mixed" : all}
            onClick={() => { if (!busy) change(all ? { remove: [label.id] } : { add: [label.id] }); }}>
            <span className="workspace-label-color" style={{ backgroundColor: label.color }} /> {label.name}
            {count > 0 && !all && <small>Часть</small>}
          </button>;
        })}
      </div>
      {allIds.length > 0 && <button className="workspace-text-button" type="button" aria-disabled={busy}
        onClick={() => { if (!busy) change({ remove: allIds }); }}>Снять все метки</button>}
      <form className="label-form" onSubmit={create}>
        <input ref={nameInput} aria-label="Имя метки" placeholder="Название метки" value={name} onChange={(event) => setName(event.target.value)} required />
        <input aria-label="Цвет метки" type="color" value={color} onChange={(event) => setColor(event.target.value)} />
        <button type="submit" disabled={busy || !name.trim()}>Создать и назначить</button>
      </form>
    </fieldset>
    <fieldset aria-busy={busy}>
      <legend>Значок</legend>
      <div className="label-options">
        {[["", "Без значка"], ["in-progress", "◷ В работе"], ["done", "✓ Готово"]].map(([value, text]) =>
          <button key={value} type="button" aria-pressed={icon === value} aria-disabled={busy}
            onClick={() => { if (!busy) change({ icon: value || null }); }}>{text}</button>
        )}
      </div>
    </fieldset>
    {error && <p role="alert">{error}</p>}
  </section>;
}

export function WorkspaceSearch({ onOpen, onReveal, labels, action, visible, refresh }) {
  const [error, setError] = useState("");
  const [filters, setFilters] = useState([]);
  const [filterId, setFilterId] = useState("");
  const [filterName, setFilterName] = useState("");
  const [criteria, setCriteria] = useState({ query: "", labelIds: [], unlabeled: false });
  const [results, setResults] = useState([]);
  const reloadFilters = () => action("list_filters", {}).then(({ filters }) => setFilters(filters)).catch((failure) => setError(failure.message));
  useEffect(() => {
    if (visible) reloadFilters();
  }, [visible, refresh]);
  useEffect(() => {
    if (!visible) return;
    let current = true;
    const timer = setTimeout(() => {
      action("search", criteria).then(({ entries }) => {
        if (current) { setResults(entries); setError(""); }
      }).catch((failure) => { if (current) setError(failure.message); });
    }, 175);
    return () => { current = false; clearTimeout(timer); };
  }, [criteria, refresh, visible]);
  const save = async () => {
    try {
      const saved = await action("save_filter", { ...(filterId ? { id: filterId } : {}), name: filterName, criteria });
      setFilterId(saved.id); reloadFilters(); setError("");
    } catch (failure) { setError(failure.message); }
  };
  const remove = async () => {
    try { await action("delete_filter", { id: filterId }); setFilterId(""); setFilterName(""); reloadFilters(); setError(""); }
    catch (failure) { setError(failure.message); }
  };
  return <section className="workspace-decoration" aria-label="Поиск и подборки">
    <input aria-label="Поиск по имени" placeholder="Поиск по имени" value={criteria.query}
      onChange={(event) => setCriteria({ ...criteria, query: event.target.value })} />
    <label><input type="checkbox" checked={criteria.unlabeled} onChange={(event) => setCriteria({ ...criteria, unlabeled: event.target.checked, labelIds: [] })} /> Без меток</label>
    <div>{Object.values(labels).map((label) => <label key={label.id}><input type="checkbox" checked={criteria.labelIds.includes(label.id)} disabled={criteria.unlabeled}
      onChange={(event) => setCriteria({ ...criteria, labelIds: event.target.checked ? [...criteria.labelIds, label.id] : criteria.labelIds.filter((id) => id !== label.id) })} />
      <span className="workspace-label-color" style={{ backgroundColor: label.color }} /> {label.name}</label>)}</div>
    <select aria-label="Подборка" value={filterId} onChange={(event) => {
      const filter = filters.find((item) => item.id === event.target.value);
      setFilterId(filter?.id || ""); setFilterName(filter?.name || ""); if (filter) setCriteria(filter.criteria);
    }}><option value="">Новая подборка</option>{filters.map((filter) => <option key={filter.id} value={filter.id}>{filter.name}</option>)}</select>
    <input aria-label="Имя подборки" value={filterName} onChange={(event) => setFilterName(event.target.value)} />
    <button type="button" onClick={save} disabled={!filterName.trim()}>Сохранить подборку</button>
    <button type="button" onClick={remove} disabled={!filterId}>Удалить подборку</button>
    <ul>{results.map((item) => <li key={item.path}><button type="button" onClick={() => onOpen(item.path, item.directory)}>{item.name}</button>
      <span>{item.path}</span> <button type="button" onClick={() => onReveal(item.path)}>Показать в дереве</button></li>)}</ul>
    {error && <p role="alert">{error}</p>}
  </section>;
}
