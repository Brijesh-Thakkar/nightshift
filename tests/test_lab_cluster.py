"""Starting, showing and stopping the lab, with fake docker, kind and kubectl.

They check the order of the steps and what is printed. Only CI runs the real thing.
"""

import json
from pathlib import Path

import pytest
import yaml
from fake_programs import FakePrograms, Rule
from lab_manifests import ROOT, items

from cluster import IMAGE, NAME, Lab, new_secrets, unhealthy
from kubectl import Kubectl, LabError, Object

READY = json.dumps({"data": {"result": [{"value": [0, "19.5"]}]}})


@pytest.fixture
def programs(tmp_path: Path) -> FakePrograms:
    return FakePrograms(tmp_path / "bin")


@pytest.fixture
def lab(programs: FakePrograms, tmp_path: Path) -> Lab:
    folder = programs.folder
    state = tmp_path / "state"
    state.mkdir()
    kubectl = Kubectl(folder / "kubectl", state / "kubeconfig")
    return Lab(str(folder / "docker"), folder / "kind", kubectl, state)


def rendered(group: str) -> str:
    found = [item.body for item in items() if item.group == group]
    return yaml.safe_dump_all(found)


def working_kubectl(programs: FakePrograms, *first: Rule) -> None:
    groups = ("namespaces", "shop", "telemetry", "traffic")
    renders = [Rule(f"kustomize .*/{name}$", rendered(name)) for name in groups]
    programs.add(
        "kubectl",
        *first,
        *renders,
        Rule("get secret"),
        Rule("get --filename=-", reads_input=True),
        Rule(" apply ", reads_input=True),
        Rule(" create ", reads_input=True),
        Rule(" wait "),
        Rule("get pods", json.dumps({"items": []})),
    )


def test_up_runs_the_steps_in_order(
    lab: Lab, programs: FakePrograms, monkeypatch: pytest.MonkeyPatch
) -> None:
    programs.add("docker", Rule("^build "), Rule("^cp "))
    programs.add("kind", Rule("get clusters"), Rule("create cluster"), Rule("^load "))
    working_kubectl(programs)
    lab.kubectl.kubeconfig.write_text("x")
    monkeypatch.setattr(Lab, "wait_for_load", lambda _: 19.5)
    lab.up(started_at=0.0)

    waits = [" ".join(call) for call in programs.calls("kubectl") if "wait" in call]
    assert "deployment/postgres deployment/redis" in waits[0]
    assert "job/database-setup" in waits[1]
    assert "--namespace=shop" in waits[2] and "--all" in waits[2]
    assert "--namespace=telemetry" in waits[3]
    [load] = [call for call in programs.calls("kind") if call[1] == "load"]
    assert IMAGE in load
    ready = json.loads((lab.state / "ready.json").read_text())
    assert ready["seconds"] > 0


def test_up_keeps_a_cluster_that_is_there(lab: Lab, programs: FakePrograms) -> None:
    programs.add("docker", Rule("^build "), Rule("^cp "))
    programs.add("kind", Rule("get clusters", f"{NAME}\n"), Rule("export kubeconfig"))
    lab.kubectl.kubeconfig.write_text("x")
    lab.create_cluster()
    assert not [call for call in programs.calls("kind") if "create" in call]


def test_every_image_name_in_the_manifests_is_the_one_that_is_built() -> None:
    own = {
        box["image"]
        for item in items()
        if item.kind in ("Deployment", "Job")
        for box in item.containers
        if "@" not in box["image"]
    }
    assert own == {IMAGE}


def test_a_failed_step_shows_the_end_of_its_output(
    lab: Lab, programs: FakePrograms
) -> None:
    programs.add("docker", Rule("^build ", output="step 7: no such file\n", code=1))
    with pytest.raises(LabError, match="step 7: no such file"):
        lab.build_image()


def test_secrets_are_random_and_match_each_other() -> None:
    first, second = new_secrets(), new_secrets()
    assert first != second
    by_name = {item["metadata"]["name"]: item["stringData"] for item in first}
    passwords = by_name["postgres-passwords"]
    assert len(set(passwords.values())) == 6
    assert all(len(password) >= 32 for password in passwords.values())
    assert by_name["postgres-monitor"]["password"] == passwords["monitor"]
    for name in ("catalog", "checkout", "inventory"):
        expected = f"postgresql://shop_{name}:{passwords[name]}@postgres:5432/shop"
        assert by_name[f"{name}-database"]["url"].startswith(expected)


def test_every_secret_that_the_manifests_use_is_created() -> None:
    made = {
        (item["metadata"]["namespace"], item["metadata"]["name"], key)
        for item in new_secrets()
        for key in item["stringData"]
    }
    used = {
        (item.group, reference["name"], reference["key"])
        for item in items()
        if item.kind in ("Deployment", "Job")
        for box in item.containers
        for entry in box.get("env", [])
        if (reference := entry.get("valueFrom", {}).get("secretKeyRef"))
    }
    assert used == made


