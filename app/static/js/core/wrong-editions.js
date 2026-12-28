// Tools, Wrong editions: movies saved with an edition their file does not have (curator/video/wrong_editions.py).

const EDITION_REASONS = {
    limited: ["LIMITED", "LIMITED in a release name is a limited cinema release, not a Limited Edition."],
    folder: ["Old folder", "Only the folder names this edition, and it is named after an earlier release than the file in it."],
    title: ["In the title", "The word belongs to the movie's title."],
};

state.wrongEditions = { items: [], locked: 0, picked: new Set(), reason: "", loaded: false };

async function openWrongEditions() {
    document.getElementById("editions-modal").classList.remove("hidden");
    await loadWrongEditions();
}

async function loadWrongEditions() {
    if (!state.wrongEditions.loaded) document.getElementById("editions-list").innerHTML = `<p class="muted">Loading…</p>`;
    const data = await api("/api/v1/wrong-editions");
    const items = data.items || [];
    Object.assign(state.wrongEditions, {
        items,
        locked: Number(data.locked) || 0,
        // The sure ones start ticked. The rest needs a look first.
        picked: new Set(items.filter((item) => item.sure).map((item) => item.id)),
        loaded: true,
    });
    renderWrongEditions();
}

function wrongEditionsShown() {
    const { items, reason } = state.wrongEditions;
    return reason ? items.filter((item) => item.reason === reason) : items;
}

// What Fix works on: ticked and on screen. A tick the reason filter hides is kept, but never acted on unseen.
function wrongEditionsPicked() {
    return wrongEditionsShown().filter((item) => state.wrongEditions.picked.has(item.id)).map((item) => item.id);
}

function wrongEditionRow(item) {
    const [label, help] = EDITION_REASONS[item.reason] || [item.reason, ""];
    const name = `${item.title || ""}${item.year ? ` (${item.year})` : ""}`;
    const on = state.wrongEditions.picked.has(item.id);
    const unsure = item.sure ? "" : `<br><small class="muted">The folder and the file may be one release. Look before you tick it.</small>`;
    return `<tr${on ? ` class="is-picked"` : ""}>
        <td class="queue-fit"><input type="checkbox" class="edition-tick" data-id="${escapeHtml(item.id)}" aria-label="Select ${escapeHtml(name)}" ${on ? "checked" : ""}></td>
        <td><strong>${escapeHtml(name)}</strong><br><small class="mono muted">File: ${escapeHtml(item.file || "")}</small>${item.folder
            ? `<br><small class="mono muted">Folder: ${escapeHtml(item.folder)}</small>` : ""}${unsure}</td>
        <td class="queue-fit">${escapeHtml(item.saved || "")}</td>
        <td class="queue-fit">${item.becomes ? escapeHtml(item.becomes) : `<span class="muted">No edition</span>`}</td>
        <td class="queue-fit"><span class="tag-pill" title="${escapeHtml(help)}">${escapeHtml(label)}</span></td>
        <td class="queue-fit"><button type="button" class="btn-ghost" data-action="editions-keep" data-id="${escapeHtml(item.id)}" title="The saved edition is right">Keep</button></td>
    </tr>`;
}

function renderWrongEditions() {
    const { items, reason } = state.wrongEditions;
    const host = document.getElementById("editions-list");
    const scroll = host.querySelector(".trash-scroll");
    const top = scroll ? scroll.scrollTop : 0;
    const counts = {};
    items.forEach((item) => { counts[item.reason] = (counts[item.reason] || 0) + 1; });
    if (reason && !counts[reason]) state.wrongEditions.reason = "";
    document.getElementById("editions-reason").innerHTML = [["", `All reasons (${items.length})`]]
        .concat(Object.keys(EDITION_REASONS).filter((key) => counts[key]).map((key) => [key, `${EDITION_REASONS[key][0]} (${counts[key]})`]))
        .map(([key, label]) => `<option value="${key}" ${key === state.wrongEditions.reason ? "selected" : ""}>${escapeHtml(label)}</option>`).join("");
    const shown = wrongEditionsShown();
    host.innerHTML = shown.length
        ? `<div class="trash-scroll"><table class="queue-table trash-table"><thead><tr><th class="queue-fit"><input type="checkbox" id="editions-tick-all" aria-label="Select all" title="Select or deselect all that are shown"></th><th>Movie</th><th>Saved as</th><th>Becomes</th><th>Why</th><th></th></tr></thead><tbody>${shown.map(wrongEditionRow).join("")}</tbody></table></div>`
        : `<p class="muted">No wrong edition found.</p>`;
    const again = host.querySelector(".trash-scroll");
    if (again) again.scrollTop = top;
    paintWrongEditionsPicked();
}

