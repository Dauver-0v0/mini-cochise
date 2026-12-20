import os

import pytest

from mini_cochise.lab import VmLabConfig, VmLabEnvironment
from mini_cochise.lab_smoke import run_lab_smoke


pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("MINI_COCHISE_RUN_DOCKER_TESTS") != "1",
        reason="set MINI_COCHISE_RUN_DOCKER_TESTS=1 with a running target VM to run",
    ),
]


def test_lab_smoke_against_real_target_vm():
    env = VmLabEnvironment(VmLabConfig.from_env())
    report = run_lab_smoke(env, timeout_s=30)
    assert report.healthy is True
