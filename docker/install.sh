#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
if [ -z "${DARNAHI_LAN_IP:-}" ]; then
    lan_address=$(ip -4 route get 192.0.2.1 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="src") {print $(i+1); exit}}')
    if [ -z "$lan_address" ]; then
        printf '%s\n' 'Set DARNAHI_LAN_IP to this computer’s network IP and try again.' >&2
        exit 1
    fi
    export DARNAHI_LAN_IP="$lan_address"
fi
docker compose build darnahi
docker compose run --rm --no-deps darnahi --init-only
docker compose up -d
printf '\nOpen http://localhost:3001 once setup completes. Run docker compose logs -f to follow startup.\n'
