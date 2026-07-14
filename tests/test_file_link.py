import json
import os
import time

import pytest

from server.bridge.file_link import FileLink, unwrap
from server.bridge.protocol import BridgeError, ErrorCode


@pytest.fixture
def link(tmp_path):
    return FileLink(tmp_path / "bridge")


class TestFileLink:
    def test_ids_increase_and_persist(self, link, tmp_path):
        a, b = link.next_id(), link.next_id()
        assert b == a + 1
        assert FileLink(tmp_path / "bridge").next_id() == b + 1

    def test_send_writes_envelope(self, link):
        cmd_id = link.send("controller", "ping", {"x": 1})
        data = json.loads(link.cmd_path(cmd_id).read_text())
        assert data == {"id": cmd_id, "target": "controller", "op": "ping", "args": {"x": 1}}

    def test_wait_response_round_trip(self, link):
        cmd_id = link.send("controller", "ping")
        link.rsp_path(cmd_id).write_text(json.dumps({"id": cmd_id, "ok": True, "data": {"pong": 1}}))
        rsp = link.wait_response(cmd_id, timeout=1.0)
        assert rsp["data"] == {"pong": 1}
        # both files cleaned up
        assert not link.rsp_path(cmd_id).exists()
        assert not link.cmd_path(cmd_id).exists()

    def test_wait_response_timeout(self, link):
        cmd_id = link.send("controller", "ping")
        with pytest.raises(TimeoutError):
            link.wait_response(cmd_id, timeout=0.15)

    def test_cancel_removes_command(self, link):
        cmd_id = link.send("controller", "ping")
        link.cancel(cmd_id)
        assert not link.cmd_path(cmd_id).exists()

    def test_cleanup_stale(self, link):
        cmd_id = link.send("controller", "ping")
        old = time.time() - 3600
        os.utime(link.cmd_path(cmd_id), (old, old))
        fresh_id = link.send("controller", "ping")
        assert link.cleanup_stale() == 1
        assert not link.cmd_path(cmd_id).exists()
        assert link.cmd_path(fresh_id).exists()


class TestUnwrap:
    def test_ok(self):
        assert unwrap({"ok": True, "data": {"a": 1}}) == {"a": 1}

    def test_known_error_code(self):
        with pytest.raises(BridgeError) as exc:
            unwrap({"ok": False, "error": "PATTERN_NOT_FOUND", "detail": "nope"})
        assert exc.value.code == ErrorCode.PATTERN_NOT_FOUND

    def test_unknown_error_code_maps_to_fl_error(self):
        with pytest.raises(BridgeError) as exc:
            unwrap({"ok": False, "error": "WEIRD", "detail": "nope"})
        assert exc.value.code == ErrorCode.FL_ERROR
