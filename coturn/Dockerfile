FROM coturn/coturn:4.6

USER root

# envsubst (from gettext) substitutes ${VAR} placeholders in the config template.
RUN apt-get update && apt-get install -y --no-install-recommends gettext-base && rm -rf /var/lib/apt/lists/*

# Config template — entrypoint writes the runtime copy to /coturn/turnserver.conf
COPY --chown=nobody:nogroup --chmod=644 turnserver.conf /coturn/turnserver.conf.template
COPY --chmod=755 entrypoint.sh /usr/local/bin/custom-entrypoint.sh

# Create dirs owned by nobody so coturn can write logs at runtime.
# /etc/coturn/tls will hold cert copies taken from the Caddy data volume.
RUN mkdir -p /var/log/turnserver /etc/coturn/tls && \
    chown -R nobody:nogroup /var/log/turnserver /etc/coturn/tls /coturn

# Entrypoint runs as root so it can copy certs and chown files,
# then drops to nobody via `exec su` before starting coturn.
ENTRYPOINT ["sh", "/usr/local/bin/custom-entrypoint.sh"]
