FROM python:3.12-slim

WORKDIR /app

# System deps for reportlab PDF generation
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libpq-dev curl putty-tools \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Create data directory for SQLite
RUN mkdir -p /data

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# --workers 1 (not 2): this app is I/O-bound -- every request just awaits
# Zabbix/GLPI/VictoriaMetrics HTTP calls -- so one asyncio event loop already
# handles concurrent requests fine; it's not CPU-bound work that needs a
# second process (and this container is capped at cpus: 0.5 anyway, so a
# 2nd worker was fighting the 1st for that same slim budget, not adding real
# parallelism). More importantly, services/zabbix.py's get_events() cache is
# a plain in-process dict -- with 2 workers each has ITS OWN cache and its
# own ZabbixClient login session, so requests landing on the other worker
# missed the cache entirely (~50/50) and both workers independently re-ran
# the same expensive month-range Zabbix query. One worker means one cache,
# so the fix in services/zabbix.py actually takes effect on every request.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
