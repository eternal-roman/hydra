"""Coinbase paper check. No network, no order, no credential read.

The product stores a Coinbase Advanced Trade view key and does not
place Coinbase orders. This module is the usability check for that
adapter: the caller passes a fixture key, and nothing is loaded from
the environment.
"""

from __future__ import annotations


def paper_status(api_key: str, api_secret: str) -> dict:
    """Validate a view key supplied by the caller.

    Returns a status dict. The secret is not copied into the result.
    """
    from hydra_ws_server import _COINBASE_KEY_NAME, normalize_coinbase_secret

    if not isinstance(api_key, str) or not _COINBASE_KEY_NAME.fullmatch(api_key.strip()):
        raise ValueError("invalid coinbase key name")
    normalize_coinbase_secret(api_secret)
    return {
        "exchange": "coinbase",
        "auth": "none",
        "orders": False,
        "view_key": "valid",
    }


def paper_order() -> dict:
    """Coinbase paper does not accept an order."""
    return {
        "accepted": False,
        "exchange": "coinbase",
        "reason": "Hydra does not place Coinbase orders",
    }
