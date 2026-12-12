// Tools, Player health: can each player read its own library right now?

async function openPlayerHealth() {
    document.getElementById("health-modal").classList.remove("hidden");
    await loadPlayerHealth();
}

async function loadPlayerHealth() {
    document.getElementById("health-list").innerHTML = `<p class="muted">Asking each player…</p>`;
    const data = await api("/api/v1/players/health");
    document.getElementById("health-list").innerHTML = playerHealthHtml(data.results || []);
}

function playerHealthHtml(results) {
    const rows = results.map((item) => {
        const state = item.ok === null ? "Not set up" : item.ok ? "Well" : "Problem";
        const tone = item.ok === null ? "muted" : item.ok ? "health-ok" : "health-bad";
        const waiting = Number(item.waiting) || 0;
        const retry = waiting
            ? `<br><small>${waiting} update${waiting === 1 ? "" : "s"} wait${waiting === 1 ? "s" : ""} for a retry.</small> <button type="button" class="btn-ghost" data-action="health-retry">Retry now</button>`
            : "";
        const restart = item.player === "kodi" && item.ok !== null
            ? ` <button type="button" class="btn-ghost" data-action="health-restart-kodi">Restart Kodi</button>`
            : "";
        return `<tr><td><strong>${escapeHtml(item.name || item.player || "")}</strong></td><td class="queue-fit ${tone}">${state}</td><td>${escapeHtml(item.message || "")}${retry}${restart}</td></tr>`;
    }).join("");
    return `<table class="compare-table"><thead><tr><th>Player</th><th>State</th><th>What it says</th></tr></thead><tbody>${rows}</tbody></table>`;
}

async function retryFromPlayerHealth() {
    const data = await api("/api/v1/queue/library/retry-failed", { method: "POST", body: {} });
    notify(`${Number(data.queued) || 0} update${Number(data.queued) === 1 ? "" : "s"} queued again.`, "info");
    await loadPlayerHealth();
}

function askRestartKodi() {
    askDanger("Restart Kodi?", "Curator tells Kodi to quit. Its container has to start it again by itself (restart: unless-stopped); if it does not, Kodi stays off until you start it. A library update that is running there stops.", "Restart Kodi",
        async () => {
            const data = await api("/api/v1/players/kodi/restart", { method: "POST", body: {} });
            notify(data.message || "Kodi was told to quit.", "info");
        }, true);
}

function onHealthAction(name) {
    if (name === "health-restart-kodi") return askRestartKodi();
    if (name === "health-refresh") return runAction(loadPlayerHealth, "Asking each player…");
    if (name === "health-retry") return runAction(retryFromPlayerHealth, "Queuing…");
    return false;
}

// Why? on a library row: its status, its Duplicate pill, files left out of it and what the players were sent.
async function openWhy(kind, id) {
    const data = await api(`/api/v1/why/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`);
    document.getElementById("why-title").textContent = `Why? ${data.title || ""}`.trim();
    document.getElementById("why-body").innerHTML = whyHtml(data);
    document.getElementById("why-modal").classList.remove("hidden");
}

function whyHtml(data) {
    const path = data.path ? `<p class="mono muted">${escapeHtml(data.path)}</p>` : "";
    return path + (data.sections || []).map((section) => {
        const lines = (section.lines || []).length
            ? `<ul>${section.lines.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>`
            : `<p class="muted">${escapeHtml(section.empty || "")}</p>`;
        return `<h3>${escapeHtml(section.heading)}</h3>${lines}`;
    }).join("");
}
