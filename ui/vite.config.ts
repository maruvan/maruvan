import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

const SOURCES = ["index.html", "package-lock.json", "vite.config.ts", "public", "src"];

/** One digest of everything the pages are built from. tests/test_ui.py computes the same and
 * fails when the built pages in the package are older than their sources. */
function digest(): string {
  const files = SOURCES.flatMap((name) =>
    name.includes(".")
      ? [name]
      : readdirSync(name, { recursive: true, withFileTypes: true })
          .filter((entry) => entry.isFile() && !entry.name.startsWith("."))
          .map((entry) => join(entry.parentPath, entry.name).replaceAll("\\", "/")),
  ).sort();
  const hash = createHash("sha256");
  for (const file of files) {
    hash.update(`${file}\0`);
    hash.update(readFileSync(file, "utf-8").replaceAll("\r\n", "\n"));
    hash.update("\0");
  }
  return hash.digest("hex");
}

/** The licenses of the packages inside the bundle, which go out with it (NFR-LIC-02). */
function licenses(): Plugin {
  return {
    name: "maruvan-licenses",
    generateBundle(_, bundle) {
      const folders = new Set<string>();
      for (const chunk of Object.values(bundle)) {
        if (chunk.type !== "chunk") continue;
        for (const id of Object.keys(chunk.modules)) {
          const found = /^.*\/node_modules\/(?:@[^/]+\/)?[^/]+/.exec(id.replaceAll("\\", "/"));
          if (found) folders.add(found[0].replace(/^\0/, ""));
        }
      }
      const texts = [...folders].sort().map((folder) => {
        const about = JSON.parse(readFileSync(join(folder, "package.json"), "utf-8"));
        const file = readdirSync(folder).find((name) => /^licen[cs]e/i.test(name));
        if (!file) this.error(`${about.name} has no license file`);
        const text = readFileSync(join(folder, file as string), "utf-8").trim();
        return `${about.name} ${about.version} (${about.license})\n\n${text}\n`;
      });
      this.emitFile({
        type: "asset",
        fileName: "licenses.txt",
        source: `The pages of Maruvan contain these packages.\n\n${texts.join(`\n${"-".repeat(72)}\n\n`)}`,
      });
      this.emitFile({
        type: "asset",
        fileName: "build.json",
        source: `${JSON.stringify({ sources_sha256: digest() }, null, 2)}\n`,
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), licenses()],
  build: {
    outDir: "../packages/maruvan-cli/src/maruvan_cli/serve/ui",
    emptyOutDir: true,
    target: "es2022",
    modulePreload: { polyfill: false },
    assetsInlineLimit: 0,
    rollupOptions: {
      output: {
        entryFileNames: "assets/app.js",
        chunkFileNames: "assets/[name].js",
        assetFileNames: "assets/[name][extname]",
      },
    },
  },
});
