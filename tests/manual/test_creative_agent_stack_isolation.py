"""Real host-Docker lifecycle acceptance: run explicitly through Cassini's host target.

This is an operational gate, outside the in-container unit/integration suites:
    cassini run ci tests/manual/test_creative_agent_stack_isolation.py
It never skips when Docker or TLS is broken.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).parents[2]
OWNER_LABEL = "org.prebid.salesagent.creative.owner"
FILES = (
    "scripts/creative-agent-stack.sh",
    "scripts/dev/ensure-test-tls.sh",
    "scripts/dev/gen_test_tls.py",
    "config/nginx/nginx-tls-test.conf.template",
)


def _run(*args, cwd=None, check=True):
    result = subprocess.run(
        args,
        cwd=cwd,
        env={**os.environ, "PYTHON": sys.executable},
        check=False,
        capture_output=True,
        text=True,
        timeout=360,
    )
    if check:
        assert result.returncode == 0, f"{args!r}: exit {result.returncode}\n{result.stdout}\n{result.stderr}"
    return result


def _stack(root, command):
    return _run("bash", str(root / "scripts/creative-agent-stack.sh"), command, cwd=root)


def _environment(root):
    return dict(
        token.split("=", 1) for line in _stack(root, "env").stdout.splitlines() for token in shlex.split(line)[1:]
    )


def _health(values, ca, *, check=True):
    endpoint = values["CREATIVE_AGENT_URL"].replace("/mcp", "/health")
    port = endpoint.split(":")[2].split("/")[0]
    return _run(
        "curl",
        "--silent",
        "--show-error",
        "--fail",
        "--max-time",
        "10",
        "--resolve",
        f"agent.localhost:{port}:127.0.0.1",
        "--cacert",
        str(ca),
        endpoint,
        check=check,
    )


def _owned(root):
    ids = _run("docker", "ps", "-aq", "--filter", f"label={OWNER_LABEL}={root}").stdout.split()
    containers = json.loads(_run("docker", "inspect", *ids).stdout) if ids else []
    networks = _run("docker", "network", "ls", "-q", "--filter", f"label={OWNER_LABEL}={root}").stdout.split()
    return containers, networks


def test_two_real_checkout_instances_keep_ports_trust_and_teardown_private(record_property):
    # Cassini runs pytest in a supervisor container. Docker resolves bind mounts
    # on its host, so temporary checkout files must live in the shared repo mount.
    workspace = tempfile.TemporaryDirectory(prefix="creative-stack-", dir=REPO / "test-results")
    roots = [Path(workspace.name) / "checkout a", Path(workspace.name) / "checkout b"]
    before = {}
    owned_volumes = set()
    for root in roots:
        for filename in FILES:
            target = root / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / filename, target)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            starts = [pool.submit(_stack, root, "up") for root in roots]
            for result in starts:
                result.result()
        values = [_environment(root) for root in roots]
        assert values[0]["CREATIVE_AGENT_URL"] != values[1]["CREATIVE_AGENT_URL"]
        expected_image = _stack(roots[0], "image").stdout.strip()
        record_property("immutable_image", expected_image)
        for root, env in zip(roots, values, strict=True):
            _health(env, root / ".test-tls/ca.pem")
            containers, networks = _owned(root)
            assert len(containers) == 3 and len(networks) == 1
            agent = next(item for item in containers if item["Name"].endswith("-agent"))
            assert agent["Image"] == expected_image
            assert all(item["Config"]["Labels"][OWNER_LABEL] == str(root) for item in containers)
            before[str(root)] = {item["Id"] for item in containers}
            record_property(
                root.name,
                {
                    "owner": str(root),
                    "url": env["CREATIVE_AGENT_URL"],
                    "containers": sorted(before[str(root)]),
                    "networks": networks,
                    "ca_sha256": hashlib.sha256((root / ".test-tls/ca.pem").read_bytes()).hexdigest(),
                },
            )
            owned_volumes.update(m["Name"] for item in containers for m in item["Mounts"] if m["Type"] == "volume")
        assert not before[str(roots[0])].intersection(before[str(roots[1])])
        assert (roots[0] / ".test-tls/ca.pem").read_bytes() != (roots[1] / ".test-tls/ca.pem").read_bytes()
        assert _health(values[1], roots[0] / ".test-tls/ca.pem", check=False).returncode == 60
        record_property("cross_ca_rejected", True)

        # Reproduce stale in-memory TLS with a freshly generated OWN CA. Up may
        # reload this instance's front, but must not rotate/restart the sibling.
        sibling_ca = (roots[1] / ".test-tls/ca.pem").read_bytes()
        loader = "import runpy; m=runpy.run_path('scripts/dev/gen_test_tls.py'); m['ensure_test_tls'](force=True)"
        _run(sys.executable, "-c", loader, cwd=roots[0])
        assert _health(values[0], roots[0] / ".test-tls/ca.pem", check=False).returncode == 60
        _stack(roots[0], "up")
        assert _environment(roots[0])["CREATIVE_AGENT_URL"] == values[0]["CREATIVE_AGENT_URL"]
        _health(values[0], roots[0] / ".test-tls/ca.pem")
        assert (roots[1] / ".test-tls/ca.pem").read_bytes() == sibling_ca
        record_property("own_rotated_ca_reloaded", True)

        _stack(roots[0], "down")
        assert _owned(roots[0]) == ([], [])
        _health(values[1], roots[1] / ".test-tls/ca.pem")
        assert {item["Id"] for item in _owned(roots[1])[0]} == before[str(roots[1])]
        record_property("sibling_healthy_after_down", True)
    finally:
        for root in roots:
            _stack(root, "down")
            assert _owned(root) == ([], [])
        for volume in owned_volumes:
            assert _run("docker", "volume", "inspect", volume, check=False).returncode != 0
        record_property("owned_resources_cleaned", True)
        workspace.cleanup()
