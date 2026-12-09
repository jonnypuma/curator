// Tools, Combine split albums: an album whose tracks ended up in several folders is put back into one.

async function openSplitAlbums() {
    document.getElementById("split-modal").classList.remove("hidden");
    document.getElementById("split-list").innerHTML = `<p class="muted">Looking for albums in several folders…</p>`;
    document.getElementById("split-summary").textContent = "";
    await loadSplitAlbums();
}

async function loadSplitAlbums() {
    const data = await api("/api/split-albums");
    state.splitAlbums = data.groups || [];
    renderSplitAlbums();
    const done = await api("/api/split-albums/undo");
    document.getElementById("split-undo").innerHTML = splitUndoHtml(done.combines || []);
}

// What was combined before, each with a way back.
function splitUndoHtml(combines) {
    if (!combines.length) return "";
    const rows = combines.slice(0, 60).map((item) =>
        `<tr><td class="queue-fit">${escapeHtml(item.at || "")}</td><td><strong>${escapeHtml(`${item.artist || ""} — ${item.title || ""}`)}</strong><br>`
        + `<small class="mono muted">${escapeHtml((item.from || []).join("  +  "))}</small></td>`
        + `<td class="queue-fit">${Number(item.tracks) || 0} track${Number(item.tracks) === 1 ? "" : "s"}</td>`
        + `<td class="queue-fit"><button type="button" class="btn-ghost" data-action="split-undo" data-id="${escapeHtml(item.id)}">Undo</button></td></tr>`).join("");
    return `<h3>Combined earlier</h3><p class="muted">Undo moves the files back into the folders they came from and reads those folders again. Artwork and .nfo files of a removed folder are in the recycle bin.</p>`
        + `<table class="compare-table"><tbody>${rows}</tbody></table>`;
}

async function undoSplitCombine(id) {
    const done = await api("/api/split-albums/undo", { method: "POST", body: { id } });
    notify(`${Number(done.back) || 0} file${Number(done.back) === 1 ? "" : "s"} moved back${Number(done.skipped) ? `, ${done.skipped} left where they are` : ""}. Those folders are read again now.`, "info");
    const folders = (done.folders || []).filter(Boolean);
    if (folders.length && Number(done.back)) {
        try {
            await api("/api/scan", { method: "POST", body: { mode: "incremental", albums: folders } });
        } catch (error) {
            notify(`Rescan those folders yourself: ${error.message}`, "warning");
        }
    }
    await loadSplitAlbums();
    if (typeof pollSystem === "function") pollSystem();
}

// How many tracks the folders hold together against how many the release has.
function splitCountText(group) {
    const have = Number(group.tracks) || 0;
    const expected = Number(group.expected) || 0;
    const folders = `${(group.folders || []).length} folders, ${have} track${have === 1 ? "" : "s"} together`;
    if (!expected) return `${folders}. The number of tracks on the release is not known${group.matched ? "" : " (the album is not matched to a release)"}.`;
    if (have === expected) return `${folders}: all ${expected} tracks of the release.`;
    if (have < expected) return `${folders} of the ${expected} on the release. ${expected - have} missing${group.missing ? `: track ${group.missing}` : ""}.`;
    return `${folders}, and the release has ${expected}. ${have - expected} more than expected.`;
}

function splitCountClass(group) {
    const have = Number(group.tracks) || 0;
    const expected = Number(group.expected) || 0;
    return !expected ? "muted" : have === expected ? "split-complete" : "split-short";
}

function tickSplitAlbums(on) {
    document.querySelectorAll(".split-tick").forEach((box) => { box.checked = on; });
    updateSplitCount();
}

function updateSplitCount() {
    const ticked = document.querySelectorAll(".split-tick:checked").length;
    const button = document.getElementById("split-confirm");
    if (!button) return;
    button.disabled = !ticked;
    button.textContent = ticked ? `Combine ${ticked} ticked album${ticked === 1 ? "" : "s"}` : "Combine ticked albums";
}

