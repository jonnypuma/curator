function jobStamp(job) {
    const started = Date.parse((job && job.started_at) || "");
    const finished = Date.parse((job && job.finished_at) || "");
    const left = Number.isFinite(started) ? started : 0;
    const right = Number.isFinite(finished) ? finished : 0;
    return Math.max(left, right);
}

function jobIsRunning(job) {
    const status = (job && job.status) || "";
    return status === "running" || status === "paused" || status === "loading" || status === "applying";
}

function jobIsLive(job) {
    const status = (job && job.status) || "";
    return jobIsRunning(job) || status === "queued" || status === "waiting";
}

function jobLane(entry) {
    const key = String((entry && entry.key) || "");
    const kind = (entry && entry.job && entry.job.kind) || "";
    if (entry && entry.lane) return entry.lane;
    if (key === "video-scrape" || /scrape/i.test(entry.label || "")) return "Scrape";
    if (key === "scan" || key === "video-scan" || key === "video-scan-other" || key.startsWith("scan-queue-")) return "Scan";
    if (key === "batch") return "Batch";
    if (key === "lookup") return "Lookup";
    if (key === "file-job") return "Files";
    if (key === "backup") return "Backup";
    if (kind.indexOf("kodi") === 0) return "Library";
    if (isArrKind(kind)) return "ARR";
    return "Job";
}

// Work jobs that delete, move or rename files show in the Files lane.
const FILE_KINDS = new Set(["music-delete", "musicvideo-delete", "musicvideo-rename", "album-combine", "artist-merge", "storage-purge"]);

function isArrKind(kind) {
    return /^(lidarr|radarr|sonarr)/.test(String(kind || "")) || kind === "arr-orphans";
}

