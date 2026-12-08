"""Checkout ownership is resolved before the lifecycle script can touch Docker resources."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]
IMAGE_ID = "sha256:" + "1" * 64


@pytest.fixture
def stack_command(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/usr/bin/env python3
import hashlib, json, os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_DOCKER_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
if args[0] == 'port':
    print('127.0.0.1:' + os.environ['FAKE_TLS_PORT'])
elif 'inspect' in args:
    flag = next((f for f in ('--format', '-f') if f in args), None)
    fmt = args[args.index(flag) + 1] if flag else ''
    if 'owner' in fmt:
        resource_id = hashlib.sha256(args[-1].encode()).hexdigest()
        print((resource_id + ' ' if '.Id' in fmt else '') + os.environ['FAKE_STACK_OWNER'])
    elif '.Id' in fmt or '.Image' in fmt:
        print('sha256:' + '1' * 64)
    elif 'Running' in fmt:
        print('true')
elif args[0] not in ('rm', 'network', 'tag', 'run', 'ps', 'start', 'logs', 'info'):
    sys.exit('unexpected Docker operation: ' + repr(args))
"""
    )
    docker.chmod(0o755)
    curl = bin_dir / "curl"
    curl.write_text('#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> "$FAKE_CURL_LOG"\nexit 0\n')
    curl.chmod(0o755)

    def run(name, command, *, foreign=False, port="43131"):
        checkout = tmp_path / name
        (checkout / "scripts").mkdir(parents=True, exist_ok=True)
        script = checkout / "scripts" / "creative-agent-stack.sh"
        shutil.copyfile(REPO / "scripts" / script.name, script)
        log = tmp_path / f"{name}-docker.jsonl"
        curl_log = tmp_path / f"{name}-curl.log"
        env = {
            **os.environ,
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "FAKE_DOCKER_LOG": str(log),
            "FAKE_CURL_LOG": str(curl_log),
            "FAKE_TLS_PORT": port,
            "FAKE_STACK_OWNER": str(tmp_path / "other-checkout" if foreign else checkout),
        }
        result = subprocess.run(["bash", str(script), command], cwd=tmp_path, env=env, capture_output=True, text=True)
        calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        probes = curl_log.read_text().splitlines() if curl_log.exists() else []
        return checkout, result, calls, probes

    return run


def test_env_uses_owned_port_and_checkout_ca_even_from_another_cwd(stack_command):
    checkout, result, calls, _ = stack_command("checkout with spaces", "env")
    assert result.returncode == 0, result.stderr
    values = dict(token.split("=", 1) for line in result.stdout.splitlines() for token in shlex.split(line)[1:])
    assert values["CREATIVE_AGENT_URL"] == "https://agent.localhost:43131/api/creative-agent/mcp"
    assert values["CREATIVE_AGENT_ORIGIN"] == "https://creative.adcontextprotocol.org"
    assert values["SSL_CERT_FILE"] == str(checkout / ".test-tls" / "combined-ca.pem")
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
    assert not probes
    assert not any(call[0] in ("rm", "run") or call[:2] == ["network", "rm"] for call in calls)


def test_image_query_returns_the_pinned_immutable_image_id(stack_command):
    _, result, _, _ = stack_command("a", "image")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == IMAGE_ID
