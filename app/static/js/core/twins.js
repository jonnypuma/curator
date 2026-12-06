// The window behind a show's Duplicate pill when another folder holds the same show.

state.twins = { id: "", shows: [], undo: null };

async function openTwinShows(id) {
    state.twins.id = id;
    state.twins.undo = null;
    document.getElementById("twin-modal").classList.remove("hidden");
    await loadTwinShows();
}

async function loadTwinShows() {
    const data = await api(`/api/v1/twin-shows/${encodeURIComponent(state.twins.id)}`);
    state.twins.shows = data.shows || [];
    renderTwinShows();
}

function renderTwinShows() {
    const shows = state.twins.shows;
    const first = shows[0] || {};
    const undo = state.twins.undo
        ? `<div class="ins-card ins-wide"><button type="button" class="btn-ghost" data-action="twin-undo">Undo not duplicates</button></div>`
        : "";
    const cards = shows.map((show) => {
        const ids = [show.tvdb_id && `TVDB ${show.tvdb_id}`, show.tmdb_id && `TMDB ${show.tmdb_id}`, show.imdb_id].filter(Boolean).join(" · ");
        return compareCardHtml({
            id: show.id,
            name: `${show.title || ""}${show.year ? ` (${show.year})` : ""}`,
            lines: [
                escapeHtml(`${Number(show.seasons) || 0} seasons · ${Number(show.episodes) || 0} episodes${Number(show.missing) ? ` · ${Number(show.missing)} missing` : ""} · ${fmtSize(show.size_bytes)}`),
                escapeHtml([show.resolutions || "Not read yet", ids].filter(Boolean).join(" · ")),
            ],
            path: show.path || "",
            del: `data-action="twin-delete" data-id="${escapeHtml(show.id)}"`,
            delTitle: "Delete this show folder from disk",
            remove: `data-action="twin-remove" data-id="${escapeHtml(show.id)}"`,
            extra: shows.length > 1
                ? `<button type="button" class="btn-ghost" data-action="twin-merge" data-id="${escapeHtml(show.id)}" title="Keep this folder and move the files of the other folder${shows.length > 2 ? "s" : ""} into it">Merge into this folder…</button>`
                : "",
        });
    }).join("");
    const shared = shows.length > 1 ? compareSharedIds(first, shows[1], [["tvdb_id", "TheTVDB id"], ["tmdb_id", "TMDB id"], ["imdb_id", "IMDb id"]]) : [];
    const reason = shows.length > 1
        ? `Folders that hold one show: ${shared.length ? `the same ${shared.join(" and ")}` : "the same title and year"}, and the same name once a year or country in brackets is left out.`
        : "";
    const actions = compareDismissButtons(shows.map((show) => ({ ...show, label: show.path })),
        (left, right) => `data-action="twin-dismiss" data-left="${escapeHtml(left.id)}" data-right="${escapeHtml(right.id)}"`);
    document.getElementById("twin-list").innerHTML = undo + compareGroupHtml({ reason, cards, actions })
        + (shows.length > 1 ? "" : `<p class="muted">No other folder holds this show now.</p>`);
}

function applyTwinMarks(marks) {
    (marks || []).forEach((mark) => {
        const show = (state.video.shows || []).find((row) => row.id === mark.id);
        if (show) Object.assign(show, { duplicate_show: mark.duplicate_show, duplicate_release: mark.duplicate_release });
    });
    if (typeof renderVideoList === "function") renderVideoList();
}

async function dismissTwinShows(left, right) {
    const data = await api("/api/v1/twin-shows/dismiss", { method: "POST", body: { left_id: left, right_id: right } });
    state.twins.undo = { left, right };
    applyTwinMarks(data.shows);
    await loadTwinShows();
}

async function undoTwinShows() {
    const pair = state.twins.undo;
    if (!pair) return;
    const data = await api("/api/v1/twin-shows/restore", { method: "POST", body: { left_id: pair.left, right_id: pair.right } });
    state.twins.undo = null;
    applyTwinMarks(data.shows);
    await loadTwinShows();
}

function deleteTwinAsk(id) {
    const show = state.twins.shows.find((row) => row.id === id) || {};
    askDanger(`Delete ${show.title || "this show"} in this folder?`, show.path || "", "Delete from disk", async () => {
        const result = await api("/api/v1/delete", { method: "POST", body: { kind: "show", ids: [id] } });
        if ((result.errors || []).length) throw new Error(result.errors[0]);
        state.video.shows = (state.video.shows || []).filter((row) => row.id !== id);
        const left = state.twins.shows.find((row) => row.id !== id);
        if (!left) {
            document.getElementById("twin-modal").classList.add("hidden");
            if (typeof renderVideoList === "function") renderVideoList();
            return;
        }
        state.twins.id = left.id;
        await loadTwinShows();
        applyTwinMarks(state.twins.shows.map((row) => ({ id: row.id, duplicate_show: state.twins.shows.length - 1, duplicate_release: state.twins.shows.length > 1 })));
    }, true, null, true);
}

