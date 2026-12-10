FROM python:3.11-slim

LABEL maintainer="Zabbix Stack"
LABEL description="Zabbix to VictoriaMetrics metrics exporter"

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY exporter.py .

ENV PYTHONUNBUFFERED=1

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import requests; requests.get('http://victoriametrics:8428/health', timeout=5)" || exit 1

CMD ["python", "exporter.py"]
