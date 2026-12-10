#!/usr/bin/env python3
"""
Registers the VM this docker-compose stack runs on as a proper monitored
host in Zabbix -- run AFTER host-agent/install_host_agent.sh has been run
directly on that VM (outside Docker).

Uses the interface address "host.docker.internal", which resolves to the
host VM's real IP from inside the zabbix-server container (see the
extra_hosts entry on zabbix-server in docker-compose.yml) -- this works
because zabbix-server is the one polling this host, so it's the one that
needs to resolve that name, and Zabbix (like most software) honours the
container's /etc/hosts for that.

Idempotent: safe to re-run.
"""

import os
from zbx_client import get_client, logger

HOST_VM_NAME = os.environ.get('HOST_VM_NAME', '').strip() or 'Docker Host VM'
HOST_GROUP_NAME = 'Infrastructure / Docker Hosts'
TEMPLATE_NAME = 'Linux by Zabbix agent'
AGENT_INTERFACE_IP = 'host.docker.internal'
AGENT_PORT = '10050'


def ensure_host_group(client):
    groups = client.call('hostgroup.get', {
        'output': ['groupid'],
        'filter': {'name': [HOST_GROUP_NAME]},
    }) or []
    if groups:
        return groups[0]['groupid']
    result = client.call('hostgroup.create', {'name': HOST_GROUP_NAME})
    groupid = result['groupids'][0]
    logger.info(f"Created host group '{HOST_GROUP_NAME}'")
    return groupid


def find_template(client):
    templates = client.call('template.get', {
        'output': ['templateid', 'host'],
        'filter': {'host': [TEMPLATE_NAME]},
    }) or []
    if not templates:
        logger.warning(f"Template '{TEMPLATE_NAME}' not found on this Zabbix version -- "
                        f"the host will still be created, just without a template linked. "
                        f"Link one manually in the Zabbix UI (Data collection > Hosts).")
        return None
    return templates[0]['templateid']


def main():
    client = get_client()

    existing = client.call('host.get', {
        'output': ['hostid'],
        'filter': {'host': [HOST_VM_NAME]},
    }) or []
    if existing:
        logger.info(f"Host '{HOST_VM_NAME}' already registered (hostid={existing[0]['hostid']}) -- nothing to do. "
                     f"Delete it in the Zabbix UI first if you want this script to recreate it.")
        return

    groupid = ensure_host_group(client)
    templateid = find_template(client)

    payload = {
        'host': HOST_VM_NAME,
        'name': HOST_VM_NAME,
        'interfaces': [{
            'type': 1,       # agent
            'main': 1,
            'useip': 0,       # use DNS name, not raw IP
            'ip': '',
            'dns': AGENT_INTERFACE_IP,
            'port': AGENT_PORT,
        }],
        'groups': [{'groupid': groupid}],
        'status': 0,  # enabled/monitored
    }
    if templateid:
        payload['templates'] = [{'templateid': templateid}]

    result = client.call('host.create', payload)
    logger.info(f"Registered host '{HOST_VM_NAME}' (hostid={result['hostids'][0]}), "
                f"polling {AGENT_INTERFACE_IP}:{AGENT_PORT}")
    logger.info("Give it a minute, then check Monitoring > Latest data in the Zabbix UI. "
                "If it shows 'red' (unreachable), check: (1) host-agent/install_host_agent.sh "
                "actually ran and zabbix-agent2 is active on the VM, (2) the VM's firewall "
                "allows the Docker bridge subnet on port 10050, (3) Docker Engine is 20.10+ "
                "(needed for the host.docker.internal extra_hosts entry to work on Linux).")


if __name__ == '__main__':
    main()
