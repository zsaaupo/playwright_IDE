(() => {
    "use strict";

    const form = document.querySelector("[data-project-import]");
    if (!form) return;

    const {archive, folder, paths, name} = form.elements;

    function selectFolder() {
        folder.setCustomValidity("");
        const files = Array.from(folder.files);
        paths.value = "";
        if (!files.length) return;
        const first = files[0].webkitRelativePath?.split("/")[0];
        const prefix = `${first}/`;
        if (!first || files.some((file) => !file.webkitRelativePath?.startsWith(prefix))) {
            folder.setCustomValidity("Choose a folder with a supported browser, or upload it as a ZIP.");
        } else {
            paths.value = JSON.stringify(files.map((file) => file.webkitRelativePath.slice(prefix.length)));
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
        if (paths.value) {
            event.formData.delete("paths");
            event.formData.set("path_manifest", new Blob([paths.value], {type: "application/json"}), "paths.json");
        }
    });
})();