function renderJobs(data) {
    const host = document.getElementById("job-list");
    state.jobs = {};
    const scan = data.scan || {};
    const batch = data.batch || {};
    const lookup = data.lookup || {};
    const video = visibleVideoJob(state.videoScan, data.video_scan);
    const scrape = visibleVideoJob(state.videoScrape, data.video_scrape);
    const entries = [];
    if (jobIsLive(scan)) entries.push({ key: "scan", label: "Music", job: scan, media: "music", lane: "Scan" });
    if (video && jobIsLive(video)) {
        entries.push({
            key: "video-scan",
            label: scanJobLabel(videoScanMedia(video)),
            job: video,
            media: videoScanMedia(video),
            lane: "Scan",
        });
    }
    const parked = state.videoPaused;
    if (parked && parked.media && (!video || video.media !== parked.media)) {
        entries.push({
            key: "video-scan-paused",
            label: scanJobLabel(parked.media),
            job: parked,
            media: parked.media,
            lane: "Scan",
        });
    }
    if (scrape && !scrape.embedded && jobIsLive(scrape)) {
        entries.push({
            key: "video-scrape",
            label: withoutLaneWord(scrapeJobLabel(scrape), "scrape"),
            job: scrape,
            media: scrape.media || "movies",
            lane: "Scrape",
        });
    }
    (data.scan_queue || []).forEach((item, index) => {
        if (item.kind === "move" || item.kind === "files" || item.kind === "action") {
            if (item.kind === "files" && item.status === "running") return;   // shown as the file job
            const running = item.status === "running";
            entries.push({
                key: `scan-queue-${index}`,
                label: item.label || "Move",
                lane: item.kind === "files" || item.kind === "move" ? "Files" : "Job",
                job: { status: running ? "running" : "queued", message: running ? "Running" : "Waiting until the library is free", queueId: item.id || "" },
            });
            return;
        }
        const scrapeWait = item.kind === "scrape";
        const sets = !scrapeWait && (item.media === "sets" || item.kind === "sets");
        const media = item.media === "tv" ? "tv" : (item.media === "movies" ? "movies" : (sets || item.media === "sets" ? "sets" : "music"));
        const mode = item.mode === "full" ? "Full" : (item.mode === "deep" ? "Deep" : "Incremental");
        const label = scrapeWait
            ? withoutLaneWord(item.label || (media === "sets" ? "Movie set scrape" : media === "tv" ? "TV scrape" : "Movie scrape"), "scrape")
            : (sets ? "Movie sets" : (media === "tv" ? "TV shows" : (media === "movies" ? "Movies" : "Music")));
        const named = (item.titles || [])[0] || "";
        entries.push({
            key: `scan-queue-${index}`,
            label,
            media,
            lane: scrapeWait || sets ? "Scrape" : "Scan",
            job: { status: "queued", message: named ? `Waiting for ${named}` : (scrapeWait || sets ? `Waiting for ${label}` : `Waiting for a ${mode.toLowerCase()} scan`), queueId: item.id || "" },
        });
    });
    const fileJob = data.file_job;
    if (fileJob && jobIsLive(fileJob)) {
        entries.push({ key: "file-job", label: fileJobLabel(fileJob.op), job: fileJob, lane: "Files" });
    }
    if (jobIsLive(lookup)) entries.push({ key: "lookup", label: "Find metadata", job: lookup, lane: "Lookup" });
    if (jobIsLive(batch)) entries.push({ key: "batch", label: "Batch", job: batch, lane: "Batch" });
    const backup = data.backup || {};
    if (jobIsLive(backup)) {
        const label = backup.kind === "import" ? "Music import" : backup.kind === "restore" ? "Database restore" : "Database backup";
        entries.push({ key: "backup", label, job: backup, lane: "Backup" });
    }
    (data.work || []).forEach((job, index) => {
        if (!jobIsLive(job)) return;
        const kind = job.kind || "";
        const lane = kind.indexOf("kodi") === 0 ? "Library" : isArrKind(kind) ? "ARR" : FILE_KINDS.has(kind) || kind.indexOf("trash-") === 0 ? "Files" : "Job";
        entries.push({ key: `work-${job.id || index}`, label: jobLabel(kind), job, lane });
    });
    const queue = (typeof live !== "undefined" && live.queue) || {};
    (queue.arr || []).forEach((item) => {
        entries.push({
            key: `arr-queue-${item.id || item.title || "arr"}`,
            label: item.title || "ARR",
            lane: "ARR",
            job: { status: item.status || "queued", message: item.where || "", kind: item.kind || item.source || "arr", queueId: item.id || "" },
        });
    });
    const imports = Number(queue.queued_items_count) || 0;
    if (queue.running || imports) {
        const titles = (queue.queued_titles || []).filter(Boolean).slice(0, 4).join(", ");
        entries.push({
            key: "webhook-queue",
            label: "Webhook queue",
            lane: "Webhook",
            job: {
                status: queue.running ? "running" : "queued",
                message: queue.running
                    ? [queue.message, webhookProgressText(queue)].filter(Boolean).join(" · ") || "Running"
                    : (queue.message || titles || (imports ? `${imports} waiting` : "Waiting")),
                kind: "webhook",
            },
        });
    }
    entries.forEach((entry) => rememberJob(entry.key, entry.label, entry.job));
    const drawer = document.getElementById("job-drawer");
    const drawerTop = drawer ? drawer.scrollTop : 0;
    const nearTop = drawerTop < 8;
    const listHeight = host ? host.scrollHeight : 0;
    const logPlaces = [];
    if (host) {
        host.querySelectorAll("[data-job-log]").forEach((log) => {
            logPlaces.push({
                key: log.dataset.jobLog,
                top: log.scrollTop,
                height: log.scrollHeight,
                atTop: log.scrollTop < 8,
            });
        });
    }
    const running = entries.filter((entry) => jobIsRunning(entry.job));
    const waiting = entries.filter((entry) => !jobIsRunning(entry.job));
    const group = (title, list) => list.length ? `<h3 class="job-group">${title}</h3>${list.map((entry) => jobRow(entry.label, entry.job, entry.key, entry.media, entry.lane)).join("")}` : "";
    const rows = `${group("Running", running)}${group("Waiting", waiting)}`;
    replaceHtml(host, (rows || `<p class="muted">Nothing is running.</p>`) + recentJobsHtml());
    loadRecentJobs();
    logPlaces.forEach((place) => {
        const log = host && host.querySelector(`[data-job-log="${CSS.escape(place.key)}"]`);
        if (!log) return;
        const growth = log.scrollHeight - place.height;
        log.scrollTop = place.atTop ? 0 : place.top + Math.max(0, growth);
    });
    if (drawer) {
        const growth = host ? host.scrollHeight - listHeight : 0;
        if (state.jobsReveal || nearTop) drawer.scrollTop = 0;
        else drawer.scrollTop = drawerTop + Math.max(0, growth);
        state.jobsReveal = false;
    }
    const heading = document.getElementById("job-heading");
    if (heading) heading.textContent = entries.length ? `Jobs (${running.length})` : "Jobs";
    const button = document.querySelector("[data-action='toggle-jobs']");
    const active = runningJobCount(data);
    if (button) {
        const label = active ? `Jobs (${active})` : "Jobs";
        button.title = label;
        button.setAttribute("aria-label", label);
        button.classList.toggle("is-live", active > 0);
    }
    const badge = document.getElementById("jobs-count");
    if (badge) {
        badge.textContent = String(active);
        badge.classList.toggle("hidden", !active);
    }
}

