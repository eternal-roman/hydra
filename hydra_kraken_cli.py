"""Hydra Kraken CLI Wrapper."""

import json
import math
import os
import re
import shlex
import subprocess
import threading
import time
from typing import Optional

WSL_DISTRO = os.environ.get("HYDRA_WSL_DISTRO", "Ubuntu")
# Process-wide floor between authenticated REST invocations (CLAUDE 2s invariant).
# Agent also sleeps at call sites; this is the hard gate for concurrent callers
# (companion ladder, multi-thread). Public market data may share the same path —
# 2s is still correct under Kraken throttle policy.
#
# Upstream confirms this floor is load-bearing and cannot be delegated:
# kraken-cli AGENTS.md states "The CLI does not pre-throttle or retry
# rate-limited requests" — the server enforces limits and the CLI surfaces the
# rejection immediately. Hydra is the only throttle in the chain.
KRAKEN_REST_FLOOR_S = 2.0

# The kraken-cli release Hydra is tested against (schema notes in the
# KrakenCLI docstring). `preflight` warns, never refuses, on another version:
# refusing would stop exits on a host that upgraded the CLI.
KRAKEN_CLI_PINNED = "0.4.1"

# ── kraken-cli error envelope (upstream AGENTS.md) ──────────────────────────
# Every failure returns {"error": "<category>", "message": "<human text>"}
# with optional "suggestion" / "docs_url" / "retryable". NOTE: `error` is a
# CATEGORY SLUG, not a sentence — upstream CONTEXT.md is explicit: "Route
# handling decisions based on the `error` field rather than message text."
# Hydra historically wrote its own human strings into the same `error` key,
# which collides with the slug namespace; `_normalize_error` keeps `error`
# byte-compatible for existing callers while adding unambiguous
# `error_category` / `error_message` / `retryable` fields alongside it.
CLI_ERROR_RETRYABLE = {
    "api": False,
    "auth": False,
    "config": False,
    "io": False,
    "network": True,
    "parse": False,
    "rate_limit": True,
    "validation": False,
    "websocket": True,
}

# Hydra-local transport failures (the CLI never ran, or its output was
# unusable). Kept distinct from the upstream categories so callers can tell
# "Kraken rejected this" from "the WSL bridge is dark".
_TRANSPORT_RETRYABLE = {
    "transport_timeout": True,
    "transport_empty": True,
    "transport_exit": False,
    "transport_parse": False,
    "transport_spawn": True,
}

# Read-only commands that are safe to retry on a retryable failure. Order
# placement, cancellation and paper trades are deliberately EXCLUDED: a retry
# after an ambiguous timeout can double-place, and no idempotency key on the
# spot order path protects against it.
_RETRY_SAFE_HEADS = frozenset(
    {
        "status",
        "ticker",
        "ohlc",
        "orderbook",
        "trades",
        "spreads",
        "assets",
        "pairs",
        "balance",
        "extended-balance",
        "open-orders",
        "closed-orders",
        "trades-history",
        "query-orders",
        "volume",
        "ledgers",
        "server-time",
        "futures",
    }
)

import hydra_platform
from hydra_pair_registry import (
    ASSET_ALIASES as _REGISTRY_ASSET_ALIASES,
    STAKED_SUFFIXES as _REGISTRY_STAKED_SUFFIXES,
    PairRegistry,
    default_registry,
    normalize_asset as _registry_normalize_asset,
)

# ═══════════════════════════════════════════════════════════════
# KRAKEN CLI WRAPPER (WSL on Windows, PATH on Linux and macOS)
# ═══════════════════════════════════════════════════════════════


def _normalize_error(payload: dict) -> dict:
    """Annotate a kraken-cli error envelope with unambiguous fields.

    Adds (never replaces) `error_category`, `error_message` and `retryable`.
    The original `error` key is left byte-identical so the many existing
    `if "error" in result` / `result["error"]` call sites keep working.

    Upstream sends `{"error": "<category>", "message": "..."}`. Hydra's own
    transport failures use an `error_category` of `transport_*`.
    """
    if not isinstance(payload, dict) or "error" not in payload:
        return payload
    raw = payload.get("error")
    category = raw if isinstance(raw, str) and raw in CLI_ERROR_RETRYABLE else None
    if category is not None:
        payload.setdefault("error_category", category)
        payload.setdefault("error_message", payload.get("message") or category)
        # Upstream may state `retryable` explicitly; its value wins over the
        # category default so a future CLI can override per-error.
        if "retryable" not in payload:
            payload["retryable"] = CLI_ERROR_RETRYABLE[category]
    else:
        payload.setdefault("error_category", "unknown")
        payload.setdefault("error_message", str(raw))
        payload.setdefault("retryable", False)
    return payload


def describe_error(payload: dict) -> str:
    """Render a CLI error for logs/journal as '<category>: <message>'.

    Prevents the "PLACEMENT_FAILED: validation" class of log line, where the
    bare category slug was printed and the actionable message discarded.
    """
    if not isinstance(payload, dict) or "error" not in payload:
        return ""
    cat = payload.get("error_category") or payload.get("error")
    msg = payload.get("error_message") or payload.get("message") or ""
    out = f"{cat}: {msg}" if msg and msg != cat else str(cat)
    sugg = payload.get("suggestion")
    if sugg:
        out += f" ({sugg})"
    return out


def _balance_error_blob(payload: dict) -> str:
    """Lowercased error text. Empty when `payload` is not an error envelope."""
    if not isinstance(payload, dict) or "error" not in payload:
        return ""
    parts = (
        payload.get("error_category"),
        payload.get("error"),
        payload.get("error_message"),
        payload.get("message"),
    )
    return " ".join(str(part) for part in parts if part).lower()


def balance_failure_notice(payload: dict) -> str:
    """One sentence for the account panel. No key material, no raw dict."""
    blob = _balance_error_blob(payload)
    if "lockout" in blob:
        return (
            "Kraken locked the key for a short time after a rejected sign-in. "
            "Hydra will read the account again when the lockout ends."
        )
    if "auth" in blob or "invalid key" in blob or "authentication" in blob:
        return (
            "Kraken rejected the API key. Account balances stay empty until that key is accepted."
        )
    detail = describe_error(payload)
    if detail:
        return f"Kraken account read failed ({detail})."
    return "Kraken account read failed."


