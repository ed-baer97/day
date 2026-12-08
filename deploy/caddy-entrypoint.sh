#!/bin/sh
# Станция rekon ходит на http://IP и не следует редиректам.
# Поэтому HTTP на 80 проксируется как есть. HTTPS включается только если задано имя.
set -eu

cfg=/tmp/Caddyfile
host="${CADDY_SITE_ADDRESS:-}"
email="${ACME_EMAIL:-}"

{
  echo "{"
  if [ -n "${email}" ]; then
    printf '\temail %s\n' "${email}"
  fi
  echo "	auto_https disable_redirects"
  echo "}"
  echo ""
  if [ -n "${host}" ]; then
    printf '%s, http:// {\n' "${host}"
  else
    echo "http:// {"
  fi
  echo "	encode gzip"
  echo "	reverse_proxy 127.0.0.1:8080"
  echo "}"
} > "${cfg}"

exec caddy run --config "${cfg}" --adapter caddyfile