// Merge: the folder whose button was pressed stays, every other folder of the show moves into it.
async function openTwinMerge(keepId) {
    const drops = state.twins.shows.filter((row) => row.id !== keepId).map((row) => row.id);
    if (!drops.length) return;
    const data = await api("/api/v1/twin-shows/merge-preview", { method: "POST", body: { keep_id: keepId, drop_ids: drops } });
    state.twins.merge = { keep: keepId, drops };
    const plans = data.plans || [];
    document.getElementById("twin-merge-lines").innerHTML = twinMergeHtml(plans);
    document.getElementById("twin-merge-clash-row").classList.toggle("hidden", !plans.some((plan) => (plan.clashes || []).length));
    document.getElementById("twin-merge-clashes").value = "leave";
    document.getElementById("twin-merge-remove").checked = true;
    document.getElementById("twin-merge-modal").classList.remove("hidden");
}

// The videos both folders hold, with the copy that would win marked.
function twinClashHtml(clashes) {
    if (!(clashes || []).length) return "";
    const mark = (text, wins) => `<td>${wins ? "<strong>" : ""}${escapeHtml(text || "")}${wins ? " (better)</strong>" : ""}</td>`;
    const rows = clashes.slice(0, 40).map((clash) =>
        `<tr><td>${escapeHtml(clash.name)}</td>${mark(clash.existing, clash.winner !== "incoming")}${mark(clash.incoming, clash.winner === "incoming")}</tr>`).join("");
    const more = clashes.length > 40 ? `<p class="muted">And ${clashes.length - 40} more.</p>` : "";
    return `<table class="compare-table"><thead><tr><th>In both folders</th><th>Folder that stays</th><th>Old folder</th></tr></thead><tbody>${rows}</tbody></table>${more}`;
}

function twinMergeHtml(plans) {
    return plans.map((plan) => (plan.lines || []).map((line) => `<p>${escapeHtml(line)}</p>`).join("") + twinClashHtml(plan.clashes)).join("")
        || `<p class="muted">Nothing to merge.</p>`;
}

async function confirmTwinMerge() {
    const merge = state.twins.merge;
    if (!merge) return;
    const remove = document.getElementById("twin-merge-remove").checked;
    const clashes = document.getElementById("twin-merge-clashes").value;
    const data = await api("/api/v1/twin-shows/merge", { method: "POST", body: { keep_id: merge.keep, drop_ids: merge.drops, remove_folder: remove, clashes } });
    state.twins.merge = null;
    document.getElementById("twin-merge-modal").classList.add("hidden");
    document.getElementById("twin-modal").classList.add("hidden");
    notify(data.status === "queued" ? "Merge queued. It starts when the current library job finishes." : "Merge started. The show is read again when the files have moved.", "info");
    if (typeof pollSystem === "function") pollSystem();
}

// Tools, Merge show folders: every show that sits in several folders, merged after one preview.
async function openTwinAll() {
    document.getElementById("twin-all-modal").classList.remove("hidden");
    document.getElementById("twin-all-list").innerHTML = `<p class="muted">Looking for shows in several folders…</p>`;
    document.getElementById("twin-all-summary").textContent = "";
    const data = await api("/api/v1/twin-shows/groups");
    state.twins.groups = data.groups || [];
    renderTwinAll();
}

function twinGroupReady(group) {
    return (group.drops || []).filter((drop) => !drop.error);
}

