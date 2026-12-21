FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Create non-root runtime user with pinned UID/GID for stable volume permissions
RUN addgroup --system --gid 10001 smartpot \
 && adduser --system --uid 10001 --ingroup smartpot smartpot

# Install dependencies first for better layer caching
COPY requirements.txt .
RUN pip install -r requirements.txt

# Copy only runtime application files with non-root ownership
COPY --chown=smartpot:smartpot main.py setup_admin.py board_registry.json schema.sql ./
COPY --chown=smartpot:smartpot core ./core
COPY --chown=smartpot:smartpot features ./features

RUN mkdir -p /data /models && chown smartpot:smartpot /data /models
USER smartpot

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=3)" || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8090", "--workers", "1", "--no-access-log"]
