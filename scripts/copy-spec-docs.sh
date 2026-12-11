#!/bin/bash
# Copy a checkout's specification PDF/DOCX from
# specification_document-releases/<version>/ (built there by build-spec-docs.sh,
# or committed there for a released version) into its Antora attachments folder
# docs/mzidentml/modules/ROOT/attachments/, replacing any PDF/DOCX already there.
#
# <version> is version (plus prerelease, if any) in the checkout's
# docs/mzidentml/antora.yml, and the files are named after its spec-basename and
# xl-basename.
#
# Used by prepare-versions.sh (CI) and build-site.sh (local preview).
#
# Usage:
#   scripts/copy-spec-docs.sh [<checkout_root>]          # copy (fails if any file is missing)
#   scripts/copy-spec-docs.sh --check [<checkout_root>]  # only report: exit 0 if all present, 1 if not
#   scripts/copy-spec-docs.sh --list [<checkout_root>]   # print the four expected paths, one per line
# <checkout_root> defaults to the checkout holding this script.

set -euo pipefail

CHECK=false
LIST=false
case "${1:-}" in
  --check) CHECK=true; shift ;;
  --list) LIST=true; shift ;;
esac
ROOT="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ANTORA_YML="${ROOT}/docs/mzidentml/antora.yml"
ATTACHMENTS="${ROOT}/docs/mzidentml/modules/ROOT/attachments"

# Value of a (possibly indented) key in antora.yml, without quotes.
antora_value() { sed -n "s/^ *$1: *//p" "${ANTORA_YML}" | tr -d "'\""; }
VERSION="$(antora_value version)$(antora_value prerelease)"
[ -n "${VERSION}" ] || { echo "ERROR: version is not set in ${ANTORA_YML}" >&2; exit 1; }
SRC="${ROOT}/specification_document-releases/${VERSION}"

FILES=()
for key in spec-basename xl-basename; do
  name="$(antora_value "${key}")"
  [ -n "${name}" ] || { echo "ERROR: ${key} is not set in ${ANTORA_YML}" >&2; exit 1; }
  FILES+=("${SRC}/${name}.pdf" "${SRC}/${name}.docx")
done

if [ "${LIST}" = true ]; then
  printf '%s\n' "${FILES[@]}"
  exit 0
fi

missing=()
for f in "${FILES[@]}"; do
  [ -f "${f}" ] || missing+=("${f}")
done

if [ "${CHECK}" = true ]; then
  if [ "${#missing[@]}" -eq 0 ]; then
    echo "present: specification PDF/DOCX in ${SRC}"
    exit 0
  fi
  echo "missing: ${missing[*]}"
  exit 1
fi

if [ "${#missing[@]}" -ne 0 ]; then
  echo "ERROR: missing ${missing[*]}; build them with scripts/build-spec-docs.sh" >&2
  exit 1
fi

mkdir -p "${ATTACHMENTS}"
# Drop any left from earlier names, so the site only carries the current ones.
rm -f "${ATTACHMENTS}"/*.pdf "${ATTACHMENTS}"/*.docx
cp "${FILES[@]}" "${ATTACHMENTS}/"
echo "==> Copied specification PDF/DOCX from ${SRC} to ${ATTACHMENTS}"