function renderTwinAll() {
    const groups = state.twins.groups || [];
    const ready = groups.filter((group) => twinGroupReady(group).length);
    const files = ready.reduce((sum, group) => sum + twinGroupReady(group).reduce((n, drop) => n + (Number(drop.files) || 0), 0), 0);
    const bytes = ready.reduce((sum, group) => sum + twinGroupReady(group).reduce((n, drop) => n + (Number(drop.size_bytes) || 0), 0), 0);
    const clashes = ready.reduce((sum, group) => sum + twinGroupReady(group).reduce((n, drop) => n + (drop.clashes || []).length, 0), 0);
    document.getElementById("twin-all-summary").textContent = groups.length
        ? `${ready.length} show${ready.length === 1 ? "" : "s"} can be merged: ${files} file${files === 1 ? "" : "s"}, ${fmtSize(bytes)}${clashes ? `, ${clashes} video${clashes === 1 ? "" : "s"} in both folders` : ""}.`
        : "";
    document.getElementById("twin-all-confirm").disabled = !ready.length;
    document.getElementById("twin-all-list").innerHTML = groups.map((group, index) => {
        const can = twinGroupReady(group).length > 0;
        const drops = (group.drops || []).map((drop) => drop.error
            ? `<p class="muted">${escapeHtml(drop.path || "")}: cannot be merged. ${escapeHtml(drop.error)}</p>`
            : `<p class="muted">From ${escapeHtml(drop.path || "")} (${Number(drop.episodes) || 0} episodes): ${Number(drop.files) || 0} files, ${Number(drop.videos) || 0} videos, ${fmtSize(drop.size_bytes)}${drop.same_disk ? "" : ", another disk"}${(drop.clashes || []).length ? `, ${drop.clashes.length} in both folders` : ""}</p>${twinClashHtml(drop.clashes)}`).join("");
        return `<div class="ins-card ins-wide"><label class="choice"><input type="checkbox" class="twin-all-tick" data-index="${index}" ${can ? "checked" : "disabled"}> <strong>${escapeHtml(group.title || "Show")}</strong></label>`
            + `<p>Stays: ${escapeHtml(group.keep.path || "")} (${Number(group.keep.episodes) || 0} episodes)</p>${drops}</div>`;
    }).join("") || `<p class="muted">No show sits in more than one folder.</p>`;
}

async function confirmTwinAll() {
    const groups = state.twins.groups || [];
    const picked = [...document.querySelectorAll(".twin-all-tick:checked")].map((box) => groups[Number(box.dataset.index)]).filter(Boolean)
        .map((group) => ({ keep_id: group.keep.id, drop_ids: twinGroupReady(group).map((drop) => drop.id) })).filter((group) => group.drop_ids.length);
    if (!picked.length) return;
    const data = await api("/api/v1/twin-shows/merge-all", { method: "POST", body: {
        groups: picked, remove_folder: document.getElementById("twin-all-remove").checked, clashes: document.getElementById("twin-all-clashes").value } });
    document.getElementById("twin-all-modal").classList.add("hidden");
    (data.errors || []).slice(0, 3).forEach((error) => notify(error, "error"));
    notify(`${Number(data.queued) || 0} merge${Number(data.queued) === 1 ? "" : "s"} queued. They run one after another in the Jobs panel.`, "info");
    if (typeof pollSystem === "function") pollSystem();
}

// The same for music: the window behind an artist's Duplicate pill.
state.twinArtists = { id: "", artists: [], undo: null };

async function openTwinArtists(id) {
    state.twinArtists.id = id;
    state.twinArtists.undo = null;
    document.getElementById("twin-artists-modal").classList.remove("hidden");
    await loadTwinArtists();
}

async function loadTwinArtists() {
    const data = await api(`/api/v1/twin-artists/${encodeURIComponent(state.twinArtists.id)}`);
    state.twinArtists.artists = data.artists || [];
    renderTwinArtists();
}

function renderTwinArtists() {
    const artists = state.twinArtists.artists;
    const first = artists[0] || {};
    const undo = state.twinArtists.undo
        ? `<div class="ins-card ins-wide"><button type="button" class="btn-ghost" data-action="twin-artists-undo">Undo not duplicates</button></div>`
        : "";
    const cards = artists.map((artist) => compareCardHtml({
        id: artist.id,
        name: artist.name || "",
        lines: [
            escapeHtml(`${Number(artist.albums) || 0} albums · ${Number(artist.tracks) || 0} tracks · ${Number(artist.size_bytes) ? formatBytes(Number(artist.size_bytes)) : "empty"}`),
            escapeHtml(artist.mbid ? `MusicBrainz ${artist.mbid}` : "No MusicBrainz id"),
        ],
        path: artist.path || "",
        remove: `data-action="twin-artists-remove" data-id="${escapeHtml(artist.id)}"`,
        extra: `<button type="button" class="btn-ghost" data-action="twin-artists-merge" data-id="${escapeHtml(artist.id)}">Merge…</button>`,
    })).join("");
    const shared = artists.length > 1 ? compareSharedIds(first, artists[1], [["mbid", "MusicBrainz artist id"]]) : [];
    const reason = artists.length > 1
        ? `Folders of one artist: ${shared.length ? "the same MusicBrainz artist id" : "the same name, ignoring capitals and punctuation"}. Merge moves the albums into one artist.`
        : "";
    const actions = compareDismissButtons(artists.map((artist) => ({ ...artist, label: artist.path })),
        (left, right) => `data-action="twin-artists-dismiss" data-left="${escapeHtml(left.id)}" data-right="${escapeHtml(right.id)}"`);
    document.getElementById("twin-artists-list").innerHTML = undo + compareGroupHtml({ reason, cards, actions })
        + (artists.length > 1 ? "" : `<p class="muted">No other folder holds this artist now.</p>`);
}

