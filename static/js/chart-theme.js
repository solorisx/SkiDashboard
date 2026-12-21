/**
 * Shared Chart.js theming from the --sl-* design tokens (ADR-0003 §4).
 *
 * SlopelogCharts.theme() reads the current colours. SlopelogCharts.register(chart, apply) calls
 * apply(chart, theme) now and again after every `sl:themechange` on document, then updates the chart.
 */
window.SlopelogCharts = (function () {
    const registered = [];

    if (window.Chart && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        Chart.defaults.animation = false;
    }

    function theme() {
        const styles = getComputedStyle(document.documentElement);
        const token = name => styles.getPropertyValue(name).trim();
        const muted = token('--sl-text-muted');
        return {
            // Categorical series; five chart tokens, so a sixth slice repeats one that touches neither neighbour
            colors: [1, 2, 3, 4, 5, 3].map(i => token(`--sl-chart-${i}`)),
            grid: token('--sl-border'),
            surface: token('--sl-bg-card'),
            text: token('--sl-text-secondary'),
            muted,
            // Outlines that keep bars visible against the card (>= 3:1)
            primaryOutline: token('--sl-link'),
            previousFill: token('--sl-border-strong'),
            previousOutline: token('--sl-text-faint'),
        };
    }

    function paint(entry) {
        entry.apply(entry.chart, theme());
        // Not update('none'): that leaves the elements' shared options (colours) stale
        entry.chart.update();
    }

    function register(chart, apply) {
        const entry = { chart, apply };
        registered.push(entry);
        paint(entry);
        return chart;
    }

    document.addEventListener('sl:themechange', () => registered.forEach(paint));

    return { theme, register };
})();