function currentJobMedia() {
    if (state.media === "movies" || state.media === "sets" || state.media === "tv") return state.media;
    return "music";
}

function videoScanMedia(scan) {
    if (!scan) return "movies";
    if (scan.media === "tv" || scan.media === "sets" || scan.media === "movies") return scan.media;
    return "movies";
}

function scanJobLabel(media) {
    if (media === "tv") return "TV shows";
    if (media === "movies") return "Movies";
    if (media === "sets") return "Movie sets";
    return "Music";
}

function withoutLaneWord(label, word) {
    const text = String(label || "");
    const suffix = ` ${word}`;
    return text.toLowerCase().endsWith(suffix) ? text.slice(0, -suffix.length) : text;
}

function currentScanEntry(here, music, video, scrape) {
    if (here === "music") return { key: "scan", label: "Music", job: music, media: "music" };
    if (here === "sets") {
        const setJob = scrape && (scrape.media === "sets" || !scrape.media) ? scrape : null;
        return {
            key: setJob ? "video-scrape" : "video-scan",
            label: "Movie sets",
            job: setJob || { status: "idle", message: "Idle" },
            media: "sets",
        };
    }
    const job = video && videoScanMedia(video) === here ? video : { status: "idle", message: "Idle" };
    return { key: "video-scan", label: scanJobLabel(here), job, media: here };
}

function visibleVideoJob(live, incoming) {
    const chosen = (live && live.status && live.status !== "idle") ? live : incoming;
    if (!chosen || chosen.embedded || !chosen.status || chosen.status === "idle") return null;
    return chosen;
}

function scrapeJobLabel(scrape) {
    if (scrape.ratings_only) return scrape.media === "tv" ? "TV ratings" : (scrape.media === "episodes" ? "Episode ratings" : "Movie ratings");
    if (scrape.media === "episodes") return scrape.art_only ? "Episode artwork" : "Episode scrape";
    if (scrape.media === "seasons") return scrape.art_only ? "Season artwork" : "Season scrape";
    const name = scrape.media === "tv" ? "TV" : (scrape.media === "sets" ? "Movie set" : "Movie");
    return scrape.art_only ? `${name} artwork` : `${name} scrape`;
}

function runningJobCount(data) {
    let count = 0;
    if (data.scan && data.scan.status === "running") count += 1;
    if ((state.videoScan && state.videoScan.status === "running") || (data.video_scan && data.video_scan.status === "running")) count += 1;
    if (state.videoPaused && state.videoPaused.media) count += 1;
    const scrape = state.videoScrape && state.videoScrape.status === "running" ? state.videoScrape : data.video_scrape;
    if (scrape && scrape.status === "running" && !scrape.embedded) count += 1;
    count += (data.scan_queue || []).length;
    if (data.backup && (data.backup.status === "running" || data.backup.status === "waiting")) count += 1;
    if (data.batch && data.batch.status === "running") count += 1;
    const lookup = (data.lookup && data.lookup.status) || "idle";
    if (lookup === "running" || lookup === "applying" || lookup === "loading") count += 1;
    if (data.file_job && data.file_job.status === "running") count += 1;
    count += (data.work || []).filter((job) => job.status === "running" || job.status === "queued").length;
    return count;
}

function rememberJob(key, label, job) {
    state.jobs[key] = { label, job: job || {} };
}