function splitGroupHtml(group, index) {
    const folders = (group.folders || []).map((folder) => {
        const stays = folder.id === group.keep_id;
        return `<tr><td>${stays ? "<strong>Stays</strong>" : "Moves in"}</td><td class="mono">${escapeHtml(folder.name || folder.path || "")}</td>`
            + `<td class="queue-fit">${Number(folder.tracks) || 0} track${Number(folder.tracks) === 1 ? "" : "s"}</td><td>${escapeHtml(folder.where || "")}</td><td class="queue-fit">${escapeHtml(folder.audio || "")}</td></tr>`;
    }).join("");
    const title = `${group.artist || ""} — ${group.title || ""}${group.year ? ` (${group.year})` : ""}`;
    const why = group.release
        ? `Every folder is matched to the same <a href="https://musicbrainz.org/release/${escapeHtml(group.release)}" target="_blank" rel="noopener">MusicBrainz release</a>, and no track is in two of them.`
        : "None of the folders is matched to a release. They have the same title and year, and no track is in two of them.";
    const caution = group.alike ? "" : `<p class="split-short">The folder names differ in more than a number, so these may be separate downloads (another disc, a promo, a remix album) that were matched to the same release, not one album a rename pulled apart. Not ticked: check before you combine.</p>`;
    return `<div class="ins-card ins-wide"><label class="choice"><input type="checkbox" class="split-tick" data-index="${index}" ${group.alike ? "checked" : ""}> <strong>${escapeHtml(title)}</strong></label>`
        + `<p class="muted">${why}</p>${caution}`
        + `<p class="${splitCountClass(group)}">${escapeHtml(splitCountText(group))}</p>`
        + `<table class="compare-table"><tbody>${folders}</tbody></table></div>`;
}

function renderSplitAlbums() {
    const groups = state.splitAlbums || [];
    const folders = groups.reduce((sum, group) => sum + (group.folders || []).length, 0);
    document.getElementById("split-summary").textContent = groups.length
        ? `${groups.length} album${groups.length === 1 ? "" : "s"} in ${folders} folders. Ticked: the ones whose folder names differ only in a number, as a rename with a bitrate leaves them.`
        : "";
    document.getElementById("split-list").innerHTML = groups.map(splitGroupHtml).join("")
        || `<p class="muted">No album is split over several folders.</p>`;
    updateSplitCount();
}

async function combineSplitAlbums() {
    const groups = state.splitAlbums || [];
    const picked = [...document.querySelectorAll(".split-tick:checked")].map((box) => groups[Number(box.dataset.index)]).filter(Boolean);
    if (!picked.length) return;
    const button = document.getElementById("split-confirm");
    button.disabled = true;
    const kept = [];
    let tracks = 0;
    let failed = 0;
    for (let index = 0; index < picked.length; index += 1) {
        const group = picked[index];
        button.textContent = `Combining ${index + 1} of ${picked.length}…`;
        try {
            const done = await api("/api/split-albums/combine", { method: "POST", body: { album_ids: group.folders.map((folder) => folder.id), keep_id: group.keep_id } });
            kept.push(done.path);
            tracks += Number(done.tracks) || 0;
            if (Number(done.set_aside)) notify(`${group.title}: ${done.set_aside} file${Number(done.set_aside) === 1 ? "" : "s"} with a name already in the folder that stays (artwork, .nfo, .cue) ${Number(done.set_aside) === 1 ? "was" : "were"} kept in “${done.aside_folder}”. Look through them and delete what you do not need.`, "info");
            if ((done.kept_folders || []).length) notify(`${group.title}: ${done.kept_folders.length} folder${done.kept_folders.length === 1 ? " was" : "s were"} left, a file with the same name was already in the folder that stays.`, "warning");
        } catch (error) {
            failed += 1;
            notify(`${group.title}: ${error.message}`, "error");
        }
    }
    notify(`${kept.length} album${kept.length === 1 ? "" : "s"} combined, ${tracks} track${tracks === 1 ? "" : "s"} moved${failed ? `, ${failed} failed` : ""}. Only the combined folders are read again now, and the players are asked to update only those artists.`, failed ? "warning" : "success");
    if (kept.length) {
        try {
            // Incremental: only what changed in these folders is read. The scan is of these albums, not of the library.
            await api("/api/scan", { method: "POST", body: { mode: "incremental", albums: kept } });
        } catch (error) {
            notify(`Rescan the combined albums yourself: ${error.message}`, "warning");
        }
    }
    await loadSplitAlbums();
    if (typeof pollSystem === "function") pollSystem();
}

function onSplitAction(name, action) {
    if (name === "split-refresh") return runAction(loadSplitAlbums, "Looking for albums in several folders…");
    if (name === "split-undo") return runAction(() => undoSplitCombine(action.dataset.id), "Moving the files back…");
    if (name === "split-all") return tickSplitAlbums(true);
    if (name === "split-none") return tickSplitAlbums(false);
    if (name === "split-complete-only") {
        const groups = state.splitAlbums || [];
        document.querySelectorAll(".split-tick").forEach((box) => {
            const group = groups[Number(box.dataset.index)] || {};
            box.checked = !!Number(group.expected) && Number(group.tracks) === Number(group.expected);
        });
        return updateSplitCount();
    }
    if (name === "split-confirm") return runAction(combineSplitAlbums);
    return false;
}

document.addEventListener("change", (event) => {
    if (event.target.classList && event.target.classList.contains("split-tick")) updateSplitCount();
});
