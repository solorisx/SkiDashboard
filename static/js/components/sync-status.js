// Show the state of the user's Strava sync (core/templates/includes/sync_status.html) and follow it while it runs.
(function () {
    const root = document.querySelector('[data-sync-status]');
    if (!root) return;

    const POLL_MS = 5000;
    const GIVE_UP_MS = 15 * 60 * 1000;
    const RESUME_GRACE_MS = 60 * 1000;
    const OLD_DONE_MS = 10 * 60 * 1000;
    const ACTIVE = ['queued', 'listing', 'importing', 'waiting'];
    const REASONS = {
        reconnect: 'Strava access has expired',
        not_connected: 'Strava is not connected',
        strava_error: 'Strava did not answer, please try again later',
    };
    const SKIPPED = { not_ski: 'not ski or snowboard', deleted: 'deleted by you', already_imported: 'already imported' };

    const line = root.querySelector('[data-sync-line]');
    const spinner = root.querySelector('[data-sync-spinner]');
    const reload = root.querySelector('[data-sync-reload]');
    const reconnect = root.querySelector('[data-sync-reconnect]');
    const startedAt = Date.now();
    let wasActive = false;

    reconnect.href = root.dataset.reconnectUrl;

    // A deferred sync whose time has passed is stale. A page that watched it wait gives the retry a moment to report.
    function isStale(data) {
        const grace = wasActive ? RESUME_GRACE_MS : 0;
        return data.state === 'waiting' && !(Date.parse(data.resume_at) + grace > Date.now());
    }

    // A result this page did not watch is only news for a short while
    function isOldNews(data) {
        return data.state === 'done' && !wasActive && Date.now() - Date.parse(data.last_synced) > OLD_DONE_MS;
    }

    // HH:MM in the profile's time zone, like "Last synced"
    function clockTime(value) {
        const format = { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' };
        let formatter;
        try {
            formatter = new Intl.DateTimeFormat([], { ...format, timeZone: root.dataset.timeZone });
        } catch (error) {
            formatter = new Intl.DateTimeFormat([], format); // a zone name this browser does not know
        }
        return formatter.format(new Date(value));
    }

    function doneText(data) {
        const parts = [`Done: imported ${data.ok}`];
        const reasons = Object.keys(SKIPPED).filter(key => data.skipped[key] > 0);
        if (reasons.length) {
            const total = reasons.reduce((sum, key) => sum + data.skipped[key], 0);
            const detail = reasons.map(key => `${data.skipped[key]} ${SKIPPED[key]}`).join(', ');
            parts.push(`skipped ${total} (${detail})`);
        }
        if (data.failed > 0) parts.push(`failed ${data.failed}`);
        return parts.join(', ');
    }

    function text(data) {
        switch (data.state) {
            case 'queued': return 'Waiting to start';
            case 'listing': return 'Checking Strava';
            case 'importing': return `Importing ${data.ok + data.failed} of ${data.total}`;
            case 'waiting': return `Strava is busy, continuing at ${clockTime(data.resume_at)}`;
            case 'done': return doneText(data);
            case 'failed': return REASONS[data.reason] ? `Sync failed: ${REASONS[data.reason]}` : 'Sync failed';
            default: return '';
        }
    }

    function historyText(history) {
        if (!history) return '';
        if (history.state === 'waiting') {
            return `Older days: today's limit is reached, continuing at ${clockTime(history.resume_at)}`;
        }
        return 'Importing older days';
    }

    function show(data) {
        const active = ACTIVE.includes(data.state) && !isStale(data);
        const syncText = isStale(data) || isOldNews(data) ? '' : text(data);
        // The older days are only mentioned when there is nothing to say about the sync itself
        const message = syncText || historyText(data.history);
        // Only write on change, so screen readers are not told the same thing every few seconds
        if (line.textContent !== message) line.textContent = message;
        spinner.classList.toggle('d-none', !active);
        // New activities are only missing from this page if it saw the sync running
        reload.classList.toggle('d-none', !(data.state === 'done' && wasActive && data.ok > 0));
        reconnect.classList.toggle('d-none', !['reconnect', 'not_connected'].includes(data.reason));
        wasActive = wasActive || active;
        return active;
    }

    function schedule() {
        if (Date.now() - startedAt < GIVE_UP_MS) {
            setTimeout(poll, POLL_MS);
        } else {
            spinner.classList.add('d-none');
            line.textContent = 'Still syncing. Reload the page to check again.';
        }
    }

    async function poll() {
        let active;
        try {
            const response = await fetch(root.dataset.statusUrl, { headers: { Accept: 'application/json' } });
            if (!response.ok) throw new Error(response.status);
            active = show(await response.json());
        } catch (error) {
            active = wasActive; // keep following a running sync through a passing error
        }
        if (active) schedule();
    }

    poll();
})();