function fileJobLabel(op) {
    return { move: "Move", rename: "Rename", subtitles: "Subtitles", extras: "Extras", trailers: "Trailers", themes: "Theme songs", thumbs: "Episode thumbnails" }[op] || "File job";
}

function jobQueueTab(key, lane, job) {
    const kind = String((job && job.kind) || "");
    const id = String(key || "");
    if (id.startsWith("scan-queue-")) return "scan";
    if (id.startsWith("arr-queue-") || lane === "ARR" || kind.indexOf("lidarr") === 0 || kind === "radarr" || kind === "sonarr") return "arr";
    if (id.startsWith("webhook-queue") || lane === "Webhook") return "webhook";
    if (lane === "Library" || kind.indexOf("kodi") === 0) return "library";
    return "";
}

function jobLabel(kind) {
    return {
        fingerprint: "Fingerprint",
        lyrics: "Lyrics",
        replaygain: "ReplayGain",
        audit: "Audit",
        artwork: "Artwork lookup",
        "missing-art": "Album artwork",
        "missing-lyrics": "Lyrics download",
        "album-bulk": "Album batch",
        "missing-artist-art": "Artist artwork",
        "lidarr-search": "Lidarr search",
        "mv-download": "Music video download",
        "radarr-add": "Add to Radarr",
        "sonarr-add": "Add to Sonarr",
        "kodi-video": "Kodi video",
        "kodi-music": "Kodi music",
        "sub-ocr": "Subtitle OCR",
        "sub-preview": "Video preview",
        "sub-auto": "Automatic subtitle sync",
        "sub-sync": "Subtitle sync",
        "sub-download": "Subtitle download",
        "episode-split": "Episode split",
        imdb_data: "IMDb data",
        "arr-orphans": "Orphan report",
        "trash-empty": "Empty recycle bin",
        "trash-delete": "Delete from recycle bin",
        "trash-restore": "Restore from recycle bin",
        "trash-purge": "Recycle bin clean-up",
        remove: "Remove from library",
        "nfo-write": "Write .nfo",
        "nfo-codecs": "Audio codec in .nfo",
        "batch-edit": "Batch edit",
        mediainfo: "Media info",
        "music-delete": "Delete music",
        "musicvideo-delete": "Delete music videos",
        "musicvideo-rename": "Rename music videos",
        "track-edit": "Track edit",
        "album-combine": "Combine album folders",
        "artist-merge": "Artist merge",
        "artwork-many": "Artwork",
        "storage-purge": "Storage clean-up",
        "real-aspect": "Real aspect ratio",
        "release-details": "Album label and catalog number",
    }[kind] || kind || "Job";
}

// "about 2 h 40 min left". Rounded, since the pace of the last minutes is only an estimate of the rest.
function timeLeftText(seconds) {
    const left = Number(seconds);
    if (!Number.isFinite(left) || left <= 0) return "";
    if (left < 60) return "less than a minute left";
    const minutes = Math.round(left / 60);
    if (minutes < 90) return `about ${minutes} min left`;
    if (minutes < 36 * 60) {
        const rounded = Math.round(minutes / 10) * 10;
        const rest = rounded % 60;
        return `about ${Math.floor(rounded / 60)} h${rest ? ` ${rest} min` : ""} left`;
    }
    return `about ${Math.round(minutes / 1440)} days left`;
}

