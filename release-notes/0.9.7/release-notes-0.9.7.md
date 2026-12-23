# Delve 0.9.7

This is a security release. In version 0.9.6 and earlier, text from one user's
events could run as script in the browser of another user who viewed it in the
explore results. Everyone should upgrade. Advisory:
[GHSA-w2f3-7hrg-9h25](https://github.com/McIndi/delve/security/advisories/GHSA-w2f3-7hrg-9h25).

## What an admin will notice

- The explore page shows result and table text as text. The same applies to
  the saved query, local context, file upload and search command tables.
- Pages send a `Content-Security-Policy` header that allows scripts only from
  your Delve host (`script-src 'self'`). Inline scripts and inline event
  handlers are blocked. Delve pages, the Django admin and the REST API pages
  need no exception. If you add templates or admin widgets of your own, keep
  scripts in static files.
- The `table` search command returns cell values as they are. It no longer
  HTML-escapes string cells, so API clients that showed those cells as HTML
  must now escape them.
- The REST API browsable pages log out with a form button instead of a link
  with an inline handler.
- Django 6.0 or newer is required (it was already what a new install got).
  The admin setup page now says Python 3.12 or higher.

## Workaround, if you cannot upgrade

Do not grant `events.search_all_users_events` until you upgrade, and avoid
value-list searches over event text that people you do not trust can write.

## Fixed

- Result and table cells in the explore view are built as text, and table
  column titles are escaped.

## Upgrade

No migration and no new settings. Install the new release or image and restart
the web and worker processes.
