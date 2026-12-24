# Stage 1: Frontend build
# Base images are pinned by digest. The tag is only a label for readers (checked 2026-12-23).
# Not pinned: apt packages inside the base images, and the npm that ships with the node image.
FROM node:26-bookworm-slim@sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214 AS frontend
WORKDIR /app
COPY package.json package-lock.json ./
COPY webpack.config.js ./
COPY frontend ./frontend
RUN npm ci
RUN npx webpack --config webpack.config.js

# Stage 2: Python builder
# python:3.14.6-slim-bookworm
FROM python:3.15.3-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017 AS builder
WORKDIR /app
COPY requirements.lock.txt .
RUN python -m pip install pip==26.3.1 && pip install -r requirements.lock.txt
COPY . .
COPY --from=frontend /app/staticfiles ./staticfiles
RUN python manage.py collectstatic --no-input

# Stage 3: Runtime
# python:3.14.6-slim-bookworm (same image as the builder: /usr/local is copied across)
FROM python:3.15.3-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd -m appuser
WORKDIR /app
COPY --from=builder /usr/local /usr/local
COPY --from=builder /app /app
RUN mkdir -p /app/log \
 && chown -R appuser:appuser /app
USER appuser
EXPOSE 8000
CMD ["python", "manage.py", "serve"]