def test_secrets_are_kept_and_never_printed(
    lab: Lab, programs: FakePrograms, capsys: pytest.CaptureFixture[str]
) -> None:
    lab.kubectl.kubeconfig.write_text("x")
    programs.add("kubectl", Rule("get secret", json.dumps({"kind": "Secret"})))
    lab.create_secrets()
    assert not [call for call in programs.calls("kubectl") if "create" in call]

    programs.add(
        "kubectl",
        Rule("get secret"),
        Rule(" create ", code=1, reads_input=True),
    )
    with pytest.raises(LabError) as caught:
        lab.create_secrets()
    sent = json.loads(programs.input("kubectl"))
    shown = str(caught.value) + str(capsys.readouterr()) + str(programs.calls())
    for item in sent["items"]:
        for value in item["stringData"].values():
            assert value not in shown


def pod(name: str, *, ready: bool, phase: str = "Running", restarts: int = 0) -> Object:
    return {
        "metadata": {"name": name, "namespace": "shop"},
        "spec": {"containers": [{"name": "main"}]},
        "status": {
            "phase": phase,
            "containerStatuses": [
                {"name": "main", "ready": ready, "restartCount": restarts}
            ],
        },
    }


def test_finds_the_pods_that_need_a_look() -> None:
    pods = [
        pod("fine", ready=True),
        pod("done", ready=False, phase="Succeeded"),
        pod("broken", ready=False),
        pod("restarted", ready=True, restarts=2),
        {"metadata": {"name": "waiting"}, "spec": {}, "status": {"phase": "Pending"}},
    ]
    names = [item["metadata"]["name"] for item in pods if unhealthy(item)]
    assert names == ["broken", "restarted", "waiting"]


def test_diagnose_prints_everything_even_if_parts_fail(
    lab: Lab,
    programs: FakePrograms,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    lab.kubectl.kubeconfig.write_text("x")
    pods = json.dumps({"items": [pod("broken", ready=False, restarts=1)]})
    programs.add("docker", Rule("", code=1))
    programs.add(
        "kubectl",
        Rule("get pods .*--output=json", pods),
        Rule("get pods .*wide", "broken 0/1 CrashLoopBackOff\n"),
        Rule("get events", "Back-off restarting\n"),
        Rule("logs .*--previous", "::error::the first run\n"),
        Rule("logs ", "the second run\n"),
        Rule("describe ", code=1),
    )
    lab.diagnose()
    out = capsys.readouterr().out
    for text in ("CrashLoopBackOff", "Back-off", "the first run", "the second run"):
        assert text in out
    # A log line can't give the runner an order.
    stop = out.index("::stop-commands::")
    assert stop < out.index("::error::the first run")
    token = out[stop:].splitlines()[0].removeprefix("::stop-commands::")
    assert out.rstrip().endswith(f"::{token}::")


def test_diagnose_shows_the_logs_of_healthy_telemetry_pods(
    lab: Lab, programs: FakePrograms, capsys: pytest.CaptureFixture[str]
) -> None:
    """The Collector stays healthy when it may not read something, and only logs it."""
    lab.kubectl.kubeconfig.write_text("x")
    collector = pod("otel-collector-1", ready=True)
    collector["metadata"]["namespace"] = "telemetry"
    pods = json.dumps({"items": [pod("cart-1", ready=True), collector]})
    programs.add("docker", Rule(""))
    programs.add(
        "kubectl",
        Rule("get pods .*--output=json", pods),
        Rule("get "),
        Rule("logs otel-collector-1", "pods is forbidden\n"),
    )
    lab.diagnose()
    assert "pods is forbidden" in capsys.readouterr().out
    assert not [call for call in programs.calls() if "cart-1" in call]


def test_diagnose_works_without_a_cluster(
    lab: Lab, programs: FakePrograms, capsys: pytest.CaptureFixture[str]
) -> None:
    programs.add("docker", Rule("", "nothing here\n"))
    lab.diagnose()
    assert "nothing here" in capsys.readouterr().out


def test_down_deletes_only_this_cluster(lab: Lab, programs: FakePrograms) -> None:
    programs.add("kind", Rule("delete cluster"))
    (lab.state / "ready.json").write_text("{}")
    lab.down()
    [call] = programs.calls("kind")
    assert call[1:4] == ["delete", "cluster", f"--name={NAME}"]
    assert not list(lab.state.iterdir())


def test_the_cluster_file_has_the_same_name() -> None:
    text = (ROOT / "lab" / "deploy" / "kind.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(text)["name"] == NAME
