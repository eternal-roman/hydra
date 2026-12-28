"""LiveExecutor \u2014 Phase 3 executor that places real Kraken orders.

Plugs into the same interface as MockExecutor:
    .execute_trade(proposal) -> dict
    .execute_ladder(proposal) -> dict

Uses `KrakenCLI.order_buy/sell` with a numeric `userref` derived from
the proposal ID so the existing ExecutionStream lifecycle
(PLACED/FILLED/PARTIALLY_FILLED/CANCELLED_UNFILLED/REJECTED) can
attribute fills to this companion + proposal.

Daily caps (per-companion) live in the coordinator, not here \u2014
coordinator.handle_confirm runs the cap check before dispatching.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import TYPE_CHECKING, Optional

from hydra_companions.config import PROPOSALS_LOG, live_execution_enabled
from hydra_companions.executor import engine_order_block
from hydra_kraken_cli import describe_error

if TYPE_CHECKING:
    from hydra_companions.executor import LadderProposal, TradeProposal


def _proposal_userref(proposal_id: str, rung_idx: int = 0) -> int:
    """Derive a stable 32-bit positive int from proposal_id (+ rung)."""
    h = hashlib.sha256(f"{proposal_id}|R{rung_idx}".encode("utf-8")).digest()
    # 31 bits so it stays positive in Kraken's int32 userref field
    return int.from_bytes(h[:4], "big") & 0x7FFFFFFF


class LiveExecutor:
    def __init__(self, *, agent, coordinator):
        self.agent = agent
        self.coordinator = coordinator

    def _money_gates(self, p) -> Optional[dict]:
        """Final pre-exchange gates (v2.27.6 audit).

        - Re-check HYDRA_COMPANION_LIVE_EXECUTION (install-time is not enough).
        - Refuse real placement when agent is in --paper mode.
        """
        if not live_execution_enabled():
            self._broadcast_failed(p.proposal_id, p.companion_id, "live execution disabled")
            return {"ok": False, "error": "live execution disabled"}
        if getattr(self.agent, "paper", False):
            self._broadcast_failed(
                p.proposal_id, p.companion_id, "agent paper mode — refuse live place"
            )
            return {"ok": False, "error": "agent paper mode — refuse live place"}
        return None

    def _engine_block(self, p, *, size: float) -> Optional[dict]:
        """Inventory / exit-only gate. Runs before order_buy / order_sell.

        Does not place a stop, a market order, or mutate the engine book.
        """
        reason = engine_order_block(
            self.agent,
            pair=p.pair,
            side=p.side,
            size=size,
        )
        if not reason:
            return None
        self._broadcast_failed(p.proposal_id, p.companion_id, reason)
        return {"ok": False, "error": reason}

    # ----- public -----

    def execute_trade(self, p: "TradeProposal") -> dict:
        denied = self._money_gates(p)
        if denied is not None:
            return denied
        # Per-companion daily cap backstop (final gate before the exchange).
        # v2.26.2: coordinator.handle_confirm reserves the slot (increments
        # the counter) BEFORE dispatching here, so the count this gate reads
        # already includes the in-flight trade — block on >, not >=, or the
        # cap-th trade would wrongly bounce.
        cap = self.coordinator.router.safety_cap(p.companion_id, "max_trades_per_day", 0)
        if cap > 0:
            k = (p.user_id, p.companion_id)
            count_today = self.coordinator._daily_trades.get(k, 0)
            if count_today > cap:
                self._broadcast_failed(
                    p.proposal_id, p.companion_id, f"daily cap hit ({count_today}/{cap})"
                )
                return {"ok": False, "error": "daily cap hit"}

        blocked = self._engine_block(p, size=float(p.size))
        if blocked is not None:
            return blocked

        cli = self._kraken_cli()
        userref = _proposal_userref(p.proposal_id)
        fn = cli.order_buy if p.side == "buy" else cli.order_sell
        try:
            result = fn(
                pair=p.pair,
                volume=float(p.size),
                price=float(p.limit_price),
                order_type="limit",
                post_only=True,
                userref=userref,
            )
        except Exception as e:
            self._broadcast_failed(p.proposal_id, p.companion_id, f"{type(e).__name__}: {e}")
            return {"ok": False, "error": str(e)}

        self._journal(
            event="LIVE_PLACED",
            proposal=p.to_dict(),
            extra={
                "userref": userref,
                "kraken_result": _safe_trim(result),
            },
        )

        if result.get("error"):
            self._broadcast_failed(p.proposal_id, p.companion_id, describe_error(result))
            return {"ok": False, "error": describe_error(result)}

        # Register with the agent's ExecutionStream so fills are not dropped
        # (unknown order_id). Engine/journal still do not book this path —
        # the size check above only refuses an oversell; it does not apply
        # the fill onto the engine. Registration at least prevents silent
        # WS event loss.
        order_id = result.get("txid") or result.get("ordertx")
        if isinstance(order_id, list):
            order_id = order_id[0] if order_id else None
        stream = getattr(self.agent, "execution_stream", None)
        if stream is not None and order_id and order_id != "unknown":
            try:
                stream.register(
                    order_id=str(order_id),
                    userref=userref,
                    pair=p.pair,
                    side=str(p.side).upper(),
                    placed_amount=float(p.size),
                    journal_index=-1,  # no agent journal row (companion path)
                    engine_ref=None,
                    pre_trade_snapshot=None,
                )
            except Exception as reg_err:
                print(
                    f"  [COMPANION LIVE] execution_stream.register failed: "
                    f"{type(reg_err).__name__}: {reg_err}"
                )

        self._broadcast(
            "companion.trade.executed",
            {
                "proposal_id": p.proposal_id,
                "companion_id": p.companion_id,
                "user_id": p.user_id,
                "status": "placed",
                "userref": userref,
                "txid": order_id,
            },
        )
        return {"ok": True, "userref": userref, "order_id": order_id}

    def execute_ladder(self, p: "LadderProposal") -> dict:
        denied = self._money_gates(p)
        if denied is not None:
            return denied
        # Per-companion daily cap backstop, mirroring execute_trade().
        # v2.26.2: the coordinator's check-and-reserve is now atomic (one lock
        # over read + compare + increment), so the TOCTOU this gate originally
        # closed is gone; it stays as defense-in-depth for any future direct
        # dispatch path. Count includes the coordinator's in-flight
        # reservation — block on >, not >=.
        cap = self.coordinator.router.safety_cap(p.companion_id, "max_trades_per_day", 0)
        if cap > 0:
            k = (p.user_id, p.companion_id)
            count_today = self.coordinator._daily_trades.get(k, 0)
            if count_today > cap:
                self._broadcast_failed(
                    p.proposal_id, p.companion_id, f"daily cap hit ({count_today}/{cap})"
                )
                return {"ok": False, "error": "daily cap hit"}

        blocked = self._engine_block(p, size=float(p.total_size))
        if blocked is not None:
            return blocked

        cli = self._kraken_cli()
        fn = cli.order_buy if p.side == "buy" else cli.order_sell
        placed = []
        for i, rung in enumerate(p.rungs):
            userref = _proposal_userref(p.proposal_id, rung_idx=i)
            size = p.total_size * rung.pct_of_total
            try:
                result = fn(
                    pair=p.pair,
                    volume=float(size),
                    price=float(rung.limit_price),
                    order_type="limit",
                    post_only=True,
                    userref=userref,
                )
            except Exception as e:
                cancelled = self._cancel_placed_rungs(placed)
                self._broadcast_failed(
                    p.proposal_id,
                    p.companion_id,
                    f"rung {i}: {type(e).__name__}: {e} — "
                    f"rolled back {len(cancelled)}/{len(placed)} placed rungs",
                )
                return {
                    "ok": False,
                    "error": str(e),
                    "placed_rungs": placed,
                    "cancelled_userrefs": cancelled,
                }
            if result.get("error"):
                cancelled = self._cancel_placed_rungs(placed)
                self._broadcast_failed(
                    p.proposal_id,
                    p.companion_id,
                    f"rung {i}: {describe_error(result)} — "
                    f"rolled back {len(cancelled)}/{len(placed)} placed rungs",
                )
                return {
                    "ok": False,
                    "error": describe_error(result),
                    "placed_rungs": placed,
                    "cancelled_userrefs": cancelled,
                }
            placed.append(
                {
                    "idx": i,
                    "userref": userref,
                    "size": size,
                    "limit_price": rung.limit_price,
                    "status": "placed",
                    "txid": result.get("txid") or result.get("ordertx"),
                }
            )
            self._journal(
                event="LIVE_LADDER_RUNG",
                proposal=p.to_dict(),
                extra={"rung": i, "userref": userref, "kraken_result": _safe_trim(result)},
            )

        # Register ladder for the watcher so invalidation cancels remaining
        # unfilled rungs. mark_fill() is the companion hook for an
        # ExecutionStream integration: when a fill arrives for a specific
        # userref, look it up here by matching against placed rung userrefs
        # and call watcher.mark_fill(proposal_id, rung_idx). Until the
        # execution-stream companion bridge lands, the watcher treats every
        # rung as unfilled and cancels all remaining on invalidation \u2014
        # which is conservative and safe.
        watcher = getattr(self.coordinator, "ladder_watcher", None)
        if watcher is not None:
            try:
                watcher.register(p, placed)
            except Exception as e:
                import logging

                logging.warning(f"Ignored exception: {e}")

        self._broadcast(
            "companion.ladder.executed",
            {
                "proposal_id": p.proposal_id,
                "companion_id": p.companion_id,
                "user_id": p.user_id,
                "rungs": placed,
                "status": "placed",
            },
        )
        return {"ok": True, "rungs": placed}

    # ----- helpers -----

    def _cancel_placed_rungs(self, placed: list) -> list:
        """Best-effort rollback after a mid-ladder placement failure so the
        user is not left holding live rungs behind an 'ok: False' reply.
        Returns userrefs of rungs whose cancel was acknowledged; rungs whose
        cancel fails keep status 'placed' and remain visible in the payload.
        cancel_order(*txids) is positional-txid-only — same contract as
        LadderWatcher._invalidate."""
        cli = self._kraken_cli()
        cancelled = []
        for rung in placed:
            txid = rung.get("txid")
            if not txid:
                continue
            try:
                txids = txid if isinstance(txid, (list, tuple)) else [txid]
                result = cli.cancel_order(*txids)
                if isinstance(result, dict) and result.get("error"):
                    import logging

                    logging.warning(
                        f"ladder rollback cancel rejected (txid={txid}): {result['error']}"
                    )
                    continue
                rung["status"] = "cancelled"
                cancelled.append(rung.get("userref"))
            except Exception as e:
                import logging

                logging.warning(f"ladder rollback cancel failed (txid={txid}): {e}")
        return cancelled

    def _kraken_cli(self):
        """Prefer an agent-attached instance; fall back to the static class."""
        cli = getattr(self.agent, "kraken_cli", None)
        if cli is not None:
            return cli
        from hydra_agent import KrakenCLI

        return KrakenCLI

    def _broadcast(self, msg_type: str, payload: dict) -> None:
        try:
            self.agent.broadcaster.broadcast_message(msg_type, payload)
        except Exception as e:
            import logging

            logging.warning(f"Ignored exception: {e}")

    def _broadcast_failed(self, proposal_id: str, companion_id: str, reason: str) -> None:
        self._broadcast(
            "companion.trade.failed",
            {
                "proposal_id": proposal_id,
                "companion_id": companion_id,
                "reason": reason,
            },
        )

    def _journal(self, *, event: str, proposal: dict, extra: dict | None = None) -> None:
        try:
            entry = {"ts": time.time(), "event": event, "proposal": proposal}
            if extra:
                entry.update(extra)
            with PROPOSALS_LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception as e:
            import logging

            logging.warning(f"Ignored exception: {e}")


def _safe_trim(r: dict) -> dict:
    """Return only the interesting fields from a Kraken CLI result, trimmed."""
    if not isinstance(r, dict):
        return {"repr": repr(r)[:200]}
    out = {}
    for k in ("txid", "ordertx", "descr", "error"):
        if k in r:
            out[k] = r[k]
    return out
