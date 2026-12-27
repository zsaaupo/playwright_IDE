import { createWorkspaceEditor } from "./workspace-editor.js";

(() => {
    "use strict";

    const root = document.querySelector("[data-files-url]");
    if (!root) return;

    const find = (selector) => root.querySelector(selector);
    const tree = find("[data-file-tree]");
    const feedback = find("[data-file-feedback]");
    const selection = find("[data-file-selection]");
    const selectedLabel = find("[data-file-selected-label]");
    const download = find("[data-file-selected-download]");
    const searchForm = find("[data-file-search-form]");
    const searchInput = searchForm.elements.query;
    const dialog = find("[data-file-dialog]");
    const dialogForm = find("[data-file-dialog-form]");
    const dialogInput = dialogForm.elements.path;
    const dialogError = find("[data-file-dialog-error]");
    const dialogSubmit = find("[data-file-dialog-submit]");
    const dialogCancel = find("[data-file-dialog-cancel]");
    const token = find('input[name="csrfmiddlewaretoken"]').value;
    const urls = {
        entries: root.dataset.filesUrl,
        content: root.dataset.fileContentUrl,
        context: root.dataset.fileContextUrl,
        move: root.dataset.fileMoveUrl,
        search: root.dataset.fileSearchUrl,
        download: root.dataset.fileDownloadUrl,
    };

    const folders = new Map();
    const expanded = new Set([""]);
    let results = null;
    let selected = null;
    let pendingAction = null;
    let treeBusy = false;
    let dialogBusy = false;
    const code = createWorkspaceEditor(root, {
        read: readEditorFile,
        write: writeEditorFile,
        loadContext: () => request(urls.context),
        report: (message) => { feedback.textContent = message; },
    });

    function urlFor(endpoint, query = {}) {
        const url = new URL(endpoint, window.location.href);
        url.search = new URLSearchParams(query);
        return url;
    }

    async function request(endpoint, {query, method = "GET", data, raw = false} = {}) {
        const headers = {"Accept": raw ? "text/plain, application/json" : "application/json"};
        const multipart = data instanceof FormData;
        if (data !== undefined) {
            if (!multipart) headers["Content-Type"] = "application/json";
            headers["X-CSRFToken"] = token;
        }
        const response = await fetch(urlFor(endpoint, query), {
            method, headers, credentials: "same-origin",
            body: data === undefined || multipart ? data : JSON.stringify(data),
        });
        if (response.status === 204) return null;
        if (raw && response.ok) {
            const decoder = new TextDecoder("utf-8", {ignoreBOM: true});
            return {
                path: query.path, revision: response.headers.get("X-Workspace-Revision"),
                content: decoder.decode(await response.arrayBuffer()),
            };
        }
        const result = await response.json().catch(() => null);
        if (!response.ok) {
            const error = result?.error;
            const fieldError = Object.values(error?.fields || {}).flat().find((value) => typeof value === "string");
            const failure = new Error(fieldError || error?.message || "The file request could not be completed.");
            failure.code = error?.code;
            throw failure;
        }
        if (!result) throw new Error("The file service returned an unexpected response.");
        return result;
    }

    async function readEditorFile(path) {
        try {
            return await request(urls.content, {query: {path}});
        } catch (error) {
            if (error.code !== "file_too_large") throw error;
            return request(urls.content, {query: {path, raw: true}, raw: true});
        }
    }

    async function writeEditorFile(data) {
        const file = new Blob([data.content], {type: "text/plain; charset=utf-8"});
        if (file.size <= 256 * 1024) {
            try {
                return await request(urls.content, {method: "PUT", data});
            } catch (error) {
                if (error.code !== "file_too_large") throw error;
            }
        }
        const upload = new FormData();
        upload.append("path", data.path);
        upload.append("revision", data.revision);
        upload.append("file", file, "content.txt");
        return request(urls.content, {method: "PUT", data: upload});
    }

    function parentOf(path) {
        return path.slice(0, Math.max(0, path.lastIndexOf("/")));
    }

    function inside(path, ancestor) {
        return path === ancestor || path.startsWith(`${ancestor}/`);
    }

    function updateSelection() {
        selection.hidden = !selected;
        if (!selected) return;
        selectedLabel.textContent = selected.path;
        download.hidden = selected.kind !== "file";
        if (!download.hidden) download.href = urlFor(urls.download, {path: selected.path});
    }

    function renderEntries(entries, showPaths = false, folderPath = "") {
        const list = document.createElement("ul");
        for (const entry of entries) {
            const item = document.createElement("li");
            const button = document.createElement("button");
            const icon = document.createElement("span");
            const name = document.createElement("span");
            button.type = "button";
            button.className = "ide-file-row";
            button.dataset.entryPath = entry.path;
            button.setAttribute("aria-pressed", String(entry.path === selected?.path));
            button.title = entry.path;
            icon.setAttribute("aria-hidden", "true");
            icon.className = "ide-file-kind";
            icon.textContent = entry.kind === "folder" ? (expanded.has(entry.path) ? "▾" : "▸") : "·";
            name.textContent = showPaths ? entry.path : entry.name;
            if (entry.kind === "folder" && !showPaths) {
                button.setAttribute("aria-expanded", String(expanded.has(entry.path)));
            }
            button.append(icon, name);
            item.append(button);
            button.addEventListener("click", () => selectEntry(entry));
            if (entry.kind === "folder" && !showPaths && expanded.has(entry.path)) {
                const children = folders.get(entry.path)?.entries;
                if (children?.length) item.append(renderEntries(children, false, entry.path));
                else if (children) {
                    const empty = document.createElement("p");
                    empty.className = "ide-hint ide-file-empty";
                    empty.textContent = "Empty folder";
                    item.append(empty);
                }
            }
            list.append(item);
        }
        if (!showPaths && folders.get(folderPath)?.next_cursor) {
            const item = document.createElement("li");
            const more = document.createElement("button");
            more.type = "button";
            more.className = "ide-file-row";
            more.textContent = "Load more";
            more.setAttribute("aria-label", `Load more entries in ${folderPath || "the workspace root"}`);
            more.addEventListener("click", () => loadMore(folderPath));
            item.append(more);
            list.append(item);
        }
        return list;
    }

    function renderTree(focusPath = null) {
        const entries = results?.entries || folders.get("")?.entries || [];
        tree.replaceChildren(renderEntries(entries, results !== null));
        updateSelection();
        if (focusPath !== null) {
            const button = Array.from(tree.querySelectorAll("[data-entry-path]"))
                .find((row) => row.dataset.entryPath === focusPath);
            button?.focus({preventScroll: true});
        }
    }

    async function withTree(action) {
        if (treeBusy) return;
        treeBusy = true;
        tree.setAttribute("aria-busy", "true");
        try {
            await action();
        } catch (error) {
            feedback.textContent = error.message;
        } finally {
            treeBusy = false;
            tree.setAttribute("aria-busy", "false");
        }
    }

    function treeMessage() {
        if (results) {
            if (results.truncated) return "Showing a limited set of matches.";
            return results.entries.length ? "" : "No matching files or folders.";
        }
        if (Array.from(folders.values()).some((folder) => folder.truncated)) return "Some folders have more entries.";
        return folders.get("")?.entries.length ? "" : "This workspace is empty.";
    }

    async function loadMore(path) {
        await withTree(async () => {
            const folder = folders.get(path);
            if (!folder?.next_cursor) return;
            feedback.textContent = "Loading files…";
            const next = await request(urls.entries, {query: {path, cursor: folder.next_cursor}});
            folders.set(path, {...next, entries: [...folder.entries, ...next.entries]});
            renderTree(next.entries[0]?.path ?? path);
            feedback.textContent = treeMessage();
        });
    }

    async function readFolder(path, focusPath) {
        let page = await request(urls.entries, {query: {path}});
        const entries = [...page.entries];
        const minimum = folders.get(path)?.entries.length || 0;
        const prefix = path ? `${path}/` : "";
        const child = focusPath?.startsWith(prefix) && focusPath.slice(prefix.length).split("/")[0];
        const childPath = child ? prefix + child : null;
        let found = !childPath || entries.some((entry) => entry.path === childPath);
        while (page.next_cursor && (entries.length < minimum || !found)) {
            page = await request(urls.entries, {query: {path, cursor: page.next_cursor}});
            for (const entry of page.entries) entries.push(entry);
            if (!found) found = page.entries.some((entry) => entry.path === childPath);
        }
        return {...page, entries};
    }

    async function refreshTree(focusPath = null) {
        await withTree(async () => {
            feedback.textContent = "Loading files…";
            const next = new Map();
            const paths = [""];
            for (let index = 0; index < paths.length; index++) {
                const path = paths[index];
                const folder = await readFolder(path, focusPath);
                next.set(path, folder);
                for (const entry of folder.entries) {
                    if (entry.kind === "folder" && expanded.has(entry.path)) paths.push(entry.path);
                }
            }
            folders.clear();
            for (const [path, folder] of next) folders.set(path, folder);
            for (const path of expanded) {
                if (!folders.has(path)) expanded.delete(path);
            }
            if (selected && !Array.from(folders.values()).some((folder) =>
                folder.entries.some((entry) => entry.path === selected.path)
            )) selected = null;
            results = null;
            searchInput.value = "";
            renderTree(focusPath);
            feedback.textContent = treeMessage();
        });
    }

    function openAncestors(path) {
        let parent = parentOf(path);
        while (parent) {
            expanded.add(parent);
            parent = parentOf(parent);
        }
    }

    async function selectEntry(entry) {
        if (treeBusy) return;
        selected = entry;
        if (entry.kind === "file") {
            renderTree(entry.path);
            await code.open(entry.path);
            return;
        }
        if (results) {
            openAncestors(entry.path);
            expanded.add(entry.path);
            await refreshTree(entry.path);
            return;
        }
        if (expanded.delete(entry.path)) {
            renderTree(entry.path);
            return;
        }
        renderTree(entry.path);
        await withTree(async () => {
            feedback.textContent = "Loading folder…";
            const folder = await request(urls.entries, {query: {path: entry.path}});
            folders.set(entry.path, folder);
            expanded.add(entry.path);
            renderTree(entry.path);
            feedback.textContent = treeMessage();
        });
    }

    function dialogOptions(action) {
        const folder = selected?.kind === "folder" ? selected.path : parentOf(selected?.path || "");
        if (action === "new-file" || action === "new-folder") {
            const kind = action === "new-file" ? "file" : "folder";
            return {
                title: `New ${kind}`, description: folder ? `Create in ${folder}` : "Create in the workspace root.",
                label: "Name", submit: "Create", folder, kind,
            };
        }
        if (action === "rename") {
            return {title: "Rename", description: selected.path, label: "New name", submit: "Rename", value: selected.name};
        }
        if (action === "move") {
            return {
                title: "Move", description: selected.path, label: "Destination path, including the name",
                submit: "Move", value: selected.path,
            };
        }
        let description = selected.kind === "folder"
            ? `Delete ${selected.path} and all of its contents?`
            : `Delete ${selected.path}?`;
        if (code.hasDirtyWithin(selected.path)) {
            description += " This also discards unsaved edits in open tabs.";
        }
        return {title: "Delete workspace entry", description, submit: "Delete"};
    }

    function showDialog(action) {
        if (treeBusy || code.isBusy() || dialog.open) return;
        const creating = action === "new-file" || action === "new-folder";
        if (!creating && !selected) return;
        const options = dialogOptions(action);
        pendingAction = {action, options, entry: selected};
        find("[data-file-dialog-title]").textContent = options.title;
        find("[data-file-dialog-description]").textContent = options.description;
        find("[data-file-dialog-field]").textContent = options.label || "";
        find("[data-file-dialog-label]").hidden = !options.label;
        dialogInput.required = Boolean(options.label);
        dialogInput.value = options.value || "";
        dialogError.textContent = "";
        dialogSubmit.textContent = options.submit;
        dialog.showModal();
        if (options.label) {
            dialogInput.focus();
            if (action === "rename") dialogInput.select();
        } else {
            dialogCancel.focus();
        }
    }

    async function commitAction(operation) {
        const {action, options, entry} = operation;
        const value = dialogInput.value;
        if (action === "delete") {
            await request(urls.entries, {method: "DELETE", data: {path: entry.path}});
            selected = null;
            for (const folder of expanded) {
                if (inside(folder, entry.path)) expanded.delete(folder);
            }
            code.removePath(entry.path);
            return;
        }
        if (action !== "move" && /[\\/]/.test(value)) throw new Error("Enter a single file or folder name.");
        if (options.kind) {
            const path = options.folder ? `${options.folder}/${value}` : value;
            selected = await request(urls.entries, {method: "POST", data: {path, kind: options.kind}});
            code.refreshContext();
        } else {
            const folder = parentOf(entry.path);
            const destination = action === "move" || !folder ? value : `${folder}/${value}`;
            selected = await request(urls.move, {method: "POST", data: {path: entry.path, destination}});
            code.movePath(entry.path, selected.path);
        }
        openAncestors(selected.path);
    }

    for (const button of root.querySelectorAll("[data-file-action]")) {
        button.addEventListener("click", () => showDialog(button.dataset.fileAction));
    }

    dialogCancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", (event) => {
        if (dialogBusy) event.preventDefault();
    });
    dialogForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (dialogBusy || !pendingAction) return;
        dialogBusy = true;
        dialogSubmit.disabled = dialogCancel.disabled = true;
        dialogError.textContent = "";
        const operation = pendingAction;
        try {
            await commitAction(operation);
            const path = selected?.path || null;
            dialog.close();
            await refreshTree(path);
            if (operation.action === "new-file" && path) await code.open(path);
        } catch (error) {
            dialogError.textContent = error.message;
        } finally {
            dialogBusy = false;
            dialogSubmit.disabled = dialogCancel.disabled = false;
        }
    });

    searchForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        const query = searchInput.value.trim();
        if (!query) {
            await refreshTree();
            return;
        }
        await withTree(async () => {
            feedback.textContent = "Searching…";
            results = await request(urls.search, {query: {query}});
            renderTree();
            feedback.textContent = treeMessage();
        });
    });

    find("[data-file-refresh]").addEventListener("click", () => refreshTree());
    root.addEventListener("workspace-proposal-applied", (event) => {
        code.refreshSavedPath(event.detail.path);
        refreshTree();
    });
    refreshTree();
})();
