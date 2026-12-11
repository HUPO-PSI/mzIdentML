#!/bin/bash
# Build and optionally preview the mzIdentML Antora documentation site using Docker.
#
# The preview shows the current branch only, whatever its name, including
# uncommitted changes. (The published site is built by CI from every v* branch;
# see antora-playbook.yml and prepare-versions.sh.)
#
# Usage:
#   scripts/build-site.sh          # build only
#   scripts/build-site.sh --serve  # build and start a local HTTP server for preview
#   scripts/build-site.sh --clean  # remove node_modules before building (force reinstall)
#   scripts/build-site.sh --with-spec  # rebuild the spec PDF/DOCX even if present
#
# The spec PDF/DOCX (the per-version downloads) are built into
# specification_document-releases/<version>/ when missing there or older than
# their sources (specification_document/asciidoc/, its figures, or
# build-spec-docs.sh), then copied into the Antora attachments folder;
# --with-spec forces a rebuild. On a released branch those files are committed:
# they are never rebuilt automatically, and a --with-spec rebuild shows up as
# modified files in git. The content of the "changes" pages is regenerated on
# every build (scripts/gen-docs.sh; needs Python 3 with lxml), so it always
# reflects the working tree.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUTPUT_DIR="${ROOT}/build/site"
# Node.js image used to install and run Antora from package-lock.json, so the
# preview uses the same Antora and extension versions as CI (npm ci on Node LTS).
NODE_IMAGE="node:lts-alpine"
SERVE=false
WITH_SPEC=false
CLEANUP=()
trap 'rm -rf ${CLEANUP[@]+"${CLEANUP[@]}"}' EXIT

for arg in "$@"; do
  case "$arg" in
    --serve) SERVE=true ;;
    --clean) rm -rf "${ROOT}/node_modules" ;;
    --with-spec) WITH_SPEC=true ;;
    --help|-h)
      echo "Usage: $0 [--serve] [--clean] [--with-spec]"
      echo "  --serve      Start a local HTTP server after building (requires Python 3)"
      echo "  --clean      Remove node_modules and reinstall before building"
      echo "  --with-spec  Rebuild the specification PDF/DOCX even if already present"
      echo "               (they are built automatically when missing or out of date;"
      echo "               on a released branch they are committed, so git will show"
      echo "               them modified)"
      exit 0
      ;;
  esac
done

echo "==> Checking for Docker..."
if ! command -v docker &>/dev/null; then
  echo "ERROR: Docker is not installed or not on PATH." >&2
  exit 1
fi

# Run a command in the Node.js image, in this checkout (mounted at /antora).
node_run() {
  docker run --rm \
    -u "$(id -u):$(id -g)" \
    -e HOME=/tmp \
    -v "${ROOT}:/antora" \
    -w /antora \
    "${NODE_IMAGE}" \
    "$@"
}

# Install Antora + extensions exactly as locked in package-lock.json.
if [ ! -d "${ROOT}/node_modules" ]; then
  echo "==> Installing Antora dependencies (first run)..."
  node_run npm ci --cache /antora/.npm-cache
else
  echo "==> node_modules present, skipping npm install (use --clean to force reinstall)."
fi

# Build the spec PDF/DOCX into specification_document-releases/<version>/ when
# any is missing there (a released version has them committed), then copy them
# into the Antora attachments folder, so the download links resolve.
if [ "${WITH_SPEC}" = false ] && ! "${ROOT}/scripts/copy-spec-docs.sh" --check "${ROOT}"; then
  echo "==> Spec PDF/DOCX not found; building them."
  WITH_SPEC=true
fi
# Out of date: a source is newer than the oldest PDF/DOCX. build-spec-docs.sh
# builds all of them together, from the documents (specification.adoc includes
# _model-in-xml-schema.adoc) and their figures. Not for files committed in git
# (a released version's): a checkout's file times say nothing about them.
if [ "${WITH_SPEC}" = false ]; then
  mapfile -t SPEC_FILES < <("${ROOT}/scripts/copy-spec-docs.sh" --list "${ROOT}")
  if ! git -C "${ROOT}" ls-files --error-unmatch "${SPEC_FILES[@]}" > /dev/null 2>&1; then
    oldest=""
    for out in "${SPEC_FILES[@]}"; do
      if [ -z "${oldest}" ] || [ "${out}" -ot "${oldest}" ]; then oldest="${out}"; fi
    done
    newer="$(find "${ROOT}/specification_document/asciidoc" "${ROOT}/scripts/build-spec-docs.sh" \
               -type f \( -name '*.adoc' -o -path '*/img/*' -o -name build-spec-docs.sh \) \
               -newer "${oldest}" -print -quit)"
    if [ -n "${newer}" ]; then
      echo "==> Spec PDF/DOCX are older than ${newer#"${ROOT}/"}; rebuilding them."
      WITH_SPEC=true
    fi
  fi
fi

if [ "${WITH_SPEC}" = true ]; then
  echo "==> Building specification PDF/DOCX..."
  "${ROOT}/scripts/build-spec-docs.sh" \
    -c "$(git -C "${ROOT}" rev-parse --short HEAD 2>/dev/null || echo local)" \
    -d "$(date -u +'%Y-%m-%d %H:%M:%S UTC')"
fi
"${ROOT}/scripts/copy-spec-docs.sh" "${ROOT}"

# Generate the content of the "changes" pages (comparison with the previous
# version's branch, e.g. v1.3.0), when this branch has any.
if grep -qs '^:changes-from:' "${ROOT}"/docs/mzidentml/modules/developers/pages/changes/*.adoc; then
  echo "==> Generating changes documents..."
  "${ROOT}/scripts/gen-docs.sh"
fi

# Same playbook, but reading only the current branch (HEAD) from this checkout. It sits next to
# antora-playbook.yml because Antora resolves the playbook's paths relative to it.
PREVIEW_PLAYBOOK="${ROOT}/.antora-preview-playbook.yml"
CLEANUP+=("${PREVIEW_PLAYBOOK}")
sed -e "s/^\( *branches:\).*/\1 HEAD/" -e "s/^\( *worktrees:\).*/\1 ./" \
  "${ROOT}/antora-playbook.yml" > "${PREVIEW_PLAYBOOK}"

echo "==> Building Antora site..."
node_run node node_modules/@antora/cli/bin/antora \
  --cache-dir /antora/.cache/antora \
  --clean \
  "$(basename "${PREVIEW_PLAYBOOK}")"

echo ""
echo "==> Site built at: ${OUTPUT_DIR}"

if [ "${SERVE}" = true ]; then
  echo ""
  echo "==> Starting local preview server at http://localhost:8080 ..."
  echo "    Press Ctrl+C to stop."
  python3 -m http.server 8080 --directory "${OUTPUT_DIR}"
else
  echo ""
  echo "To preview the site, run one of:"
  echo "  scripts/build-site.sh --serve"
  echo "  python3 -m http.server 8080 --directory '${OUTPUT_DIR}'"
fi
