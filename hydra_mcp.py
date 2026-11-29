"""Hydra MCP server: connect your own agent app to a running Hydra (audit section 7, mode B).

Claude Code, Claude Desktop or any MCP client launches this file over stdio.
Each tool call opens the running agent's dashboard WebSocket as a local
non-browser client (the per-process token file proves the same file access
the owner has), reads what it needs, and closes. Your agent app does the
reasoning on its own plan; Hydra stores no provider key for this path.

READ-ONLY AND RESEARCH ONLY. No tool places, cancels or modifies an order,
starts or stops an engine, or writes a setting: the tool table below is the
whole surface, and tests/test_mcp.py greps this file for order verbs, as the
S3 and heartbeat surfaces are guarded. "The LLM may veto or exit, never
open" and HYDRA_COMPANION_LIVE_EXECUTION default-off are untouched.

    python hydra_mcp.py                 # stdio server (what the client runs)
    python hydra_mcp.py --print-config  # snippets for Claude Code / Desktop

Environment: HYDRA_MCP_WS_URL (default ws://127.0.0.1:8765),
HYDRA_WS_TOKEN_DIR (where the agent wrote its token files).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import hydra_platform

SERVER_NAME = "hydra"
PROTOCOL_VERSION = "2025-06-18"
DEFAULT_URL = "ws://127.0.0.1:8765"
WS_TIMEOUT_S = 10.0
MAX_JOURNAL_ROWS = 50
MAX_DOC_CHARS = 20_000

# Pair fields a summary keeps. Candle arrays and indicator series are left out.
_PAIR_SUMMARY_KEYS = ("price", "regime", "strategy", "signal", "position", "portfolio", "tradable")


class ToolError(Exception):
    """A tool failure the client should see as text, not a protocol error."""


def _log(text: str) -> None:
    # stdout is the protocol channel; everything else goes to stderr.
    print(f"[hydra-mcp] {text}", file=sys.stderr, flush=True)


def _ws_url() -> str:
    return os.environ.get("HYDRA_MCP_WS_URL") or DEFAULT_URL


def _port_of(url: str) -> int:
    tail = url.rsplit(":", 1)[-1].split("/", 1)[0]
    return int(tail) if tail.isdigit() else 8765


def _read_token(port: int) -> str:
    root = Path(os.environ.get("HYDRA_WS_TOKEN_DIR") or hydra_platform.repo_root())
    names = [f"hydra_ws_token_{port}.json"]
    if port == 8765:
        names.append("hydra_ws_token.json")
    for name in names:
        try:
            token = json.loads((root / name).read_text(encoding="utf-8")).get("token")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(token, str) and token:
            return token
    raise ToolError(
        f"No Hydra token file for port {port} under {root}. Is the agent running? "
        "Start it (start_demo, start_hydra, or hydra run) and try again."
    )


def _exchange(request: Optional[dict], want: str) -> dict:
    """Authenticate, optionally send one request, return the first `want` frame."""
    try:
        from websockets.sync.client import connect
    except ImportError as e:  # pragma: no cover - websockets is a requirement
        raise ToolError(f"websockets is not installed ({e})")
    url = _ws_url()
    token = _read_token(_port_of(url))
    try:
        with connect(url, open_timeout=WS_TIMEOUT_S, close_timeout=2) as ws:
            ws.send(json.dumps({"type": "auth", "auth": token}))
            sent = False
            deadline = time.monotonic() + WS_TIMEOUT_S
            while time.monotonic() < deadline:
                raw = ws.recv(timeout=max(0.1, deadline - time.monotonic()))
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("type")
                if kind == "auth_ack":
                    if not msg.get("success"):
                        raise ToolError(f"Hydra refused the connection: {msg.get('error')}")
                    if request is not None and not sent:
                        ws.send(json.dumps({**request, "auth": token}))
                        sent = True
                    continue
                if kind == want:
                    return msg.get("data") if want == "state" else msg
    except ToolError:
        raise
    except TimeoutError:
        raise ToolError(f"Hydra at {url} sent no {want} within {WS_TIMEOUT_S:.0f}s")
    except OSError as e:
        raise ToolError(f"Hydra is not answering at {url} ({type(e).__name__}). Is it running?")
    except Exception as e:
        raise ToolError(f"Hydra connection failed: {type(e).__name__}: {e}")
    raise ToolError(f"Hydra at {url} sent no {want} within {WS_TIMEOUT_S:.0f}s")


def _state() -> dict:
    data = _exchange(None, "state")
    if not isinstance(data, dict):
        raise ToolError("Hydra has not published a tick yet; try again after its first tick.")
    return data


def _mode(state: dict) -> str:
    return "demo" if state.get("demo") else ("paper" if state.get("paper") else "live")


# ─── Tools ────────────────────────────────────────────────────────────────


def tool_status(_args: dict) -> dict:
    s = _state()
    pairs = s.get("pairs") or {}
    return {
        "mode": _mode(s),
        "tick": s.get("tick"),
        "timestamp": s.get("timestamp"),
        "balance_usd": s.get("balance_usd"),
        "portfolio_drawdown": s.get("portfolio_drawdown"),
        "pairs": {p: {k: (d or {}).get(k) for k in _PAIR_SUMMARY_KEYS} for p, d in pairs.items()},
        "journal_stats": s.get("journal_stats"),
    }


def tool_pair(args: dict) -> dict:
    pair = args.get("pair")
    if not isinstance(pair, str) or "/" not in pair:
        raise ToolError("pair is required, e.g. BTC/USD")
    pairs = _state().get("pairs") or {}
    key = next((p for p in pairs if p.upper() == pair.upper()), None)
    if key is None:
        raise ToolError(f"{pair} is not running. Running: {', '.join(sorted(pairs)) or 'none'}")
    data = dict(pairs[key])
    candles = data.pop("candles", None)
    if isinstance(candles, list):
        data["recent_candles"] = candles[-24:]
    return {"pair": key, **data}


def tool_journal(args: dict) -> dict:
    try:
        limit = int(args.get("limit", 20))
    except (TypeError, ValueError):
        raise ToolError("limit must be a number")
    limit = max(1, min(MAX_JOURNAL_ROWS, limit))
    rows = _state().get("order_journal") or []
    return {"rows": rows[-limit:], "shown": min(limit, len(rows))}


def tool_research_status(_args: dict) -> dict:
    s = _state()
    out = {}
    for pair, d in (s.get("pairs") or {}).items():
        qi = (d or {}).get("quant_indicators") or {}
        out[pair] = {
            "strategy_gate": (d or {}).get("strategy_gate"),
            "heartbeat": qi.get("heartbeat"),
            "s3": (d or {}).get("s3") or qi.get("s3"),
        }
    return {
        "note": "Research surfaces are shadow and display only; none of them trades.",
        "pairs": out,
    }


def tool_trade_plan(_args: dict) -> dict:
    path = hydra_platform.repo_root() / "docs" / "TRADE_PLAN.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise ToolError("docs/TRADE_PLAN.md is missing from this checkout")
    return {"path": str(path), "truncated": len(text) > MAX_DOC_CHARS, "text": text[:MAX_DOC_CHARS]}


def tool_dataset_coverage(_args: dict) -> dict:
    ack = _exchange({"type": "research_dataset_coverage"}, "research_dataset_coverage_ack")
    if not ack.get("success"):
        raise ToolError(ack.get("error") or "coverage unavailable")
    return {"rows": ack.get("data") or []}


TOOLS: Dict[str, Dict[str, Any]] = {
    "hydra_status": {
        "fn": tool_status,
        "description": "Mode (demo/paper/live), balance, portfolio drawdown and breaker, and per-pair price, regime, strategy, signal, position and equity.",
        "schema": {"type": "object", "properties": {}},
    },
    "hydra_pair": {
        "fn": tool_pair,
        "description": "Full state for one running pair: indicators, signal reason, position, the last 24 candles.",
        "schema": {
            "type": "object",
            "properties": {"pair": {"type": "string", "description": "e.g. BTC/USD"}},
            "required": ["pair"],
        },
    },
    "hydra_journal": {
        "fn": tool_journal,
        "description": f"The most recent order-journal rows (up to {MAX_JOURNAL_ROWS}).",
        "schema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_JOURNAL_ROWS}},
        },
    },
    "hydra_research_status": {
        "fn": tool_research_status,
        "description": "Per pair: the strategy gate verdict, heartbeat P(up) and S3 shadow status. Display only.",
        "schema": {"type": "object", "properties": {}},
    },
    "hydra_trade_plan": {
        "fn": tool_trade_plan,
        "description": "docs/TRADE_PLAN.md: the plan each pair trades and the evidence behind each rule.",
        "schema": {"type": "object", "properties": {}},
    },
    "hydra_dataset_coverage": {
        "fn": tool_dataset_coverage,
        "description": "What the local OHLC history store holds per pair and bar size.",
        "schema": {"type": "object", "properties": {}},
    },
}


# ─── JSON-RPC over stdio ──────────────────────────────────────────────────


def _result(req_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle(message: Any, call: Optional[Callable[[str, dict], dict]] = None) -> Optional[dict]:
    """One JSON-RPC message in, one response out (None for notifications)."""
    if not isinstance(message, dict):
        return _error(None, -32600, "invalid request")
    method = message.get("method")
    req_id = message.get("id")
    is_notification = "id" not in message
    if method == "initialize":
        params = message.get("params") or {}
        version = params.get("protocolVersion") or PROTOCOL_VERSION
        from hydra_backtest import HYDRA_VERSION

        return _result(
            req_id,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": HYDRA_VERSION},
                "instructions": (
                    "Read-only view of a running Hydra agent. No tool trades, "
                    "cancels orders or changes settings."
                ),
            },
        )
    if is_notification:
        return None
    if method == "ping":
        return _result(req_id, {})
    if method == "tools/list":
        return _result(
            req_id,
            {
                "tools": [
                    {"name": name, "description": t["description"], "inputSchema": t["schema"]}
                    for name, t in TOOLS.items()
                ]
            },
        )
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name not in TOOLS:
            return _error(req_id, -32602, f"unknown tool: {name}")
        if not isinstance(args, dict):
            return _error(req_id, -32602, "arguments must be an object")
        try:
            out = (call or (lambda n, a: TOOLS[n]["fn"](a)))(name, args)
            text, is_error = json.dumps(out, default=str), False
        except ToolError as e:
            text, is_error = str(e), True
        return _result(req_id, {"content": [{"type": "text", "text": text}], "isError": is_error})
    return _error(req_id, -32601, f"method not found: {method}")


def serve(stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    _log(f"serving {len(TOOLS)} read-only tools for {_ws_url()}")
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = _error(None, -32700, "parse error")
        else:
            reply = handle(message)
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()


def config_snippets() -> str:
    script = str(Path(__file__).resolve())
    py = sys.executable
    desktop = {"mcpServers": {SERVER_NAME: {"command": py, "args": [script]}}}
    return (
        "Claude Code:\n"
        f'  claude mcp add {SERVER_NAME} -- "{py}" "{script}"\n\n'
        "Claude Desktop (claude_desktop_config.json):\n"
        + json.dumps(desktop, indent=2)
        + "\n\nThe agent must be running on this machine. Tools are read-only.\n"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python hydra_mcp.py", description=__doc__.split("\n")[0])
    parser.add_argument("--print-config", action="store_true", help="print client config snippets")
    args = parser.parse_args(argv)
    if args.print_config:
        sys.stdout.write(config_snippets())
        return 0
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
