# UI component and page inventory

Mechanical inventory of templates, shared components and static assets, so the redesign issues can be specced from facts. Generated from `main` at `985281b` by the commands below; no code changed. Re-run the commands from the repo root of a checkout at that commit (or later) and the counts should match, unless the templates have changed.

Context: [ADR-0003](adr/0003-ui-design-direction.md) §8–9 lists the fields this inventory follows.

## Table 1: templates

Command (one row per template, from `git ls-files`):

```sh
#!/bin/sh
prio() {
  case "$1" in
    admin/*) echo P4 ;;
    account/*|socialaccount/*|emails/*|base/privacy.html|base/terms.html|landing.html) echo P3 ;;
    home.html|cost/cost_home.html|activities/insights.html|activities/activity_list.html|activities/activity_detail.html|activities/lift_insights.html|activities/piste_insights.html|liftrides/statistics_season.html|activities/ski_area_piste_completeness_all.html|trips/trip_list.html|premium/premium_info.html) echo P1 ;;
    base/*|*/base.html|includes/*) echo layout ;;
    *) echo P2 ;;
  esac
}
for f in $(git ls-files '*/templates/*.html'); do
  p=$(echo "$f" | sed 's|.*/templates/||')
  ext=$(grep -oE "\{% extends ['\"][^'\"]+['\"]" "$f" | head -1 | sed -E "s/.*['\"]([^'\"]+)['\"]/\1/")
  inc=$(grep -oE "\{% include ['\"][^'\"]+['\"]" "$f" | sed -E "s/.*['\"]([^'\"]+)['\"]/\1/" | sed 's|.*/||; s|\.html$||' | paste -sd, -)
  comp=$(grep -oE 'class="[^"]*"' "$f" | sed -E 's/^class="//; s/"$//' | tr ' ' '\n' | awk '
    BEGIN { n = split("card modal table nav-tabs offcanvas dropdown accordion list-group form badge toast", C, " ") }
    { tok[$0] = 1 }
    END { out = ""; for (i = 1; i <= n; i++) { c = C[i]; hit = 0
            for (t in tok) if (t == c || index(t, c "-") == 1) { hit = 1; break }
            if (hit) out = out (out ? " " : "") c }
          print out }')
  s=$(grep -o 'style="' "$f" | wc -l)
  st=$(grep -o '<style' "$f" | wc -l)
  hex=$(grep -oE '#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b' "$f" | wc -l)
  js=""
  grep -q 'L\.map(' "$f" && js="$js leaflet"
  grep -q 'new Chart(' "$f" && js="$js chartjs"
  grep -qi 'select2' "$f" && js="$js select2"
  grep -qi 'datepicker' "$f" && js="$js datepicker"
  grep -q '\$(' "$f" && js="$js jquery"
  bi=$(grep -oE '\bbi-[a-z]' "$f" | wc -l)
  fa=$(grep -oE '\bfa-[a-z]' "$f" | wc -l)
  mob=""
  if grep -q '<table' "$f" && ! grep -q 'table-responsive' "$f"; then mob="table-no-wrap"; fi
  if grep -oE '(^|[ ;"{])(min-)?width:[[:space:]]*[0-9]+px' "$f" | grep -oE '[0-9]+' | awk '$1>=400{f=1} END{exit !f}'; then mob="$mob px>=400"; fi
  printf '| %s | %s | %s | %s | %s | %s | %s | %s | %s/%s | %s | %s |\n' \
    "$p" "${ext:-–}" "${inc:-–}" "${comp:-–}" "$s" "$st" "$hex" "${js:-–}" "$bi" "$fa" "${mob:--}" "$(prio "$p")"
done
```

Columns: template (under `*/templates/`), `{% extends %}` target as written, `{% include %}` targets, Bootstrap components (class token equal to, or prefixed `name-` by, the listed name), `style="` count, `<style` count, hex colours (3 or 6 digits, whole word), JS libraries (`L.map(`, `new Chart(`, `select2`, `datepicker`, `$(`), icons (`bi-` / `fa-` tokens), mobile flags, priority.

Mobile flags are static: `table-no-wrap` = a `<table` with no `table-responsive` in the file; `px>=400` = an inline `width:` or `min-width:` of 400px or more. Priority: P4 = `admin/*`; P3 = `account/*`, `socialaccount/*`, `emails/*`, privacy, terms and the public `landing.html`; P1 = dashboard (`home.html`), activity detail and the navbar/sidebar-linked pages; P2 = other logged-in pages; `layout` = shared partials and base templates (no priority). Where a page matches two rules, the earlier one in this order wins: P4, P3, P1, P2.

