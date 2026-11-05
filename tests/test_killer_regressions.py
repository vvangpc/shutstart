from types import SimpleNamespace

import psutil
import pytest

from shutstart import killer


class Process:
    def __init__(self, pid, name, children=(), killable=True, suspendable=True):
        self.pid = pid
        self.info = {"name": name}
        self.descendants = list(children)
        self.killable = killable
        self.suspendable = suspendable
        self.running = True
        self.suspended = False
        self.resumes = 0
        self.kills = 0

    def children(self, recursive=True):
        return self.descendants

    def is_running(self):
        return self.running

    def suspend(self):
        if not self.suspendable:
            raise psutil.AccessDenied(self.pid)
        self.suspended = True

    def resume(self):
        self.suspended = False
        self.resumes += 1

    def kill(self):
        self.kills += 1
        if not self.killable:
            raise psutil.AccessDenied(self.pid)
        self.running = False


def setup_processes(monkeypatch, processes):
    monkeypatch.setattr(killer, "_self_pids", lambda: set())
    monkeypatch.setattr(psutil, "process_iter", lambda _: (p for p in processes if p.running))
    monkeypatch.setattr(psutil, "wait_procs", lambda procs, timeout: (
        [p for p in procs if not p.running], [p for p in procs if p.running]
    ))


def test_orphan_survivor_is_retried_and_reported(monkeypatch):
    child = Process(101, "helper.exe", killable=False)
    parent = Process(100, "target.exe", [child])
    setup_processes(monkeypatch, [parent, child])
    report = killer.kill_by_names({"target"})
    assert (report.killed, report.failed) == (1, 1)
    assert child.kills == 2
    assert not child.suspended


def test_resume_only_successfully_suspended_processes(monkeypatch):
    child = Process(101, "target.exe", killable=False, suspendable=False)
    setup_processes(monkeypatch, [child])
    report = killer.kill_by_names({"target"})
    assert report.failed == 1
    assert child.resumes == 0


def test_wait_failure_still_resumes_survivors(monkeypatch):
    child = Process(101, "target.exe", killable=False)
    setup_processes(monkeypatch, [child])

    def fail_wait(*args, **kwargs):
        raise RuntimeError("wait failed")

    monkeypatch.setattr(psutil, "wait_procs", fail_wait)
    with pytest.raises(RuntimeError):
        killer.kill_by_names({"target"})
    assert child.resumes == 1
    assert not child.suspended


def test_excluded_parent_does_not_target_unrelated_descendants(monkeypatch):
    sibling = Process(102, "other.exe")
    parent = Process(100, "python.exe", [sibling])
    setup_processes(monkeypatch, [parent, sibling])
    assert killer._collect({"python"}, {100}) == {}


def test_scan_preserves_all_items_sharing_process_names(monkeypatch):
    proc = SimpleNamespace(info={"name": "TARGET.EXE"})
    monkeypatch.setattr(psutil, "process_iter", lambda _: [proc])
    report = killer.scan([
        {"id": "a", "process_names": ["target", "Target.exe"]},
        {"id": "b", "process_names": ["target.exe"]},
        {"id": "c", "process_names": ["different"]},
    ])
    assert report.by_id == {"a": [proc], "b": [proc], "c": []}
