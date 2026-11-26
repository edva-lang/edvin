#!/bin/sh
set -eu

out=$1
cc=${CC:-clang}
probe=$(mktemp)
trap 'unlink "$probe"' EXIT

try_archive() {
    [ -r "$1" ] || return 1
    "$cc" -x c - -x none "$1" -lm -ldl -pthread -o "$probe" 2>/dev/null <<'C' || return 1
extern const char *sqlite3_libversion(void);
int main(void) { return sqlite3_libversion() == 0; }
C
    mkdir -p "$(dirname "$out")"
    cp -f "$(realpath "$1")" "$out"
}

if [ -n "${FIELDNOTES_SQLITE_ARCHIVE:-}" ]; then
    try_archive "$FIELDNOTES_SQLITE_ARCHIVE" && exit 0
else
    try_archive "$("$cc" -print-file-name=libsqlite3.a)" && exit 0
    if command -v nix-store >/dev/null 2>&1 && [ -e /run/current-system ]; then
        for package in $(nix-store --query --requisites /run/current-system); do
            case "$package" in
                *-sqlite-*) try_archive "$package/lib/libsqlite3.a" && exit 0 ;;
            esac
        done
    fi
fi

echo 'Fieldnotes needs a native libsqlite3.a. Install the SQLite development package or set FIELDNOTES_SQLITE_ARCHIVE.' >&2
exit 1
