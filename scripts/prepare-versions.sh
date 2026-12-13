#!/bin/bash
# Prepare every v* branch for the Antora build (antora-playbook.yml publishes
# the v* branches, reading each from its worktree: 'worktrees: true').
#
# For each local v* branch this:
#   1. uses the current checkout if it is that branch, otherwise adds a linked
#      worktree for it under build/worktrees/<branch>;
#   2. puts that branch's specification PDF/DOCX in its Antora attachments
#      folder, with its own copy-spec-docs.sh, from its
#      specification_document-releases/<version>/. A released branch has them
#      committed there (by release.yml), so they are copied, not rebuilt; any
#      other branch has them built there first with its own build-spec-docs.sh;
#   3. writes the branch's last commit hash and date into its antora.yml, so the
#      pages and the PDF/DOCX of each version name the commit they come from
#      (a released version's committed PDF/DOCX name the tagged commit, which
#      their text comes from; its pages name the release commit on top of it);
#   4. if the branch has "changes" pages (developers/pages/changes/), generates
#      their content with its own gen-docs.sh (never committed either).
#
# Used by CI. It edits antora.yml in each worktree, so run it locally only in a
# throwaway clone; for a local preview use scripts/build-site.sh instead.
#
# Usage: scripts/prepare-versions.sh

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}"

CURRENT="$(git rev-parse --abbrev-ref HEAD)"
mapfile -t BRANCHES < <(git for-each-ref --format='%(refname:short)' 'refs/heads/v*')
if [ "${#BRANCHES[@]}" -eq 0 ]; then
  echo "ERROR: no local v* branches, so there is nothing to publish." >&2
  exit 1
fi

for branch in "${BRANCHES[@]}"; do
  echo "==> ${branch}"
  if [ "${branch}" = "${CURRENT}" ]; then
    wt="${ROOT}"
  else
    wt="${ROOT}/build/worktrees/${branch}"
    [ -d "${wt}" ] || git worktree add --quiet "${wt}" "${branch}"
  fi

  # Full ref, in case a tag has the same name as the branch.
  sha="$(git rev-parse --short "refs/heads/${branch}")"
  date="$(TZ=UTC git log -1 --format=%cd --date=format-local:'%Y-%m-%d %H:%M:%S UTC' "refs/heads/${branch}")"
  component="${wt}/docs/mzidentml"

  # Named after spec-basename / xl-basename in the branch's antora.yml.
  if ! "${wt}/scripts/copy-spec-docs.sh" --check "${wt}"; then
    "${wt}/scripts/build-spec-docs.sh" -c "${sha}" -d "${date}"
  fi
  "${wt}/scripts/copy-spec-docs.sh" "${wt}"

  sed -i -E \
    -e "s|^( *commit-hash:).*|\1 '${sha}'|" \
    -e "s|^( *build-date:).*|\1 '${date}'|" \
    "${component}/antora.yml"

  # Only branches with changes pages: older ones (e.g. v1.3.0) have only a
  # placeholder gen-docs.sh. It reads the commit hash and date written above.
  if grep -qs '^:changes-from:' "${component}"/modules/developers/pages/changes/*.adoc; then
    "${wt}/scripts/gen-docs.sh"
  fi
done