function jobRow(label, job, key, media, lane) {
    const running = job.status === "running" || job.status === "loading" || job.status === "applying";
    const waiting = job.status === "queued" || job.status === "waiting";
    const queueTab = jobQueueTab(key, lane, job);
    const scrapeJob = !queueTab && (key === "video-scrape" || (String(key || "").startsWith("scan-queue-") && lane === "Scrape"));
    const scanJob = !queueTab && !scrapeJob && (key === "scan" || key === "video-scan" || key === "video-scan-paused" || key === "video-scan-other" || (String(key || "").startsWith("scan-queue-") && lane === "Scan"));
    const counts = job.total ? `${job.processed || 0}/${job.total}` : "";
    const message = job.message || "";
    const detail = waiting ? (message || "Waiting") : (message && (!counts || message.includes(counts)) ? message : [counts, message].filter(Boolean).join(" · "));
    const left = running ? timeLeftText(job.seconds_left) : "";
    const log = jobLogHtml(job.log || "", key);
    const body = `<span class="job-copy"><span class="job-name"><span class="job-lane">${escapeHtml(lane || jobLane({ key, job, label }))}</span> ${escapeHtml(label)}</span><span class="job-detail">${escapeHtml(detail)}</span>${left ? `<span class="job-left" title="At the pace of the last minutes, for the step that is running">${left}</span>` : ""}</span>`;
    const open = queueTab
        ? ` data-action="open-queue" data-tab="${escapeHtml(queueTab)}" title="Open the queue"`
        : (scrapeJob
            ? ` data-action="open-scrape" title="Open the scrape"`
            : (scanJob ? ` data-action="open-scan" data-scan-media="${escapeHtml(media || "music")}" title="Open the scan engine"` : ""));
    const scanEngine = scrapeJob
        ? `<button type="button" class="btn-ghost" data-action="open-scrape">Open scrape</button>`
        : (scanJob ? `<button type="button" class="btn-ghost" data-action="open-scan" data-scan-media="${escapeHtml(media || "music")}">${scanEngineIcon(media || "music")}Scan engine</button>` : "");
    const tools = `<div class="job-actions">${scanEngine}<button type="button" class="btn-ghost" data-action="copy-job" data-job="${escapeHtml(key)}">Copy</button><button type="button" class="btn-ghost" data-action="export-job" data-job="${escapeHtml(key)}">Export JSON</button></div>`;
    const bar = running && job.total ? scanJobBar(job) : "";
    const stop = jobCancelButton(key, job, media, running);
    return `<div class="job-row${running ? " is-running" : ""}"${open}>${body}${stop}</div>${bar}${log}${tools}`;
}

// The red X on a job: stops it when it runs, takes it out of the queue when it waits.
function jobCancelButton(key, job, media, running) {
    const text = String(key || "");
    let how = "";
    if (text === "scan") how = "music-scan";
    else if (text === "video-scan" || text === "video-scan-other" || text === "video-scan-paused") how = "video-scan";
    else if (text === "video-scrape") how = "scrape";
    else if (text === "file-job") how = "files";
    else if (text.startsWith("scan-queue-") && job.queueId) how = running ? "queue-cancel" : "queue-drop";
    else if (text.startsWith("arr-queue-") && job.queueId && !running) how = "arr-drop";
    else if (text.startsWith("work-") && job.kind === "album-bulk" && running) how = "album-bulk";
    if (!how) return "";
    const title = running ? "Stop this job" : "Remove this job from the queue";
    return `<button type="button" class="btn-ghost btn-remove job-cancel" data-action="job-cancel" data-how="${how}" data-id="${escapeHtml(job.queueId || "")}" title="${title}" aria-label="${title}">✕</button>`;
}

async function cancelJob(how, id) {
    if (how === "music-scan") await api("/api/scan/cancel", { method: "POST", body: {} });
    else if (how === "video-scan") await api("/api/v1/scan/cancel", { method: "POST", body: {} });
    else if (how === "scrape") await api("/api/v1/scrape/cancel", { method: "POST", body: {} });
    else if (how === "files") await api("/api/v1/files/cancel", { method: "POST", body: {} });
    else if (how === "queue-cancel") await api(`/api/v1/queue/scans/${encodeURIComponent(id)}/cancel`, { method: "POST", body: {} });
    else if (how === "queue-drop") await api(`/api/v1/queue/scans/${encodeURIComponent(id)}`, { method: "DELETE", body: {} });
    else if (how === "arr-drop") await api(`/api/v1/queue/arr/${encodeURIComponent(id)}`, { method: "DELETE", body: {} });
    else if (how === "album-bulk") await api("/api/bulk/cancel", { method: "POST", body: {} });
    notify(how.endsWith("drop") ? "Removed from the queue." : "Stopping the job.", "info");
    if (typeof pollSystem === "function") pollSystem();
}

function jobLineClass(line) {
    if (line.startsWith("Working —")) return "is-working";
    if (line.startsWith("Saved —") || line.startsWith("Found —")) return "is-saved";
    if (line.startsWith("Failed —") || line.startsWith("Failed:")) return "is-failed";
    if (line.startsWith("No artwork —") || line.startsWith("No release —")) return "is-missing";
    if (line.startsWith("Queued —") || line.startsWith("Already complete —") || /^\d+ still queued/.test(line)) return "is-queued";
    return "";
}

