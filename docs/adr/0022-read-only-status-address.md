# ADR-0022: A read-only status address for agents

- **Status:** Proposed
- **Date:** 2026-12-31
- **Milestone:** 2.0 (all phases)
- **Issues:** solorisx/slopelog-planning#714

## Context

After each release somebody has to check that all services run the new version and that the nightly tasks ran, and with what result. The answers are in the server logs, which a person reads by hand. Agents prepare the releases and should be able to check this themselves, without being able to change anything.

Some of it is already kept: the state of the map import for a staff page, and the state of the scheduled Strava sync.

## Options

### A: The app answers one address with a fixed list of facts
Pros: no new provider, no personal data, access to nothing else, little code on top of what exists.
Cons: answers only what was foreseen; silent while the web service is down.

### B: Send the logs to an outside store that agents can query
Pros: search, full text, works while the app is down.
Cons: log lines can identify accounts and would go to a further processor of personal data.

### C: A log viewer of our own (Loki with Grafana)
It has real read-only roles and nothing leaves our services, but the logs would have to be forwarded, there would be two more services to run, and log lines with ids would reach agents. It can be added later beside A.

### D: Something in between that has full access to the logs and only passes them on
Pros: the real logs.
Cons: access that can do much more than read would lie in one more place.

### E: A ready-made package
`django-health-check` and `django-watchman` say whether a service answers, not which version runs or how a task ended; the first needs a newer Django. `django-celery-results` stores the arguments of tasks, which hold user ids.

## Decision

**A.** B or C is looked at again if the text of the logs is missed.

- **One address,** `GET /manage/status.json`, outside the client's API and its schema. It has a key of its own, sent in a header. Without a configured key, or with a wrong one, it answers like an address that doesn't exist (404).
- **It only reads.** The view runs in a read-only database transaction and starts no task.
- **An allow-list of facts:** version and last starts of the services, the age of the worker's last regular task, the length of the queue, last run and outcome of named tasks with their totals, the state of the map import and of the Strava sync, the size of the database. A new field needs a review against the next rule.
- **No free text and nothing about single users.** No log or error messages, no requested addresses, no names from map data, no ids of users or activities. Every text in the answer comes from our code or a fixed list. Agents treat the answer as data all the same.
- **Unknown is not ok.** A fact that is missing or can't be read is reported as such; the other facts are still answered.
- **Kept in the cache,** best effort, like the state of the map import.

Decided later, once this has served a release: kinds of errors since the release, which would need a table and so a decision of its own, and a staff page with the same facts. Response times only if they are missed.

## Consequences

- No change to the schema, no new package or service. One more setting; without it the address is off.
- Most checks after a release no longer need the logs. Errors come by mail where that is switched on; their text is still only in the logs.
- After the first release with it, and after the cache was cleared, a task is unknown until it has run again.
- A new nightly task has to be added to the list by hand.
- Failed starts, warnings, the database's own log and timeouts of the web server stay invisible to agents.
- The handling of the key is in solorisx/slopelog-planning#714.

## Open questions

- None for this step.
