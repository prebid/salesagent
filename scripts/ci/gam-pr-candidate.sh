#!/usr/bin/env bash
# Public PR objects stay out of the trusted working tree. Build only main's image.
set -euo pipefail
git fetch --no-tags --depth=1 origin "refs/pull/$PR_NUMBER/head"
test "$(git rev-parse FETCH_HEAD)" = "$REVIEWED_SHA"
docker build -f Dockerfile.test -t gam-pr-tests .
docker network create --internal gam-pr
docker run -d --name postgres --network gam-pr -e POSTGRES_PASSWORD=test postgres:17-alpine
timeout 60 bash -c 'until docker exec postgres pg_isready -h 127.0.0.1 -U postgres; do sleep 1; done'

# Disposable hosted runner. No host workspace, runner commands, Docker socket, token
# or shared cache in the container. Never interpret its output as Actions commands.
git archive "$REVIEWED_SHA" | docker run --rm -i --network gam-pr \
    --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges --pids-limit 512 \
    --read-only --tmpfs /app:rw,mode=1777 --tmpfs /tmp:rw,mode=1777 \
    --mount "type=bind,src=$PWD/scripts/gam_pr.py,dst=/gam_pr.py,readonly" \
    -e HOME=/tmp -e DATABASE_URL=postgresql://postgres:test@postgres:5432/postgres \
    -e ADCP_TESTING=true -e ENCRYPTION_KEY -e GEMINI_API_KEY=test_key_for_mocking \
    -e GOOGLE_CLIENT_ID=test_client_id -e GOOGLE_CLIENT_SECRET=test_client_secret \
    -e SUPER_ADMIN_EMAILS=test@example.com gam-pr-tests \
    sh -ec 'tar -xf - && exec python /gam_pr.py candidate "$1"' sh "$SUITE" >/dev/null 2>&1 || {
        echo "PR booking check failed or required cases were missing. No live bookings requested." >&2
        exit 1
    }
