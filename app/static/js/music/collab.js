// Collaboration folders (an artist folder such as "Beth Orton & The Chemical Brothers"): the members on its page,
// and on a member's page the albums in its collaboration folders.

// An album that sits in another artist's folder: it opens the artist that holds it.
function collabAlbumChips(rows) {
    return (rows || []).map((row) =>
        `<button type="button" class="tag-pill vlink-chip" data-action="collab-open-artist" data-id="${escapeHtml(row.artist_id)}" title="In the folder of ${escapeHtml(row.artist_name || "")}">${escapeHtml(row.title || "")}${row.year ? ` (${escapeHtml(String(row.year))})` : ""} · ${escapeHtml(row.credit_text || row.artist_name || "")}</button>`).join(" ");
}

function artistCollabHtml(artist) {
    const members = artist.members || [];
    if (members.length) {
        const names = members.map((member) => {
            const name = escapeHtml(member.name || "Unknown artist");
            return member.artist_id
                ? `<button type="button" class="tag-pill vlink-chip" data-action="collab-open-artist" data-id="${escapeHtml(member.artist_id)}" title="Open this artist">${name}</button>`
                : `<a class="tag-pill" href="https://musicbrainz.org/artist/${escapeHtml(member.id)}" target="_blank" rel="noopener" title="Not in the library. Opens MusicBrainz.">${name}</a>`;
        }).join(" ");
        const options = members.map((member) =>
            `<option value="${escapeHtml(member.id)}"${member.lead ? " selected" : ""}>${escapeHtml(member.name || member.id)}</option>`).join("");
        const elsewhere = (artist.elsewhere || []).length
            ? `<div class="collab-line"><span class="muted">Its albums in other folders</span> ${collabAlbumChips(artist.elsewhere)}</div>`
            : "";
        return `<div class="collab-line"><span class="muted">Collaboration of</span> ${names}
            <label class="muted collab-lead" title="MusicBrainz has no artist for this pairing, so the artwork is looked up for one of its members. The biography is made of those of all members.">Artwork from
                <select data-action-change="collab-lead">${options}</select></label></div>${elsewhere}`;
    }
    const others = artist.with_others || [];
    if (!others.length) return "";
    return `<div class="collab-line"><span class="muted">With others</span> ${collabAlbumChips(others)}</div>`;
}

async function setCollabLead(memberId) {
    const artist = state.artistDetail && state.artistDetail.artist;
    if (!artist) return;
    const data = await api(`/api/artists/${encodeURIComponent(artist.id)}/collab-lead`, { method: "POST", body: { member_id: memberId } });
    artist.members = data.members || [];
    notify("Find metadata and Download missing artist artwork now use that member.", "info");
}

function onCollabAction(name, action) {
    if (name === "collab-open-artist") return runAction(() => selectArtist(action.dataset.id));
    return false;
}

document.addEventListener("change", (event) => {
    const select = event.target.closest('select[data-action-change="collab-lead"]');
    if (select) runAction(() => setCollabLead(select.value));
});