| Template | extends | include | Bootstrap | `style=` | `<style` | hex | JS | icons bi/fa | mobile | priority |
|---|---|---|---|---|---|---|---|---|---|---|
| admin/activity_profiling_dashboard.html | admin/base_site.html | – | table form | 0 | 0 | 0 | – | 0/0 | table-no-wrap | P4 |
| admin/activity_profiling_detail.html | admin/base_site.html | – | table | 2 | 1 | 4 | – | 0/0 | table-no-wrap | P4 |
| admin/strava-admin.html | admin/base_site.html | – | form | 0 | 0 | 0 | – | 0/0 | - | P4 |
| segment_map.html | – | map_tiles | – | 0 | 1 | 0 |  leaflet | 0/0 | - | P2 |
| account/email.html | base/base.html | – | table form badge | 2 | 0 | 0 | – | 0/0 | - | P3 |
| account/email/welcome_message.html | – | – | – | 21 | 0 | 14 | – | 0/0 | - | P3 |
| account/email_confirm.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/login.html | base/base.html | provider_list | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/logout.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/password_change.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/password_reset.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/password_reset_done.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/password_reset_from_key.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/password_reset_from_key_done.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/password_set.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/profile.html | base/base.html | – | card form badge | 2 | 1 | 2 | – | 11/0 | - | P3 |
| account/signup.html | base/base.html | provider_list | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/strava.html | base/base.html | – | card | 1 | 0 | 0 | – | 4/0 | - | P3 |
| account/user_deletion.html | base/base.html | – | form | 1 | 0 | 0 | – | 0/0 | - | P3 |
| account/verification_sent.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| activities/activity_card.html | – | – | card badge | 2 | 0 | 0 | – | 5/0 | - | P2 |
| activities/activity_detail.html | ../base/base.html | – | card modal table list-group form badge toast | 65 | 1 | 9 |  leaflet chartjs | 64/0 | - | P1 |
| activities/activity_list.html | ../base/base.html | activity_card,activity_card | card form badge | 3 | 0 | 2 |  leaflet | 24/0 | - | P1 |
| activities/activity_map.html | ../base/base.html | – | card form | 10 | 1 | 27 |  leaflet | 1/0 | - | P2 |
| activities/insights.html | ../base/base.html | – | card table dropdown badge | 11 | 1 | 18 |  chartjs | 24/0 | table-no-wrap | P1 |
| activities/lift_insights.html | ../base/base.html | – | card dropdown | 8 | 1 | 9 |  chartjs | 19/0 | - | P1 |
| activities/piste_insights.html | ../base/base.html | – | card dropdown | 5 | 0 | 7 |  chartjs | 18/0 | - | P1 |
| activities/ski_area_completeness_all.html | ../base/base.html | – | card dropdown | 5 | 1 | 0 | – | 4/0 | - | P2 |
| activities/ski_area_completeness_detail.html | ../base/base.html | – | card modal dropdown badge | 2 | 1 | 0 | – | 18/0 | - | P2 |
| activities/ski_area_piste_completeness_all.html | ../base/base.html | – | card dropdown | 7 | 1 | 0 | – | 4/0 | - | P1 |
| activities/ski_area_piste_completeness_detail.html | ../base/base.html | – | card table dropdown badge | 0 | 0 | 0 | – | 12/0 | - | P2 |
| admin/membership.html | base/base.html | – | card table form badge | 0 | 0 | 0 | – | 9/0 | - | P4 |
| admin/skiarea_network_upload.html | base/base.html | – | – | 1 | 1 | 17 | – | 0/0 | - | P4 |
| base/base.html | – | head,sidebar,messages,navbar,messages,footer,footer,scripts | – | 0 | 0 | 0 |  select2 | 3/0 | - | layout |
| base/footer.html | – | – | modal | 0 | 0 | 0 | – | 19/0 | - | layout |
| base/head.html | – | map_tiles | – | 0 | 1 | 2 |  select2 | 0/0 | - | layout |
| base/messages.html | – | – | – | 1 | 0 | 0 | – | 0/0 | - | layout |
| base/navbar.html | – | – | dropdown | 0 | 0 | 0 | – | 31/0 | - | layout |
| base/privacy.html | ../base/base.html | – | card | 4 | 0 | 0 | – | 47/0 | - | P3 |
| base/scripts.html | – | – | – | 0 | 0 | 0 | – | 0/0 | - | layout |
| base/season-navigation.html | – | – | – | 0 | 0 | 0 | – | 0/0 | - | layout |
| base/sidebar.html | – | – | – | 12 | 0 | 0 | – | 20/0 | - | layout |
| base/terms.html | ../base/base.html | – | card | 3 | 0 | 0 | – | 59/0 | - | P3 |
| cost/cost_home.html | base/base.html | – | card modal form badge | 0 | 0 | 0 |  datepicker | 25/0 | - | P1 |
| cost/season_pass_detail.html | base/base.html | – | card table badge | 0 | 0 | 0 | – | 25/0 | - | P2 |
| emails/activity_summary.html | – | – | – | 73 | 0 | 72 | – | 0/0 | table-no-wrap | P3 |
| home.html | base/base.html | – | modal | 32 | 1 | 14 |  chartjs | 27/0 | - | P1 |
| includes/map_tiles.html | – | – | – | 0 | 0 | 0 | – | 0/0 | - | layout |
| landing.html | base/base.html | – | – | 0 | 1 | 13 | – | 9/0 | - | P3 |
| liftrides/base.html | ../base/base.html | – | badge | 0 | 0 | 0 | – | 8/0 | - | layout |
| liftrides/statistics.html | liftrides/base.html | – | – | 0 | 0 | 0 | – | 5/0 | - | P2 |
| liftrides/statistics_season.html | liftrides/base.html | – | – | 0 | 0 | 0 | – | 5/0 | - | P1 |
| premium/premium_info.html | base/base.html | – | card table badge | 1 | 0 | 0 | – | 19/0 | table-no-wrap | P1 |
| socialaccount/signup.html | base/base.html | – | – | 1 | 0 | 0 | – | 0/0 | - | P3 |
| socialaccount/snippets/provider_list.html | – | – | – | 0 | 0 | 0 | – | 0/0 | - | P3 |
| trips/trip_detail.html | ../base/base.html | activity_card | card table badge | 3 | 0 | 4 |  leaflet chartjs | 11/0 | - | P2 |
| trips/trip_list.html | ../base/base.html | – | card badge | 1 | 0 | 0 | – | 8/0 | - | P1 |
| admin/osm-admin.html | admin/base_site.html | – | form | 38 | 0 | 19 |  select2 | 0/0 | table-no-wrap | P4 |
| area_segment_map.html | – | map_tiles | – | 0 | 1 | 0 |  leaflet | 0/0 | - | P2 |
| map.html | – | map_tiles | – | 0 | 1 | 0 |  leaflet | 0/0 | - | P2 |
| **Total (60 templates)** | | | | **328** | **16** | **233** | | **538/0** | | |

