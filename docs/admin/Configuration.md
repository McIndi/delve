# Configuration

Delve uses the Django configuration system, which involves setting various options in the `settings.py` file. This file contains all the configuration settings for your Delve instance.

## Overview of Django Configuration
Django configuration is typically done in the `settings.py` file, which includes settings for the database, installed apps, middleware, and more. You can also use environment variables to override settings, which is useful for different environments (e.g., development, testing, production).

### Using Environment Variables
To use environment variables in Django, you can use the `os` module to read environment variables and set them in `settings.py`. For example:

```python
import os

DEBUG = os.getenv('DJANGO_DEBUG', 'False') == 'True'
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('DB_NAME', 'delve'),
        'USER': os.getenv('DB_USER', 'delve_user'),
        'PASSWORD': os.getenv('DB_PASSWORD', 'password'),
        'HOST': os.getenv('DB_HOST', 'localhost'),
        'PORT': os.getenv('DB_PORT', '5432'),
    }
}
```

**NOTE**: The second argument to `os.getenv` is for the default value if the environment variable is not set.

## Configuration with docker-compose
When running Delve with Docker, configuration values are typically supplied via
environment variables defined in an `.env` file.  The project includes a
`docker-compose.yaml` and a corresponding `.env.example` file.  Copy the example
file to `.env`, update the values for your database and secret key, and
`docker-compose` will inject those settings into the containers at startup.

The standard `delve/settings.py` already looks for these environment variables,
so no additional changes are required to the image.  This approach keeps secrets
out of the settings file while still allowing easy configuration for different
environments.

## Configuring Email Settings
Django provides a flexible email backend system that allows you to configure various email settings. Here are the steps to configure email settings in `settings.py`:

### SMTP Email Backend
To use an SMTP server for sending emails, configure the following settings in `settings.py`:

```python
# filepath: /delve/settings.py
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = 'smtp.your-email-provider.com'
EMAIL_PORT = 587  # Common ports are 587 (TLS) or 465 (SSL)
EMAIL_USE_TLS = True
EMAIL_HOST_USER = 'your-email@example.com'
EMAIL_HOST_PASSWORD = 'your-app-specific-password'
DEFAULT_FROM_EMAIL = 'Delve Alerts <alerts@your-domain.com>'
```

### File-Based Email Backend
For development purposes, you can use the file-based email backend, which writes emails to a file instead of sending them. Configure the following settings in `settings.py`:

```python
# filepath: /delve/settings.py
EMAIL_BACKEND = 'django.core.mail.backends.filebased.EmailBackend'
EMAIL_FILE_PATH = '/tmp/app-messages'  # Change this to your preferred location
```

## Delve-Specific Configuration Options
Delve has several specific configuration options that you can set in `settings.py`:

- **DELVE_AUTORELOAD**: If `True`, Python source code changes will result in a reload of the server to apply the new code.
- **DELVE_SERVER_HOST**: The host on which to serve the Delve web UI (must also be in `ALLOWED_HOSTS` setting).
- **DELVE_SERVER_PORT**: The TCP port on which to serve the Delve web UI.
- **DELVE_SERVER_LOG_STDOUT**: If `True`, send HTTP server logging to stdout.
- **DELVE_MAX_REQUEST_BODY_SIZE**: The max size in bytes for request body size.
- **DELVE_MAX_REQUEST_HEADER_SIZE**: The max size in bytes for request headers.
- **DELVE_SSL_PRIVATE_KEY**: The TLS Private Key (in PEM format) to use for TLS.
- **DELVE_SSL_CERTIFICATE**: The TLS Certificate (in PEM format) to use for TLS.
- **DELVE_SSL_MODULE**: The SSL module to use with the web server (`builtin` or `openssl`).
- **DELVE_SOCKET_TIMEOUT**: The number of seconds to wait for sockets to be established.
- **DELVE_SOCKET_QUEUE_SIZE**: The number of connections to allow to queue before being rejected.
- **DELVE_ACCEPTED_QUEUE_TIMEOUT**: How long to wait for an HTTP request to be accepted before timing out.
- **DELVE_SERVER_MAX_THREADS**: The max number of threads to spawn to handle web requests.
- **DELVE_ENABLE_EXTRACTIONS_ON_CREATE**: If `True`, Delve will run field extraction functions on events based on sourcetype when the events are created.
- **DELVE_ENABLE_PROCESSORSS_ON_CREATE**: If `True`, Delve will run processor functions on events based on sourcetype when the events are created.
- **DELVE_ENABLE_EXTRACTIONS_ON_UPDATE**: If `True`, Delve will run field extraction functions on events based on sourcetype when the events are updated.
- **DELVE_ENABLE_PROCESSORSS_ON_UPDATE**: If `True`, Delve will run processor functions on events based on sourcetype when the events are updated.
- **DELVE_STRICT_VALIDATION**: (Experimental) If enabled, type checks will be performed on the values passed between search commands, which can cause crashes.
- **DELVE_DOCUMENTATION_DIRECTORY**: The directory where the Delve documentation will be served from.
- **DELVE_EXTRACTION_MAP**: A mapping of sourcetype to field extraction function to be called on each event with the specified sourcetype.
- **DELVE_PROCESSOR_MAP**: A mapping of sourcetype and processor function to be called on each event with the specified sourcetype.
- **DELVE_NAV_MENU**: A mapping of title and view to add to the side nav of the Delve web UI.
- **DELVE_SEARCH_COMMANDS**: A mapping of search commands to their functions.
- **Q_CLUSTER**: Not specific to Delve, but is the task scheduler used by Delve.
- **DELVE_SERVICE_COMMANDS**: The commands specifying the processes for the Delve Supervisor Service to spawn and keep alive.
- **DELVE_SERVICE_INTERVAL**: The number of seconds to sleep before the next check on the processes for the Delve Supervisor Service.

## The request search command

The `request` search command fetches URLs on behalf of a user, so it is restricted in two ways.

**Permission.** Users need the `events.use_request_command` permission ("Can use the request search command"). No default group has it. Grant it to a user or group in the admin site. Superusers always have it.

**Destinations.** By default a request may only reach public addresses. Delve resolves the host name, checks the resulting address, and connects to that same address, so a changing DNS answer cannot redirect the connection. Every redirect is checked again. These are refused: loopback (127.0.0.0/8, ::1), link-local (169.254.0.0/16 including cloud metadata addresses, fe80::/10), private ranges (10/8, 172.16/12, 192.168/16, fc00::/7), unspecified, multicast and other reserved ranges, plus IPv6 forms that embed an IPv4 address. Proxy environment variables are ignored.

To let users reach an internal source on purpose, set `DELVE_REQUEST_ALLOWED_NETWORKS` (environment variable, or `DELVE_REQUEST_ALLOWED_NETWORKS` in `settings.py` as a list). It takes host names and CIDR networks:

```bash
DELVE_REQUEST_ALLOWED_NETWORKS="intranet.example.com,10.20.0.0/16"
```

Allow the narrowest entries you can. A host name entry trusts whatever address that name resolves to, now and later: if its DNS record changes or is controlled by someone else, requests can reach the new address. Prefer CIDR entries for internal hosts. A CIDR entry allows those addresses whatever the name.

## Example Configuration

Use the existing `delve/settings.py` file in the project root as a reference for available options and environment variable support.


[Previous: Bootstrap Guide](Bootstrap_Guide.md) | [Next: Ingesting Data](Ingesting_Data.md)
