(() => {
    "use strict";

    const form = document.querySelector("[data-project-import]");
    if (!form) return;

    const {archive, folder, paths, name} = form.elements;
    const status = form.querySelector("[data-import-status]");
    const limitFiles = 4000;
    const excluded = new Set([
        ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".next",
        "playwright-report", "test-results", ".ssh", ".aws", ".agents", ".codex", ".npmrc", ".pypirc",
    ]);
    let selected = [];

    function excludedPath(relative) {
        return relative.split("/").some((piece) => {
            const part = piece.toLowerCase();
            return excluded.has(part) || part.startsWith(".eqa-") || part === ".env"
                || (part.startsWith(".env.") && part !== ".env.example");
        });
    }

    function selectFolder() {
        folder.setCustomValidity("");
        const files = Array.from(folder.files);
        paths.value = "";
        status.textContent = "";
        selected = [];
        if (!files.length) return;
        const first = files[0].webkitRelativePath?.split("/")[0];
        const prefix = `${first}/`;
        if (!first || files.some((file) => !file.webkitRelativePath?.startsWith(prefix))) {
            folder.setCustomValidity("Choose a folder with a supported browser, or upload it as a ZIP.");
        } else {
            selected = files.filter((file) => !excludedPath(file.webkitRelativePath.slice(prefix.length)));
            if (!selected.length) {
                folder.setCustomValidity("The selected folder has no importable files.");
            } else if (selected.length > limitFiles) {
                folder.setCustomValidity("Choose up to 4,000 source files.");
            } else {
                paths.value = JSON.stringify(selected.map((file) => file.webkitRelativePath.slice(prefix.length)));
                if (selected.length < files.length) {
                    status.textContent = `${files.length - selected.length} private or generated files skipped.`;
                }
            }
        }
    }

    folder.addEventListener("change", () => {
        if (folder.files.length) archive.value = "";
        selectFolder();
    });
    archive.addEventListener("change", () => {
        if (archive.files.length) {
            folder.value = "";
            selectFolder();
        }
    });
    form.addEventListener("submit", (event) => {
        selectFolder();
        if (!folder.checkValidity()) {
            event.preventDefault();
            folder.reportValidity();
        } else if (folder.files.length && !name.value.trim()) {
            name.value = folder.files[0].webkitRelativePath.split("/")[0].slice(0, 120);
        }
    });
    form.addEventListener("formdata", (event) => {
        event.formData.delete("folder");
        for (const file of selected) event.formData.append("folder", file, file.name);
    });
})();
