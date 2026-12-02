import React, { useId, useLayoutEffect, useRef } from "react";

export function WorkspaceMenu({ menu, onClose, children }) {
  const ref = useRef(null);

  useLayoutEffect(() => {
    const element = ref.current;
    const padding = 8;
    function place() {
      element.style.left = Math.max(padding, Math.min(menu.x, innerWidth - element.offsetWidth - padding)) + "px";
      element.style.top = Math.max(padding, Math.min(menu.y, innerHeight - element.offsetHeight - padding)) + "px";
    }
    function outside(event) {
      if (!element.contains(event.target)) onClose();
    }
    place();
    element.querySelector("button")?.focus({ preventScroll: true });
    document.addEventListener("pointerdown", outside);
    window.addEventListener("resize", place);
    return () => {
      document.removeEventListener("pointerdown", outside);
      window.removeEventListener("resize", place);
    };
  }, [menu]);

  function close() {
    menu.anchor.focus({ preventScroll: true });
    onClose();
  }

  function keys(event) {
    if (event.key === "Escape" || event.key === "Tab") {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
      }
      close();
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const buttons = [...ref.current.querySelectorAll("button")];
    const current = buttons.indexOf(document.activeElement);
    const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 :
      (current + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length;
    buttons[next]?.focus();
  }

  return <div ref={ref} className="workspace-menu" role="menu" aria-label="Действия с файлами"
    onKeyDown={keys} onClick={(event) => { if (event.target.closest("button")) close(); }}>
    {children}
  </div>;
}

export function WorkspaceDialog({ title, onClose, children }) {
  const ref = useRef(null);
  const titleId = useId();
  useLayoutEffect(() => {
    const element = ref.current;
    element.showModal();
    return () => { if (element.open) element.close(); };
  }, []);

  return <dialog ref={ref} className="workspace-dialog" aria-labelledby={titleId}
    onCancel={(event) => { event.preventDefault(); onClose(); }}>
    <h2 id={titleId}>{title}</h2>
    {children}
  </dialog>;
}