function applyTwinArtistMarks(marks) {
    (marks || []).forEach((mark) => {
        const artist = (state.artists || []).find((row) => row.id === mark.id);
        if (artist) Object.assign(artist, { duplicate: mark.duplicate, twin_count: mark.twin_count });
    });
    if (typeof renderTree === "function") renderTree();
}

async function dismissTwinArtists(left, right) {
    const data = await api("/api/v1/twin-artists/dismiss", { method: "POST", body: { left_id: left, right_id: right } });
    state.twinArtists.undo = { left, right };
    applyTwinArtistMarks(data.artists);
    await loadTwinArtists();
}

async function undoTwinArtists() {
    const pair = state.twinArtists.undo;
    if (!pair) return;
    const data = await api("/api/v1/twin-artists/restore", { method: "POST", body: { left_id: pair.left, right_id: pair.right } });
    state.twinArtists.undo = null;
    applyTwinArtistMarks(data.artists);
    await loadTwinArtists();
}

// The merge window of the artist page does the work: open that artist and its merge picker, which lists the twin first.
async function mergeTwinArtist(id) {
    document.getElementById("twin-artists-modal").classList.add("hidden");
    await selectArtist(id);
    openArtistPick();
}

// Remove from library (the files stay) for one show folder or one artist folder of a compare.
function removeTwinShowAsk(id) {
    const show = state.twins.shows.find((row) => row.id === id) || {};
    askDanger(`Remove ${show.title || "this show"} in this folder from the library?`, `${show.path || ""} The files stay on disk, and the next scan adds the show back.`,
        "Remove from library", async () => {
            const result = await api("/api/v1/remove", { method: "POST", body: { kind: "show", ids: [id] } });
            if ((result.errors || []).length) throw new Error(result.errors[0]);
            state.video.shows = (state.video.shows || []).filter((row) => row.id !== id);
            const left = state.twins.shows.find((row) => row.id !== id);
            if (!left) {
                document.getElementById("twin-modal").classList.add("hidden");
                if (typeof renderVideoList === "function") renderVideoList();
                return;
            }
            state.twins.id = left.id;
            await loadTwinShows();
        }, false);
}

function removeTwinArtistAsk(id) {
    const artist = state.twinArtists.artists.find((row) => row.id === id) || {};
    askDanger(`Remove ${artist.name || "this artist"} in this folder from the library?`, `${artist.path || ""} The files stay on disk, and the next scan adds the artist back.`,
        "Remove from library", async () => {
            await forgetLibrary({ artist_ids: [id] }, artist.name || "1 artist");
            const left = state.twinArtists.artists.find((row) => row.id !== id);
            if (!left) {
                document.getElementById("twin-artists-modal").classList.add("hidden");
                return;
            }
            state.twinArtists.id = left.id;
            await loadTwinArtists();
        }, false);
}

function onTwinAction(name, action) {
    if (name === "twin-artists") return runAction(() => openTwinArtists(action.dataset.id));
    if (name === "twin-artists-dismiss") return runAction(() => dismissTwinArtists(action.dataset.left, action.dataset.right));
    if (name === "twin-artists-undo") return runAction(undoTwinArtists);
    if (name === "twin-artists-merge") return runAction(() => mergeTwinArtist(action.dataset.id));
    if (name === "twin-merge") return runAction(() => openTwinMerge(action.dataset.id), "Working out what moves…");
    if (name === "twin-merge-confirm") return runAction(confirmTwinMerge);
    if (name === "twin-all-confirm") return runAction(confirmTwinAll);
    if (name === "twin-dismiss") return runAction(() => dismissTwinShows(action.dataset.left, action.dataset.right));
    if (name === "twin-undo") return runAction(undoTwinShows);
    if (name === "twin-delete") return deleteTwinAsk(action.dataset.id);
    if (name === "twin-remove") return removeTwinShowAsk(action.dataset.id);
    if (name === "twin-artists-remove") return removeTwinArtistAsk(action.dataset.id);
    return false;
}
