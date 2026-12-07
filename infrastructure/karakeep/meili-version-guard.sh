#!/bin/sh
set -eu

recover_version() (
    data=$1
    version=$2
    database=$data/data.ms
    marker=$database/VERSION
    checkpoint=$data/.l3b-version-checkpoint
    auth=$database/auth/data.mdb

    # Leave fresh databases and every nonempty marker to Meilisearch's own checks.
    if [ ! -f "$marker" ] || [ -L "$marker" ] || [ -s "$marker" ]; then
        exit 0
    fi
    if [ ! -f "$checkpoint" ] || [ -L "$checkpoint" ] || [ -L "$database" ] \
        || [ -L "$auth" ] || [ ! -s "$auth" ]; then
        echo 'meili-version-guard: empty VERSION without a trusted checkpoint; leaving it unchanged' >&2
        exit 0
    fi
    database_inode=$(stat -c %i "$database")
    auth_inode=$(stat -c %i "$auth")
    if [ "$(cat "$checkpoint")" != "$version $database_inode $auth_inode" ]; then
        echo 'meili-version-guard: database or binary version changed; leaving VERSION unchanged' >&2
        exit 0
    fi

    temporary=$(mktemp "$database/.VERSION-recovery.XXXXXX")
    trap 'rm -f "$temporary"' EXIT
    printf '%s' "$version" > "$temporary"
    chmod 600 "$temporary"
    sync "$temporary"
    mv -f "$temporary" "$marker"
    sync "$database"
    echo "meili-version-guard: restored empty VERSION for verified database ($version)" >&2
)

if [ "${1:-}" = "--check" ]; then
    [ "$#" -eq 3 ]
    recover_version "$2" "$3"
    exit
fi

version=$(/bin/meilisearch --version)
case "$version" in
    'meilisearch '*) recover_version /meili_data "${version#meilisearch }" ;;
esac
exec /bin/meilisearch "$@"
