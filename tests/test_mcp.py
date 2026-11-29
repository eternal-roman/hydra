"""hydra_mcp.py: read-only MCP server for an external agent (audit section 7, mode B).

- Structural guard: the module has no order, engine-control or settings
  verbs, and the only frames it sends are `auth` and the coverage read.
- JSON-RPC: initialize, tools/list, tools/call (success and tool error),
  notifications, unknown methods.
- A real round trip through a running DashboardBroadcaster: the token file,
  the non-browser auth handshake and the state frame.
"""

import io
import json
import re
import socket
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hydra_mcp  # noqa: E402

SRC = (ROOT / "hydra_mcp.py").read_text(encoding="utf-8")


def test_no_order_or_control_path():
    forbidden = re.compile(
        r"_place_order|add_order|execute_signal|order_buy|order_sell|KrakenCLI|kraken_cli"
        r"|ExecutionStream|subprocess|start_agent|stop_agent|save_keys|change_password"
        r"|add_user|confirm_setup|companion\.|cancel_|\.buy\(|\.sell\("
    )
    assert forbidden.findall(SRC) == []


def test_only_auth_and_coverage_frames_are_sent():
    sent = set(re.findall(r'\{\*?\*?[^{}]*?"type":\s*"([a-z_.]+)"', SRC))
    sent -= {"object", "integer", "string", "text"}
    assert sent == {"auth", "research_dataset_coverage"}, sent


def test_initialize_and_list():
    init = hydra_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "hydra"
    assert "tools" in init["result"]["capabilities"]
    names = {
        t["name"] for t in hydra_mcp.handle({"id": 2, "method": "tools/list"})["result"]["tools"]
    }
    assert names == set(hydra_mcp.TOOLS)
    assert all(n.startswith("hydra_") for n in names)
    assert hydra_mcp.handle({"method": "notifications/initialized"}) is None
    assert hydra_mcp.handle({"id": 3, "method": "nope"})["error"]["code"] == -32601
    assert hydra_mcp.handle({"id": 4, "method": "ping"})["result"] == {}


def test_tool_errors_are_results_not_protocol_errors():
    def boom(name, args):
        raise hydra_mcp.ToolError("agent not running")

    r = hydra_mcp.handle(
        {"id": 5, "method": "tools/call", "params": {"name": "hydra_status"}}, call=boom
    )
    assert r["result"]["isError"] is True
    assert "agent not running" in r["result"]["content"][0]["text"]
    bad = hydra_mcp.handle({"id": 6, "method": "tools/call", "params": {"name": "place_order"}})
    assert bad["error"]["code"] == -32602


def test_serve_speaks_line_delimited_json():
    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        + "\nnot json\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
    )
    out = io.StringIO()
    hydra_mcp.serve(stdin, out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert replies[0] == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert replies[1]["error"]["code"] == -32700
    assert len(replies) == 2


def test_missing_token_says_start_the_agent(monkeypatch, tmp_path):
    monkeypatch.setenv("HYDRA_WS_TOKEN_DIR", str(tmp_path))
    with pytest.raises(hydra_mcp.ToolError, match="Is the agent running"):
        hydra_mcp._read_token(8765)


def test_trade_plan_reads_the_doc():
    out = hydra_mcp.tool_trade_plan({})
    assert "text" in out and out["text"]


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_round_trip_through_a_running_broadcaster(monkeypatch, tmp_path):
    from hydra_ws_server import DashboardBroadcaster

    monkeypatch.setenv("HYDRA_WS_TOKEN_DIR", str(tmp_path))
    port = _free_port()
    b = DashboardBroadcaster(host="127.0.0.1", port=port, host_mode="demo")
    b.latest_state = {
        "tick": 7,
        "demo": True,
        "pairs": {
            "BTC/USD": {
                "price": 75000.0,
                "regime": "RANGING",
                "strategy": "MEAN_REVERSION",
                "signal": {"action": "HOLD", "confidence": 0.5},
                "candles": [{"c": i} for i in range(100)],
            }
        },
        "order_journal": [{"pair": "BTC/USD", "n": i} for i in range(30)],
    }
    b.register_handler(
        "research_dataset_coverage", lambda p: {"success": True, "data": [{"pair": "BTC/USD"}]}
    )
    b.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.05)
        monkeypatch.setenv("HYDRA_MCP_WS_URL", f"ws://127.0.0.1:{port}")
        status = hydra_mcp.tool_status({})
        assert status["mode"] == "demo" and status["tick"] == 7
        assert status["pairs"]["BTC/USD"]["regime"] == "RANGING"
        assert "candles" not in status["pairs"]["BTC/USD"]
        pair = hydra_mcp.tool_pair({"pair": "btc/usd"})
        assert len(pair["recent_candles"]) == 24 and "candles" not in pair
        assert len(hydra_mcp.tool_journal({"limit": 5})["rows"]) == 5
        assert hydra_mcp.tool_dataset_coverage({})["rows"] == [{"pair": "BTC/USD"}]
        with pytest.raises(hydra_mcp.ToolError, match="not running"):
            hydra_mcp.tool_pair({"pair": "DOGE/USD"})
    finally:
        b.stop()


def test_print_config_names_this_script(capsys):
    assert hydra_mcp.main(["--print-config"]) == 0
    out = capsys.readouterr().out
    assert "claude mcp add hydra" in out and "hydra_mcp.py" in out
    assert json.loads(out.split("claude_desktop_config.json):\n")[1].split("\n\n")[0])
