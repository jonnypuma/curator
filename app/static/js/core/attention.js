// Tools, Needs attention: every kind of problem or open choice on one page, with a button for each library that opens
// the filter or window it sits behind. Movies, shows and sets are counted with the filters of their own lists
// (MOVIE_RIBBONS and the others), so a button always says what its filter shows. The rest comes from curator/attention.py.

// filters: {library: filter}. window: a Tools window that has its own list, and count: its number in the answer.
const ATTENTION_GROUPS = [
    ["Something went wrong", [
        { key: "connections", label: "Services that do not answer", help: "The last request to them failed." },
        { key: "updates", label: "Player updates that failed", help: "Retry or remove them in the Queue.", window: "updates", count: "updates" },
        { key: "corrupt", label: "Corrupt files", help: "The file check found damage.", filters: { movies: "corrupt", tv: "corrupt", music: "corrupt" } },
        { key: "probefail", label: "Files that could not be read", help: "Their resolution, sound and subtitles are unknown.", filters: { movies: "probefail" } },
        { key: "scrapefail", label: "Lookups that failed", help: "The last lookup ended with an error or found nothing certain.", filters: { movies: "scrapefail", tv: "scrapefail", sets: "scrapefail" } },
        { key: "held", label: "Not found on disk", help: "In the library, but the last scan did not find them.", filters: { movies: "held", tv: "held", music: "prune-held" } },
    ]],
    ["Waiting for your choice", [
        { key: "nomatch", label: "No match", help: "Curator does not know which title this is, or waits for you to confirm it.", filters: { movies: "nomatch", tv: "nomatch", music: "unmatched" } },
        { key: "duplicates", label: "Marked as duplicate", help: "Compare them, and delete one or keep both.", filters: { movies: "duplicate", tv: "duplicate", music: "duplicates" } },
        { key: "twins", label: "Shows in several folders", help: "Merge them into one folder.", window: "tools-showmerge", count: "twins" },
        { key: "split", label: "Albums in several folders", help: "Combine them into one folder.", window: "tools-splitalbums", count: "split" },
        { key: "case", label: "Artist folders that differ only by capital letters", help: "Usually one artist twice.", filters: { music: "case-folders" } },
        { key: "wrongtags", label: "Wrongly tagged albums", help: "The folder says another album than the title.", window: "tools-wrongtags", count: "wrongtags" },
        { key: "editions", label: "Wrong editions", help: "The edition came from an old folder name.", window: "tools-editions", count: "editions" },
        { key: "leftout", label: "Left out files", help: "Too short to be a film or an episode, so the scan skipped them.", window: "tools-leftout", count: "leftout" },
    ]],
    ["Can be better", [
        { key: "upgrade", label: "Upgrade available", help: "A better copy is on disk already.", filters: { movies: "upgrade", tv: "upgrade", music: "upgrade" } },
        { key: "nfo", label: ".nfo differs from the library", help: "Write the .nfo to bring the two in line.", filters: { movies: "nfo", tv: "nfo", sets: "nfo", music: "nfo-changes" } },
        { key: "audio", label: "Audio language unknown", help: "Set it in the audio table of the details. An MKV takes the change, other files do not.", filters: { movies: "unknown_audio", tv: "unknown_audio" } },
        { key: "subs", label: "Subtitle language unknown", help: "Set it in the subtitle table of the details. An MKV takes the change, other files do not.", filters: { movies: "unknown_subs", tv: "unknown_subs" } },
    ]],
];
const ATTENTION_LIBRARIES = { movies: "Movies", tv: "TV shows", sets: "Movie sets", music: "Music" };

state.attention = { data: null, waiting: new Set() };

function attentionRows(media) {
    return { movies: state.video.movies, tv: state.video.shows, sets: state.video.sets }[media];
}

// How many items one filter of a library shows, or null while that is not known.
function attentionCount(media, filter) {
    const data = state.attention.data || {};
    if (media === "music") return data.music ? Number(data.music[filter]) || 0 : null;
    if (filter === "nomatch") return data.nomatch ? Number(data.nomatch[media]) || 0 : null;
    const rows = attentionRows(media);
    if (!rows) return null;
    const definitions = { movies: MOVIE_RIBBONS, tv: TV_RIBBONS, sets: SET_RIBBONS }[media];
    const test = definitions.find(([key]) => key === filter)[2];
    return rows.reduce((sum, row) => sum + (test(media === "tv" ? { ...row, _kind: "show", _showId: row.id } : row) ? 1 : 0), 0);
}

async function openAttention() {
    document.getElementById("attention-modal").classList.remove("hidden");
    await loadAttention(false);
}

