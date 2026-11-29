"""Coinbase view-key checks. No auth import, no network, and no file write.

The paper adapter and the dashboard share the name pattern and the PEM
check. Keeping them here avoids loading the server module.
"""

from __future__ import annotations

import re

_COINBASE_KEY_NAME = re.compile(r"^organizations/[A-Za-z0-9_-]{1,80}/apiKeys/[A-Za-z0-9_-]{1,80}$")


def normalize_coinbase_secret(secret: str) -> str:
    """PEM text with real newlines. Rejects anything that is not a key block."""
    if not isinstance(secret, str):
        raise ValueError("invalid env value")
    text = secret.replace("\r\n", "\n").replace("\r", "\n").strip()
    if "\\n" in text:
        text = text.replace("\\n", "\n").strip()
    if len(text) > 8000 or "\x00" in text:
        raise ValueError("invalid env value")
    lines = text.split("\n")
    begin = lines[0]
    if begin == "-----BEGIN EC PRIVATE KEY-----":
        end = "-----END EC PRIVATE KEY-----"
    elif begin == "-----BEGIN PRIVATE KEY-----":
        end = "-----END PRIVATE KEY-----"
    else:
        raise ValueError("invalid env value")
    if len(lines) < 3 or lines[-1] != end:
        raise ValueError("invalid env value")
    for line in lines[1:-1]:
        if not line or not re.fullmatch(r"[A-Za-z0-9+/=]+", line):
            raise ValueError("invalid env value")
    return "\n".join(lines) + "\n"
