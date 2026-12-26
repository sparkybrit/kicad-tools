#!/usr/bin/env bash
#
# Export fabrication outputs stamped with the git commit they were built from,
# but only from a board that has passed pcb_check.
#
#   release-gerbers.sh [--no-erc] --layers LAYERS PROJECT_DIR
#
# Called by a board repo's own scripts/release-gerbers.sh, which supplies the
# layer list. In order:
#
#   1. Refuse a dirty working tree: the stamp must name a commit that holds
#      exactly this board.
#   2. Copy the project and run pcb_check.py on the copy: ERC, and DRC with the
#      zones refilled, against the repo's pcb-baseline.json. If it fails,
#      nothing is exported and the script exits 1.
#   3. Export gerbers and drill files FROM THE CHECKED COPY, whose zone fill is
#      fresh, so a stale fill in the committed board cannot reach the fab.
#
# The board file in git never contains its own commit hash (writing the hash in
# would change the file, which changes the hash). The hash is passed to
# kicad-cli as the GIT_REV text variable at export time instead.
#
# Output: PROJECT_DIR/fab/<project>-<tag or hash>/ and the same as a .zip.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ERC=()
LAYERS=""
while [ $# -gt 1 ]; do
    case "$1" in
        --no-erc) ERC=(--no-erc); shift ;;
        --layers) LAYERS="$2"; shift 2 ;;
        *) echo "release-gerbers: unknown option $1" >&2; exit 2 ;;
    esac
done
[ $# -eq 1 ] && [ -n "$LAYERS" ] || { echo "usage: release-gerbers.sh [--no-erc] --layers LAYERS PROJECT_DIR" >&2; exit 2; }
ROOT="$(cd "$1" && pwd)"
cd "$ROOT"

# On PATH on Linux; inside the app bundle on the Mac.
KICAD_CLI="$(command -v kicad-cli || true)"
[ -n "$KICAD_CLI" ] || KICAD_CLI="/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"
[ -x "$KICAD_CLI" ] || { echo "kicad-cli not found" >&2; exit 2; }

UV="${UV:-$HOME/.local/bin/uv}"
[ -x "$UV" ] || UV="$(command -v uv || true)"
[ -n "$UV" ] || { echo "uv not found" >&2; exit 2; }

BOARDS=(*.kicad_pcb)
[ ${#BOARDS[@]} -eq 1 ] && [ -f "${BOARDS[0]}" ] || { echo "expected one .kicad_pcb in $ROOT" >&2; exit 2; }
PROJECT="${BOARDS[0]%.kicad_pcb}"

if ! git diff --quiet || ! git diff --cached --quiet; then
    echo "Working tree is dirty -- commit or stash before releasing." >&2
    exit 1
fi

REV="$(git rev-parse --short HEAD)"
TAG="$(git describe --tags --exact-match 2>/dev/null || true)"
NAME="${TAG:-$REV}"
OUT="$ROOT/fab/$PROJECT-$NAME"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
CHECKED="$STAGE/checked"

if ! "$UV" run --no-project python -I "$HERE/pcb_check.py" -C "$ROOT" --keep "$CHECKED" ${ERC[@]+"${ERC[@]}"}; then
    echo "pcb_check did not pass: nothing exported." >&2
    exit 1
fi

rm -rf "$OUT" "$OUT.zip"
mkdir -p "$OUT"
# Protel extensions (.gtl/.gbl/.g1/.g2/.gts/...) are KiCad's default and are
# the most widely recognised by fab parsers, JLCPCB included.
"$KICAD_CLI" pcb export gerbers --layers "$LAYERS" --define-var "GIT_REV=$REV" \
    --output "$OUT/" "$CHECKED/$PROJECT.kicad_pcb"
"$KICAD_CLI" pcb export drill --format excellon --drill-origin absolute \
    --excellon-units mm --output "$OUT/" "$CHECKED/$PROJECT.kicad_pcb"
( cd "$ROOT/fab" && zip -qr "$PROJECT-$NAME.zip" "$PROJECT-$NAME" )

echo "Stamped $NAME (commit $REV) -> fab/$PROJECT-$NAME.zip"
