#!/bin/bash
#
# Generate GLPI API Tokens and configure API access
#
# GLPI (10.x) stores glpi_apiclients.app_token and glpi_users.api_token
# ENCRYPTED at rest (XChaCha20-Poly1305 via libsodium, key at
# /var/glpi/config/glpicrypt.key inside the glpi container -- see
# src/GLPIKey.php). A plain SQL INSERT of the raw token string is silently
# wrong: GLPI will reject every request with ERROR_WRONG_APP_TOKEN_PARAMETER
# since it decrypts-then-compares. So tokens are encrypted with GLPI's own
# key/algorithm (via `docker exec glpi php`) before being written to the DB;
# the PLAINTEXT tokens (only known to us) are what get put in .env and sent
# as headers by glpi-webhook.
#
# Also note: glpi_configs' real unique key is (context, name), not name
# alone -- an INSERT ... ON DUPLICATE KEY UPDATE that only lists `name`
# silently creates a new context=NULL row instead of updating the real
# context='core' row Zabbix/glpi-webhook actually reads. So those 3 flags
# are set with a plain UPDATE against the pre-existing context='core' rows
# (which any normal GLPI install already has) instead.

set -e

cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ -f .env ] && set -a && source .env && set +a

: "${GLPI_DB_PASSWORD:?GLPI_DB_PASSWORD must be set in .env}"

echo "=============================================="
echo "GLPI API Token Generation"
echo "=============================================="

# Generate random tokens
APP_TOKEN=$(openssl rand -hex 32)
USER_TOKEN=$(openssl rand -hex 32)

echo ""
echo "Generated tokens:"
echo "  App Token:  $APP_TOKEN"
echo "  User Token: $USER_TOKEN"
echo ""

# Encrypt with GLPI's own key/algorithm so the DB copy is valid (see note above).
APP_TOKEN_ENC=$(docker exec glpi php -r '
$key = file_get_contents("/var/glpi/config/glpicrypt.key");
$nonce = random_bytes(SODIUM_CRYPTO_AEAD_XCHACHA20POLY1305_IETF_NPUBBYTES);
$enc = sodium_crypto_aead_xchacha20poly1305_ietf_encrypt($argv[1], $nonce, $nonce, $key);
echo base64_encode($nonce . $enc);
' "$APP_TOKEN")
USER_TOKEN_ENC=$(docker exec glpi php -r '
$key = file_get_contents("/var/glpi/config/glpicrypt.key");
$nonce = random_bytes(SODIUM_CRYPTO_AEAD_XCHACHA20POLY1305_IETF_NPUBBYTES);
$enc = sodium_crypto_aead_xchacha20poly1305_ietf_encrypt($argv[1], $nonce, $nonce, $key);
echo base64_encode($nonce . $enc);
' "$USER_TOKEN")

# Look up the 'glpi' user's id rather than assuming it's 2.
GLPI_USER_ID=$(docker exec -i glpi-mariadb mysql -uglpi -p"$GLPI_DB_PASSWORD" glpi -N -e \
  "SELECT id FROM glpi_users WHERE name = 'glpi' LIMIT 1;")
if [ -z "$GLPI_USER_ID" ]; then
    echo "ERROR: could not find GLPI user 'glpi' -- has GLPI finished its first-run setup?"
    exit 1
fi

echo "Configuring GLPI database..."

docker exec -i glpi-mariadb mysql -uglpi -p"$GLPI_DB_PASSWORD" glpi << EOF

-- Enable the REST API (these rows already exist under context='core' on any
-- normal GLPI install -- update in place, see note above for why not
-- INSERT ... ON DUPLICATE KEY UPDATE).
UPDATE glpi_configs SET value = '1' WHERE context = 'core' AND name = 'enable_api';
UPDATE glpi_configs SET value = '1' WHERE context = 'core' AND name = 'enable_api_login_credentials';
UPDATE glpi_configs SET value = '1' WHERE context = 'core' AND name = 'enable_api_login_external_token';

-- Create/update API Client (for App Token). glpi_apiclients is only unique
-- on id, so INSERT ... ON DUPLICATE KEY UPDATE never matched and every run
-- added another client row: update the existing one by name, else insert.
SET @client_id := (SELECT id FROM glpi_apiclients WHERE name = 'Zabbix-GLPI-Integration' ORDER BY id LIMIT 1);
UPDATE glpi_apiclients
SET app_token = '$APP_TOKEN_ENC', app_token_date = NOW(), is_active = 1
WHERE id = @client_id;
INSERT INTO glpi_apiclients (name, is_active, ipv4_range_start, ipv4_range_end, app_token, app_token_date, dolog_method, comment)
SELECT 'Zabbix-GLPI-Integration', 1, INET_ATON('0.0.0.0'), INET_ATON('255.255.255.255'),
       '$APP_TOKEN_ENC', NOW(), 0, 'Auto-generated for Zabbix-GLPI Integration'
FROM DUAL WHERE @client_id IS NULL;

-- Create User API Token for glpi user
UPDATE glpi_users
SET api_token = '$USER_TOKEN_ENC',
    api_token_date = NOW()
WHERE id = $GLPI_USER_ID;

-- Verify the configuration
SELECT 'API Clients:' as info;
SELECT id, name, is_active FROM glpi_apiclients WHERE name = 'Zabbix-GLPI-Integration';

SELECT 'User Token set for:' as info;
SELECT id, name FROM glpi_users WHERE id = $GLPI_USER_ID;

EOF

echo ""
echo "=============================================="
echo "API Configuration Complete!"
echo "=============================================="
echo ""
echo "Add these to your .env file:"
echo ""
echo "GLPI_APP_TOKEN=$APP_TOKEN"
echo "GLPI_USER_TOKEN=$USER_TOKEN"
echo ""

# Update .env file automatically
ENV_FILE="$(pwd)/.env"

if grep -q "^GLPI_APP_TOKEN=" "$ENV_FILE"; then
    sed -i "s/^GLPI_APP_TOKEN=.*/GLPI_APP_TOKEN=$APP_TOKEN/" "$ENV_FILE"
else
    echo "GLPI_APP_TOKEN=$APP_TOKEN" >> "$ENV_FILE"
fi

if grep -q "^GLPI_USER_TOKEN=" "$ENV_FILE"; then
    sed -i "s/^GLPI_USER_TOKEN=.*/GLPI_USER_TOKEN=$USER_TOKEN/" "$ENV_FILE"
else
    echo "GLPI_USER_TOKEN=$USER_TOKEN" >> "$ENV_FILE"
fi

echo ".env file updated automatically!"
echo ""
echo "Now restart the glpi-webhook service:"
echo "  docker compose up -d --build glpi-webhook"
echo ""
