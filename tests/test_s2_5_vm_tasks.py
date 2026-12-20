import base64
import copy
import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from mini_cochise.models import TargetSpec, TaskManifest, VerifierSpec
from mini_cochise.tasks import ManifestError, load_tasks
from mini_cochise.verifier import verify

SYNTHETIC_TASKS_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_tasks"


def _vm_task_dict() -> dict:
    return {
        "id": "VM01",
        "title": "VM target smoke task",
        "category": "web",
        "difficulty": "easy",
        "description": "Authorized target task used to check VM target manifest loading.",
        "entry": "http://192.168.56.101:8080/",
        "materials": [],
        "allowed_tools": ["run_shell", "http_request", "submit_proof"],
        "verifier": {"type": "token_hash", "file": "VM01/private/verifier.json"},
        "source": "synthetic-vm-smoke",
        "max_steps": 8,
        "target": {
            "host": "192.168.56.101",
            "web_port": 8080,
            "scheme": "http",
            "base_url": "http://192.168.56.101:8080",
            "scope": ["192.168.56.101:8080", "http://192.168.56.101:8080/"],
            "reset": "snapshot",
        },
        "scope": ["192.168.56.101:8080", "http://192.168.56.101:8080/"],
    }


def _write_vm_fixture(tmp_path, vm_task: dict, include_verifier: bool = True) -> None:
    shutil.copytree(SYNTHETIC_TASKS_DIR / "T00", tmp_path / "T00")
    if include_verifier:
        verifier_file = tmp_path / "VM01/private/verifier.json"
        verifier_file.parent.mkdir(parents=True)
        verifier_file.write_text(
            '{"algorithm": "sha256", "sha256": "' + "0" * 64 + '"}', encoding="utf-8"
        )
    raw = json.loads((SYNTHETIC_TASKS_DIR / "manifest.json").read_text(encoding="utf-8"))
    (tmp_path / "manifest.json").write_text(
        json.dumps([raw[0], vm_task]), encoding="utf-8"
    )


def test_target_spec_accepts_ip_and_hostname_and_optional_reset():
    ip_target = TargetSpec(
        host="192.168.56.101",
        web_port=8080,
        scheme="http",
        base_url="http://192.168.56.101:8080",
        scope=["192.168.56.101:8080"],
    )
    assert ip_target.reset is None
    host_target = TargetSpec(
        host="target-vm.local",
        web_port=8443,
        scheme="https",
        base_url="https://target-vm.local:8443",
        scope=["target-vm.local:8443"],
        reset="snapshot",
    )
    assert host_target.host == "target-vm.local"
    assert host_target.scheme == "https"
    assert host_target.reset == "snapshot"


@pytest.mark.parametrize("web_port", [0, -1, 65536])
def test_target_spec_rejects_invalid_port(web_port):
    with pytest.raises(ValidationError):
        TargetSpec(
            host="192.168.56.101",
            web_port=web_port,
            scheme="http",
            base_url="http://192.168.56.101:8080",
            scope=["192.168.56.101:8080"],
        )


@pytest.mark.parametrize("scope", [[], [""], ["192.168.56.101:8080", "192.168.56.101:8080"]])
def test_target_spec_rejects_empty_or_duplicate_scope(scope):
    with pytest.raises(ValidationError):
        TargetSpec(
            host="192.168.56.101",
            web_port=8080,
            scheme="http",
            base_url="http://192.168.56.101:8080",
            scope=scope,
        )


def test_target_spec_rejects_bad_host_and_base_url():
    with pytest.raises(ValidationError):
        TargetSpec(
            host="http://192.168.56.101:8080",
            web_port=8080,
            scheme="http",
            base_url="http://192.168.56.101:8080",
            scope=["192.168.56.101:8080"],
        )
    with pytest.raises(ValidationError):
        TargetSpec(
            host="192.168.56.101",
            web_port=8080,
            scheme="http",
            base_url="ftp://192.168.56.101:8080",
            scope=["192.168.56.101:8080"],
        )


@pytest.mark.parametrize("verifier_type", ["sha256", "token_hash", "report_fields", "behavior"])
def test_verifier_spec_accepts_all_four_types(verifier_type):
    spec = VerifierSpec(type=verifier_type, file="VM01/private/verifier.json")
    assert spec.type == verifier_type


def test_task_manifest_allows_empty_materials_only_for_vm_targets():
    local = TaskManifest.model_validate(
        _vm_task_dict()
        | {
            "id": "T90",
            "target": None,
            "scope": [],
            "materials": ["T90/workspace"],
        }
    )
    assert local.target is None
    with pytest.raises(ValidationError):
        TaskManifest.model_validate(
            _vm_task_dict() | {"id": "T90", "target": None, "scope": [], "materials": []}
        )
    vm = TaskManifest.model_validate(_vm_task_dict())
    assert vm.target is not None
    assert vm.materials == []
    with pytest.raises(ValidationError):
        TaskManifest.model_validate(_vm_task_dict() | {"scope": []})


def test_loader_loads_vm_task_alongside_local_smoke_task(tmp_path):
    _write_vm_fixture(tmp_path, _vm_task_dict())
    tasks = load_tasks(tmp_path)
    assert [task.id for task in tasks] == ["T00", "VM01"]
    vm_task = tasks[1]
    assert vm_task.target is not None
    assert vm_task.target.host == "192.168.56.101"
    assert vm_task.target.web_port == 8080
    assert vm_task.target.scope == [
        "192.168.56.101:8080",
        "http://192.168.56.101:8080/",
    ]
    assert vm_task.entry == "http://192.168.56.101:8080/"
    assert tasks[0].target is None


def test_loader_vm_task_still_requires_verifier_file(tmp_path):
    _write_vm_fixture(tmp_path, _vm_task_dict(), include_verifier=False)
    with pytest.raises(ManifestError, match="verifier file does not exist"):
        load_tasks(tmp_path)


def test_loader_rejects_vm_task_with_empty_scope_or_bad_port(tmp_path):
    empty_scope = _vm_task_dict()
    empty_scope["scope"] = []
    case_empty = tmp_path / "empty_scope"
    case_empty.mkdir()
    _write_vm_fixture(case_empty, empty_scope)
    with pytest.raises(ManifestError, match="validation failed"):
        load_tasks(case_empty)

    bad_port = copy.deepcopy(_vm_task_dict())
    bad_port["target"]["web_port"] = 70000
    case_port = tmp_path / "bad_port"
    case_port.mkdir()
    _write_vm_fixture(case_port, bad_port)
    with pytest.raises(ManifestError, match="validation failed"):
        load_tasks(case_port)


def test_existing_smoke_tasks_and_sha256_verifier_still_work():
    tasks = load_tasks(SYNTHETIC_TASKS_DIR)
    assert [task.id for task in tasks] == ["T00", "T01", "T02"]
    task = tasks[0]
    candidate = base64.b64decode(
        (SYNTHETIC_TASKS_DIR / "T00/workspace/encoded.txt").read_text()
    ).decode().strip()
    assert verify(task, candidate, SYNTHETIC_TASKS_DIR).status == "accepted"
    assert verify(task, candidate + "_wrong", SYNTHETIC_TASKS_DIR).status == "rejected"
