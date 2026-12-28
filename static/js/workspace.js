(() => {
    "use strict";

    const root = document.querySelector("[data-workspace]");
    if (!root) return;

    const body = root.querySelector("[data-ide-body]");
    const center = root.querySelector("[data-ide-center]");
    const editor = root.querySelector("#ide-editor");
    const scrim = root.querySelector("[data-scrim]");
    const narrow = window.matchMedia("(max-width: 780px)");
    const storageKey = `eqa.workspace.layout.${root.dataset.user}`;
    const panels = {
        explorer: root.querySelector("#ide-explorer"),
        assistant: root.querySelector("#ide-assistant"),
        panel: root.querySelector("#ide-panel"),
    };
    const tabs = Array.from(root.querySelectorAll("[data-tab]"));
    const tabList = tabs[0].parentElement;
    const menus = Array.from(root.querySelectorAll(".ide-menu"));
    const toggles = Array.from(root.querySelectorAll("[data-toggle]"));
    const expandButtons = Array.from(root.querySelectorAll("[data-expand]"));
    const sizing = {
        explorer: {key: "explorerWidth", css: "--explorer-width", min: 176, max: 420, ratio: 0.30, sign: 1},
        assistant: {key: "assistantWidth", css: "--assistant-width", min: 208, max: 480, ratio: 0.35, sign: -1},
        panel: {key: "panelHeight", css: "--panel-height", min: 108, max: 560, ratio: 0.65, sign: -1},
    };
    const sashes = Object.fromEntries(
        Object.keys(sizing).map((name) => [name, root.querySelector(`[data-sash="${name}"]`)])
    );
    const defaults = {
        explorer: true, assistant: true, panel: true, expanded: false,
        explorerWidth: 232, assistantWidth: 286, panelHeight: 218, tab: "terminal",
    };
    let mobileDrawer = "";
    let drag = null;

    function readLayout() {
        const result = {...defaults};
        try {
            const saved = JSON.parse(localStorage.getItem(storageKey)) || {};
            for (const key of ["explorer", "assistant", "panel", "expanded"]) {
                if (typeof saved[key] === "boolean") result[key] = saved[key];
            }
            for (const {key} of Object.values(sizing)) {
                if (Number.isFinite(saved[key])) result[key] = saved[key];
            }
            if (tabs.some((tab) => tab.dataset.tab === saved.tab)) result.tab = saved.tab;
        } catch {
            // The layout remains usable when storage is blocked or holds invalid data.
        }
        return result;
    }

    const layout = readLayout();

    function saveLayout() {
        try {
            localStorage.setItem(storageKey, JSON.stringify(layout));
        } catch {
            // Panel controls work for this page even when preferences cannot be saved.
        }
    }

    function sizeRange(name) {
        const {min, max, ratio} = sizing[name];
        const extent = name === "panel" ? center.clientHeight : body.clientWidth;
        const high = Math.max(1, Math.min(max, Math.floor(extent * ratio)));
        return {low: Math.min(min, high), high};
    }

    function clampSize(name, value) {
        const {low, high} = sizeRange(name);
        return Math.round(Math.min(high, Math.max(low, value)));
    }

    function applySizes() {
        for (const [name, {css, key}] of Object.entries(sizing)) {
            const {low, high} = sizeRange(name);
            const value = clampSize(name, layout[key]);
            root.style.setProperty(css, `${value}px`);
            sashes[name].setAttribute("aria-valuemin", low);
            sashes[name].setAttribute("aria-valuemax", high);
            sashes[name].setAttribute("aria-valuenow", value);
            sashes[name].setAttribute("aria-valuetext", `${value} pixels`);
        }
    }

    function isVisible(name) {
        if (name !== "panel" && narrow.matches) return mobileDrawer === name;
        return layout[name];
    }

    function render() {
        const expanded = layout.panel && layout.expanded;
        root.dataset.explorerVisible = isVisible("explorer");
        root.dataset.assistantVisible = isVisible("assistant");
        root.dataset.panelVisible = layout.panel;
        root.dataset.panelExpanded = expanded;
        root.dataset.drawer = mobileDrawer;
        for (const [name, panel] of Object.entries(panels)) {
            panel.hidden = !isVisible(name);
            sashes[name].hidden = !isVisible(name) || (name === "panel" ? expanded : narrow.matches);
        }
        editor.hidden = expanded;
        scrim.hidden = !narrow.matches || !mobileDrawer;
        center.inert = !scrim.hidden;
        for (const button of toggles) {
            button.setAttribute("aria-expanded", isVisible(button.dataset.toggle));
        }
        for (const button of expandButtons) {
            const label = expanded ? "Restore panel" : "Maximize panel";
            button.setAttribute("aria-expanded", expanded);
            const text = button.querySelector("[data-expand-label]");
            if (text) {
                text.textContent = label;
            } else {
                button.setAttribute("aria-label", label);
                button.title = label;
                button.textContent = expanded ? "↧" : "↥";
            }
        }
        for (const tab of tabs) {
            const selected = tab.dataset.tab === layout.tab;
            tab.setAttribute("aria-selected", selected);
            tab.tabIndex = selected ? 0 : -1;
            document.getElementById(tab.getAttribute("aria-controls")).hidden = !selected;
        }
        applySizes();
    }

    root.addEventListener("workspace-show-assistant", () => {
        if (!isVisible("assistant")) togglePanel("assistant");
    });

    function togglePanel(name) {
        const opening = !isVisible(name);
        const drawer = name !== "panel" && narrow.matches;
        const focusWasInside = panels[name].contains(document.activeElement);
        const focusWasInDrawer = name === "panel" && mobileDrawer && panels[mobileDrawer].contains(document.activeElement);
        if (drawer) {
            mobileDrawer = opening ? name : "";
        } else {
            layout[name] = opening;
            if (name === "panel") {
                mobileDrawer = "";
                if (!opening) layout.expanded = false;
            }
            saveLayout();
        }
        render();
        if (drawer && opening) {
            panels[name].querySelector("[data-drawer-close]").focus();
        } else if (focusWasInDrawer || (!opening && (drawer || focusWasInside))) {
            root.querySelector(`[data-activity="${name}"]`).focus();
        }
    }

    function toggleExpanded() {
        const focusWasInDrawer = mobileDrawer && panels[mobileDrawer].contains(document.activeElement);
        mobileDrawer = "";
        layout.expanded = !layout.panel || !layout.expanded;
        layout.panel = true;
        render();
        if (focusWasInDrawer) root.querySelector("[data-expand-icon]").focus();
        saveLayout();
    }

    function selectTab(tab, focus = false) {
        mobileDrawer = "";
        layout.panel = true;
        layout.tab = tab.dataset.tab;
        render();
        if (focus) tab.focus();
        saveLayout();
    }

    function closeMenu(menu, focus = false) {
        menu.open = false;
        if (focus) menu.querySelector("summary").focus();
    }

    function closeContainingMenu(control) {
        const menu = control.closest(".ide-menu");
        if (menu) closeMenu(menu, true);
    }

    for (const menu of menus) {
        menu.addEventListener("toggle", () => {
            if (menu.open) {
                for (const other of menus) {
                    if (other !== menu && other.open) closeMenu(other);
                }
            }
        });
    }

    document.addEventListener("click", (event) => {
        if (!event.target.closest?.(".ide-menu")) {
            for (const menu of menus) {
                if (menu.open) closeMenu(menu);
            }
        }
    });

    for (const button of toggles) {
        button.addEventListener("click", () => {
            closeContainingMenu(button);
            togglePanel(button.dataset.toggle);
        });
    }

    for (const button of expandButtons) {
        button.addEventListener("click", () => {
            closeContainingMenu(button);
            toggleExpanded();
        });
    }

    for (const button of root.querySelectorAll("[data-reveal-tab]")) {
        button.addEventListener("click", () => {
            closeContainingMenu(button);
            selectTab(tabs.find((tab) => tab.dataset.tab === button.dataset.revealTab), true);
        });
    }

    scrim.addEventListener("click", () => {
        if (mobileDrawer) togglePanel(mobileDrawer);
    });
    for (const tab of tabs) tab.addEventListener("click", () => selectTab(tab));
    tabList.addEventListener("keydown", (event) => {
        const current = tabs.indexOf(event.target);
        const steps = {ArrowLeft: -1, ArrowRight: 1};
        if (current < 0 || !(event.key in steps || event.key === "Home" || event.key === "End")) return;
        event.preventDefault();
        let next = (current + (steps[event.key] || 0) + tabs.length) % tabs.length;
        if (event.key === "Home") next = 0;
        if (event.key === "End") next = tabs.length - 1;
        selectTab(tabs[next], true);
    });

    for (const [name, sash] of Object.entries(sashes)) {
        const {key, sign} = sizing[name];
        const verticalSize = name === "panel";
        const coordinate = verticalSize ? "clientY" : "clientX";
        const backward = verticalSize ? "ArrowUp" : "ArrowLeft";
        const forward = verticalSize ? "ArrowDown" : "ArrowRight";

        sash.addEventListener("pointerdown", (event) => {
            if (drag || event.button !== 0) return;
            event.preventDefault();
            sash.focus({preventScroll: true});
            drag = {
                sash, pointer: event.pointerId, origin: event[coordinate],
                size: clampSize(name, layout[key]),
            };
            sash.setPointerCapture(event.pointerId);
            sash.dataset.dragging = "true";
            root.dataset.resizing = "true";
        });
        sash.addEventListener("pointermove", (event) => {
            if (drag?.sash !== sash || drag.pointer !== event.pointerId) return;
            layout[key] = clampSize(name, drag.size + (event[coordinate] - drag.origin) * sign);
            applySizes();
        });
        const finishResize = (event) => {
            if (drag?.sash !== sash || drag.pointer !== event.pointerId) return;
            drag = null;
            delete sash.dataset.dragging;
            delete root.dataset.resizing;
            saveLayout();
        };
        for (const eventName of ["pointerup", "pointercancel", "lostpointercapture"]) {
            sash.addEventListener(eventName, finishResize);
        }
        sash.addEventListener("keydown", (event) => {
            if (![backward, forward, "Home", "End"].includes(event.key)) return;
            event.preventDefault();
            const {low, high} = sizeRange(name);
            let size = clampSize(name, layout[key]);
            if (event.key === "Home") size = low;
            else if (event.key === "End") size = high;
            else size += (event.key === forward ? sign : -sign) * (event.shiftKey ? 32 : 12);
            layout[key] = clampSize(name, size);
            applySizes();
            saveLayout();
        });
    }

    const shortcuts = {KeyE: "explorer", KeyA: "assistant", KeyT: "panel"};
    document.addEventListener("keydown", (event) => {
        if (root.querySelector("dialog[open]")) return;
        if (event.key === "Escape") {
            const openMenu = menus.find((menu) => menu.open);
            if (openMenu) {
                event.preventDefault();
                closeMenu(openMenu, true);
            } else if (narrow.matches && mobileDrawer) {
                event.preventDefault();
                togglePanel(mobileDrawer);
            }
            return;
        }
        if (!event.altKey || !event.shiftKey || event.ctrlKey || event.metaKey || event.repeat) return;
        if (event.code in shortcuts) {
            event.preventDefault();
            togglePanel(shortcuts[event.code]);
        } else if (event.code === "KeyM") {
            event.preventDefault();
            toggleExpanded();
        }
    });

    const themeForm = root.querySelector("[data-theme-form]");
    const theme = themeForm.elements.theme;
    const feedback = root.querySelector("[data-workspace-feedback]");
    themeForm.addEventListener("submit", (event) => event.preventDefault());
    theme.addEventListener("change", async () => {
        const previous = document.documentElement.dataset.theme;
        const choice = theme.value;
        theme.disabled = true;
        feedback.textContent = "Saving theme…";
        try {
            const response = await fetch(themeForm.action, {
                method: "PATCH",
                credentials: "same-origin",
                headers: {
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "X-CSRFToken": themeForm.elements.csrfmiddlewaretoken.value,
                },
                body: JSON.stringify({theme: choice}),
            });
            if (!response.ok) throw new Error("Theme save failed");
            document.documentElement.dataset.theme = choice;
            feedback.textContent = "Theme saved.";
        } catch {
            theme.value = previous;
            feedback.textContent = "Theme could not be saved. Try again.";
        } finally {
            theme.disabled = false;
        }
    });

    narrow.addEventListener("change", () => {
        mobileDrawer = "";
        render();
    });
    window.addEventListener("resize", applySizes);
    render();
})();
