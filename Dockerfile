# One container that serves the whole app: the FastAPI optimizer API under /api
# and the Next.js dashboard (built to static files) at /. Works on Render,
# Railway, Fly.io, Google Cloud Run or any VM with Docker.
#
#   docker build -t fleet-dispatch .
#   docker run -p 8000:8000 -e DATABASE_URL=... fleet-dispatch   # open http://localhost:8000

# ---- 1. Build the dashboard to plain HTML/JS (frontend/out) ----
FROM node:20-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# Empty = call the API on the same origin that served the page.
ENV NEXT_PUBLIC_API_URL=""
RUN npm run build

# ---- 2. Python API, which also serves the built dashboard ----
FROM python:3.12-slim
# LightGBM needs the OpenMP runtime.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY --from=web /web/out ./static

# Public deployment defaults: view-only (no retraining from the browser).
ENV FRONTEND_DIR=/app/static \
    ALLOW_RETRAIN=false \
    PYTHONUNBUFFERED=1
EXPOSE 8000
# Hosts like Render set $PORT; default to 8000 elsewhere.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
