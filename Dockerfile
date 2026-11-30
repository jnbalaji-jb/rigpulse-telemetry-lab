FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RIGPULSE_DATABASE_URL=/data/rigpulse.db

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir . && \
    useradd --create-home --shell /bin/bash rigpulse && \
    mkdir -p /data && chown -R rigpulse:rigpulse /app /data

USER rigpulse
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"

CMD ["uvicorn", "--factory", "rigpulse.api:create_app", "--host", "0.0.0.0", "--port", "8000"]