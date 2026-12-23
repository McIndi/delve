# Security

Implementing security best practices is crucial for protecting your Delve instance and the data it processes. This section covers key security aspects, including the `SECRET_KEY` setting, configuring TLS, and other relevant security practices.

## SECRET_KEY Setting
The `SECRET_KEY` setting in `settings.py` is a critical component of your Django project's security. It is used for cryptographic signing and should be kept secret. Here are some best practices for managing the `SECRET_KEY`:

- **Keep It Secret**: Never share your `SECRET_KEY` or commit it to version control.
- **Use a Strong Key**: Generate a strong, random key. You can use tools like `python manage.py gen-secret-key` to generate a new key.
- **Rotate Secret Keys**: The `SECRET_KEY_FALLBACKS` can be set to a list of fallback secret keys for a particular Django installation. These are used to allow rotation of the `SECRET_KEY`.
- **Environment Variables**: Store the `SECRET_KEY` in an environment variable and read it in `settings.py`. For example:
  ```python
  import os

  SECRET_KEY = os.getenv('DJANGO_SECRET_KEY', 'your-default-secret-key')
  ```

## Configuring TLS
Transport Layer Security (TLS) is essential for securing data in transit between clients and the Delve server. Delve provides several configuration options for enabling and configuring TLS:

- **DELVE_SSL_PRIVATE_KEY**: The path to the TLS private key file (in PEM format).
- **DELVE_SSL_CERTIFICATE**: The path to the TLS certificate file (in PEM format).
- **DELVE_SSL_MODULE**: The SSL module to use with the web server.

To configure TLS, set these options in `settings.py`:

```python
DELVE_SSL_PRIVATE_KEY = '/path/to/private_key.pem'
DELVE_SSL_CERTIFICATE = '/path/to/certificate.pem'
DELVE_SSL_MODULE = 'builtin'
```

## Additional Security Practices
- **Use HTTPS**: Ensure that your Delve instance is accessible only over HTTPS to protect data in transit.
- **Update Regularly**: Keep your Delve instance and its dependencies up to date with the latest security patches.
- **Restrict Access**: Use firewalls and access controls to restrict access to your Delve instance.
- **Monitor Logs**: Regularly monitor application and server logs for suspicious activity.
- **Database Security**: Secure your database by using strong passwords, enabling encryption, and restricting access.

## Access Model
Each signed-in user sees and changes only their own events, saved queries, local and global contexts, and uploaded files. This is enforced by the stock search commands (`search`, `join`, `run_query`, `qs_delete`, `qs_update`, `qs_select_related`) on models that have a `user` owner field, by the REST API, and by the Django admin for staff who are not superusers. Superusers can see all rows in the Django admin. Sharing between users is not supported.

One exception, granted on purpose: the permission `events.search_all_users_events` lets a user search and read the events of all users (read only, events only). No group or user has it by default, and superusers must be granted it like anyone else. It does not allow changes or deletes of other users' events, or access to their saved queries, contexts or files. See User and Group Management.

Custom search commands, and models or commands you add to `DELVE_SEARCH_COMMANDS`, are not covered and must apply the same rule themselves. The rule does not protect against database administrators, server logs or backups.

## Field path rules
The stock search commands check every field name before they build a query.

- A name must be a stored field of the model, or a key inside a JSON field (for example `extracted_fields__status`). Lookups such as `__gt` or `__startswith` may follow.
- Relation names are refused in every mode: the owner field and its id (`user`, `user_id`), reverse relations, and any path that follows one (`user__username`, `user__groups__name`). The owner is applied for you, so a search never needs to name it. Refusals start with a code in square brackets: `[relation]`, `[unknown_field]` or `[alias_shadows_field]`.
- Names you create with `qs_annotate`, `qs_alias`, `qs_aggregate`, `qs_values` and `qs_group_by` must be plain names and cannot be the name of a real field, id attribute or relation. Real fields are checked first. A later step may use an alias only if an earlier step in the same search defined it. `qs_filter`, `qs_exclude`, `qs_having` and `qs_update` use `name=expression` to compare or assign a real field, not to create an alias.
- `--order-by` takes stored fields and JSON keys, with a leading `-` for descending order (write `--order-by=-created`, or with a space). `--latest-by` is not a sort: it groups events by the given fields and returns the newest event in each group. `--latest` returns the single newest event.
- Query expressions use a fixed list of functions and options. Quoted text is always a value, never SQL.
- `qs_select_related` keeps a compatibility path that follows only the owner join, and only for the caller's own rows. It does not let a search read fields of other records.
- The shared read permission is the one deliberate exception to the owner rule, for events only. Writes after such a search act on the caller's own events.
- `qs_update` may not change `user` or `id` unless the caller is a superuser. A superuser may assign a new owner; the rows selected are still the caller's own.

## Content-Security-Policy
Delve sends a `Content-Security-Policy` header on responses that pass through the Django CSP middleware: `script-src 'self'; object-src 'none'; base-uri 'self'`. Only scripts served from your Delve host can run. Inline scripts, inline event handlers (`onclick=` and similar), `javascript:` links and plugins are blocked, so a missed escaping bug is much harder to turn into running script. The policy has no rule for styles, images or fonts.

The header comes from Django's `ContentSecurityPolicyMiddleware` and the `SECURE_CSP` setting in `delve/settings.py`. This needs Django 6.0 or higher. The Delve pages, the Django admin and the REST API pages need no exception. If you add templates or admin widgets of your own, keep scripts in static files. Do not add `'unsafe-inline'` to `script-src`; that removes the protection.

## Reporting a Security Problem
Report problems privately, not in a public issue. The McIndi organization security policy applies: use GitHub private vulnerability reporting for this repository, or email security@mcindi.com.

---

[Previous: Monitoring and Maintenance](Monitoring_and_Maintenance.md) | [Next: Troubleshooting](Troubleshooting.md)
