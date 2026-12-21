# Delve 0.9.6

This is a security release. In version 0.9.5 and earlier, a signed-in user
could use search commands to read or change other users' events and saved
queries, and could make the server fetch a URL, including internal addresses.
Everyone should upgrade. Advisory: [GHSA-pwxp-ff9r-h7wv](https://github.com/McIndi/delve/security/advisories/GHSA-pwxp-ff9r-h7wv).

## What an admin will notice

- Searches, saved queries, scheduled searches and the Django admin work on the
  signed-in user's own data only. Staff who are not superusers see only their
  own rows in the admin. Superusers still see all rows there.
- The `request` command needs a new permission, `events.use_request_command`,
  which no group has by default. It also refuses private and special-use
  addresses unless you allow them in `DELVE_REQUEST_ALLOWED_NETWORKS`.
- A new permission, `events.search_all_users_events`, lets chosen users read
  (not change) the events of all users, for example events that log collectors
  send under one service account. No one has it by default, and superusers must
  be granted it too.
- Scheduled searches must name the owner and the saved query in the new form
  (`owner='username:alice'` or `owner='id:<uuid>'`; `'name:<text>'` or
  `'id:<uuid>'`). Update old schedules in place; until then they fail.
- Searches can no longer name relations in field paths (for example `user`,
  `user_id` or `user__username`), and raw SQL options in query expressions are
  refused. The owner is applied for you.
- `search` with `--limit` and no sort order now uses creation time, then id.
- Run `python manage.py migrate`, then make your grants, then start the workers.
  See the [upgrade steps](https://github.com/McIndi/delve/blob/v0.9.6/release-notes/0.9.6/upgrade-steps-0.9.6.md).

## Fixed

- `search`, `join`, `run_query`, `qs_delete`, `qs_update` and
  `qs_select_related` work on the signed-in user's own events and saved
  queries, on models with a `user` owner field. Models with no owner field are
  refused.
- The owner check runs when a query is built, before it is sent, including
  counts, aggregates, updates and deletes.
- `run_query` finds only your own saved queries.
- `qs_update` cannot change the owner or id of a row unless you are a
  superuser. A superuser may assign a new owner; which rows change is still
  limited to the caller's own rows.
- The REST local-context create call checks the name against the caller's own
  contexts only.
- `request` refuses private, loopback, link-local and other special-use
  addresses (IPv4 and IPv6) unless an admin allows them. A host name in the
  allow list trusts whatever address it resolves to, so prefer address ranges.

Details of the field path rules, alias rules and the owner join in
`qs_select_related` are in the admin guide, Security page.

## Notes

- Custom search commands and models you add to the command registry must apply
  the owner rule themselves.
- `qs_delete` and `qs_update` change only the rows the owner-scoped search
  selected, and still need the Django model permission.
- The Users group grants Django model permissions (search commands, admin). The
  REST API does not use them.
- Writes after a search by a holder of `events.search_all_users_events`
  (`qs_delete`, `qs_update`) still touch only the caller's own events. Saved
  queries, contexts and files of others stay private.
- Superusers still see all rows in the Django admin.
- There is no sharing between users in this release, with one exception: an
  admin can grant `events.search_all_users_events` so chosen users can read the
  events of all users (read only).
- The `send_email` command is absent from the default command registry; docs
  that mentioned it were corrected.
- This release adds a two-user test suite for the search commands, the admin
  and scheduled searches.
