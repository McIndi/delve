[![Build Status](https://github.com/McIndi/delve/actions/workflows/release.yml/badge.svg)](https://github.com/McIndi/delve/actions)
[![GitHub Sponsors](https://img.shields.io/github/sponsors/notesofcliff?style=social)](https://github.com/sponsors/notesofcliff)

# Delve

Delve is an open-source data workbench for ops teams, ad-hoc analysis and lightweight ETL. A pipeline search pulls data from anywhere, reshapes it, and sends the results out:

- **Pull:** `request` calls HTTP APIs, `run_query` runs SQL against your databases, and `read_file` reads files.
- **Reshape:** `eval`, `rex`, `chart`, `transpose` and the rest of Delve's 33 search commands.
- **Push:** scheduled searches run on a timer, as the user who owns the saved query.

Dashboards and alerts sit on top of the same searches. Delve runs locally for development and in Docker for production.

## Features
- Ingest data from diverse sources (REST API, file tail, syslog, scheduled queries)
- Transform and normalize data with custom pipelines
- Perform powerful search and filtering with a pipeline syntax
- Create interactive dashboards and visualizations
- Set up alerts and notifications
- Extend functionality with custom apps and commands

## Project Structure
- `manage.py` at the repository root for standard Django management
- Core apps (e.g., `events`, `users`) and configuration in top-level folders
- `requirements.txt` and `pyproject.toml` for Python dependencies
- `bootstrap.py` for automated build, packaging, and asset management
- `frontend/` for JavaScript and SCSS assets
- `docs/` for user and admin documentation, published via MkDocs and GitHub Pages
- `utilities/cli/` for ingestion utilities such as `tail-files.py` and `syslog-receiver.py`

## Quick Start

### 1. Clone the repository
```bash
git clone https://github.com/McIndi/delve
cd delve
```

### 2. Create and activate a virtual environment
```bash
python -m venv .venv
.venv\Scripts\activate  # On Windows
source .venv/bin/activate  # On Linux/macOS
```


### 3. Install dependencies
```bash
pip install -r requirements.lock.txt
```


### 4. Run database migrations
```bash
python manage.py migrate
```

### 5. Install frontend dependencies and build assets
```bash
npm ci
npx webpack --config webpack.config.js
```

### 6. Collect static files
```bash
python manage.py collectstatic --no-input
```

### 7. Create a superuser
```bash
python manage.py createsuperuser
```

### 8. Start the development server
```bash
python manage.py runserver
```

### 9. (Optional) Start additional services
```bash
# Task scheduler
python manage.py qcluster

# Syslog server
python utilities/cli/syslog-receiver.py

# Tail log files
python utilities/cli/tail-files.py /var/log/*.log
```

> **Defaults:** Delve ships with Whitenoise + CherryPy by default to keep air-gapped/offline use simple. Swap components as desired.
## Dependency Management

Python runtime dependencies are declared as ranges in `requirements.txt` at the repository root and pinned to exact versions in `requirements.lock.txt`. Do not add runtime dependencies to `pyproject.toml` or use `pip install .` or `pip install -e .`. For local development, Docker, and ZIP/air-gapped workflows, always install the lock:

```bash
pip install -r requirements.lock.txt
```

npm packages are pinned in `package-lock.json`; install them with `npm ci`.

To update dependencies, change the range in `requirements.txt`, then regenerate the lock as described in `docs/licences-and-sbom.md`.


## Database Creation in Docker Compose

When you set `DELVE_DATABASE_NAME`, `DELVE_DATABASE_USER`, and `DELVE_DATABASE_PASSWORD` in your `.env`, the Postgres container automatically creates the database and user with those credentials on first startup. No manual setup is required.

## Using Delve with Docker Compose

Delve ships with a `docker-compose.yaml` for easy setup. Make sure to copy `.env.example` to `.env` and fill in required values (see comments in the file).

### Build and Start All Services
```bash
docker-compose up --build
```
This will build the images and start the web server, worker, and Postgres database.

### Run Database Migrations (required after first start)
```bash
docker-compose exec web python manage.py migrate
```

### Create a Superuser (for admin access)
```bash
docker-compose exec web python manage.py createsuperuser
```

### View Logs for All Services
```bash
docker-compose logs -f
```

### Restart All Services
```bash
docker-compose restart
```

### Stop and Remove All Containers
```bash
docker-compose down
```

Visit http://127.0.0.1:8000/ in your browser to access the web UI.

### Docker Troubleshooting & Cleanup
- If a service fails to start, check logs with `docker-compose logs <service>`
- If environment variables are missing, Compose will error out with a message (for required secrets and DB credentials)
- To rebuild images after changing the Dockerfile, use `docker-compose build`

#### Inspect Docker State
- List all containers (running and stopped):
  ```bash
  docker ps -a
  ```
- List all images:
  ```bash
  docker images
  ```
- List all volumes:
  ```bash
  docker volume ls
  ```
- Show disk usage (images, containers, volumes, build cache):
  ```bash
  docker system df
  ```

#### Clean Docker Environment (remove all containers, images, volumes, caches)
- Remove stopped containers:
  ```bash
  docker container prune -f
  ```
- Remove unused images:
  ```bash
  docker image prune -a -f
  ```
- Remove unused volumes:
  ```bash
  docker volume prune -f
  ```
- Remove everything (containers, images, volumes, networks, build cache):
  ```bash
  docker system prune -a -f
  ```

## Advanced: Automated Build & Packaging For Air-Gapped Systems

You can use `bootstrap.py` to automate building, packaging, and asset management for deployment to air-gapped systems. While containerization is also supported, this utility enables deployment to air-gapped environments without requiring dependencies on the target system.

After running the following commands, you will have a zip file under `./dist/` containing everything needed to deploy Delve to an air-gapped system, including source code, Python interpreter, frontend and backend dependencies, and more:

- Clean build artefacts:
  ```bash
  python bootstrap.py clean --all
  ```
- Download and extract Python:
  ```bash
  python bootstrap.py download_python
  python bootstrap.py extract_python
  ```
- Install Python dependencies:
  ```bash
  python bootstrap.py run_pip_install
  ```
- Install frontend dependencies and build assets:
  ```bash
  python bootstrap.py run_npm_install
  python bootstrap.py build_frontend
  ```
- Collect static files:
  ```bash
  python bootstrap.py collectstatic
  ```
- Package everything:
  ```bash
  python bootstrap.py package
  ```

Or run all steps in sequence:
```bash
python bootstrap.py all
```

See the [Bootstrap Guide](docs/admin/Bootstrap_Guide.md) for full details and extensibility options.

## Documentation

Read the full documentation at **https://www.mcindi.com/delve/**.

- User Guide: [docs/user/Getting_Started.md](docs/user/Getting_Started.md)
- Admin Guide: [docs/admin/Installation_and_Setup.md](docs/admin/Installation_and_Setup.md), [docs/admin/Bootstrap_Guide.md](docs/admin/Bootstrap_Guide.md)
- Python API reference: generated from docstrings and signatures
- REST API: browse it via the web UI after starting the server

Generated reference docs live under `docs/reference/` and are published via
MkDocs and GitHub Pages. Build docs locally:

```bash
python -m pip install -r requirements-docs.txt
mkdocs build --strict
```

## Key Concepts
- **Events:** The core data unit, with indexed and extracted fields
- **Queries:** Pipeline-based data retrieval and transformation
- **Ingestion:** Multiple methods, including REST, file tail, and syslog
- **Field Extraction:** Index-time and search-time extraction
- **Custom Apps:** Extend Delve with new commands, dashboards, and APIs
- **Alerts:** Search-based and processor-based alerting

## Contributing
Contributions are welcome! Please see the documentation and open an issue or pull request.

## Support

Delve is an open-source project maintained in my spare time. 

If you find it useful, please consider [sponsoring me on GitHub](https://github.com/sponsors/notesofcliff)

## Delve or SIEMatic?

Delve and [SIEMatic](https://github.com/McIndi/SIEMatic) are both Django platforms with a pipeline search language, dashboards and alerts, and they do different jobs. Use Delve to work with any data: call APIs, query databases, read files, reshape the results and send them on. Delve is open source under AGPL-3.0. Use SIEMatic for security audit and detection: agents that ship Kubernetes and Keycloak events, findings with severity and MITRE mapping, and retention policies. SIEMatic is source-available under the Business Source License, with commercial licensing and support.

## License
Delve is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0). Copyright (c) 2025-2026 McIndi Solutions, LLC. The full licence text is in the `LICENSE` file at the root of this repository.
