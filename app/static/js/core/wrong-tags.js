// Tools, Wrongly tagged albums: the folder says one album and the title another (resonance/wrong_tags.py).

const WRONG_TAG_REASONS = {
    twin: ["Same title twice", "Another folder of this artist has the same title but other songs, so one of them is tagged as the wrong album."],
    several: ["Several albums", "The songs in this folder are tagged with more than one album name."],
    name: ["Another name", "The folder and the album title share no word that matters."],
};

state.wrongTags = { items: [], kept: 0, reason: "", loaded: false };

async function openWrongTags() {
    document.getElementById("wrongtags-modal").classList.remove("hidden");
    await loadWrongTags();
}

async function loadWrongTags() {
    if (!state.wrongTags.loaded) document.getElementById("wrongtags-list").innerHTML = `<p class="muted">Loading…</p>`;
    const data = await api("/api/v1/wrong-tags");
    Object.assign(state.wrongTags, { items: data.items || [], kept: Number(data.kept) || 0, loaded: true });
    renderWrongTags();
}

function wrongTagRow(item) {
    const [label, help] = WRONG_TAG_REASONS[item.reason] || [item.reason, ""];
    const id = escapeHtml(item.id);
    const more = item.album_count - item.albums.length;
    const notes = [
        item.twin ? `Also titled so: ${item.twin}` : "",
        item.albums.length ? `Album names in the files: ${item.albums.join("; ")}${more > 0 ? `; and ${more} more` : ""}` : "",
    ].filter(Boolean).map((text) => `<br><small class="muted">${escapeHtml(text)}</small>`).join("");
    return `<tr>
        <td><strong>${escapeHtml(item.artist || "")}</strong><br><small class="muted">${item.tracks} song${item.tracks === 1 ? "" : "s"}</small></td>
        <td title="${escapeHtml(item.path || "")}">${escapeHtml(item.folder)}</td>
        <td>${escapeHtml(item.title)}${item.year ? ` <span class="muted">(${item.year})</span>` : ""}${item.matched ? "" : ` <span class="tag-pill">Not matched</span>`}${notes}</td>
        <td class="queue-fit"><span class="tag-pill" title="${escapeHtml(help)}">${escapeHtml(label)}</span></td>
        <td class="queue-fit"><button type="button" class="btn-ghost" data-action="wrongtags-open" data-id="${id}" title="Show the album, to find its right metadata">Open</button>
            <button type="button" class="btn-ghost" data-action="wrongtags-keep" data-id="${id}" title="The title is right">Keep</button></td>
    </tr>`;
}

function renderWrongTags() {
    const { items, kept } = state.wrongTags;
    const host = document.getElementById("wrongtags-list");
    const scroll = host.querySelector(".trash-scroll");
    const top = scroll ? scroll.scrollTop : 0;
    const counts = {};
    items.forEach((item) => { counts[item.reason] = (counts[item.reason] || 0) + 1; });
    if (state.wrongTags.reason && !counts[state.wrongTags.reason]) state.wrongTags.reason = "";
    const reason = state.wrongTags.reason;
    document.getElementById("wrongtags-reason").innerHTML = [["", `All reasons (${items.length})`]]
        .concat(Object.keys(WRONG_TAG_REASONS).filter((key) => counts[key]).map((key) => [key, `${WRONG_TAG_REASONS[key][0]} (${counts[key]})`]))
        .map(([key, label]) => `<option value="${key}" ${key === reason ? "selected" : ""}>${escapeHtml(label)}</option>`).join("");
    const shown = reason ? items.filter((item) => item.reason === reason) : items;
    host.innerHTML = shown.length
        ? `<div class="trash-scroll"><table class="queue-table trash-table stack-table"><thead><tr><th>Artist</th><th>Folder</th><th>Album title</th><th>Why</th><th></th></tr></thead><tbody>${shown.map(wrongTagRow).join("")}</tbody></table></div>`
        : `<p class="muted">No album to look at.</p>`;
    const again = host.querySelector(".trash-scroll");
    if (again) again.scrollTop = top;
    document.getElementById("wrongtags-summary").textContent = `${items.length} album${items.length === 1 ? "" : "s"}.`
        + (kept ? ` ${kept} more ${kept === 1 ? "is" : "are"} kept or locked and not listed.` : "");
}

async function openWrongTag(id) {
    document.getElementById("wrongtags-modal").classList.add("hidden");
    if (state.media !== "music") switchMedia("music");
    await selectAlbum(id);
    if (isPhoneWidth()) showPane("center");
}

async function keepWrongTag(id) {
    await api("/api/v1/wrong-tags/keep", { method: "POST", body: { ids: [id] } });
    state.wrongTags.items = state.wrongTags.items.filter((item) => item.id !== id);
    state.wrongTags.kept += 1;
    renderWrongTags();
}

function onWrongTagsAction(name, action) {
    if (name === "wrongtags-refresh") return runAction(loadWrongTags);
    if (name === "wrongtags-open") return runAction(() => openWrongTag(action.dataset.id));
    if (name === "wrongtags-keep") return runAction(() => keepWrongTag(action.dataset.id));
    return false;
}

document.addEventListener("change", (event) => {
    if (!event.target || event.target.id !== "wrongtags-reason") return;
    state.wrongTags.reason = event.target.value;
    renderWrongTags();
});
