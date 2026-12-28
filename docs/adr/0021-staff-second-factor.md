# ADR-0021: A second factor for staff, with django-allauth

- **Status:** Accepted
- **Date:** 2026-12-28
- **Milestone:** 2.0
- **Issues:** solorisx/slopelog-planning#690

## Context

Staff pages should ask for more than the ordinary sign-in (password or Strava). There is very little staff, working mostly on the phone. Ordinary users should notice nothing. We don't want to write our own sign-in code.

## Options

### A: `allauth.mfa`, required for staff
Part of the package we already use; it works for every way of signing in. Authenticator app and recovery codes; passkeys can follow by a setting. Adds one table and three packages (`qrcode`, `fido2`, `cryptography`). Requiring it for staff only is a small middleware of ours.

### B: `django-otp` or `django-two-factor-auth`
Mature, but a second sign-in system beside allauth's, which we would have to join for Strava sign-in.

### C: Staff pages behind an access proxy
No code in the app. A further provider that all traffic or a further host depends on, and staff pages live among the ordinary addresses.

### D: No change
No work, no new packages; doesn't meet the goal.

## Decision

**A.**

- The authenticator app is the method, with recovery codes. No "remember this browser", no passkeys for now.
- Every staff page needs a session that was confirmed with the second factor. Staff without one are led to set it up. The new client and its API stay usable without it: they show staff only their own days.
- The admin's own sign-in form is replaced by the ordinary one.
- The second factor is for staff only; its pages don't exist for other users and are not translated.
- Required on the cloud by default, not in local copies.

## Consequences

- **Schema:** allauth's migrations add the table `mfa_authenticator`. No existing table changes, no data moves, no downtime.
- **Rollback** to a release without it: the table stays unused and sign-in is as before.
- After losing the phone and all recovery codes, another superuser can reset it in the admin. Without one it takes access to the hosting account, which must have a second factor of its own.
- Staff enter a code at each new sign-in.
- How the authenticator key is stored: solorisx/slopelog-planning#690.

## Open questions

- Passkeys later, instead of typing a code on the phone? A setting and one more page; not needed for this decision.
