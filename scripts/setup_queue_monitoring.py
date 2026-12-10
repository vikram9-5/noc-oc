#!/usr/bin/env python3
"""
Sets up Zabbix internal queue monitoring, so a backed-up processing queue
(pollers/preprocessors falling behind) actually raises an alert instead of
silently causing delayed data.

What it does:
  - Finds the built-in "Zabbix server" host (every Zabbix install ships
    one, monitoring itself) and confirms/links the official "Zabbix server
    health" template on it (it usually already is, but this makes sure).
  - Adds an item: zabbix[queue] (count of items whose data is more than
    10 minutes overdue) -- if the "Zabbix server health" template's
    already-included queue item isn't present for some reason, this adds
    it explicitly, keyed 'zabbix.queue.overdue' with a friendly name.
  - Adds a trigger: fires when the queue exceeds QUEUE_WARN_THRESHOLD
    (default 100) for QUEUE_WARN_PERIOD (default 5m), tagged
    scope:performance so it flows through the same tagging/correlation
    pipeline as everything else.

Idempotent: safe to re-run (checks before creating anything).
"""

import os
from zbx_client import get_client, logger

QUEUE_WARN_THRESHOLD = os.environ.get('QUEUE_WARN_THRESHOLD', '100')
QUEUE_WARN_PERIOD = os.environ.get('QUEUE_WARN_PERIOD', '5m')
ITEM_KEY = 'zabbix[queue]'


def find_zabbix_server_host(client):
    hosts = client.call('host.get', {
        'output': ['hostid', 'host', 'name'],
        'filter': {'host': ['Zabbix server']},
    }) or []
    if hosts:
        return hosts[0]

    # Extremely unusual (every default install ships this host), but
    # handle it rather than crashing -- fall back to any host tagged as
    # the Zabbix server itself isn't reliably discoverable otherwise, so
    # just warn and bail cleanly.
    logger.warning("Could not find the built-in 'Zabbix server' host -- "
                    "skipping queue monitoring setup. This is unusual; check "
                    "that Zabbix's default objects weren't deleted.")
    return None


def ensure_template_linked(client, host):
    templates = client.call('template.get', {
        'output': ['templateid', 'host'],
        'filter': {'host': ['Zabbix server health']},
    }) or []
    if not templates:
        logger.warning("Template 'Zabbix server health' not found on this Zabbix "
                        "version -- skipping template link (queue item will still "
                        "be added directly below).")
        return

    template = templates[0]
    current = client.call('host.get', {
        'output': ['hostid'],
        'hostids': host['hostid'],
        'selectParentTemplates': ['templateid'],
    })[0]
    linked_ids = {t['templateid'] for t in current.get('parentTemplates', [])}

    if template['templateid'] in linked_ids:
        logger.info("'Zabbix server health' template already linked to Zabbix server host")
        return

    new_templates = [{'templateid': t} for t in linked_ids] + [{'templateid': template['templateid']}]
    client.call('host.update', {'hostid': host['hostid'], 'templates': new_templates})
    logger.info("Linked 'Zabbix server health' template to Zabbix server host")


def ensure_queue_item(client, host):
    items = client.call('item.get', {
        'output': ['itemid', 'key_'],
        'hostids': host['hostid'],
        'filter': {'key_': ITEM_KEY},
    }) or []
    if items:
        logger.info(f"Queue item already present on Zabbix server host (key: {items[0]['key_']})")
        return items[0]['itemid']

    # ITEM_KEY ('zabbix[queue]') ships natively as part of the stock "Zabbix
    # server health" template (already linked above), so in practice it's
    # always already present -- the item.create below is just a fallback for
    # unusual setups where that template item was removed.

    result = client.call('item.create', {
        'hostid': host['hostid'],
        'name': 'Zabbix processing queue (>10m overdue)',
        'key_': ITEM_KEY,
        'type': 5,          # internal check
        'value_type': 3,    # unsigned int
        'delay': '1m',
        'tags': [{'tag': 'scope', 'value': 'performance'}],
    })
    itemid = result['itemids'][0]
    logger.info(f"Created queue item {ITEM_KEY} (itemid={itemid})")
    return itemid


def ensure_queue_trigger(client, host):
    trigger_name = 'Zabbix processing queue is backed up'
    existing = client.call('trigger.get', {
        'output': ['triggerid'],
        'hostids': host['hostid'],
        'search': {'description': trigger_name},
    }) or []
    if existing:
        logger.info("Queue trigger already exists")
        return

    expression = f"min(/Zabbix server/{ITEM_KEY},{QUEUE_WARN_PERIOD})>{QUEUE_WARN_THRESHOLD}"
    client.call('trigger.create', {
        'description': trigger_name,
        'expression': expression,
        'priority': 3,  # Average
        'tags': [
            {'tag': 'scope', 'value': 'performance'},
            {'tag': 'component', 'value': 'zabbix-server'},
        ],
    })
    logger.info(f"Created trigger '{trigger_name}' (expression: {expression})")


def main():
    client = get_client()
    host = find_zabbix_server_host(client)
    if not host:
        return

    ensure_template_linked(client, host)
    ensure_queue_item(client, host)
    ensure_queue_trigger(client, host)
    logger.info("Queue monitoring setup complete. Check Monitoring > Latest data > "
                "'Zabbix server' host, or Monitoring > Problems, for "
                "'Zabbix processing queue is backed up' if it ever fires.")


if __name__ == '__main__':
    main()
