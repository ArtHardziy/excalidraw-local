function replaceOnce(source, pattern, replacement) {
  const matches = [...source.matchAll(pattern)];
  if (matches.length !== 1) {
    throw new Error("Diagram import integration changed in Excalidraw.");
  }
  return source.replace(pattern, replacement);
}

export function removeDiagramImport(source) {
  // Keep these checks tied to the pinned production distribution.
  const toolbar = /,\w+\(\w+\.Item,\{onSelect:\(\)=>\w+\.setOpenDialog\(\{name:"ttd",tab:"mermaid"\}\),icon:\w+,"data-testid":"toolbar-embeddable",children:\w+\("toolBar\.mermaidToExcalidraw"\)\}\)/g;
  const palette = /,\{label:`\$\{\w+\("toolBar\.mermaidToExcalidraw"\)\}\.\.\.`,category:\w+\.tools,icon:\w+,viewMode:!1,predicate:\w+\.aiEnabled,perform:\(\)=>\{\w+\(\w+=>\(\{\.\.\.\w+,openDialog:\{name:"ttd",tab:"mermaid"\}\}\)\)\}\}/g;
  const paste = /if\(\w+\.text&&\w+\(\w+\.text\)\)\{let \w+=await import\("@excalidraw\/mermaid-to-excalidraw"\);try\{[^]*?console\.warn\(`parsing pasted text as mermaid definition failed: \$\{\w+\.message\}`\)\}\}/g;
  const dialog = /api:import\("@excalidraw\/mermaid-to-excalidraw"\)/g;
  let result = replaceOnce(source, toolbar, "");
  result = replaceOnce(result, palette, "");
  result = replaceOnce(result, paste, "");
  return replaceOnce(result, dialog, "api:Promise.resolve({})");
}
