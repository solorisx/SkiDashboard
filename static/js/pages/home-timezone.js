// Dashboard, settings not saved yet: send the browser's time zone once per tab. No visible change.
(function () {
    const card = document.querySelector('[data-detect-timezone-url]');
    if (!card) return;

    const utcAliases = ['UTC', 'Etc/UTC', 'Etc/UCT', 'Etc/Universal', 'Etc/Zulu', 'UCT', 'Universal', 'Zulu'];
    try {
        const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
        if (!zone || utcAliases.includes(zone) || sessionStorage.getItem('timezoneSent')) return;
        sessionStorage.setItem('timezoneSent', '1');
        fetch(card.dataset.detectTimezoneUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': card.dataset.csrf },
            body: JSON.stringify({ timezone: zone }),
        }).catch(() => {});
    } catch (error) {
        // Detection is optional: the settings page still offers it
    }
})();
