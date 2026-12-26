// The season pass calculator: copying the address of a result. Where the browser has no clipboard, no button shows.
(function () {
    const box = document.querySelector('.copy');
    if (!box || !navigator.clipboard || !navigator.clipboard.writeText) {
        return;
    }
    const status = box.querySelector('[role="status"]');
    box.querySelector('button').addEventListener('click', function () {
        status.textContent = '';
        navigator.clipboard.writeText(window.location.href).then(
            function () { status.textContent = status.dataset.copied; },
            function () { status.textContent = status.dataset.failed; }
        );
    });
    box.hidden = false;
}());
