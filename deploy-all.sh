#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    if ! [[ -e ./secrets/devbox-hostname.txt ]] ; then
        echo "Please pass an IP/hostname as ARG1 or create ./secrets/devbox-hostname.txt with that data within"
        exit 1
    fi
    SERVER=$(cat ./secrets/devbox-hostname.txt)
else
    SERVER="$1"
fi

KEY="secrets/admin_id_ed25519"

if [[ ! -f "$KEY" ]]; then
    echo "Missing SSH private key: $KEY" >&2
    exit 1
fi

echo "Deploying to SERVER=$SERVER"

# Much insecurity # TODO remove if this becomes valuable infra
export ANSIBLE_HOST_KEY_CHECKING=False

ansible-playbook \
    -i "${SERVER}," \
    -u devbox-admin \
    --private-key "$KEY" \
    playbook.yml