Priority counts: P1 11, P2 11, P3 22, P4 6, layout 10 (60 total).

Context check against ADR-0003 (≈330 `style=`, 16 `<style`, ≈220 hex): the totals above are 328, 16 and 233. The style and `<style` counts match; hex is about 6% above the ADR estimate; the ADR counts are approximate and were not made with this rule, so the gap is not yet explained.

## Table 2: static CSS and JS

Command (one row per file under `static/css/` and `static/js/`):

```sh
#!/bin/sh
for f in $(git ls-files static/css static/js); do
  b=${f#static/}
  hex=$(grep -oE '#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b' "$f" | wc -l)
  var=$(grep -o 'var(--sl-' "$f" | wc -l)
  dark=$(grep -o 'html\.dark' "$f" | wc -l)
  direct=$(git grep -l -F "$b" -- '*.html' | sed 's|^core/templates/||' | paste -sd' ' -)
  printf '| `%s` | %s | %s | %s | %s |\n' "$f" "$hex" "$var" "$dark" "${direct:-–}"
done
```

"Loaded by" lists the files that reference the asset by path. `base/head.html` loads the global assets (`core/templates/base/head.html:50-57`), and it is included by `base/base.html`, so every template that reaches `base/base.html` gets those assets. That is 40 templates from Table 1 (directly or through `liftrides/base.html`); the table names `base/head.html` for them rather than repeating the list. `static/examples/activity-cards-example.html` is a static demo page, not a template; it is listed where it loads an asset.