function jobLogHtml(text, key) {
    const lines = String(text || "").split("\n").filter((line) => line.trim()).reverse();
    if (!lines.length) return "";
    return `<div class="job-log" data-job-log="${escapeHtml(key || "")}">${lines.map((line) => {
        const kind = jobLineClass(line);
        return `<div class="job-line${kind ? ` ${kind}` : ""}">${escapeHtml(line)}</div>`;
    }).join("")}</div>`;
}

function jobStatusText(key) {
    const entry = state.jobs[key] || { label: key || "Job", job: {} };
    const job = entry.job || {};
    const counts = job.total ? `${job.processed || 0}/${job.total}` : "";
    const head = [entry.label, job.status || "idle", job.message || "", counts, timeLeftText(job.seconds_left)].filter(Boolean).join(" · ");
    return job.log ? `${head}\n${job.log}` : head;
}

function copyPlainText(text) {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "0";
    area.style.left = "0";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.focus();
    area.select();
    area.setSelectionRange(0, area.value.length);
    let copied = false;
    try {
        copied = document.execCommand("copy");
    } catch (error) {
        copied = false;
    }
    area.remove();
    if (!copied) throw new Error("copy failed");
}

async function copyJob(key) {
    const text = jobStatusText(key);
    try {
        if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
        else copyPlainText(text);
        notify("Job status copied.", "info");
    } catch (error) {
        try {
            copyPlainText(text);
            notify("Job status copied.", "info");
        } catch (fallbackError) {
            notify("Could not copy the job status.", "warning");
        }
    }
}

