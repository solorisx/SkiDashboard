// First profile setup: preselect the browser's time zone. Nothing is saved until the form is submitted.
(function () {
    const select = document.querySelector('select[data-detect-timezone]');
    if (!select) return;

    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (Array.from(select.options).some((option) => option.value === zone)) {
        select.value = zone;
    }
})();
