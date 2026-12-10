"""Checkout ownership is resolved before the lifecycle script can touch Docker resources."""

from __future__ import annotations

import shlex
import shutil
from pathlib import Path

import pytest

from tests.helpers.bash_stubs import run_bash_with_stubs

REPO = Path(__file__).parents[2]
IMAGE_ID = "sha256:" + "1" * 64


_DOCKER = r"""#!/usr/bin/env bash
set -eu
printf '%s\0' "$@" '' >> "$FAKE_DOCKER_LOG"
case " $* " in
    " port "*) printf '127.0.0.1:%s\n' "$FAKE_TLS_PORT" ;;
    *" inspect "*)
        case "$*" in
            *org.prebid.salesagent.creative.owner*)
                resource_id="$(printf '%s' "${!#}" | cksum | cut -d' ' -f1)"
                printf '%s %s\n' "$resource_id" "$(cd "$FAKE_STACK_OWNER" && pwd -P)" ;;
            *'.Id'*|*'.Image'*) printf '%s\n' "$FAKE_IMAGE_ID" ;;
            *Running*) echo true ;;
        esac ;;
    " rm "*|" network "*|" tag "*|" run "*|" ps "*|" start "*|" logs "*|" info "*) ;;
    *) echo "unexpected Docker operation: $*" >&2; exit 1 ;;
esac
"""


@pytest.fixture
def stack_command(tmp_path):
    def run(name, command, *, foreign=False, port="43131"):
        checkout = tmp_path / name
        (checkout / "scripts").mkdir(parents=True, exist_ok=True)
        script = checkout / "scripts" / "creative-agent-stack.sh"
        shutil.copyfile(REPO / "scripts" / script.name, script)
        owner = tmp_path / "other-checkout" if foreign else checkout
        owner.mkdir(exist_ok=True)
        log = tmp_path / f"{name}-docker.log"
        curl_log = tmp_path / f"{name}-curl.log"
        result = run_bash_with_stubs(
            [script.as_posix(), command],
            cwd=tmp_path,
            stub_dir=tmp_path / "bin",
            stubs={"docker": _DOCKER, "curl": '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$FAKE_CURL_LOG"\n'},
            env={
                "FAKE_DOCKER_LOG": log.as_posix(),
                "FAKE_CURL_LOG": curl_log.as_posix(),
                "FAKE_TLS_PORT": port,
                "FAKE_STACK_OWNER": owner.as_posix(),
                "FAKE_IMAGE_ID": IMAGE_ID,
            },
        )
        entries = log.read_bytes().decode().split("\0\0") if log.exists() else []
        calls = [entry.split("\0") for entry in entries if entry]
        probes = curl_log.read_text().splitlines() if curl_log.exists() else []
        return checkout, result, calls, probes

    return run


def test_env_uses_owned_port_and_checkout_ca_even_from_another_cwd(stack_command):
    checkout, result, calls, _ = stack_command("checkout with spaces", "env")
    assert result.returncode == 0, result.stderr
    values = dict(token.split("=", 1) for line in result.stdout.splitlines() for token in shlex.split(line)[1:])
    assert values["CREATIVE_AGENT_URL"] == "https://agent.localhost:43131/api/creative-agent/mcp"
    assert values["CREATIVE_AGENT_ORIGIN"] == "https://creative.adcontextprotocol.org"
    # Compare paths in the shell that consumes the exports, including Git Bash's /c/ paths.
    root = run_bash_with_stubs(["-c", "pwd -P"], cwd=checkout, stub_dir=checkout / "bin", stubs={})
    assert root.returncode == 0, root.stderr
    assert values["SSL_CERT_FILE"] == f"{root.stdout.strip()}/.test-tls/combined-ca.pem"
    assert any(call[0] == "port" for call in calls)


def test_url_uses_its_own_docker_binding(stack_command):
    _, a, _, _ = stack_command("a", "url", port="43131")
    _, b, _, _ = stack_command("b", "url", port="43132")
    assert a.returncode == b.returncode == 0
    assert a.stdout.strip() == "https://agent.localhost:43131/api/creative-agent/mcp"
    assert b.stdout.strip() == "https://agent.localhost:43132/api/creative-agent/mcp"


def test_down_refuses_a_foreign_owner_before_removing_anything(stack_command):
    _, result, calls, _ = stack_command("a", "down", foreign=True)
    assert result.returncode != 0
    assert "refusing unowned container" in result.stderr
    assert not any(call[0] == "rm" or call[:2] == ["network", "rm"] for call in calls)


def test_distinct_checkouts_remove_only_distinct_owned_names(stack_command):
    names = []
    for name in ("a", "b"):
        _, result, calls, _ = stack_command(name, "down")
        assert result.returncode == 0, result.stderr
        removed = {arg for call in calls if call[0] == "rm" for arg in call[1:] if not arg.startswith("-")}
        assert len(removed) == 3
        assert not removed.intersection({"creative-agent", "adcp-postgres", "creative-agent-tls"})
        assert ["network", "rm", "creative-net"] not in calls
        names.append(removed)
    assert not names[0].intersection(names[1])


def test_a_healthy_foreign_listener_is_never_reused_or_removed(stack_command):
    _, result, calls, probes = stack_command("a", "up", foreign=True)
    assert result.returncode != 0
    assert "refusing unowned container" in result.stderr
    assert not probes
    assert not any(call[0] in ("rm", "run") or call[:2] == ["network", "rm"] for call in calls)


def test_image_query_returns_the_pinned_immutable_image_id(stack_command):
    _, result, _, _ = stack_command("a", "image")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == IMAGE_ID