function paintWrongEditionsPicked() {
    const { items, locked } = state.wrongEditions;
    const shown = wrongEditionsShown().length;
    const count = wrongEditionsPicked().length;
    const summary = document.getElementById("editions-summary");
    summary.textContent = `${items.length} movie${items.length === 1 ? "" : "s"}, ${count} selected.`
        + (locked ? ` ${locked} more ${locked === 1 ? "is" : "are"} locked and left alone.` : "");
    const button = document.getElementById("editions-fix");
    button.disabled = !count;
    button.textContent = count ? `Fix ${count} selected` : "Fix selected";
    const master = document.getElementById("editions-tick-all");
    if (master) {
        master.checked = shown > 0 && count === shown;
        master.indeterminate = count > 0 && count < shown;
    }
}

function dropWrongEditions(ids) {
    const gone = new Set(ids);
    state.wrongEditions.items = state.wrongEditions.items.filter((item) => !gone.has(item.id));
    renderWrongEditions();
}

async function fixWrongEditions() {
    const ids = wrongEditionsPicked();
    if (!ids.length) return;
    const data = await api("/api/v1/wrong-editions/fix", { method: "POST", body: { ids } });
    const fixed = data.fixed || [];
    const errors = data.nfo_errors || [];
    dropWrongEditions(fixed);
    const skipped = data.skipped ? ` ${data.skipped} skipped: locked or changed since the list was read.` : "";
    notify(`Corrected the edition of ${fixed.length} movie${fixed.length === 1 ? "" : "s"}.${skipped}`, fixed.length ? "success" : "warning");
    if (errors.length) {
        notify(`${errors.length} .nfo file${errors.length === 1 ? "" : "s"} could not be written, so the edition is locked there instead. ${errors[0]}`, "warning");
    }
    if (state.media === "movies" && fixed.length) {
        await loadVideo("movies", { keepScroll: true, quiet: true });
        if (state.video.movieId && fixed.includes(state.video.movieId)) await openMovie(state.video.movieId, true);
    }
}

async function keepWrongEdition(id) {
    await api("/api/v1/wrong-editions/keep", { method: "POST", body: { ids: [id] } });
    dropWrongEditions([id]);
    notify("Kept, and its edition is locked. The padlock in Edit unlocks it.", "success");
}

function onEditionsAction(name, action) {
    if (name === "editions-refresh") return runAction(loadWrongEditions);
    // runAction puts the button's old label back when the work is done, so its count is painted once more.
    if (name === "editions-fix") return runAction(fixWrongEditions, "Fixing…").then(paintWrongEditionsPicked);
    if (name === "editions-keep") return runAction(() => keepWrongEdition(action.dataset.id));
    return false;
}

document.addEventListener("change", (event) => {
    const box = event.target;
    if (!box || !box.classList) return;
    const picked = state.wrongEditions.picked;
    if (box.id === "editions-reason") {
        state.wrongEditions.reason = box.value;
        renderWrongEditions();
    } else if (box.id === "editions-tick-all") {
        wrongEditionsShown().forEach((item) => (box.checked ? picked.add(item.id) : picked.delete(item.id)));
        renderWrongEditions();
    } else if (box.classList.contains("edition-tick")) {
        if (box.checked) picked.add(box.dataset.id);
        else picked.delete(box.dataset.id);
        const row = box.closest("tr");
        if (row) row.classList.toggle("is-picked", box.checked);
        paintWrongEditionsPicked();
    }
});
