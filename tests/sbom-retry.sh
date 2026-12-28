#!/usr/bin/env bash
# `just sbom` retries a failed buildstream-sbom install a bounded number of
# times, and generates nothing when every attempt fails.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
mkdir scripts bin
cp "$root/Justfile" .
export HOME="$tmp" PATH="$tmp/bin:$PATH"

# Run the real container command locally with no network or retry delays.
printf '#!/bin/sh\n' > scripts/stage-fsdk-version.sh
printf '#!/bin/sh\n' > bin/sleep
cat > bin/podman <<'SCRIPT'
#!/usr/bin/env bash
while [[ "$1" != bash ]]; do shift; done
exec "$@"
SCRIPT
cat > bin/pip <<'SCRIPT'
#!/usr/bin/env bash
attempt=$(( $(cat attempts) + 1 ))
echo "$attempt" > attempts
[[ "$attempt" -gt "$FAIL_TIMES" ]]
SCRIPT
cat > bin/buildstream-sbom <<'SCRIPT'
#!/bin/sh
touch generated
SCRIPT
chmod +x scripts/stage-fsdk-version.sh bin/*
git init -q
git -c user.name=Test -c user.email=test@example.com -c commit.gpgsign=false \
    commit -q --allow-empty -m 'Test revision'

echo 0 > attempts
FAIL_TIMES=2 just sbom || { echo 'sbom should succeed on the third install' >&2; exit 1; }
[[ $(cat attempts) == 3 && -f generated ]] || { echo 'expected 3 installs and an SBOM' >&2; exit 1; }

rm generated
echo 0 > attempts
if FAIL_TIMES=99 just sbom; then
    echo 'sbom should fail after three failed installs' >&2
    exit 1
fi
[[ $(cat attempts) == 3 && ! -e generated ]] || { echo 'expected 3 installs and no SBOM' >&2; exit 1; }
echo 'OK: sbom retry'