// Read what is not known yet, or everything again (Refresh). Each part is shown as soon as it arrives.
async function loadAttention(again) {
    const waiting = state.attention.waiting;
    const read = async (name, work) => {
        waiting.add(name);
        try { await work(); } finally { waiting.delete(name); renderAttention(); }
    };
    const list = (media) => read(media, async () => {
        const loading = () => (state.video.loading || {})[media];
        if (!loading() && (again || !attentionRows(media) || (state.video.stale || {})[media])) await loadVideo(media, { quiet: true, keepScroll: true });
        while (loading()) await new Promise((done) => setTimeout(done, 300));
    });
    const work = [read("data", async () => { state.attention.data = await api("/api/v1/attention"); }), ...["movies", "tv", "sets"].map(list)];
    renderAttention();
    await Promise.all(work);
}

function attentionButton(count, label, data) {
    return `<button type="button" class="btn-ghost" data-action="attention-open" ${data}>${label ? `${escapeHtml(label)} ` : ""}<strong>${count.toLocaleString()}</strong></button>`;
}

function attentionRowHtml(row) {
    const { data } = state.attention;
    let buttons = "";
    let help = escapeHtml(row.help);
    if (row.key === "connections") {
        const failed = (data && data.connections) || [];
        if (!failed.length) return "";
        help = failed.map((item) => `<strong>${escapeHtml(item.name)}</strong>: ${escapeHtml(item.message)}`).join("<br>");
        buttons = attentionButton(failed.length, "Settings", `data-window="settings"`);
    } else if (row.window) {
        const count = Number(data && data[row.count]) || 0;
        buttons = count ? attentionButton(count, "Open", `data-window="${row.window}"`) : "";
    } else {
        buttons = Object.entries(row.filters).map(([media, filter]) => {
            const count = attentionCount(media, filter);
            return count ? attentionButton(count, ATTENTION_LIBRARIES[media], `data-media="${media}" data-filter="${filter}"`) : "";
        }).join("");
    }
    if (!buttons) return "";
    return `<div class="attention-row"><div><strong>${escapeHtml(row.label)}</strong><br><small class="muted">${help}</small></div><div class="attention-buttons">${buttons}</div></div>`;
}

// What could not be counted: a part that failed must not read as "nothing wrong".
function attentionUnknown() {
    const { data, waiting } = state.attention;
    const names = Object.keys(ATTENTION_LIBRARIES).filter((media) => media !== "music" && !waiting.has(media) && !attentionRows(media))
        .map((media) => ATTENTION_LIBRARIES[media]);
    if (waiting.has("data")) return names;
    if (!data) return names.concat("Music and the Tools windows");
    if (data.music === null) names.push("Music");
    const labels = { connections: "Services", nomatch: "No match" };
    ATTENTION_GROUPS.forEach(([, rows]) => rows.forEach((row) => { if (row.window) labels[row.count] = row.label; }));
    return names.concat(Object.keys(labels).filter((key) => data[key] === null).map((key) => labels[key]));
}

function renderAttention() {
    const { waiting } = state.attention;
    const html = ATTENTION_GROUPS.map(([title, rows]) => {
        const shown = rows.map(attentionRowHtml).join("");
        return shown ? `<h3>${escapeHtml(title)}</h3>${shown}` : "";
    }).join("");
    const unknown = attentionUnknown();
    const nothing = !html && !waiting.size && !unknown.length ? `<p class="muted">Nothing needs your attention.</p>` : "";
    document.getElementById("attention-list").innerHTML = html + nothing;
    document.getElementById("attention-status").textContent = waiting.size ? "Counting…"
        : unknown.length ? `Could not be counted: ${unknown.join(", ")}.` : "";
}

async function openAttentionFilter(media, filter) {
    document.getElementById("attention-modal").classList.add("hidden");
    if (state.media !== media) switchMedia(media);
    if (filter === "nomatch") return openPendingMatches(media);
    if (isPhoneWidth()) showPane("left");
    if (media === "music") {
        const search = document.getElementById("artist-search");
        if (search) search.value = "";
        state.query = "";
        return applyMusicPreset(filter);
    }
    clearLibraryFilters();
    libraryRibbons().add(filter);
    renderVideoList();
}

function openAttentionWindow(name) {
    document.getElementById("attention-modal").classList.add("hidden");
    if (name === "settings") return openSettings();
    if (name === "updates") return openQueuePanel();
    return TOOLS_OPEN[name]();
}

function onAttentionAction(name, action) {
    if (name === "attention-refresh") return runAction(() => loadAttention(true));
    if (name !== "attention-open") return false;
    const { window: target, media, filter } = action.dataset;
    return runAction(() => (target ? openAttentionWindow(target) : openAttentionFilter(media, filter)));
}
