// Tools, Schedules: every schedule on one page with its next run (curator/schedules.py).

state.schedules = { data: null, editing: "" };

const SCHEDULE_DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

async function openSchedules() {
    document.getElementById("schedules-modal").classList.remove("hidden");
    state.schedules.editing = "";
    if (!state.schedules.data) document.getElementById("schedules-list").innerHTML = `<p class="muted">Loading…</p>`;
    await loadSchedules();
}

async function loadSchedules() {
    showSchedules(await api("/api/v1/schedules"));
}

function showSchedules(data) {
    state.schedules.data = data;
    renderSchedules();
}

// The time of a crontab for the form: {mode, time, weekday, day, cron}. What the simple forms cannot say stays a crontab.
function scheduleClock(cron) {
    const text = String(cron || "").trim().split(/\s+/).join(" ");
    const [minute, hour, day, month, weekday] = text.split(" ");
    const clock = { mode: "custom", time: "03:00", weekday: 0, day: 1, cron: text };
    const number = (value) => /^\d+$/.test(value || "");
    if (!number(minute) || !number(hour) || month !== "*") return clock;
    clock.time = `${hour.padStart(2, "0")}:${minute.padStart(2, "0")}`;
    if (day === "*" && weekday === "*") clock.mode = "daily";
    else if (day === "*" && number(weekday)) Object.assign(clock, { mode: "weekly", weekday: Number(weekday) % 7 });
    else if (number(day) && weekday === "*") Object.assign(clock, { mode: "monthly", day: Number(day) });
    return clock;
}

function scheduleForm(item) {
    const clock = scheduleClock(item.cron);
    const option = (value, label, chosen) => `<option value="${value}" ${String(value) === String(chosen) ? "selected" : ""}>${label}</option>`;
    const modes = [["daily", "Every day"], ["weekly", "Every week"], ["monthly", "Every month"], ["custom", "Crontab"]];
    return `<tr class="schedule-edit" data-mode="${clock.mode}"><td colspan="4">
        <div class="job-actions" data-key="${escapeHtml(item.key)}">
            <select id="schedules-mode" aria-label="How often">${modes.map(([value, label]) => option(value, label, clock.mode)).join("")}</select>
            <select id="schedules-weekday" data-for="weekly" aria-label="Weekday">${SCHEDULE_DAYS.map((name, index) => option(index, name, clock.weekday)).join("")}</select>
            <label data-for="monthly">Day <input id="schedules-day" type="number" min="1" max="31" value="${clock.day}"></label>
            <input id="schedules-time" data-for="daily weekly monthly" type="time" value="${clock.time}" aria-label="Time">
            <input id="schedules-cron" data-for="custom" type="text" class="mono" value="${escapeHtml(clock.cron)}" aria-label="Crontab: minute hour day month weekday" placeholder="minute hour day month weekday">
            <button type="button" class="btn-primary" data-action="schedules-save">Save</button>
            <button type="button" class="btn-ghost" data-action="schedules-cancel">Cancel</button>
        </div></td></tr>`;
}

function scheduleRow(item) {
    const key = escapeHtml(item.key);
    const buttons = [
        item.edit ? `<button type="button" class="btn-ghost" data-action="schedules-edit" data-key="${key}">Change</button>` : "",
        item.remove ? `<button type="button" class="btn-ghost btn-remove" data-action="schedules-remove" data-key="${key}" data-name="${escapeHtml(item.name)}">Remove</button>` : "",
        item.settings ? `<button type="button" class="btn-ghost" data-action="schedules-settings" data-tab="${escapeHtml(item.settings)}">Settings</button>` : "",
    ].join(" ");
    const [day, rest] = String(item.next_text || "").split(" (");
    const next = item.on && item.next_text ? `<strong>${escapeHtml(day)}</strong>${rest ? `<br><small class="muted">${escapeHtml(rest.replace(")", ""))}</small>` : ""}`
        : `<span class="tag-pill">${item.on ? "Not planned yet" : "Off"}</span>`;
    const row = `<tr${item.on ? "" : ` class="schedule-off"`}>
        <td class="queue-fit">${next}</td>
        <td><strong>${escapeHtml(item.name)}</strong><br><small class="muted">${escapeHtml(item.group)}${item.note ? `. ${escapeHtml(item.note)}.` : ""}</small></td>
        <td class="queue-fit"${item.cron ? ` title="Crontab ${escapeHtml(item.cron)}"` : ""}>${escapeHtml(item.when)}</td>
        <td class="queue-fit">${buttons}</td>
    </tr>`;
    return state.schedules.editing === item.key ? row + scheduleForm(item) : row;
}

