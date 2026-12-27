import { build } from "esbuild";
import { readdir, readFile, writeFile } from "node:fs/promises";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const output = "static/vendor/monaco";
const monaco = "node_modules/monaco-editor/esm/vs";

await build({
    absWorkingDir: root,
    entryPoints: {
        "workspace-files": "static/js/workspace-files.js",
        "workspace-terminal": "static/js/workspace-terminal.js",
        "editor.worker": `${monaco}/editor/editor.worker.js`,
        "typescript.worker": `${monaco}/language/typescript/ts.worker.js`,
        "json.worker": `${monaco}/language/json/json.worker.js`,
    },
    outdir: output,
    bundle: true,
    minify: true,
    format: "esm",
    target: ["es2022"],
    assetNames: "[name]",
    loader: {".ttf": "file"},
});

const modules = join(root, "node_modules");
const libraries = [];

async function collectDeclarations(folder, manifest) {
    for (const entry of await readdir(folder, {withFileTypes: true})) {
        const path = join(folder, entry.name);
        if (entry.isDirectory() && !["node_modules", ".git"].includes(entry.name)) {
            await collectDeclarations(path, manifest);
        } else if (entry.isFile() && (path === manifest || /\.d\.[cm]?ts$/.test(entry.name))) {
            const modulePath = relative(modules, path).split(sep).join("/");
            libraries.push({filePath: `file:///node_modules/${modulePath}`, content: await readFile(path, "utf8")});
        }
    }
}

for (const name of ["@playwright/test", "playwright", "playwright-core", "@types/node", "undici-types"]) {
    const folder = join(modules, name);
    await collectDeclarations(folder, join(folder, "package.json"));
}

libraries.sort((left, right) => left.filePath.localeCompare(right.filePath));
await writeFile(join(root, output, "playwright-types.json"), JSON.stringify(libraries));
console.log(`Monaco assets built with ${libraries.length} declaration and package files.`);
