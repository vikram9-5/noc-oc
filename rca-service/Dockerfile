FROM python:3.11-slim

LABEL maintainer="Zabbix Stack"
LABEL description="RCA (Root Cause Analysis) service: Zabbix problem -> LangGraph pipeline -> Zabbix event message"

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./
COPY *.js ./

ENV PYTHONUNBUFFERED=1

EXPOSE 5003

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:5003/health || exit 1

# One worker process only: app.py keeps the RCA queue in memory.
CMD ["gunicorn", "--bind", "0.0.0.0:5003", "--workers", "1", "--threads", "4", "--timeout", "60", "app:app"]