def balance_retry_delay_s(payload: dict) -> float:
    """Seconds to wait before another account read.

    A rejected key and a lockout wait 15 minutes. A closer retry is what
    extended the last lockout. Other failures wait less.
    """
    blob = _balance_error_blob(payload)
    if "lockout" in blob or "auth" in blob or "invalid key" in blob or "authentication" in blob:
        return 15 * 60
    if isinstance(payload, dict) and payload.get("retryable") is True:
        return 60.0
    return 5 * 60


class KrakenCLI:
    """Wraps kraken-cli v0.4.1.

    Windows runs it inside WSL (``HYDRA_WSL_DISTRO``, default Ubuntu).
    Linux and macOS run ``kraken`` from PATH and never call ``wsl``.

    Contract alignment carried forward from the v0.3.2 pin:
      - `paper buy|sell` take VOLUME positionally, not via `--volume`.
      - errors are category slugs with a `retryable` hint (see
        `_normalize_error`), not human sentences.
      - the CLI does not pre-throttle or retry; Hydra owns the 2s floor.

    Re-verified 2026-08-07 against the installed v0.4.1 (`kraken --help`
    per subcommand). Every flag Hydra passes still exists:
      - `order buy|sell PAIR VOLUME --type limit --price P --oflags post
        --userref N [--validate] --yes` — all present, unchanged.
      - `order cancel TXID --yes` — present.
      - `pairs --pair`, `ticker PAIRS...`, `ohlc PAIR --interval --since`,
        `balance`, `extended-balance`, `trades-history --start --end`,
        `volume --pair`, `query-orders TXIDS... --userref --trades` —
        all present.
      - `--asset-class` is canonical (`--aclass` is a hidden alias);
        Hydra never passed `--aclass`.
      - `ticker` emits named fields per pair (`last_price`, `bid_price`,
        `ask_price`, `high_24h`, ...), not the legacy `c`/`b`/`a` arrays;
        `ticker()` flattens both (re-verified 2026-09-27).
      - `kraken futures tickers` is still the read-only public endpoint
        Hydra reads, still emitting `fundingRate` (absolute,
        USD/contract/period), converted to relative bps by
        `_absolute_to_relative_bps` in `hydra_derivatives_stream.py`.

    v0.4.1 ADDS surface Hydra deliberately does not use: `order amend`
    (in-place, preserves queue priority), `order batch`/`cancel-batch`,
    `--cl-ord-id`, `--reduce-only`, `--timeinforce`, `--stptype`,
    `--deadline`, and the `workspace`/`session`/`tape`/`lab`/`record`/
    `replay`/`mcp`/`streamd` command families. Adopting any of them is a
    deliberate change, not a drift fix.

    Schema drift is handled defensively rather than assumed away:
    `load_pair_constants` refuses to overlay the registry when a constant
    is missing, and `balance()` skips unparseable entries. Both log loudly
    — a renamed key must never silently become a wrong number.

    Pair metadata (precision, ordermin, costmin, alias resolution) is
    delegated to `hydra_pair_registry.PairRegistry`. The class-level
    `registry` attribute is the shared registry instance; live agent
    boot calls `KrakenCLI.apply_pair_constants(load_pair_constants(...))`
    to overlay authoritative metadata from `kraken pairs`.
    """

    # Single source of truth for pair metadata. Class-level so the
    # static-method API (_resolve_pair, _format_price, ...) can delegate
    # without threading an instance through every callsite. Tests that
    # need isolation can call `set_registry(default_registry())` to
    # reset between cases.
    registry: PairRegistry = default_registry()

    # Global REST spacing (monotonic + lock). Shared across all KrakenCLI uses.
    _rest_lock = threading.Lock()
    _last_rest_mono: float = 0.0

    # Suffixes Kraken uses for non-tradable (staked/bonded/locked/earn) assets.
    # Re-exposed from hydra_pair_registry so external callers
    # (KrakenCLI.STAKED_SUFFIXES) continue to resolve.
    STAKED_SUFFIXES = _REGISTRY_STAKED_SUFFIXES

    # Re-export for external callers that previously read this dict.
    # Prefer `hydra_pair_registry.normalize_asset` for new code.
    ASSET_NORMALIZE = _REGISTRY_ASSET_ALIASES

    # Conservative fallback for any pair not in the registry — preserves
    # the legacy `_format_price` passthrough behavior for unknown pairs.
    PRICE_DECIMALS_DEFAULT = 8

    @classmethod
    def set_registry(cls, registry: PairRegistry) -> None:
        """Replace the class-level registry (test/boot use only)."""
        cls.registry = registry

    @staticmethod
    def _is_staked(asset: str) -> bool:
        """Check if an asset name represents a staked/bonded/locked position."""
        if not asset:
            return False
        return any(asset.endswith(s) for s in _REGISTRY_STAKED_SUFFIXES)

    @staticmethod
    def _normalize_asset(asset: str) -> str:
        """Normalize Kraken asset name to canonical form (e.g. XXBT → BTC).

        Strips staked suffixes (.B/.S/.M/.F) first, then applies
        Z/X-prefix aliases (ZUSD→USD, XXBT→BTC).
        """
        return _registry_normalize_asset(asset)

    # Set by `preflight`; the boot banner and the dashboard state read it.
    detected_version: Optional[str] = None

    @staticmethod
    def _version_output(timeout: float = 5):
        """(exited 0, stdout) for `kraken --version`. Never raises."""
        try:
            if hydra_platform.uses_wsl():
                cmd = [
                    "wsl",
                    "-d",
                    WSL_DISTRO,
                    "--",
                    "bash",
                    "-c",
                    "source ~/.cargo/env && kraken --version 2>/dev/null",
                ]
            else:
                cmd = ["kraken", "--version"]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            # Exit status alone says "installed": a build that prints its
            # version to stderr (discarded under WSL) still counts.
            return result.returncode == 0, (result.stdout or "").strip()
        except Exception:
            return False, ""

    @staticmethod
    def version(timeout: float = 5) -> str:
        """Return the installed kraken-cli version, or 'unknown' on failure."""
        _ran, out = KrakenCLI._version_output(timeout=timeout)
        parts = out.split()
        if len(parts) >= 2:
            return parts[1]
        return "unknown"

    @classmethod
    def preflight(cls, attempts: int = 2, timeout: float = 10.0) -> dict:
        """Is kraken-cli reachable? No network, no credentials (M7, v2.36.0).

        Paper and live used to boot without the CLI and grind through about
        50 s of failing calls before an empty loop. The agent calls this
        before binding anything and exits with `message` when `ok` is False.
        Retried once so a cold WSL start does not read as missing.
        Returns ok, version, pinned, matches_pin, message.
        """
        ran, out = False, ""
        for i in range(max(1, int(attempts))):
            ran, out = cls._version_output(timeout=timeout)
            if ran:
                break
            if i + 1 < attempts:
                time.sleep(2)
        # Refuse only when the binary is missing or fails. A CLI that runs
        # but prints a format this parser does not know must not keep the
        # production watchdog restarting with no trading and no exits.
        ok = ran
        m = re.search(r"\d+\.\d+\.\d+", out)
        clean = m.group(0) if m else ("unparsed" if ok else "")
        cls.detected_version = clean if ok else None
        if ok:
            message = f"kraken-cli v{clean}"
            if clean != KRAKEN_CLI_PINNED:
                message += (
                    f" is installed; Hydra is tested against v{KRAKEN_CLI_PINNED}. "
                    "Check `--validate` schema errors against the KrakenCLI docstring first."
                )
        elif hydra_platform.uses_wsl():
            message = (
                f"kraken-cli was not found in WSL distro '{WSL_DISTRO}'. Install "
                f"kraken-cli v{KRAKEN_CLI_PINNED} there (or set HYDRA_WSL_DISTRO to the "
                "distro that has it), or run with --demo: no exchange, no keys, no WSL."
            )
        else:
            message = (
                f"kraken-cli was not found on PATH. Install kraken-cli v{KRAKEN_CLI_PINNED}, "
                "or run with --demo: no exchange, no keys."
            )
        return {
            "ok": ok,
            "version": clean if ok else None,
            "pinned": KRAKEN_CLI_PINNED,
            "matches_pin": ok and clean == KRAKEN_CLI_PINNED,
            "message": message,
        }

    @classmethod
    def _throttle_rest(cls) -> None:
        """Enforce ≥KRAKEN_REST_FLOOR_S between any KrakenCLI._run calls."""
        with cls._rest_lock:
            now = time.monotonic()
            wait = KRAKEN_REST_FLOOR_S - (now - cls._last_rest_mono)
            if wait > 0:
                time.sleep(wait)
            cls._last_rest_mono = time.monotonic()

    @classmethod
    def forward_credentials(cls, cmd_str: str) -> tuple:
        """Return (cmd_str, env) with Kraken credentials kept out of argv.

        Credentials are handed to the child process through its ENVIRONMENT
        (forwarded into the distro via WSLENV), never interpolated into the
        bash -c string. The old `export KRAKEN_API_SECRET=...` form put the
        live trading secret in the `wsl` process argv, where any local user
        could read it out of `ps` / procfs. shlex.quote stopped injection but
        never disclosure. Set HYDRA_CLI_LEGACY_SECRET_EXPORT=1 to revert if a
        WSLENV-less environment cannot forward the variables.

        Shared by the REST wrapper (`_build_invocation`) and by the long-lived
        WebSocket stream subprocesses (`hydra_streams.BaseStream.start`).
        v2.15.0 hardened only the REST path; the five stream subprocesses kept
        the legacy export form and hold their argv for the WHOLE session, so
        they were the longer disclosure window of the two.
        """
        env = os.environ.copy()
        api_key = os.environ.get("KRAKEN_API_KEY")
        api_secret = os.environ.get("KRAKEN_API_SECRET")
        if not (api_key and api_secret):
            return cmd_str, env

        if os.environ.get("HYDRA_CLI_LEGACY_SECRET_EXPORT") == "1":
            cmd_str = (
                f"export KRAKEN_API_KEY={shlex.quote(api_key)}"
                f" && export KRAKEN_API_SECRET={shlex.quote(api_secret)}"
                f" && {cmd_str}"
            )
            return cmd_str, env

        # WSLENV is a colon-separated list of variable NAMES to forward
        # across the Windows→WSL boundary. The values stay in the
        # environment block, out of argv.
        parts = [p for p in env.get("WSLENV", "").split(":") if p]
        for n in ("KRAKEN_API_KEY", "KRAKEN_API_SECRET"):
            if n not in parts:
                parts.append(n)
        env["WSLENV"] = ":".join(parts)
        return cmd_str, env

    @classmethod
    def _native_argv(cls, shell_body: str) -> tuple:
        """(argv, env) for a kraken shell body on Linux or macOS.

        ``kraken`` is taken from PATH. ``source ~/.cargo/env`` is a WSL
        install detail and is not required. Credentials stay in the
        child environment and are never placed on argv.
        """
        body = shell_body.strip()
        prefix = "source ~/.cargo/env && "
        if body.startswith(prefix):
            body = body[len(prefix) :].strip()
        if body.startswith("exec "):
            body = body[5:].strip()
        body = body.replace("2>/dev/null", "").strip()
        env = os.environ.copy()
        if any(tok in body for tok in ("&&", ";", "|", ">", "<")):
            return ["bash", "-c", body], env
        return shlex.split(body), env

    @classmethod
    def wrap_shell(cls, shell_body: str) -> tuple:
        """(argv, env) for a long-lived or one-shot kraken shell body.

        Windows: ``wsl -d $HYDRA_WSL_DISTRO -- bash -c ...`` with
        credentials forwarded via ``WSLENV`` (see ``forward_credentials``).
        Linux and macOS: ``kraken`` on PATH, no WSL.
        """
        if hydra_platform.uses_wsl():
            cmd_str, env = cls.forward_credentials(shell_body)
            return ["wsl", "-d", WSL_DISTRO, "--", "bash", "-c", cmd_str], env
        return cls._native_argv(shell_body)

    @classmethod
    def _build_invocation(cls, args: list) -> tuple:
        """Return (argv, env) for a kraken CLI call.

        Every arg is passed through `shlex.quote` before being joined
        into the bash -c string on Windows — internal callers use typed
        numerics and known-good pair names today, but the companion/dashboard
        surface is growing and a single unescaped caller would grant
        RCE in the WSL environment. v2.15.0 hardens the boundary.
        Linux and macOS pass the same args as a direct ``kraken`` argv.

        Credential handling on Windows lives in `forward_credentials`.
        Native calls never put secrets on argv.
        """
        if not hydra_platform.uses_wsl():
            return ["kraken", *[str(a) for a in args], "-o", "json"], os.environ.copy()
        quoted = " ".join(shlex.quote(str(a)) for a in args)
        cmd_str, env = cls.forward_credentials("source ~/.cargo/env")
        cmd_str += f" && kraken {quoted} -o json 2>/dev/null"
        return ["wsl", "-d", WSL_DISTRO, "--", "bash", "-c", cmd_str], env

    @classmethod
    def _run_once(cls, args: list, timeout: int = 20) -> dict:
        """Single CLI invocation. Enforces the REST floor, returns parsed JSON.

        v2.27.6: process-wide 2s REST floor (lock + monotonic) so concurrent
        callers cannot stack under the Kraken throttle.
        """
        cls._throttle_rest()
        cmd, env = cls._build_invocation(args)
        stdout = ""
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
            )
            stdout = result.stdout.strip()
            rc = result.returncode
            if not stdout:
                return _normalize_error(
                    {
                        "error": f"Empty response (exit code {rc})",
                        "error_category": "transport_empty",
                        "error_message": f"kraken CLI produced no stdout (exit code {rc})",
                        "retryable": _TRANSPORT_RETRYABLE["transport_empty"],
                    }
                )
            data = json.loads(stdout)
            if isinstance(data, dict) and "error" in data:
                return _normalize_error(data)
            if rc != 0:
                # Non-zero exit with parseable stdout: surface the failure so
                # callers don't treat partial output as success.
                return _normalize_error(
                    {
                        "error": f"Non-zero exit code {rc}",
                        "error_category": "transport_exit",
                        "error_message": f"kraken CLI exited {rc} with parseable output",
                        "retryable": _TRANSPORT_RETRYABLE["transport_exit"],
                        "partial": data,
                    }
                )
            return data
        except subprocess.TimeoutExpired:
            return _normalize_error(
                {
                    "error": "Command timed out",
                    "error_category": "transport_timeout",
                    "error_message": f"kraken CLI exceeded {timeout}s",
                    "retryable": _TRANSPORT_RETRYABLE["transport_timeout"],
                }
            )
        except json.JSONDecodeError as e:
            return _normalize_error(
                {
                    "error": f"JSON parse error: {e}",
                    "error_category": "transport_parse",
                    "error_message": f"unparseable CLI stdout: {e}",
                    "retryable": _TRANSPORT_RETRYABLE["transport_parse"],
                    "raw": stdout[:200] if stdout else "",
                }
            )
        except Exception as e:
            return _normalize_error(
                {
                    "error": str(e),
                    "error_category": "transport_spawn",
                    "error_message": f"{type(e).__name__}: {e}",
                    "retryable": _TRANSPORT_RETRYABLE["transport_spawn"],
                }
            )

    @classmethod
    def _is_retry_safe(cls, args: list) -> bool:
        """True only for read-only commands (never order/cancel/paper).

        A retry after an ambiguous timeout on a placement call can double-
        place: the first invocation may have reached Kraken even though we
        never saw the response, and the spot order path carries no
        idempotency key that would collapse the duplicate.
        """
        if not args:
            return False
        head = str(args[0])
        if head not in _RETRY_SAFE_HEADS:
            return False
        # `futures` is retry-safe only for its public read subcommands.
        if head == "futures":
            sub = str(args[1]) if len(args) > 1 else ""
            return sub in (
                "instruments",
                "tickers",
                "ticker",
                "orderbook",
                "history",
                "feeschedules",
                "historical-funding-rates",
            )
        return True

    @classmethod
    def _run(cls, args: list, timeout: int = 20, retries: int = None) -> dict:
        """Execute a kraken CLI command and return parsed JSON.

        Retries are attempted ONLY when the command is read-only and the CLI
        reported a retryable failure (`network`, `rate_limit`, or a Hydra
        transport timeout). Upstream AGENTS.md: the CLI never retries on its
        own, so an unretried transient blanks an indicator for a whole tick.
        The 2s REST floor still gates every attempt.
        """
        if retries is None:
            retries = 2 if cls._is_retry_safe(args) else 0
        attempt = 0
        while True:
            data = cls._run_once(args, timeout=timeout)
            if not (isinstance(data, dict) and "error" in data):
                return data
            if attempt >= retries or not data.get("retryable"):
                return data
            attempt += 1
            # _throttle_rest already spaces attempts by KRAKEN_REST_FLOOR_S;
            # add escalating backoff on top for rate_limit/network.
            time.sleep(min(2.0**attempt, 8.0))

    @classmethod
    def _resolve_pair(cls, pair: str) -> str:
        """Resolve to CLI pair format (e.g. SOL/BTC, BTC/USD).

        Unknown pairs are returned unchanged (passthrough), matching
        the pre-v2.19 behavior.
        """
        p = cls.registry.get(pair)
        return p.cli_format if p else pair

    @classmethod
    def _resolve_ws_pair(cls, pair: str) -> str:
        """Resolve to WS v2 pair format (e.g. SOL/BTC, BTC/USD).

        Unknown pairs returned unchanged. With BTC as canonical, WS v2
        format matches CLI format directly for all known pairs.
        """
        p = cls.registry.get(pair)
        return p.ws_format if p else pair

    @classmethod
    def _format_volume(cls, pair: str, volume: float) -> str:
        """Volume floored to the pair's lot decimals (default 8).

        `f"{volume:.8f}"` rounds to nearest, so it could send MORE than
        intended: a SELL clamped to the free balance (reported to 10
        decimals) went out a hair above the holding, was rejected, and the
        identical exit repeated every tick. Flooring never oversells and
        never overspends.
        """
        decimals = 8
        p = cls.registry.get(pair)
        if p is not None:
            try:
                decimals = max(0, min(12, int(p.lot_decimals)))
            except (TypeError, ValueError):
                decimals = 8
        scale = 10**decimals
        # round() first strips float representation noise (0.1 * 1e8 is
        # 9999999.999999998), then floor drops any real excess precision.
        floored = math.floor(round(float(volume) * scale, 6)) / scale
        return f"{floored:.{decimals}f}"

    @classmethod
    def _format_price(cls, pair: str, price: float) -> str:
        """Format a price at the pair's native precision.

        Looks up the pair in the registry, rounds the price to the
        allowed number of decimals, and formats with trailing zeros to
        8dp (Kraken accepts trailing zeros as insignificant but rejects
        meaningful decimals beyond the pair's precision). Unknown pairs
        fall back to PRICE_DECIMALS_DEFAULT (8).
        """
        p = cls.registry.get(pair)
        if p is not None:
            return p.format_price(price)
        rounded = round(float(price), cls.PRICE_DECIMALS_DEFAULT)
        return f"{rounded:.8f}"

    # ─── System Status ───

    @staticmethod
    def system_status() -> dict:
        """Get Kraken system status.

        Returns {"status": "online"|"cancel_only"|"post_only"|"maintenance",
                 "timestamp": "..."} or {"error": "..."} on failure.
        """
        return KrakenCLI._run(["status"])

    # ─── Asset Pair Info ───

    @classmethod
    def asset_pairs(cls, pairs: list = None) -> dict:
        """Get tradable asset pair info.

        Returns {pair_name: {pair_decimals, ordermin, costmin, base, quote, ...}}
        or {"error": "..."} on failure.
        """
        args = ["pairs"]
        if pairs:
            resolved = ",".join(cls._resolve_pair(p) for p in pairs)
            args.extend(["--pair", resolved])
        return cls._run(args)

    @classmethod
    def load_pair_constants(cls, pairs: list) -> dict:
        """Fetch pair info from Kraken and return normalized constants.

        Returns {friendly_pair: {price_decimals, ordermin, costmin, base, quote,
        lot_decimals, tick_size}} for each requested pair that Kraken knows about.
        Returns {} on API failure (caller should use registry fallback values).
        """
        data = cls.asset_pairs(pairs)
        if not isinstance(data, dict) or "error" in data:
            # `kraken pairs --pair A,B,C` fails the entire batch if ANY
            # name is unlisted (ZEC/USDC). Auto-pairs then saw {} and
            # treated every core as missing — USD fallback on a USDC-only
            # book, $0 engines. Recover the listed pairs one at a time.
            if pairs and len(pairs) > 1:
                recovered = {}
                for p in pairs:
                    recovered.update(cls.load_pair_constants([p]))
                if recovered:
                    err = data.get("error") if isinstance(data, dict) else data
                    print(
                        f"  [WARN] pairs batch failed ({err}); "
                        f"recovered {len(recovered)}/{len(pairs)} individually"
                    )
                    return recovered
            return {}

        # Build a friendly-name lookup using the registry for input forms.
        # Kraken returns wsname like "SOL/USD" or "XBT/USDC"; altname like
        # "SOLUSD" or "XBTUSDC"; and the top-level dict key uses Kraken's
        # internal name. The registry resolves all these forms.
        result = {}
        for kraken_name, info in data.items():
            if not isinstance(info, dict):
                continue
            friendly_pair = (
                cls.registry.get(info.get("wsname"))
                or cls.registry.get(info.get("altname"))
                or cls.registry.get(kraken_name)
            )
            # If we asked for a pair not in the registry, fall back to the
            # original friendly form the caller passed.
            friendly = friendly_pair.cli_format if friendly_pair else None
            if not friendly:
                # Best-effort: if Kraken's altname matches one of our
                # requested pairs in a slashless form, use the original.
                slashless = (info.get("altname") or kraken_name).upper()
                for requested in pairs or []:
                    if requested.replace("/", "").upper() == slashless:
                        friendly = requested
                        break
            if not friendly:
                continue
            base = cls._normalize_asset(info.get("base", ""))
            quote = cls._normalize_asset(info.get("quote", ""))
            # Schema-drift guard. These three fields are overlaid onto the
            # registry by apply_pair_constants, so a generic literal fallback
            # does not degrade gracefully — it OVERWRITES correct per-pair
            # values with wrong ones. A renamed key (a real risk across CLI
            # upgrades) previously gave every pair ordermin=0.02 and
            # price_decimals=8, which makes hydra_engine.write_off_dust
            # silently erase any BTC position under 0.02 BTC and makes
            # _format_price emit a precision Kraken rejects. Skipping the pair
            # keeps the registry's authoritative values (the documented
            # "caller should use registry fallback" path) and says so loudly.
            missing = [k for k in ("pair_decimals", "ordermin", "costmin") if info.get(k) is None]
            if missing:
                print(
                    f"  [WARN] kraken pairs schema drift for {friendly}: "
                    f"missing {', '.join(missing)} — keeping registry values. "
                    f"Check `kraken pairs` output against this CLI version."
                )
                continue
            try:
                price_decimals = int(info["pair_decimals"])
                ordermin = float(info["ordermin"])
                costmin = float(info["costmin"])
            except (TypeError, ValueError) as e:
                print(
                    f"  [WARN] kraken pairs unparseable constants for "
                    f"{friendly}: {e} — keeping registry values."
                )
                continue

            result[friendly] = {
                "price_decimals": price_decimals,
                "ordermin": ordermin,
                "costmin": costmin,
                "base": base,
                "quote": quote,
                "lot_decimals": int(info.get("lot_decimals", 8)),
                "tick_size": info.get("tick_size"),
            }
        return result

    @classmethod
    def apply_pair_constants(cls, loaded: dict):
        """Merge dynamically loaded pair constants into the shared registry.

        Calls `PairRegistry.bootstrap_from_kraken(loaded)` — overlays
        precision/ordermin/costmin from live Kraken data. Idempotent.
        """
        cls.registry.bootstrap_from_kraken(loaded)

    # ─── Public Market Data ───

    @classmethod
    def ticker(cls, pair: str) -> dict:
        """Get current ticker data as a flat row: pair, price, ask, bid, 24h
        high / low / volume, and today's open.

        Accepts both shapes kraken-cli has emitted for `{PAIR: {...}}`:
          - v0.4.1 named fields: last_price, ask_price, bid_price, high_24h,
            low_24h, volume_24h, open
          - legacy REST arrays: c, a, b, h, l, v (index 1 = last 24h), o
        Any other payload is returned unchanged.
        """
        p = cls._resolve_pair(pair)
        data = cls._run(["ticker", p])
        if "error" in data:
            return data
        for key, val in data.items():
            if isinstance(val, dict) and "last_price" in val:
                return {
                    "pair": pair,
                    "price": float(val.get("last_price") or 0),
                    "ask": float(val.get("ask_price") or 0),
                    "bid": float(val.get("bid_price") or 0),
                    "high_24h": float(val.get("high_24h") or 0),
                    "low_24h": float(val.get("low_24h") or 0),
                    "volume_24h": float(val.get("volume_24h") or 0),
                    "open": float(val.get("open") or 0),
                }
            if isinstance(val, dict) and "c" in val:
                return {
                    "pair": pair,
                    "price": float(val["c"][0]) if val.get("c") else 0,
                    "ask": float(val["a"][0]) if val.get("a") else 0,
                    "bid": float(val["b"][0]) if val.get("b") else 0,
                    "high_24h": float(val["h"][1]) if len(val.get("h", [])) > 1 else 0,
                    "low_24h": float(val["l"][1]) if len(val.get("l", [])) > 1 else 0,
                    "volume_24h": float(val["v"][1]) if len(val.get("v", [])) > 1 else 0,
                    "open": float(val.get("o", 0)),
                }
        return data

    @classmethod
    def ohlc(cls, pair: str, interval: int = 1) -> list:
        """Fetch OHLC candles. Returns list of candle dicts."""
        return cls.ohlc_paged(pair, interval=interval, since=0)[0]

    @staticmethod
    def _parse_ohlc_row(row) -> Optional[dict]:
        """Normalize one CLI OHLC row into Hydra's ingest_candle dict.

        Accepts both shapes kraken-cli has emitted:
          - v0.4.1+ object: {time, open, high, low, close, volume, ...}
          - legacy REST list: [ts, open, high, low, close, vwap, volume, count]
        Returns None on a malformed row rather than raising — one bad bar
        must not blank the whole warmup (that hid every dashboard chart).
        """
        try:
            if isinstance(row, dict):
                ts = row.get("time", row.get("timestamp"))
                if ts is None:
                    return None
                return {
                    "timestamp": float(ts),
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row.get("volume") or 0),
                }
            if isinstance(row, (list, tuple)) and len(row) >= 7:
                return {
                    "timestamp": float(row[0]),
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[6]),
                }
        except (TypeError, ValueError, KeyError):
            return None
        return None

    @classmethod
    def ohlc_paged(cls, pair: str, interval: int = 1, since: int = 0) -> tuple:
        """Like ohlc() but exposes the `last` cursor for pagination.

        Returns (candles: list, last_cursor: int). last_cursor is the timestamp
        of the most recent candle returned; pass it back as `since` for the
        next page. Returns (candles, 0) if no more data.

        Parses both the v0.4.1+ `{candles: [{time, open, ...}], last, pair}`
        envelope and the legacy `{PAIR: [[ts, o, h, l, c, vwap, vol, n], ...]}`
        REST shape. A shape the parser does not recognize logs a warning and
        returns empty — never a fabricated bar.
        """
        p = cls._resolve_pair(pair)
        args = ["ohlc", p, "--interval", str(interval)]
        if since > 0:
            args += ["--since", str(int(since))]
        data = cls._run(args)
        if isinstance(data, dict) and "error" in data:
            print(f"  [WARN] OHLC fetch error for {pair}: {data['error']}")
            return [], 0
        candles = []
        last_cursor = 0
        if isinstance(data, dict):
            if "last" in data:
                try:
                    last_cursor = int(data["last"])
                except (TypeError, ValueError):
                    last_cursor = 0
            for key, values in data.items():
                if key in ("error", "last", "pair"):
                    continue
                if not isinstance(values, list):
                    continue
                for row in values:
                    parsed = cls._parse_ohlc_row(row)
                    if parsed is not None:
                        candles.append(parsed)
        if isinstance(data, dict) and not candles and data.get("candles") is None:
            # Legacy pair-key missing AND no `candles` array: schema we do
            # not know. Loud so the next drift does not silently starve
            # warmup / dashboard charts again.
            print(f"  [WARN] OHLC unrecognized shape for {pair}: keys={sorted(data.keys())}")
        return candles, last_cursor

    # ─── Private Account ───

    @staticmethod
    def balance() -> dict:
        """Get account balance. Returns {asset: gross amount} for non-zero balances.

        Gross includes funds locked in open orders. Spendable cash is
        `free_balance()`. A scalar row is the amount. A dict row uses
        `balance`, then `total` (kraken-cli workspace balances).
        `available` is spendable, not gross.

        Parses defensively: entries that are not amounts are skipped
        rather than raised on. The previous comprehension called `float(v)`
        unguarded, so a per-asset dict, an added metadata key, or a `result`
        envelope raised TypeError/ValueError straight out of the wrapper —
        and the three callers (`run`, `discover_portfolio_pairs`,
        `_print_final_report`) have no try/except, so a CLI shape change
        killed `main()` before the trading loop started and `start_hydra.bat`
        restarted into the identical crash forever. When rows are present
        and none is an amount, this returns an error envelope instead of
        `{}` so boot does not seed an empty account.
        """
        data = KrakenCLI._run(["balance"])
        if not isinstance(data, dict) or "error" in data:
            return data

        # Unwrap a single-key envelope if the CLI ever adds one.
        for envelope in ("result", "balances"):
            inner = data.get(envelope)
            if isinstance(inner, dict):
                data = inner
                break

        out = {}
        skipped = []
        parsed = False
        for k, v in data.items():
            if k in ("error", "result", "balances"):
                continue
            # Gross, not free. Holds stay in this map so equity and the
            # drawdown still count resting-order funds as ours.
            # free_balance() is the spendable view.
            amount = KrakenCLI._extract_gross(v)
            if amount is None:
                skipped.append(k)
                continue
            parsed = True
            if amount > 0:
                out[k] = amount
        if skipped:
            print(
                f"  [WARN] kraken balance: skipped {len(skipped)} unparseable "
                f"entries ({', '.join(skipped[:5])}) — possible CLI schema drift."
            )
        # Rows were present and none was an amount. {} would look like an
        # empty account and seed the --balance placeholder.
        if skipped and not parsed:
            return {
                "error": "parse",
                "message": "kraken balance rows were not amounts",
            }
        return out

    # Field spellings Kraken/kraken-cli have used for "amount locked in open
    # orders". Probed in order; the first numeric hit wins. Unknown shapes
    # fall through to "nothing held", which reproduces the pre-v2.32 gross
    # behavior exactly — this path fails OPEN by construction.
    _HELD_KEYS = ("hold_trade", "holds", "held", "hold")

    @staticmethod
    def extended_balance() -> dict:
        """Get extended balances (`kraken extended-balance`).

        Returns Kraken's per-asset dict — typically
        {asset: {"balance": "...", "hold_trade": "...", "credit": ...}}.
        """
        return KrakenCLI._run(["extended-balance"])

    @staticmethod
    def _extract_gross(info) -> Optional[float]:
        """Gross holding. Does not subtract funds locked in open orders.

        A scalar is the amount. A dict row uses `balance`, then `total`
        (kraken-cli workspace balances). `available` is spendable, not gross.
        """
        if isinstance(info, bool):
            return None
        if isinstance(info, (int, float)):
            return float(info)
        if isinstance(info, str):
            try:
                return float(info)
            except ValueError:
                return None
        if not isinstance(info, dict):
            return None
        for key in ("balance", "total"):
            if key not in info:
                continue
            try:
                return float(info[key])
            except (TypeError, ValueError):
                return None
        return None

    @classmethod
    def _extract_free(cls, info) -> Optional[float]:
        """Return spendable balance from one extended-balance entry.

        `balance` is the GROSS holding and includes funds locked behind
        resting orders; only `balance - held` is actually spendable. A
        workspace row names the spendable figure `available` and the gross
        figure `total`. Returns None when the entry shape is unrecognized
        so callers can fail open.
        """
        if isinstance(info, (int, float)):
            return float(info)
        if isinstance(info, str):
            try:
                return float(info)
            except ValueError:
                return None
        if not isinstance(info, dict):
            return None
        # Workspace CLI rows. Prefer the named spendable figure over
        # recomputing it. A row that still has `balance` keeps the
        # hold-netted path below.
        if "available" in info and "balance" not in info:
            try:
                return max(0.0, float(info["available"]))
            except (TypeError, ValueError):
                return None
        if "balance" not in info and "total" in info:
            try:
                total = float(info["total"])
            except (TypeError, ValueError):
                return None
            reserved = 0.0
            if "reserved" in info:
                try:
                    reserved = float(info["reserved"])
                except (TypeError, ValueError):
                    reserved = 0.0
            return max(0.0, total - max(0.0, reserved))
        try:
            total = float(info.get("balance"))
        except (TypeError, ValueError):
            return None
        held = 0.0
        for key in cls._HELD_KEYS:
            if key in info:
                try:
                    held = float(info[key])
                    break
                except (TypeError, ValueError):
                    continue
        return max(0.0, total - max(0.0, held))

    @classmethod
    def free_balance(cls) -> Optional[dict]:
        """Return {asset: spendable_amount}, net of funds held in open orders.

        Motivation: `kraken balance` reports the GROSS holding. With a
        post-only BUY resting on the book its quote currency is committed but
        still counted, so the sizer re-spends it on the next tick and the
        exchange rejects the order — the `PLACEMENT_FAILED:
        insufficient_<quote>_balance` loop. Netting out holds removes the
        cause rather than absorbing the rejection.

        A fully locked asset is included as 0.0. Dropping that zero made the
        map empty, and callers treated empty as "no data" and sized against
        gross. {} is a successful read with no asset rows (nothing to spend),
        not a failure.

        Returns None when the call failed — error envelope, exception, or a
        payload that is not an extended-balance map — so callers fail open
        to gross. An absent hold field still counts as free == gross
        (`_extract_free`).
        """
        try:
            data = cls.extended_balance()
        except Exception as exc:
            print(f"  [WARN] free_balance failed: {type(exc).__name__}: {exc}")
            return None
        if not isinstance(data, dict) or "error" in data:
            return None

        def _is_balance_entry(value) -> bool:
            if isinstance(value, (int, float, str)):
                return True
            return isinstance(value, dict) and (
                "balance" in value
                or "total" in value
                or "available" in value
                or any(k in value for k in cls._HELD_KEYS)
            )

        # Unwrap a single envelope only when the top level is not already
        # the asset map. A real asset dict must not be replaced by `result`.
        if not any(_is_balance_entry(v) for v in data.values()):
            for envelope in ("result", "balances"):
                inner = data.get(envelope)
                if isinstance(inner, dict):
                    data = inner
                    break
            if not isinstance(data, dict) or "error" in data:
                return None

        out = {}
        parsed = False
        for asset, info in data.items():
            if asset in ("error", "result", "balances"):
                continue
            free = cls._extract_free(info)
            if free is None:
                continue
            parsed = True
            out[asset] = free
        # Keys were present but none were balances: unrecognized shape.
        if data and not parsed:
            return None
        return out

    @staticmethod
    def trades_history(start: float = None, end: float = None) -> dict:
        """Get trade history, optionally filtered by time range.

        start/end: Unix timestamps. Returns {"count": N, "trades": {trade_id: {...}}}.
        """
        args = ["trades-history"]
        if start is not None:
            args.extend(["--start", str(start)])
        if end is not None:
            args.extend(["--end", str(end)])
        return KrakenCLI._run(args)

    @classmethod
    def volume(cls, pairs=None) -> dict:
        """Get 30-day trade volume and current fee tier.

        pairs: optional list of friendly pair symbols (e.g. ["SOL/USD","BTC/USD"])
        or a pre-formatted comma-separated string. Returns raw Kraken response dict,
        or {"error": ...} on failure.
        """
        args = ["volume"]
        if pairs:
            if isinstance(pairs, (list, tuple)):
                resolved = ",".join(cls._resolve_pair(p) for p in pairs)
            else:
                resolved = pairs
            args.extend(["--pair", resolved])
        return cls._run(args)

    # ─── Order Execution ───

    @classmethod
    def _assert_spot_limit_post_only(cls, order_type: str, post_only: bool) -> Optional[dict]:
        """Hard gate: Hydra places only limit post-only spot orders.

        Returns an error dict if rejected, else None. Opt-in market is
        intentionally unsupported (CLAUDE limit-post-only invariant).
        """
        ot = (order_type or "").strip().lower()
        if ot != "limit":
            return {
                "error": (
                    f"Hydra refuses order_type={order_type!r}; only limit post-only is allowed"
                ),
            }
        if not post_only:
            return {
                "error": "Hydra refuses post_only=False; only limit post-only is allowed",
            }
        return None

    @classmethod
    def order_buy(
        cls,
        pair: str,
        volume: float,
        price: float = None,
        order_type: str = "limit",
        post_only: bool = True,
        validate: bool = False,
        userref: int = None,
    ) -> dict:
        """Place a buy order. Defaults to limit post-only (maker).

        `userref` is the numeric client tag that flows back to us via
        `order_userref` on the WS executions stream — our primary
        correlation key between a local journal entry and the exchange.

        v2.27.6: hard-rejects non-limit / non-post-only (defense in depth).
        """
        denied = cls._assert_spot_limit_post_only(order_type, post_only)
        if denied is not None:
            return denied
        p = cls._resolve_pair(pair)
        args = ["order", "buy", p, cls._format_volume(pair, volume), "--type", "limit", "--yes"]
        if price is not None:
            args.extend(["--price", cls._format_price(pair, price)])
        args.extend(["--oflags", "post"])
        if userref is not None:
            args.extend(["--userref", str(int(userref))])
        if validate:
            args.append("--validate")
        return cls._run(args)

    @classmethod
    def order_sell(
        cls,
        pair: str,
        volume: float,
        price: float = None,
        order_type: str = "limit",
        post_only: bool = True,
        validate: bool = False,
        userref: int = None,
    ) -> dict:
        """Place a sell order. Defaults to limit post-only (maker).

        `userref` is the numeric client tag that flows back to us via
        `order_userref` on the WS executions stream — our primary
        correlation key between a local journal entry and the exchange.

        v2.27.6: hard-rejects non-limit / non-post-only (defense in depth).
        """
        denied = cls._assert_spot_limit_post_only(order_type, post_only)
        if denied is not None:
            return denied
        p = cls._resolve_pair(pair)
        args = ["order", "sell", p, cls._format_volume(pair, volume), "--type", "limit", "--yes"]
        if price is not None:
            args.extend(["--price", cls._format_price(pair, price)])
        args.extend(["--oflags", "post"])
        if userref is not None:
            args.extend(["--userref", str(int(userref))])
        if validate:
            args.append("--validate")
        return cls._run(args)

    @staticmethod
    def query_orders(*txids, userref: int = None, trades: bool = False) -> dict:
        """Query specific orders by txid or userref.

        Returns {txid: {status, vol_exec, price, fee, ...}} for each order,
        or {"error": "..."} on failure.
        """
        args = ["query-orders"]
        if txids:
            args.extend([str(t) for t in txids])
        if userref is not None:
            args.extend(["--userref", str(userref)])
        if trades:
            args.append("--trades")
        return KrakenCLI._run(args)

    @staticmethod
    def find_order(userref: int) -> Optional[str]:
        """Txid of the order placed with `userref`, "" when Kraken has none,
        None when it could not be asked. Open first, then closed, so an order
        that finishes between the two calls is still found."""
        for status in ("open", "closed"):
            time.sleep(KRAKEN_REST_FLOOR_S)
            resp = KrakenCLI._run([f"{status}-orders", "--userref", str(int(userref))])
            orders = resp.get(status) if isinstance(resp, dict) else None
            if not isinstance(orders, dict):
                return None
            if orders:
                mine = [t for t, o in orders.items() if str(o.get("userref")) == str(userref)]
                return mine[0] if mine else None
        return ""

    @staticmethod
    def cancel_order(*txids) -> dict:
        """Cancel specific order(s) by txid.

        Returns Kraken response (typically {"count": N}) or {"error": "..."}.
        """
        args = ["order", "cancel"]
        args.extend([str(t) for t in txids])
        args.append("--yes")
        return KrakenCLI._run(args)

    # ─── Paper Trading ───

    @classmethod
    def _paper_args(
        cls, side: str, pair: str, volume: float, order_type: str = "limit", price: float = None
    ) -> list:
        """Build argv for `kraken paper buy|sell`.

        Upstream contract (agents/tool-catalog.json, AGENTS.md, CONTEXT.md all
        agree): `kraken paper buy <PAIR> <VOLUME> [--type T] [--price P]`.
        VOLUME is POSITIONAL. Hydra previously passed it as `--volume`, which
        the CLI rejects as an unexpected argument with the required positional
        missing — every paper order failed at the CLI boundary. The whole test
        suite stubs `_run`, so no test ever saw the malformed argv.

        A limit order additionally requires `--price`; sending `--type limit`
        with no price is a validation error upstream. Callers that cannot
        supply a price fall back to `market` so paper mode still transacts.
        Note the spot paper engine models neither post-only nor partial fills
        (upstream "Limitations"), so paper fills remain an approximation of
        the live maker path — that gap is unchanged by this fix.
        """
        p = cls._resolve_pair(pair)
        ot = (order_type or "limit").strip().lower()
        if ot == "limit" and (price is None or float(price) <= 0):
            ot = "market"
        args = ["paper", side, p, f"{volume:.8f}", "--type", ot]
        if ot == "limit":
            args.extend(["--price", cls._format_price(pair, price)])
        return args

    @classmethod
    def paper_buy(
        cls, pair: str, volume: float, order_type: str = "limit", price: float = None
    ) -> dict:
        """Paper trade buy — no API keys needed."""
        return cls._run(cls._paper_args("buy", pair, volume, order_type, price))

    @classmethod
    def paper_sell(
        cls, pair: str, volume: float, order_type: str = "limit", price: float = None
    ) -> dict:
        """Paper trade sell — no API keys needed."""
        return cls._run(cls._paper_args("sell", pair, volume, order_type, price))

    @staticmethod
    def paper_balance() -> dict:
        """Get paper trading balance."""
        return KrakenCLI._run(["paper", "balance"])