function renderSchedules() {
    const data = state.schedules.data || { items: [] };
    const host = document.getElementById("schedules-list");
    host.innerHTML = data.items.length
        ? `<div class="trash-scroll"><table class="queue-table trash-table stack-table"><thead><tr><th>Next run</th><th>Schedule</th><th>When</th><th></th></tr></thead><tbody>${data.items.map(scheduleRow).join("")}</tbody></table></div>`
        : `<p class="muted">Nothing is scheduled.</p>`;
    document.getElementById("schedules-zone").textContent = data.timezone ? `Times use ${data.timezone}.` : "";
    document.getElementById("schedules-scans").checked = !!data.scans_on;
    document.getElementById("schedules-backup").checked = !!data.backup_on;
}

// The page keeps a copy of the settings and writes all of it back on Save, so that copy gets the new lists too.
async function changeSchedules(path, body, done) {
    showSchedules(await api(`/api/v1/schedules/${path}`, { method: "POST", body }));
    if (done) notify(done, "success");
    if (!state.settings) return;
    const cfg = await api("/api/settings");
    ["scan_schedules", "scan_schedule_summaries", "player_clean_schedules", "schedule_enabled", "backup_enabled", "backup_mode", "backup_time",
        "backup_weekday", "backup_day", "backup_cron"].forEach((name) => { state.settings[name] = cfg[name]; });
}

async function saveScheduleTime() {
    const value = (id) => document.getElementById(id).value;
    const body = {
        key: state.schedules.editing, mode: value("schedules-mode"), time: value("schedules-time") || "03:00",
        weekday: Number(value("schedules-weekday")) || 0, day: Number(value("schedules-day")) || 1, cron: value("schedules-cron"),
    };
    await changeSchedules("change", body, "The schedule was changed.");
    state.schedules.editing = "";
    renderSchedules();
}

async function openScheduleSettings(tab) {
    document.getElementById("schedules-modal").classList.add("hidden");
    await openSettings();
    gotoSettingsTab(tab);
}

function onSchedulesAction(name, action) {
    if (name === "schedules-refresh") return runAction(loadSchedules);
    if (name === "schedules-edit" || name === "schedules-cancel") {
        state.schedules.editing = name === "schedules-edit" ? action.dataset.key : "";
        renderSchedules();
        const mode = document.getElementById("schedules-mode");
        if (mode && mode.focus && state.schedules.editing) mode.focus();
        return true;
    }
    if (name === "schedules-save") return runAction(saveScheduleTime);
    if (name === "schedules-settings") return runAction(() => openScheduleSettings(action.dataset.tab));
    if (name === "schedules-remove") {
        if (!window.confirm(`Remove this schedule?\n\n${action.dataset.name}`)) return true;
        return runAction(() => changeSchedules("remove", { key: action.dataset.key }, "The schedule was removed."));
    }
    return false;
}

document.addEventListener("change", (event) => {
    const box = event.target;
    if (!box) return;
    if (box.id === "schedules-mode") box.closest("tr").dataset.mode = box.value;
    if (box.id === "schedules-scans" || box.id === "schedules-backup") {
        const what = box.id === "schedules-scans" ? "scan" : "backup";
        runAction(() => changeSchedules("switch", { what, on: box.checked })).then(renderSchedules);      // a refused change shows the old state again
    }
});
