import json
import os
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).parent.parent / "scripts" / "deploy-app.sh"
DEPLOYED = "cloudformation deploy"
EXECUTABLE = 0o755
UNREACHABLE = None
INITIAL, BOTH = ["shard-1"], ["shard-1", "shard-2"]
DRAIN = "--do scale_down"
# Answers reads; records every call that changes AWS.
FAKE_AWS = """#!/usr/bin/env bash
case "$*" in
  *get-caller-identity*) echo arn:aws:sts::1:assumed-role/voclabs/s ;;
  *kv-bench*) echo "Stack does not exist" >&2; exit 1 ;;
  *StackStatus*) echo UPDATE_COMPLETE ;;
  *Shard2AsgNames*) echo asg-1,asg-2,asg-3 ;;
  *CoordinatorUrl*) echo http://coordinator ;;
  *describe-auto-scaling-groups*) echo 0 ;;
  *) echo "$*" >> "$AWS_CHANGES" ;;
esac
"""
FAKE_CURL = """#!/usr/bin/env bash
[ -n "$HEALTH" ] || exit 7
echo "$HEALTH"
"""


@pytest.fixture
def deploy(tmp_path):
    for name, body in {"aws": FAKE_AWS, "curl": FAKE_CURL}.items():
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(EXECUTABLE)
    changes = tmp_path / "changes"
    changes.touch()

    def run(health: dict | None, force: str = "0") -> tuple[int, str, str]:
        env = {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "HEALTH": "" if health is None else json.dumps(health),
            "AWS_CHANGES": str(changes),
            "FORCE_RESET": force,
            "KV_JWT_PUBLIC_KEY": "key",
            "OPERATOR_CIDR": "192.0.2.1/32",
        }
        done = subprocess.run([DEPLOY, "owner", "tag"], env=env, capture_output=True, text=True)
        return done.returncode, done.stderr, changes.read_text()

    return run


def test_deploys_over_a_drained_idle_ring(deploy):
    code, stderr, changes = deploy({"ring": INITIAL, "migration": "idle"})
    assert code == 0, stderr
    assert DEPLOYED in changes


@pytest.mark.parametrize("force", ["0", "1"])
@pytest.mark.parametrize(
    ("health", "advice"),
    [
        ({"ring": INITIAL, "migration": "running"}, "wait"),
        ({"ring": BOTH, "migration": "running"}, "wait"),
        ({"ring": INITIAL, "migration": "failed"}, DRAIN),
        ({"ring": BOTH, "migration": "failed"}, DRAIN),
        ({"ring": BOTH, "migration": "idle"}, DRAIN),
        ({"ring": INITIAL}, "delete the stacks"),
    ],
)
def test_refuses_and_changes_nothing_while_shard_2_may_hold_keys(deploy, health, advice, force):
    code, stderr, changes = deploy(health, force)
    assert code == 1
    assert advice in stderr
    assert changes == ""


@pytest.mark.parametrize(("force", "deployed"), [("0", False), ("1", True)])
def test_unreadable_coordinator_needs_force_reset(deploy, force, deployed):
    code, stderr, changes = deploy(UNREACHABLE, force)
    assert (code == 0) is deployed, stderr
    assert (DEPLOYED in changes) is deployed
