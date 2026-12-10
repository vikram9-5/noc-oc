#!/usr/bin/env python3
"""
Shared Zabbix API client for the automation scripts in this folder
(retention_setup.py, auto_tag.py, event_correlation.py).

Same login/call pattern as zabbix-exporter/exporter.py so behaviour is
consistent across the stack. Reads connection info from environment
variables (see docker-compose.yml -> zabbix-automation service).
"""

import os
import sys
import logging
import requests

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

ZABBIX_URL = os.environ.get('ZABBIX_URL', 'http://zabbix-web:8080/api_jsonrpc.php')
ZABBIX_USER = os.environ.get('ZABBIX_USER', 'Admin')
ZABBIX_PASSWORD = os.environ.get('ZABBIX_PASSWORD', 'zabbix')


class ZabbixAPIError(Exception):
    pass


class ZabbixClient:
    def __init__(self, url=ZABBIX_URL, user=ZABBIX_USER, password=ZABBIX_PASSWORD):
        self.url = url
        self.user = user
        self.password = password
        self.auth_token = None
        self.request_id = 0

    def _call(self, method, params=None, raise_on_error=True):
        self.request_id += 1
        payload = {
            'jsonrpc': '2.0',
            'method': method,
            'params': params or {},
            'id': self.request_id,
        }
        headers = {'Content-Type': 'application/json-rpc'}
        if self.auth_token and method != 'user.login':
            # Zabbix 6.4+/7.x prefer the Authorization header
            headers['Authorization'] = f'Bearer {self.auth_token}'

        resp = requests.post(self.url, headers=headers, json=payload, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        if 'error' in data:
            msg = f"Zabbix API error on {method}: {data['error']}"
            if raise_on_error:
                raise ZabbixAPIError(msg)
            logger.error(msg)
            return None

        return data.get('result')

    def login(self):
        # Newer Zabbix (7.x) -> 'username'/'password'; older -> 'user'/'password'
        for params in (
            {'username': self.user, 'password': self.password},
            {'user': self.user, 'password': self.password},
        ):
            try:
                result = self._call('user.login', params, raise_on_error=False)
            except Exception as e:
                result = None
                logger.warning(f"Login attempt failed: {e}")
            if result:
                self.auth_token = result
                logger.info("Authenticated with Zabbix API")
                return True
        logger.error("Could not authenticate with Zabbix API (check ZABBIX_USER/ZABBIX_PASSWORD)")
        return False

    def call(self, method, params=None):
        return self._call(method, params)


def get_client():
    client = ZabbixClient()
    if not client.login():
        sys.exit(1)
    return client
