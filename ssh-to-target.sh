#!/bin/bash
set -euo pipefail

SERVER=$(cat ./secrets/devbox-hostname.txt)
KEY="secrets/admin_id_ed25519"

if [[ ! -f "$KEY" ]]; then
    echo "Missing SSH private key: $KEY" >&2
    exit 1
fi

exec ssh \
  -o UserKnownHostsFile=/dev/null \
  -o StrictHostKeyChecking=no \
  -i "$KEY" \
  devbox-admin@$SERVER "$@"