| File | hex | `var(--sl-` | `html.dark` | Loaded by |
|---|---|---|---|---|
| `static/css/components/action-cards.css` | 0 | 0 | 0 | base/head.html |
| `static/css/components/activity-cards.css` | 23 | 0 | 0 | static/examples/activity-cards-example.html |
| `static/css/components/area-completeness.css` | 0 | 0 | 0 | base/head.html |
| `static/css/components/badges.css` | 30 | 0 | 0 | activities/insights.html activities/lift_insights.html activities/piste_insights.html activities/ski_area_completeness_all.html activities/ski_area_completeness_detail.html activities/ski_area_piste_completeness_all.html activities/ski_area_piste_completeness_detail.html base/head.html static/examples/activity-cards-example.html |
| `static/css/components/cards.css` | 19 | 0 | 0 | base/head.html cost/cost_home.html liftrides/base.html |
| `static/css/components/display-toggles.css` | 0 | 0 | 0 | liftrides/base.html |
| `static/css/components/empty-states.css` | 6 | 0 | 0 | cost/cost_home.html liftrides/base.html |
| `static/css/components/progress-circles.css` | 16 | 0 | 0 | activities/lift_insights.html activities/piste_insights.html activities/ski_area_completeness_all.html activities/ski_area_completeness_detail.html activities/ski_area_piste_completeness_all.html activities/ski_area_piste_completeness_detail.html base/head.html static/examples/activity-cards-example.html |
| `static/css/components/season-pass.css` | 2 | 0 | 0 | base/head.html |
| `static/css/design-tokens.css` | 59 | 0 | 1 | base/head.html |
| `static/css/layouts/common-layouts.css` | 16 | 0 | 0 | static/examples/activity-cards-example.html |
| `static/css/layouts/page-header.css` | 11 | 0 | 0 | cost/cost_home.html landing.html liftrides/base.html |
| `static/css/layouts/sidebar.css` | 0 | 44 | 0 | base/head.html |
| `static/js/components/activity-cards.js` | 1 | 0 | 0 | static/examples/activity-cards-example.html |
| `static/js/cost_home.js` | 0 | 0 | 0 | cost/cost_home.html |
| `static/js/display-toggles.js` | 0 | 0 | 0 | liftrides/base.html |
| `static/js/map-tiles.js` | 0 | 0 | 0 | includes/map_tiles.html |
| `static/js/utils/common-utils.js` | 0 | 0 | 0 | static/examples/activity-cards-example.html |

## Table 3: shared class values

Command (exact `class="…"` values, counted once per template, kept where they appear in at least 3 templates, top 25):

```sh
#!/bin/sh
for f in $(git ls-files '*/templates/*.html'); do
  grep -oE 'class="[^"]*"' "$f" | sort -u
done | sort | uniq -c | awk '$1>=3' | sort -k1,1nr -k2 | head -25
```

Exact-string matches only: a value that differs by one class is counted separately. Values containing `{% %}` tags are counted as written. These are candidates for shared components; they are not proposals.

| Templates | `class` value |
|---|---|
| 26 | `class="text-muted"` |
| 17 | `class="col-12"` |
| 16 | `class="row g-4"` |
| 13 | `class="container mt-5 text-center"` |
| 13 | `class="mb-0"` |
| 12 | `class="container-fluid px-4 py-5"` |
| 12 | `class="row mb-5"` |
| 12 | `class="text-muted fw-medium"` |
| 11 | `class="card border-0 shadow-sm"` |
| 11 | `class="card-body"` |
| 11 | `class="p-4 bg-white rounded shadow-sm"` |
| 11 | `class="text-primary fw-bold"` |
| 10 | `class="fw-bold"` |
| 10 | `class="mb-3"` |
| 10 | `class="text-muted fs-5 mb-0"` |
| 9 | `class="col-md-6"` |
| 8 | `class="btn btn-primary"` |
| 8 | `class="display-6 fw-bold text-dark mb-2"` |
| 8 | `class="fw-bold mb-0"` |
| 8 | `class="mb-2"` |
| 8 | `class="mb-4"` |
| 8 | `class="row g-3"` |
| 8 | `class="text-decoration-none"` |
| 8 | `class="text-muted mb-0"` |
| 7 | `class="bi bi-calendar-event"` |

## Notes

- Counts are static: they come from the source text, not rendered HTML. Templates that pull classes in through Python or JS, and classes set at runtime, are not counted.
- Hex counts include any 3- or 6-digit `#` token (e.g. an `href="#abc"`); a few may not be colours.
- Bootstrap detection is per class token, so project classes that share a Bootstrap name (for example `card`) are counted too.
- `layout` rows are partials or base templates; they have no priority of their own.
- Table 2 covers `static/css/` and `static/js/` only; `static/examples/` appears only where it loads one of those assets.
