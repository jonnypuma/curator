// Left out: files a scan did not add because they are too short to be a film or an episode. Add anyway lets one in.

state.leftOut = { items: [] };

async function openLeftOut() {
    document.getElementById("leftout-modal").classList.remove("hidden");
    await loadLeftOut();
}

async function loadLeftOut() {
    const data = await api("/api/v1/left-out");
    state.leftOut.items = data.items || [];
    state.leftOut.limits = { movie: data.min_movie_minutes, episode: data.min_episode_minutes };
    renderLeftOut();
}

function leftOutLength(seconds) {
    const total = Number(seconds) || 0;
    return total >= 60 ? `${Math.floor(total / 60)} min ${String(total % 60).padStart(2, "0")} s` : `${total} s`;
}

function leftOutRow(item) {
    return `<tr data-key="${escapeHtml(item.path)}">
        <td><strong>${escapeHtml(item.name || "")}</strong><br><small class="mono muted">${escapeHtml(item.path || "")}</small></td>
        <td class="queue-fit">${item.kind === "episode" ? "Episode" : "Film"}</td>
        <td class="queue-fit">${escapeHtml(leftOutLength(item.seconds))}</td>
        <td class="queue-fit">${escapeHtml(typeof fmtSize === "function" ? fmtSize(item.size_bytes) || "" : "")}</td>
        <td class="queue-fit">${escapeHtml(String(item.noted_at || "").replace("T", " ").slice(0, 16))}</td>
        <td class="queue-fit"><button type="button" data-action="leftout-allow" data-path="${escapeHtml(item.path)}">Add anyway</button></td>
    </tr>`;
}

function renderLeftOut() {
    const items = state.leftOut.items;
    const limits = state.leftOut.limits || {};
    document.getElementById("leftout-summary").textContent =
        `A new file shorter than ${Number(limits.movie) || 0} min (film) or ${Number(limits.episode) || 0} min (episode) is not added to the library. `
        + "Change the lengths under Settings, Files, Shortest film and episode. Nothing here is deleted.";
    document.getElementById("leftout-list").innerHTML = items.length
        ? `<table class="queue-table"><thead><tr><th>File</th><th>As</th><th>Length</th><th>Size</th><th>Left out</th><th></th></tr></thead><tbody>${items.map(leftOutRow).join("")}</tbody></table>`
        : `<p class="muted">No file is left out.</p>`;
}

async function allowLeftOut(path) {
    const data = await api("/api/v1/left-out/allow", { method: "POST", body: { paths: [path] } });
    // Take the row out of what the page holds; the list is not read again.
    state.leftOut.items = state.leftOut.items.filter((item) => item.path !== path);
    renderLeftOut();
    notify(data.queued ? "It is being added: its folder is being scanned." : "It will be added by the next scan of its folder.", "success");
}

function onLeftOutAction(name, action) {
    if (name === "leftout-open") return runAction(openLeftOut);
    if (name === "leftout-refresh") return runAction(loadLeftOut);
    if (name === "leftout-allow") return runAction(() => allowLeftOut(action.dataset.path), "Adding…");
    return false;
}
