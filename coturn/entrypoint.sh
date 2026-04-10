#!/bin/sh
# Coturn entrypoint — copies TLS certs, injects env vars, then drops to nobody.
set -e

# ---------- Required env var guards ----------
# Fail fast with a clear message rather than starting with broken config.
: "${COTURN_SECRET:?COTURN_SECRET must be set}"
: "${COTURN_REALM:?COTURN_REALM must be set (e.g. calls.yourdomain.com)}"
: "${COTURN_EXTERNAL_IP:?COTURN_EXTERNAL_IP must be set to your server's public IP}"
: "${COTURN_CLI_PASSWORD:?COTURN_CLI_PASSWORD must be set}"

# ---------- TLS cert copy ----------
# Caddy stores certificates under /data/caddy/certificates/<ca>/<domain>/.
# We use a wildcard for the CA directory so this works with both Let's Encrypt
# and ZeroSSL without any config change.
# The volume must be mounted as:  caddy_data:/data:ro
if [ -n "$DOMAIN" ]; then
    echo "[coturn-entrypoint] Copying TLS certificates for $DOMAIN..."
    if cp /data/caddy/certificates/*/"$DOMAIN"/"$DOMAIN".crt /etc/coturn/tls/ 2>/dev/null && \
       cp /data/caddy/certificates/*/"$DOMAIN"/"$DOMAIN".key /etc/coturn/tls/ 2>/dev/null; then
        # cert: world-readable; key: owner-readable only
        chmod 644 /etc/coturn/tls/"$DOMAIN".crt
        chmod 600 /etc/coturn/tls/"$DOMAIN".key
        chown nobody:nogroup /etc/coturn/tls/"$DOMAIN".crt /etc/coturn/tls/"$DOMAIN".key
        echo "[coturn-entrypoint] TLS certificates installed."
    else
        echo "[coturn-entrypoint] WARNING: Could not find certificates for $DOMAIN." >&2
        echo "[coturn-entrypoint] Expected: /data/caddy/certificates/*/$DOMAIN/$DOMAIN.{crt,key}" >&2
        echo "[coturn-entrypoint] Coturn will start without TLS." >&2
    fi
else
    echo "[coturn-entrypoint] DOMAIN not set — skipping TLS cert copy."
fi

# ---------- Config substitution ----------
# envsubst replaces every ${VAR} in the template with the current environment.
# This handles COTURN_SECRET, COTURN_REALM, COTURN_EXTERNAL_IP, COTURN_CLI_PASSWORD,
# and DOMAIN (used in cert paths) in one pass.
echo "[coturn-entrypoint] Writing runtime config..."
envsubst < /coturn/turnserver.conf.template > /coturn/turnserver.conf
chown nobody:nogroup /coturn/turnserver.conf

# ---------- Drop privileges and start ----------
echo "[coturn-entrypoint] Starting Coturn as nobody..."
exec su -s /bin/sh nobody -c "turnserver -c /coturn/turnserver.conf"
