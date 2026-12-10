#!/usr/bin/env python3
"""
First-deploy Zabbix setup, run on the host by ./install.sh (stdlib only).

  1. waits for the Zabbix API behind nginx
  2. moves the 'Admin' user from the factory password ('zabbix') to
     ZABBIX_PASSWORD from .env -- or confirms it is already on it
  3. points Zabbix's frontend URL (used in alert links) at
     https://<SERVER_IP>/zabbix/
  4. points the built-in 'Zabbix server' host at the zabbix-agent container
  5. creates an API token for 'Admin' and saves it as ZABBIX_API_TOKEN in
     .env (host-scripts/tools/* authenticate with it), unless the one in
     .env still works

Idempotent: on a host that is already set up it only checks the login.
Exit code 0 = Admin logs in with ZABBIX_PASSWORD afterwards.
"""
import json
import os
import pathlib
import ssl
import sys
import time
import urllib.error
import urllib.request

URL = "https://localhost/zabbix/api_jsonrpc.php"
FACTORY_PASSWORD = "zabbix"
TOKEN_NAME = "zabbix-stack"
ENV_FILE = pathlib.Path(__file__).resolve().parent.parent / ".env"

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


def call(method, params, token=None):
    headers = {"Content-Type": "application/json-rpc"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(URL, data=json.dumps(
        {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}).encode(), headers=headers)
    with urllib.request.urlopen(req, context=_CTX, timeout=30) as r:
        res = json.loads(r.read().decode())
    if "error" in res:
        raise RuntimeError(f"{method}: {res['error'].get('data') or res['error']}")
    return res["result"]


def login(user, password):
    try:
        return call("user.login", {"username": user, "password": password})
    except RuntimeError:
        return None


def set_env(key, value):
    lines = ENV_FILE.read_text().splitlines()
    for i, line in enumerate(lines):
        if line.startswith(f"{key}="):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(lines) + "\n")


def ensure_api_token(session, user):
    current = os.environ.get("ZABBIX_API_TOKEN") or ""
    if current:
        try:
            call("host.get", {"countOutput": True}, current)
            print("  ZABBIX_API_TOKEN in .env works (kept)")
            return
        except (RuntimeError, urllib.error.URLError):
            pass
    uid = call("user.get", {"filter": {"username": user}, "output": ["userid"]}, session)[0]["userid"]
    old = call("token.get", {"output": ["tokenid"], "filter": {"name": TOKEN_NAME, "userid": uid}}, session)
    if old:
        call("token.delete", [t["tokenid"] for t in old], session)
    tid = call("token.create", {"name": TOKEN_NAME, "userid": uid,
                                "description": "Created by install.sh for host-scripts/tools"}, session)["tokenids"][0]
    set_env("ZABBIX_API_TOKEN", call("token.generate", [tid], session)[0]["token"])
    print("  API token created and saved to .env as ZABBIX_API_TOKEN")


def main():
    user = os.environ.get("ZABBIX_USER") or "Admin"
    password = os.environ.get("ZABBIX_PASSWORD") or ""
    server_ip = os.environ.get("SERVER_IP") or ""
    if not password:
        sys.exit("ZABBIX_PASSWORD is empty in .env")
    # With ZABBIX_PASSWORD=zabbix the login below "succeeds" and the factory
    # password stayed live on an internet-facing server -- that is how the
    # 2026-10-15 compromise got in. Refuse instead of confirming it.
    if password == FACTORY_PASSWORD or len(password) < 12:
        sys.exit("ZABBIX_PASSWORD in .env is the factory default or shorter than 12 characters -- "
                 "run ./generate_secrets.sh (it replaces it with a random one) and re-run")

    deadline = time.time() + 600
    while True:
        try:
            version = call("apiinfo.version", [])
            break
        except (urllib.error.URLError, OSError, RuntimeError, json.JSONDecodeError):
            if time.time() > deadline:
                sys.exit("Zabbix API did not come up within 10 minutes")
            time.sleep(10)
    print(f"  Zabbix API up (version {version})")

    token = login(user, password)
    if token:
        print(f"  '{user}' already uses ZABBIX_PASSWORD")
    else:
        token = login(user, FACTORY_PASSWORD)
        if not token:
            sys.exit(f"  '{user}' logs in with neither ZABBIX_PASSWORD nor the factory default -- "
                     "set ZABBIX_PASSWORD in .env to the current Admin password")
        uid = call("user.get", {"filter": {"username": user}, "output": ["userid"]}, token)[0]["userid"]
        call("user.update", {"userid": uid, "current_passwd": FACTORY_PASSWORD, "passwd": password}, token)
        token = login(user, password)
        if not token:
            sys.exit("  password change did not take effect")
        print(f"  '{user}' password changed from the factory default to ZABBIX_PASSWORD")

    if server_ip:
        url = f"https://{server_ip}/zabbix/"
        current = call("settings.get", {"output": ["url"]}, token).get("url")
        if current != url:
            call("settings.update", {"url": url}, token)
            print(f"  frontend URL set to {url}")

    ensure_agent_interface(token)
    ensure_api_token(token, user)


def ensure_agent_interface(session):
    """Zabbix's built-in 'Zabbix server' host polls an agent on 127.0.0.1,
    which inside the zabbix-server container is nothing -- the agent is the
    separate zabbix-agent container. Point it there by DNS name."""
    hosts = call("host.get", {"output": ["hostid"], "filter": {"host": ["Zabbix server"]},
                              "selectInterfaces": ["interfaceid", "type", "useip", "dns"]}, session)
    for h in hosts:
        for i in h["interfaces"]:
            if i["type"] == "1" and (i["useip"] != "0" or i["dns"] != "zabbix-agent"):
                call("hostinterface.update", {"interfaceid": i["interfaceid"], "useip": 0, "dns": "zabbix-agent"},
                     session)
                print("  'Zabbix server' host now polls the zabbix-agent container")


if __name__ == "__main__":
    main()
