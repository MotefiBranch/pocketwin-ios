from __future__ import annotations

import subprocess
import sys

import pytest

from pocketwin_bridge.processes import AttachedProcess, choose_existing_process


def test_choose_existing_process_prefers_visible_window_then_oldest():
    candidates = [(30, 200.0), (10, 300.0), (20, 100.0)]

    assert choose_existing_process(candidates, lambda pid: pid == 30) == 30
    assert choose_existing_process(candidates, lambda pid: pid == 10) == 10
    # No visible window: pick the oldest instance.
    assert choose_existing_process(candidates, lambda pid: False) == 20
    # Missing create times sort after known ones but still resolve.
    assert choose_existing_process([(8, None), (7, 50.0)], lambda pid: False) == 7
    assert choose_existing_process([(8, None)], lambda pid: False) == 8
    assert choose_existing_process([], lambda pid: True) is None


@pytest.mark.skipif(sys.platform != "win32", reason="psutil is Windows-only here")
def test_attached_process_reports_liveness_and_terminates():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        handle = AttachedProcess(child.pid)
        assert handle.poll() is None
        handle.terminate()
        assert child.wait(timeout=5) is not None
        assert handle.poll() == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
