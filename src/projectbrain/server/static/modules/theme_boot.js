/**
 * Pre-paint color-scheme bootstrap (INV-WF-12: Zero-Inline-Script CSP).
 *
 * Loaded synchronously in <head> right after <meta name="color-scheme"> so the
 * saved user preference ("light" | "dark" | "light dark") applies before first
 * paint without requiring `'unsafe-inline'` in `script-src`.
 */
(function () {
    "use strict";
    try {
        var meta = document.querySelector('meta[name="color-scheme"]');
        if (!meta) return;
        var stored = window.localStorage.getItem("pb-color-scheme");
        meta.content = (stored === "light" || stored === "dark" || stored === "light dark")
            ? stored
            : "light dark";
    } catch (_) {
        // Ignore storage/DOM access errors (e.g., restricted sandbox or private mode).
    }
})();
