# ADR-0003: UI design direction

- **Status:** Proposed
- **Date:** 2026-12-21
- **Milestone:** 2.0 · P5
- **Issues:** solorisx/slopelog-planning#48, #49, #50

## Context

The owner made P5 mobile-first: users check and share stats on their phones (planning #81). One person maintains the app, so cost and no new toolchain matter most.

Today: Django templates on Bootstrap 5.3.3 and Bootstrap Icons (~530 uses), with `static/css/design-tokens.css` (`--sl-*`, dark mode via `html.dark` from `UserProfile.dark_mode`). `head.html` loads Leaflet and Chart.js 4.4.4 on every page and carries ~100 lines of Bootstrap dark-mode overrides. jQuery is loaded only for Select2 (plus bootstrap-datepicker on the cost page). Font Awesome serves only badge icons. Mobile nav is an off-canvas sidebar behind a hamburger (`<992px`). Templates contain ~330 `style=""`, 16 `<style>` blocks and ~220 hex colours. `--sl-slope` on white is 2.8:1 and `--sl-text-faint` 2.6:1, below AA for text. The app is a PWA (#91); CDN assets are being self-hosted (#111, #112). No npm build exists.

## Options

**CSS.** A: Bootstrap 5.3 + tokens: no migration, no build; tokens map onto `--bs-*` and `data-bs-theme`. Generic look unless tokens are applied consistently. B: Tailwind: utility-first and small output, but needs a Node build on Railway and a rewrite of every template. C: component library (Shoelace/Web Awesome, DaisyUI): ready components, but a second system beside Bootstrap during migration, and DaisyUI needs Tailwind.

**JS.** A: server-rendered templates + vanilla JS: no change. B: A + htmx (one vendored file, no build) for partial updates (filters, lists, "load more"); Alpine only if state grows. C: SPA (React/Vue) on a JSON API: doubles the surface (API, auth, routing), needs a build, and throws away working pages.

## Decision

1. **Stay on Bootstrap 5.3 + design tokens; no build step.** Tokens are the single source: map `--sl-*` onto Bootstrap's CSS variables and switch dark mode to `data-bs-theme="dark"`, removing the override block. New colours, spacing and radii are added as tokens, never as hex in templates.
2. **Server-rendered Django templates stay.** Progressive enhancement in small static JS modules; every page works without JS except maps and charts. htmx is the only allowed addition, vendored, adopted per page when a spec needs partial updates. No SPA. Removing jQuery/Select2 is a goal, not a P5 requirement.
3. **Icons and fonts:** Bootstrap Icons for all UI. Font Awesome Free stays only for badge icons (`Badge.icon` values live in migrations, so changing them is a data migration). Inter and both icon sets are self-hosted per #111/#112 with system-font fallback.
4. **Charts and maps:** keep Chart.js 4 and Leaflet. Load them only on pages that use them, and theme charts from tokens through one shared helper so dark mode and colours match.
5. **Mobile-first layout:** design at 360 px first; Bootstrap breakpoints. Below 992 px a bottom tab bar with 4 destinations + "More" replaces the hamburger; ≥992 px keeps the sidebar. Touch targets ≥44×44 px. Hover effects only under `@media (hover: hover)`. Respect `prefers-reduced-motion` and the safe-area insets (standalone PWA).
6. **Dark mode via tokens only.** Every component reads tokens; no `html.dark .x` selectors in new code.
7. **Accessibility baseline: WCAG 2.2 AA** for redesigned pages: 4.5:1 text contrast (fix `--sl-slope` and `--sl-text-faint` for text use), visible focus, labelled controls and icon buttons, keyboard-usable nav, charts with a text or table summary.
8. **Incremental migration, no big bang.** One page (or shared component) per PR, finished in that PR, so `main` stays promotable (ADR-0005). Order: shared layout and nav, then dashboard and activity detail (#50), then #85/#87/#88, then the rest. Token and Bootstrap-variable changes land first; they restyle old pages without breaking them. A page touched for a redesign leaves with no inline colours. No parallel "v2" templates or feature flag unless a spec needs one.
9. **The inventory (#49) must produce**, per template: base it extends, components used, `style=""` / `<style>` / hex counts, JS libraries, charts and maps, icon set, problems at 360 px, axe findings, and a priority from usage. Plus a list of repeated patterns that should become shared components.

## Consequences

- No schema or migration impact, unless dark mode gets a "follow system" option (see open questions).
- Easier: no toolchain to maintain; old and new pages coexist; agents can redesign one page per session.
- Harder: Bootstrap keeps a generic look unless the tokens are used with discipline; reviewers must reject new hex colours and inline styles.
- Any new front-end package (htmx included) or a build step is **tier 2** and needs the owner.
- Follow-up issues: "Map design tokens onto Bootstrap variables and `data-bs-theme`", "Mobile bottom navigation", "Load Chart.js and Leaflet per page", "Chart theme helper from tokens", "AA contrast fixes for tokens".

## Open questions (owner)

1. Bootstrap 5.3 + tokens, no build step. **Recommended.** (Alternative: Tailwind, tier 2.)
2. Allow vendored htmx when a spec needs it. **Recommended: yes, per spec.**
3. Bottom tab bar on mobile. **Recommended: yes**; which 4 destinations (proposal: Home, Activities, Trips, Insights).
4. Dark mode "follow system" for logged-in users (schema change, needs its own ADR). **Recommended: later**; anonymous pages follow the system now.
5. WCAG 2.2 AA as the bar for redesigned pages. **Recommended: yes.**
