#!/usr/bin/env bash
# Build a qa-agents release: wheel + sdist, web UI, container image, SBOM, license review, checksums, and (when a key is configured)
# signatures. Signing keys are the maintainer's: nothing is signed with a key this script creates.
#   QA_RELEASE_VERSION=0.7.0 scripts/release.sh
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="${QA_RELEASE_VERSION:-$(python3 -c 'import tomllib;print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')}"
OUT="dist/$VERSION"
rm -rf "$OUT" && mkdir -p "$OUT"
(cd web && npm ci --no-audit --no-fund --loglevel=error && npm run build)
# both from the checkout: a wheel built from the sdist would miss web/dist (git-ignored, so not in the sdist)
uv build --sdist --wheel --out-dir "$OUT"
uv run python scripts/sbom.py "$OUT"
docker build -q -f deployment/Dockerfile -t "qa-agents:$VERSION" . > "$OUT/image-id.txt"
docker save "qa-agents:$VERSION" | gzip > "$OUT/qa-agents-image-$VERSION.tar.gz"
(cd "$OUT" && shasum -a 256 ./*.whl ./*.tar.gz sbom.cdx.json > SHA256SUMS)
if [ -n "${QA_MINISIGN_KEY:-}" ] && command -v minisign >/dev/null; then
  minisign -S -s "$QA_MINISIGN_KEY" -m "$OUT/SHA256SUMS"
elif [ -n "${QA_COSIGN_KEY:-}" ] && command -v cosign >/dev/null; then
  cosign sign-blob --yes --key "$QA_COSIGN_KEY" --output-signature "$OUT/SHA256SUMS.sig" "$OUT/SHA256SUMS"
else
  echo "not signed: set QA_MINISIGN_KEY (minisign) or QA_COSIGN_KEY (cosign) to the maintainer's key"
fi
echo "release artifacts in $OUT"