function exportJob(key) {
    const entry = state.jobs[key] || { label: key || "Job", job: {} };
    const job = entry.job || {};
    const payload = {
        label: entry.label,
        status: job.status || "idle",
        message: job.message || "",
        phase: job.phase || null,
        mode: job.mode || null,
        processed: job.processed || 0,
        total: job.total || 0,
        log: job.log || "",
        result: job.result || null,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2) + "\n"], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
    link.href = url;
    link.download = `${String(entry.label || "job").toLowerCase().replace(/\s+/g, "-")}-${stamp}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
}

function scanJobBar(job) {
    const width = job.total ? Math.round(100 * (job.processed || 0) / job.total) : 0;
    return `<div class="progress-bar-bg job-progress" role="progressbar" aria-valuenow="${width}" aria-valuemin="0" aria-valuemax="100"><div class="progress-bar-fill" style="width:${width}%"></div></div>`;
}

const SPECIAL_COUNTRIES = {
    XW: "Worldwide",
    XE: "Europe",
    XU: "Unknown country",
    XX: "Unknown country",
};


// Recent: finished jobs of every kind (file jobs, scans, scrapes, background jobs), with how they ended and their log.
// Read while the Jobs panel is open, at most every 5 seconds; a job that just ended shows here instead of vanishing.
function loadRecentJobs(force) {
    const drawer = document.getElementById("job-drawer");
    if (!drawer || drawer.classList.contains("hidden")) return;
    const now = Date.now();
    if (!force && (state.recentJobsLoading || now - (state.recentJobsAt || 0) < 5000)) return;
    state.recentJobsLoading = true;
    state.recentJobsAt = now;
    api("/api/v1/jobs/recent?limit=30").then((data) => {
        const before = JSON.stringify(state.recentJobs || []);
        state.recentJobs = data.jobs || [];
        if (JSON.stringify(state.recentJobs) !== before) paintRecentJobs();
    }).catch(() => {}).finally(() => { state.recentJobsLoading = false; });
}

function recentJobLabel(job) {
    if (job.source === "files") return job.label || fileJobLabel(job.kind);
    if (job.source === "work") return jobLabel(job.kind);
    return job.label || "Job";
}

// What a finished job worked on: "Heat (1995), Alien (1979) and 3 more", every kept name in the tooltip.
function recentJobItemsText(job, shown = 5) {
    const names = (job && Array.isArray(job.items) ? job.items : []).filter(Boolean);
    if (!names.length) return "";
    const count = Math.max(Number(job.item_count) || 0, names.length);
    const head = names.slice(0, shown).join(", ");
    const rest = count - Math.min(shown, names.length);
    return rest > 0 ? `${head} and ${rest} more` : head;
}

function recentJobItemsHtml(job) {
    const text = recentJobItemsText(job);
    if (!text) return "";
    const all = (job.items || []).join("\n") + ((Number(job.item_count) || 0) > (job.items || []).length ? "\n…" : "");
    return `<div class="recent-job-items" title="${escapeHtml(all)}">${escapeHtml(text)}</div>`;
}

function recentJobsHtml() {
    const jobs = state.recentJobs || [];
    if (!jobs.length) return "";
    const status = (value) => {
        const text = String(value || "").toLowerCase();
        const word = { done: "Done", completed: "Done", failed: "Failed", error: "Failed", cancelled: "Stopped", canceled: "Stopped" }[text] || (value || "");
        const tone = word === "Failed" ? "is-failed" : word === "Stopped" ? "is-stopped" : "is-done";
        return `<span class="recent-job-status ${tone}">${escapeHtml(word)}</span>`;
    };
    const when = (value) => escapeHtml(String(value || "").replace("T", " ").slice(0, 19));
    const open = state.recentJobOpen || "";
    const rows = jobs.map((job) => {
        const key = `${job.source}:${job.id}`;
        const logButton = job.has_log
            ? `<button type="button" class="btn-ghost" data-action="recent-job-log" data-key="${escapeHtml(key)}">${open === key ? "Hide log" : "Log"}</button>`
            : (job.source === "video-scan" || job.source === "scrape" ? `<span class="muted" title="Open the scan engine, Scan history, for this log">Log in Scan history</span>` : "");
        const log = open === key ? `<div class="recent-job-log"><div class="job-actions"><button type="button" class="btn-ghost" data-action="recent-job-copy" data-key="${escapeHtml(key)}">Copy</button></div><pre class="job-log">${escapeHtml(state.recentJobLog || "Loading…")}</pre></div>` : "";
        return `<div class="recent-job">
            <div class="recent-job-head">${status(job.status)}<strong>${escapeHtml(recentJobLabel(job))}</strong><span class="muted">${when(job.finished_at)}</span>${logButton}</div>
            ${recentJobItemsHtml(job)}
            ${job.message ? `<div class="recent-job-message muted">${escapeHtml(job.message)}</div>` : ""}
            ${log}
        </div>`;
    }).join("");
    return `<div id="recent-jobs"><h3 class="job-group">Recent</h3>${rows}</div>`;
}

function paintRecentJobs() {
    const host = document.getElementById("job-list");
    if (!host) return;
    const old = document.getElementById("recent-jobs");
    const html = recentJobsHtml();
    if (old) old.outerHTML = html || "";
    else if (html) host.insertAdjacentHTML("beforeend", html);
}

async function toggleRecentJobLog(key) {
    if (state.recentJobOpen === key) {
        state.recentJobOpen = "";
        paintRecentJobs();
        return;
    }
    state.recentJobOpen = key;
    state.recentJobLog = "";
    paintRecentJobs();
    const [source, id] = key.split(":");
    try {
        const data = await api(`/api/v1/jobs/recent/${encodeURIComponent(source)}/${encodeURIComponent(id)}/log`);
        state.recentJobLog = data.log || "This job kept no log.";
    } catch (error) {
        state.recentJobLog = `The log could not be read: ${error.message}`;
    }
    if (state.recentJobOpen === key) paintRecentJobs();
}

// Runs straight from the click, not through the action queue: over plain http the browser only lets a page copy
// while it is still handling the click, and a copy that waited behind another action was refused without a word.
async function copyRecentJobLog() {
    const text = state.recentJobLog || "";
    if (!text) return notify("The log is still loading. Try again in a moment.", "info");
    try {
        if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
        else copyPlainText(text);
        notify("Job log copied.", "info");
    } catch (error) {
        try {
            copyPlainText(text);
            notify("Job log copied.", "info");
        } catch (fallbackError) {
            notify("The browser refused to copy. Select the log text and press Ctrl+C.", "warning");
        }
    }
}
