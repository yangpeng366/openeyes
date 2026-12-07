import importlib.util
import io
import json
import re
import subprocess
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "examples" / "mcp-stdio-probe.py"


def _probe_module():
    spec = importlib.util.spec_from_file_location("mcp_stdio_probe", PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_probe() -> dict:
    """Run the probe end-to-end and return its stdout receipt."""
    result = subprocess.run(
        [sys.executable, "examples/mcp-stdio-probe.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    return json.loads(result.stdout)


READY_RECEIPT_KEYS = {"ready", "protocol", "tool_count", "tool_names", "tool_calls"}

# The ordered name list is part of the receipt contract, not a by-product of the
# count: a host that zips names with per-tool receipts, or branches on the
# position of a tool, breaks on a rename or a reorder while ``tool_count`` stays
# put. Pinned as a literal so adding, renaming, dropping or reordering a tool is
# a deliberate edit here, next to the readiness gate it feeds.
READY_TOOL_NAMES = [
    "list_windows",
    "capture_window",
    "detect_elements",
    "click",
    "grid",
    "hotkey",
    "type_text",
    "browser_launch",
    "browser_tabs",
    "browser_scan",
    "browser_click",
    "browser_type",
    "browser_exec",
    "browser_shot",
    "resolve_elements",
    "vision_detect",
    "app_ensure",
    "click_by_id",
    "act_and_verify",
    "native_surfaces",
    "anchor_probe",
    "anchor_wait",
    "scene_describe",
    "record_replay",
]

TOOL_CALL_KEYS = {
    "browser_type": {"sent", "dry_run", "would_send_chars"},
    "browser_shot": {"captured", "dry_run", "path"},
    "browser_exec": {"executed", "dry_run", "would_execute"},
}


def test_mcp_stdio_probe_passes():
    payload = _run_probe()
    assert payload["ready"] is True
    assert payload["tool_count"] == len(READY_TOOL_NAMES)
    assert payload["protocol"] == "stdio"
    assert payload["tool_names"] == READY_TOOL_NAMES

    type_call = payload["tool_calls"]["browser_type"]
    assert type_call == {
        "sent": False,
        "dry_run": True,
        "would_send_chars": len("acceptance"),
    }

    shot_call = payload["tool_calls"]["browser_shot"]
    assert shot_call == {
        "captured": False,
        "dry_run": True,
        "path": "shots/stdio-acceptance.png",
    }

    exec_call = payload["tool_calls"]["browser_exec"]
    assert exec_call == {
        "executed": False,
        "dry_run": True,
        "would_execute": True,
    }


def test_ready_receipt_key_set_is_pinned():
    """The success receipt's shape is a contract, not a superset.

    A downstream consumer reads ``tool_calls[<verb>]`` by name; a key added
    here (or a verb quietly renamed) changes that contract silently because
    nothing else notices. The full key set is pinned at all three levels - the
    receipt, the verb table, and each verb's fields - so an addition has to be
    a deliberate edit to this test. ``roi`` stays absent for the same reason
    ``_starved_receipt`` keeps it absent: this probe issues no anchor call.

    The two scalar fields are pinned by value too: ``protocol`` is what a host
    branches on to pick a transport, and ``tool_names`` is ordered, so a rename
    or a reorder would leave both the key set and the count untouched.
    """
    payload = _run_probe()

    assert set(payload) == READY_RECEIPT_KEYS
    assert payload["protocol"] == "stdio"
    assert payload["tool_names"] == READY_TOOL_NAMES
    assert payload["tool_count"] == len(READY_TOOL_NAMES)
    assert set(payload["tool_calls"]) == set(TOOL_CALL_KEYS)
    for verb, keys in TOOL_CALL_KEYS.items():
        assert set(payload["tool_calls"][verb]) == keys, verb
    assert "roi" not in json.dumps(payload)
    assert "error" not in payload


def test_starved_receipt_names_the_verbs_that_never_answered():
    """A stall says which requests starved, and counts against what was sent.

    The receipt used to read ``no reply to request id(s) [3, 4] within 15s
    (2/4 replies received)``: a caller had to map ids back to verbs, and the
    denominator said 4 while five requests were written. Both are pinned here
    on the receipt builder, so the diagnostic survives without a stalled
    server.
    """
    module = _probe_module()
    answered = [{"jsonrpc": "2.0", "id": 1, "result": {}},
                {"jsonrpc": "2.0", "id": 2, "result": {"tools": []}}]

    receipt = module._starved_receipt(answered, budget=15.0, stderr="")

    assert receipt["ready"] is False
    assert receipt["error_type"] == "TimeoutError"
    assert receipt["missing"] == [3, 4, 5]
    assert receipt["error"] == (
        "no reply to browser_type (id 3), browser_shot (id 4), "
        "browser_exec (id 5) within 15s (2/5 replies received)"
    )


def test_starved_receipt_is_empty_of_verbs_when_nothing_replied():
    """Nothing received names no verb, but still reports 0 of the real total."""
    module = _probe_module()

    receipt = module._starved_receipt([], budget=15.0, stderr="boom")

    assert receipt["missing"] == [1, 2, 3, 4, 5]
    assert "replies received" in receipt["error"]
    assert receipt["error"].endswith("(0/5 replies received)")
    assert receipt["stderr"] == "boom"


def test_starved_receipt_carries_no_roi_clause():
    """A window-free stdio probe owes no ``roi`` clause, and must not fake one.

    ``anchor_wait`` with ``roi_pad`` but no captured frame reports ``roi: null``
    because the roll-up is built from the deciding frame, and this probe issues
    no anchor call at all. A report consumer that greps for ``roi`` must
    therefore be told the field is absent by design, not silently handed a
    placeholder: the receipt key set is pinned here so adding ``"roi": None``
    to look complete fails loudly and sends the reader to the module docstring.
    """
    module = _probe_module()

    receipt = module._starved_receipt([], budget=15.0, stderr="")

    assert set(receipt) == {"ready", "error", "error_type", "missing", "stderr"}
    assert "roi" not in json.dumps(receipt)


def test_except_receipt_falls_back_to_class_name_when_str_is_empty(monkeypatch, capsys):
    """The failure path always reports something, exits 2, and carries no ``roi``.

    ``str(OSError())`` is empty, so ``{"error": str(exc)}`` used to hand a
    reader a blank string exactly when the probe had failed - the one moment
    the field matters. The receipt now falls back to the class name, keeps a
    non-empty message when the exception has one, exits 2 in both cases, and
    stays free of the ``roi`` clause this window-free probe never produces.
    """
    module = _probe_module()

    class _Stdin:
        def __init__(self, exc):
            self.exc = exc
            self.payload = ""

        def write(self, text):
            raise self.exc

        def flush(self):
            pass

    class _Process:
        """Just enough of ``subprocess.Popen`` to reach the except branch."""

        def __init__(self, stdin):
            self.stdin = stdin
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")
            self.returncode = 0

        def poll(self):
            return self.returncode

        def terminate(self):  # pragma: no cover - poll() reports it stopped
            self.returncode = -15

        def wait(self, timeout=None):
            return self.returncode

    def _fail_with(exc):
        monkeypatch.setattr(
            module,
            "subprocess",
            types.SimpleNamespace(
                Popen=lambda *args, **kwargs: _Process(_Stdin(exc)),
                TimeoutExpired=subprocess.TimeoutExpired,
                PIPE=subprocess.PIPE,
            ),
        )
        code = module.main()
        return code, json.loads(capsys.readouterr().out)

    code, receipt = _fail_with(OSError())

    assert code == 2
    assert receipt["ready"] is False
    assert receipt["error"] == "OSError"
    assert receipt["error_type"] == "OSError"
    assert set(receipt) == {"ready", "error", "error_type", "stderr"}
    assert "roi" not in json.dumps(receipt)

    # A message that exists is not replaced by the class name.
    code, receipt = _fail_with(OSError("broken pipe"))

    assert code == 2
    assert receipt["error"] == "broken pipe"
    assert receipt["error_type"] == "OSError"
    assert "roi" not in json.dumps(receipt)


def test_docstring_points_at_tests_that_exist():
    """The scope note names tests that really exist.

    The docstring explains where the ``roi`` clause is produced instead; those
    pointers are the only thing standing between a reader and re-adding the
    clause here, so a renamed or deleted test must break this one.
    """
    module = _probe_module()
    named = set(re.findall(r"test_[a-z0-9_]+", module.__doc__ or ""))

    assert named, "docstring should name the tests that pin the roi clause"
    defined = set()
    for path in (ROOT / "tests").rglob("test_*.py"):
        defined.update(re.findall(
            r"^def (test_[a-z0-9_]+)",
            path.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        ))
    assert named <= defined, f"docstring names missing tests: {sorted(named - defined)}"


def test_probe_request_ids_cover_every_expected_verb():
    """The receipt's id table is exactly the ids the probe writes into the pipe."""
    module = _probe_module()

    assert module.EXPECTED_REQUESTS == {
        1: "initialize",
        2: "tools/list",
        3: "browser_type",
        4: "browser_shot",
        5: "browser_exec",
    }
    written = sorted(int(match) for match in re.findall(
        r"_request\(\s*(\d+),", PROBE.read_text(encoding="utf-8")))
    assert written == sorted(module.EXPECTED_REQUESTS)
