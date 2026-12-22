// Dashboard, settings not saved yet: send the browser's time zone once per tab. No visible change.
(function () {
    const card = document.querySelector('[data-detect-timezone-url]');
    if (!card) return;

    try {
        const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
        if (!zone || zone === 'UTC' || sessionStorage.getItem('timezoneSent')) return;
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
