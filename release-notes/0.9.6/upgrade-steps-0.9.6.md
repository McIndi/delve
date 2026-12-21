# Upgrade to 0.9.6

## Steps, in this order

1. Back up the database.
2. Stop the web and worker (Django Q) processes.
3. Install the new release (or image).
4. Set the `request` command's network rules before anything starts. By
   default `request` refuses loopback, private, link-local and other
   special-use addresses (IPv4 and IPv6). To allow some, list them in
   `DELVE_REQUEST_ALLOWED_NETWORKS`. Prefer address ranges (CIDR). A host name
   entry trusts whatever address that name resolves to, now and later, so a
   changed or hijacked DNS record changes where requests can go.
5. Run `python manage.py migrate`. It creates two permissions,
   `events.use_request_command` and `events.search_all_users_events`. Neither is
   granted to any group or user, on new or upgraded installs.
6. Start the web process only. Keep the worker (Django Q) process stopped.
7. Make the deliberate grants in the Django admin (Groups or Users):
   - `events.use_request_command` for the users or groups who need the
     `request` command. Without it the command is refused.
   - `events.search_all_users_events` for analysts who must search events
     other accounts own. Example: log collectors (`tail-files.py`,
     `syslog-receiver.py`, ...) send everything as one account, the
     `DELVE_INGEST_USERNAME` service user (default `delve-ingest`) or the
     basic-auth user. After the upgrade nobody else can search those events.
     Create a group such as `analysts`, give it `events | event | Can view event`
     and `events | event | Can search and read the events of all users`, and
     add the analysts. Superusers must be granted it too; they get nothing
     automatically. It is read only. A scheduled search sees all events only if
     its owner holds it.
8. Update your existing scheduled searches in place, in the admin, to the
   explicit selectors (see "Scheduled and unattended searches" below). Old
   schedules fail until updated.
9. Start the worker (Django Q) process.
10. Sign in as two ordinary users and check each sees only their own events and
    saved queries, and that an analyst with the new permission sees the
    collector events.
11. Review your groups in the Django admin. The "Users" group grants Django
    model permissions, which search commands and the admin check. The REST API
    does not use them: it requires a signed-in user and filters its
    endpoints to the user's own rows. Remove "change" and "delete"
    permissions from any group that does not need them.

## What changes if people relied on seeing each other's data

- In this document, `join` means the Delve search command that joins two result
  sets in Python. It is not the same as ORM relationships (database joins and
  subqueries across related models such as users, groups, saved queries and
  contexts). Stock searches refuse any field path that crosses a relation to
  another model, before a query is built. This includes
  the owner field itself (`user`, `user_id`), in normal and shared searches.
- The stock search commands `search`, `join`, `run_query`, `qs_delete`,
  `qs_update` and `qs_select_related` work on the signed-in user's own rows
  only, on models that have a `user` owner field (events, saved queries and
  similar). This includes superusers. The one exception is the opt-in
  permission above, which widens reads of events (`search`, `join`) and nothing else.
  Writes after such a search (`qs_delete`, `qs_update`) are re-scoped to the
  caller's own events; a limited (`--limit`) shared search cannot be written to.
- A model with no `user` field is refused in `search`.
- Custom search commands, and models or commands you add to
  `DELVE_SEARCH_COMMANDS`, are not covered. They must apply the same rule
  themselves, and Delve cannot check them.
- `qs_delete` and `qs_update` change only the rows the owner-scoped search
  selected, and the user also needs the Django model permission. Nothing
  authorizes them separately beyond that.
- `run_query` finds saved queries you own. A query saved by a colleague is not
  found, even with the same name.
- Query paths that follow relations past your own user row are refused.
- The stock query commands accept a fixed list of functions and options, and
  treat quoted text as a value. Expressions that used other functions or
  SQL options stop working. This is a rule for those commands, not a general
  guarantee about every query path.
- `qs_update` cannot change the `user` or `id` fields unless you are a superuser.
- Staff who are not superusers see only their own rows in the Django admin and
  cannot change the owner there. Superusers still see all rows in the admin.
- `search` with `--limit` and no order uses creation time, then id. Other
  commands keep the database's own order unless you sort.
- Delve 0.9.6 has no sharing between users, with one exception: the
  permission `events.search_all_users_events` (read only, events only). Without
  it, data one user ingested is not visible to others. Plan how teams will get
  data under the accounts that need it: either ingest it with each user's own
  credentials or token, or grant that permission to the analysts who need to
  read the shared events. Superusers must be granted it too.

The owner rule does not protect against database administrators, server logs or
backups.

## Scheduled and unattended searches

Scheduled tasks (Django Q calling `events.util.run_query`) run as the user who
owns the saved query and see only that user's events. Schedules must now name
the owner.

Update each schedule in place. In the Django admin go to Django Q, Scheduled
tasks, and for each task whose function is `events.util.run_query`:

1. Check who owns the saved query. That owner is the identity the search runs as.
2. Set Args to the saved query, in one explicit form, as a Python literal:
   `'name:High Error Rate Alert'` or `'id:<query uuid>'`. Django Q2 reads this
   field as Python literals, not JSON; a JSON list is read as one list argument.
3. Set Keyword arguments to the owner, in one explicit form:
   `owner='username:alice'` or `owner='id:<user uuid>'`. A bare name or id is refused.
4. Save. Check the next run in the Django Q task results.

What to expect:

- A schedule with no `owner`, or with a bare name or id, fails with an error
  and runs nothing. Old name-only schedules fail until you update them.
- Delve looks up one saved query matching the query and the owner. If none or
  several match, the task fails. Rename duplicates, or use the id.
- A saved query owned by userA sees userA's events only.
- Query text that is not a saved query is refused.
- An owner who is deactivated or missing is refused with an error.
- A schedule that read data owned by another account returns less now. Move
  the saved query to the account that holds the data.
- The `send_email` command exists in the code but is absent from the default
  command registry (`DELVE_SEARCH_COMMANDS`). Scheduled searches cannot send
  email unless you add it yourself, and it has no permission check. Use
  processor-based alerts for email. No other recurring job path was found in
  the code.

## Limits to know about

- The `request` command checks the address it connects to and re-checks every
  redirect. It does not replace network rules: also limit outbound traffic
  from the Delve server.
