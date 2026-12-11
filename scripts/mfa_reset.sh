#!/bin/bash
# =============================================================================
# EMERGENCY (break-glass): remove portal MFA for one user, when no other admin
# can reset it from Settings -> MFA (e.g. every admin lost their phone).
#   sudo scripts/mfa_reset.sh admin@example.com
# Root only. Writes the portal audit log and a Wazuh event (mfa_reset_emergency).
# =============================================================================
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
EMAIL="${1:?usage: $0 <user-email>}"
read -r -p "Remove MFA for $EMAIL? Type YES: " ok
[ "$ok" = "YES" ] || { echo "cancelled"; exit 1; }
docker exec -i -e EMAIL="$EMAIL" -e OPERATOR="${SUDO_USER:-root}" customer-portal-api python - <<'PY'
import os, sqlite3, sys
sys.path.insert(0, "/app")
from security import sec_event
email, op = os.environ["EMAIL"], os.environ["OPERATOR"]
c = sqlite3.connect("/data/portal.db")
row = c.execute("select id from users where lower(email)=lower(?)", (email,)).fetchone()
if not row:
    sys.exit(f"no portal user {email}")
uid = row[0]
n = c.execute("delete from user_mfa where user_id=?", (uid,)).rowcount
c.execute("insert into audit_logs (user_id, action, detail, ip_address, created_at) values (?, 'mfa.reset_emergency', ?, 'server', datetime('now'))",
          (uid, f"MFA removed from the server by {op}"))
c.commit()
sec_event("mfa_reset_emergency", user=email, operator=op, removed=bool(n))
print("MFA removed: the user sets it up again after login" if n else "user had no MFA; nothing removed")
PY
