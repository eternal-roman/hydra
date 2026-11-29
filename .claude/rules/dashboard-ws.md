---
paths:
  - "hydra_ws_server.py"
  - "dashboard/src/**"
  - "tests/test_auth.py"
  - "tests/test_ws_token_files.py"
---

# Dashboard WebSocket auth invariant (HIGH severity if violated)

Moved verbatim from `CLAUDE.md` §Pairs, config and auth. Loads when the
files above are touched.

- **The dashboard WS authenticates BOTH directions** — an accepted socket sits in `DashboardBroadcaster.pending` and receives nothing (no `latest_state`, no broadcast) until `_promote_client` moves it into `clients`, reached by a `{"type":"auth"}` handshake or any command whose credential passes `_client_authenticated` (per-process token; JWT in production mode). Unauthenticated sockets close after `HYDRA_WS_AUTH_GRACE_S`. Auth, not loopback binding, protects the account. `_origin_allowed` deliberately fails open on a missing `Origin` (tests, CLI, Electron) and is browser-CSRF defence only — never restore state-on-connect behind it. Client side, `connected` flips on `auth_ack`, not socket open.
- **A browser sees an engine's state only if its account may view that engine (H4 interim, v2.35.x)** — `_view_denied` runs on every promotion. A socket that sends an `Origin` (every browser) must also carry a JWT for an account that is an admin, the engine's `owner` (`hydra_agent.py --user`, set for Settings-started engines), or, on an operator engine (no owner) whose users DB has no confirmed admin, any account (a legacy `create-user` install). Anything else gets `engine_not_yours` / `sign_in_required` and is never added to `clients`. A signed-in non-viewer is taken out of `pending` (so the grace reaper leaves it open) and may send only `ACCOUNT_COMMANDS` (own keys, own password, start/stop its own engine, admin add-user), which return no engine state. A non-browser client (no Origin) with the per-process token is unchanged: it already has the owner's file access. Companions use the engine's home account (`owner`, else `local`), never a client-supplied `user_id`. Profiles (v2.36) replace the owner rule with per-account state.
