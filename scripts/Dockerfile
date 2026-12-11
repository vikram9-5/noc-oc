FROM python:3.11-slim

LABEL maintainer="Zabbix Stack"
LABEL description="Zabbix one-shot automation: retention, auto-tag, event correlation"

RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip setuptools wheel jaraco.context && pip install --no-cache-dir -r requirements.txt

COPY *.py .

ENV PYTHONUNBUFFERED=1
RUN useradd -r -u 10001 -s /usr/sbin/nologin app
USER 10001

# Default: run all automation scripts in sequence.
# NOTE (production audit): this used to call the older auto_tag.py, but
# zabbix_tagger.py is a superset (adds customer/env/os/service_type tags
# too) and was already in this folder but never actually invoked anywhere.
# Removed auto_tag.py and wired zabbix_tagger.py in here instead.
# event_correlation.py, setup_trigger_dependencies.py, and setup_alerting.py
# all depend on the scope=availability tag the tagger applies, so they run
# after it. setup_sustained_conditions.py is independent of tagging (it
# matches on item key, not tags) but sits here alongside the other
# trigger-shape changes rather than off with the report-only tools below.
# setup_queue_monitoring.py, setup_glpi_webhook.py, and setup_rca_webhook.py
# are independent, run last (setup_glpi_webhook.py no-ops until
# ./setup_glpi_api.sh has been run, setup_rca_webhook.py no-ops when
# RCA_ENABLED=false in .env -- see their own docstrings).
#
# analyze_alert_noise.py is NOT in this chain -- it's a report (never
# changes Zabbix config), run on demand:
#   docker compose run --rm zabbix-automation python analyze_alert_noise.py
CMD ["sh", "-c", "python retention_setup.py && python zabbix_tagger.py && python event_correlation.py && python setup_trigger_dependencies.py && python setup_topology_dependencies.py && python setup_sustained_conditions.py && python setup_thresholds.py && python setup_alerting.py && python setup_mail_policy.py && python setup_queue_monitoring.py && python setup_sophos_firewall.py && python setup_isp_monitoring.py && python setup_nvr_isapi.py && python setup_glpi_webhook.py && python setup_rca_webhook.py"]
