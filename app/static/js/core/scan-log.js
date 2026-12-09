// The live log of the two Scan engine windows: Copy log, and a log whose last lines can always be scrolled to.

async function copyScanLog(id) {
    const node = document.getElementById(id);
    const text = node ? String(node.textContent || "").trim() : "";
    if (!text || text === "Idle.") return notify("The log is empty.", "warning");
    try {
        if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
        else copyPlainText(text);
        notify("Scan log copied.", "info");
    } catch (error) {
        try {
            copyPlainText(text);
            notify("Scan log copied.", "info");
        } catch (fallback) {
            notify("The log could not be copied. Select it and copy it by hand.", "error");
        }
    }
}

// The window's own scroll area holds the log, and a bar with the buttons stays fixed at its foot. A log scrolled to
// its end could still have its last lines under that bar, and the scroll stopped there: the log does not hand the
// scroll on to the window. When the log is at its end, the window is moved just enough to show the last line.
function revealScanLogEnd(node) {
    if (!node) return;
    const atEnd = node.scrollHeight - node.scrollTop - node.clientHeight < 4;
    if (!atEnd) return;
    const body = node.closest(".modal-body");
    const bar = body ? body.querySelector(".scan-sticky") : null;
    if (!body || !bar) return;
    const hidden = node.getBoundingClientRect().bottom - bar.getBoundingClientRect().top;
    if (hidden > 0) body.scrollTop += hidden + 8;
}

["scan-log", "video-scan-log"].forEach((id) => {
    document.addEventListener("scroll", (event) => {
        if (event.target && event.target.id === id) revealScanLogEnd(event.target);
    }, true);
});
