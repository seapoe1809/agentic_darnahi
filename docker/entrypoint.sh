#!/bin/sh
set -eu
mkdir -p "${DARNAHI_CLAMAV_DATABASE}"
case " $* " in
  *" --init-only "*) ;;
  *)
    if [ ! -f "$DARNAHI_CLAMAV_DATABASE/daily.cvd" ] && [ ! -f "$DARNAHI_CLAMAV_DATABASE/daily.cld" ]; then
      freshclam --config-file=/app/docker/freshclam.conf --datadir="$DARNAHI_CLAMAV_DATABASE" ||
        printf '%s\n' 'ClamAV definitions are unavailable. Uploads require definitions.' >&2
    fi
    ;;
esac
exec python /app/setupapp.py "$@"
