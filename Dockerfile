# Stage 1: Frontend build
FROM node:24-bookworm-slim AS frontend
WORKDIR /app
COPY package.json package-lock.json ./
COPY webpack.config.js ./
COPY frontend ./frontend
RUN npm ci
RUN npx webpack --config webpack.config.js

# Stage 2: Python builder
FROM python:slim AS builder
WORKDIR /app
COPY requirements.lock.txt .
RUN python -m pip install --upgrade pip && pip install -r requirements.lock.txt
COPY . .
COPY --from=frontend /app/staticfiles ./staticfiles
RUN python manage.py collectstatic --no-input

# Stage 3: Runtime
FROM python:slim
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