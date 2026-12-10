#!/usr/bin/env python3
"""
Zabbix API client for the RCA service.
Trimmed sibling of zabbix-glpi-integration/zabbix_client.py -- same
login/call pattern, only the methods RCA actually needs.
"""

import logging
from typing import Any, Dict, List, Optional

import requests

from config import ZABBIX_URL, ZABBIX_USER, ZABBIX_PASSWORD

logger = logging.getLogger(__name__)


class ZabbixClient:
    def __init__(self):
        self.url = ZABBIX_URL
        self.auth_token = None
        self._request_id = 1

    def _api_request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Optional[Any]:
        payload = {
            'jsonrpc': '2.0',
            'method': method,
            'params': params or {},
            'id': self._request_id,
        }
        self._request_id += 1

        headers = {'Content-Type': 'application/json-rpc'}
        if self.auth_token and method != 'user.login':
            headers['Authorization'] = f'Bearer {self.auth_token}'

        try:
            resp = requests.post(self.url, json=payload, headers=headers, timeout=30)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.error(f"Zabbix API request failed ({method}): {e}")
            return None

        data = resp.json()
        if 'error' in data:
            logger.error(f"Zabbix API error on {method}: {data['error']}")
            return None
        return data.get('result')

    def login(self) -> bool:
        for params in (
            {'username': ZABBIX_USER, 'password': ZABBIX_PASSWORD},
            {'user': ZABBIX_USER, 'password': ZABBIX_PASSWORD},
        ):
            result = self._api_request('user.login', params)
            if result:
                self.auth_token = result
                return True
        logger.error("Could not authenticate with Zabbix API (check ZABBIX_USER/ZABBIX_PASSWORD)")
        return False

    def _ensure_login(self) -> bool:
        return bool(self.auth_token) or self.login()

    def call(self, method: str, params: Dict[str, Any]) -> Optional[Any]:
        """Any read API call (None on failure), logging in first if needed."""
        if not self._ensure_login():
            return None
        return self._api_request(method, params)

    # -- Trigger / item context -------------------------------------------------

    def get_trigger(self, trigger_id: str) -> Optional[Dict[str, Any]]:
        if not self._ensure_login():
            return None
        result = self._api_request('trigger.get', {
            'triggerids': [trigger_id],
            'output': 'extend',
            'selectHosts': ['hostid', 'name'],
            # state/error/lastclock/lastvalue are the authoritative signal for
            # *why* Zabbix has no data for this item (e.g. "Unsupported item
            # key", agent timeout, permission denied) -- without these the
            # LLM has nothing but the trigger name to guess from, and wrongly
            # assumes the underlying service is down instead of a polling/
            # config problem.
            'selectItems': ['itemid', 'name', 'key_', 'value_type', 'state', 'error', 'lastclock', 'lastvalue'],
        })
        return result[0] if result else None

    def get_host(self, host_id: str) -> Optional[Dict[str, Any]]:
        if not self._ensure_login():
            return None
        result = self._api_request('host.get', {
            'hostids': [host_id],
            'output': ['hostid', 'host', 'name'],
            'selectInventory': 'extend',
        })
        return result[0] if result else None

    def get_open_problems_for_host(self, host_id: str, exclude_event_id: str) -> List[Dict[str, Any]]:
        """Other problems currently open on this host, for co-occurrence context."""
        if not self._ensure_login():
            return []
        result = self._api_request('problem.get', {
            'hostids': [host_id],
            'output': ['eventid', 'name', 'severity', 'clock'],
            'recent': False,
        }) or []
        return [p for p in result if p.get('eventid') != str(exclude_event_id)]

    # -- Write-back ---------------------------------------------------------

    def acknowledge_with_message(self, event_id: str, message: str) -> bool:
        """Add a message to the problem's event WITHOUT acknowledging/closing it
        (action=4 == ZBX_ACKNOWLEDGE_ACTION_ADD_MESSAGE), so it shows up under
        Monitoring -> Problems -> (click problem) -> Messages in the Zabbix GUI."""
        if not self._ensure_login():
            return False
        result = self._api_request('event.acknowledge', {
            'eventids': [event_id],
            'message': message,
            'action': 4,
        })
        if result:
            logger.info(f"Posted RCA message to event {event_id}")
            return True
        return False


def get_client() -> ZabbixClient:
    client = ZabbixClient()
    client.login()
    return client
