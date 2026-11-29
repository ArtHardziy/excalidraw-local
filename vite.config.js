import { cpSync } from "node:fs";

export default {
  plugins: [{
    name: "local-excalidraw-fonts",
    closeBundle() {
      cpSync("node_modules/@excalidraw/excalidraw/dist/prod/fonts", "dist/fonts", {
        recursive: true,
      });
    },
  }],
  build: { chunkSizeWarningLimit: 2200 },
};
