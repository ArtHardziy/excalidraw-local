import { cpSync } from "node:fs";
import { removeDiagramImport } from "./compat/editor-transform.js";

export default {
  plugins: [{
    name: "local-excalidraw-help",
    enforce: "pre",
    transform(code, id) {
      if (!/\/node_modules\/@excalidraw\/excalidraw\/dist\/(dev|prod)\/index\.js$/.test(id)) return;

      // Excalidraw 0.18.1 has no public slot for the help dialog header.
      const linkPattern = /(?:\/\* @__PURE__ \*\/ )?(\w+)\(\s*"a",\s*\{\s*className:\s*"HelpDialog__btn",\s*href:\s*"([^"]+)"[\s\S]*?children:\s*\[[\s\S]*?\]\s*\}\s*\)/g;
      if (id.endsWith("/prod/index.js")) code = removeDiagramImport(code);
      const links = [...code.matchAll(linkPattern)];
      const [docs, blog, issues, youtube] = links;
      const githubLabel = /\w+\("helpDialog\.github"\)/;
      if (links.length !== 4 ||
          docs[2] !== "https://docs.excalidraw.com" ||
          blog[2] !== "https://plus.excalidraw.com/blog" ||
          issues[2] !== "https://github.com/excalidraw/excalidraw/issues" ||
          youtube[2] !== "https://youtube.com/@excalidraw" ||
          !githubLabel.test(issues[0])) {
        this.error("The Excalidraw help dialog changed. Update the local help header.");
      }

      const github = issues[0]
        .replace(issues[2], "https://github.com/ArtHardziy/excalidraw-local")
        .replace(githubLabel, '"GitHub"');
      const description = `${docs[1]}("span", { className: "local-help-description", children: ["Это форк Excalidraw, который запускается локально."] })`;
      return code.slice(0, blog.index) + github + ", " + description + code.slice(youtube.index + youtube[0].length);
    },
  }, {
    name: "local-excalidraw-fonts",
    closeBundle() {
      cpSync("node_modules/@excalidraw/excalidraw/dist/prod/fonts", "dist/fonts", {
        recursive: true,
      });
    },
  }],
  build: { chunkSizeWarningLimit: 2200 },
};
