"""Test a trading idea the same way every time, and remember the answer.

    python -m tools.strategy_lab list             # ideas and past verdicts
    python -m tools.strategy_lab test <idea>      # download tape, judge, record
    python -m tools.strategy_lab evidence         # the tables in research/EVIDENCE.md
    python -m tools.strategy_lab review [journal] # what live fills really cost

An idea is a function from daily bars to a wish in [0, 1] per day: how much of
the vol-scaled position cap to hold after that day's close. It must not use
later bars; the lab checks that by cutting the future off. Every idea gets the
same costs, sizing and coins, and must beat the live rule on coins it was not
designed on. The verdict goes to research/ledger.json, and each recorded test
raises the bar for the next one, because enough tries always find a lucky one.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import io
import json
import math
import random
import re
import sys
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".hydra-lab"
LEDGER = ROOT / "research" / "ledger.json"
TBILLS = ROOT / "research" / "tbill_3m.csv"  # FRED TB3MS, percent a year by month
TAPE_URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"

DESIGN = ("BTC", "ETH", "ZEC")
SURVIVORS = ("SOL", "XRP", "LTC", "ADA", "LINK", "BNB", "DOGE")
# Ten old tickers delisted from Binance. Coins that survived flatter every idea,
# and flatter holding most. Four of the ten live on under a new ticker: EOS (A),
# MATIC (POL), NANO (XNO) and BTT (BTTC, 1,000 for 1). XMR trades elsewhere.
DELISTED = ("EOS", "ICX", "NULS", "BTT", "WAVES", "XMR", "MATIC", "MITH", "NANO", "OMG")
HELD_OUT = SURVIVORS + DELISTED
COST = 0.005  # per side: 40 bps maker fee (Kraken Pro tier 1) + 10 bps slippage
KLINES = "data/spot/monthly/klines/"
# Not coins of their own: pegged to money or metal, or a wrapper of another coin.
PEGGED = set(
    "USDC BUSD TUSD USDP PAX DAI FDUSD UST USTC SUSD USDS USDSB EUR GBP AUD AEUR EURI USD1 XUSD "
    "BFUSD USDE RLUSD PAXG XAUT WBTC WBETH BNSOL BETH BKRW IDRT BIDR NGN RUB TRY BRL UAH BVND U".split()
)
CAP, TARGET_VOL, RESIZE_DAYS, RESIZE_TOL, WARMUP = 0.40, 30.0, 30, 0.10, 210


class Bar(NamedTuple):
    day: int
    open: float
    high: float
    low: float
    close: float
    volume: float


Bars = List[Bar]
Idea = Callable[[Bars], List[float]]


# ── ideas ────────────────────────────────────────────────────────


def _ema(x: List[float], span: int) -> List[float]:
    """NaN until `span` closes, then seeded with their mean."""
    if len(x) < span:
        return [math.nan] * len(x)
    out, v, a = [math.nan] * (span - 1), sum(x[:span]) / span, 2.0 / (span + 1)
    out.append(v)
    for c in x[span:]:
        v += a * (c - v)
        out.append(v)
    return out


def _channel(c: List[float], enter: int = 55, leave: int = 20) -> List[int]:
    out, state = [], 0
    for i, x in enumerate(c):
        if i >= enter:
            if not state and x > max(c[i - enter : i]):
                state = 1
            elif state and x < min(c[i - leave : i]):
                state = 0
        out.append(state)
    return out


def trend(bars: Bars) -> List[float]:
    """The live rule (docs/TRADE_PLAN.md)."""
    c = [b.close for b in bars]
    fast, slow, don = _ema(c, 20), _ema(c, 100), _channel(c)
    out, total = [], 0.0
    for i, x in enumerate(c):
        total += x - (c[i - 200] if i >= 200 else 0.0)
        above = i >= 199 and x > total / 200
        score = 0.4 * above + 0.4 * (fast[i] > slow[i]) + 0.2 * don[i]
        out.append(1.0 if score > 0.59 else 0.0)
    return out


def hold(bars: Bars) -> List[float]:
    """Always in. What vol-scaled sizing earns with no timing."""
    return [1.0] * len(bars)


def momentum_quarters(bars: Bars) -> List[float]:
    """One third each for a positive 30, 90 and 180 day return."""
    c = [b.close for b in bars]
    return [sum(i >= n and c[i] > c[i - n] for n in (30, 90, 180)) / 3 for i in range(len(c))]


def breakout_only(bars: Bars) -> List[float]:
    """The 55-day in, 20-day out channel alone."""
    return [float(x) for x in _channel([b.close for b in bars])]


def trend_strength(bars: Bars) -> List[float]:
    """The live vote, but sized by how many of its three parts agree."""
    c = [b.close for b in bars]
    fast, slow, don, live = _ema(c, 20), _ema(c, 100), _channel(c), trend(bars)
    return [
        on * (0.4 * (i >= 199 and x > sum(c[i - 199 : i + 1]) / 200) + 0.4 * (f > s) + 0.2 * d)
        for i, (x, f, s, d, on) in enumerate(zip(c, fast, slow, don, live))
    ]


def dip_in_uptrend(bars: Bars) -> List[float]:
    """Hold only while the trend is up and price is under its 10-day mean."""
    c, live = [b.close for b in bars], trend(bars)
    return [on * (x < sum(c[max(0, i - 9) : i + 1]) / 10) for i, (x, on) in enumerate(zip(c, live))]


def trend_breakout_blend(bars: Bars) -> List[float]:
    """Half the live vote, half the 55-day in, 20-day out channel."""
    return [(a + b) / 2 for a, b in zip(trend(bars), breakout_only(bars))]


IDEAS: Dict[str, Idea] = {
    f.__name__: f
    for f in (
        hold,
        momentum_quarters,
        breakout_only,
        trend_strength,
        dip_in_uptrend,
        trend_breakout_blend,
    )
}


# ── the simulator ────────────────────────────────────────────────


def tbills(path: Path = TBILLS) -> Callable[[int], float]:
    """What a dollar in 3-month T-bills earns on a day. The last month carries on."""
    rows = dict(line.split(",") for line in path.read_text(encoding="utf-8").split()[1:])
    by_month = {month[:7]: float(pct) / 36500 for month, pct in rows.items()}
    last = by_month[max(by_month)]
    return lambda day: by_month.get(time.strftime("%Y-%m", time.gmtime(day * 86400)), last)


def daily_returns(
    bars: Bars,
    wish: List[float],
    cost: float = COST,
    cap: float = CAP,
    interest: Callable[[int], float] = lambda day: 0.0,
) -> Dict[int, float]:
    """Net return of each day. Decide at the close, fill at the next open."""
    c = [b.close for b in bars]
    logs = [0.0] + [math.log(b / a) for a, b in zip(c, c[1:])]
    cash, units, sized, pending = 1.0, 0.0, 0, None  # type: float, float, int, Optional[float]
    before, out = 1.0, {}
    for i in range(WARMUP, len(bars)):
        b = bars[i]
        cash *= 1 + interest(b.day)
        if pending is not None:
            delta = pending * (cash + units * b.open) / b.open - units
            cash -= delta * b.open + abs(delta) * b.open * cost
            units, pending = units + delta, None
        equity = cash + units * b.close
        out[b.day], before = equity / before - 1.0, equity
        window = logs[i - 20 : i + 1]
        mean = sum(window) / 21
        vol = 100 * math.sqrt(365 * sum((x - mean) ** 2 for x in window) / 21)
        scale = min(1.0, max(0.2, TARGET_VOL / vol)) if vol > 0 else 1.0
        target, held = cap * scale * wish[i], units * b.close / equity
        if not target or not units:
            if bool(target) != bool(units):
                pending, sized = target, i
        elif i - sized >= RESIZE_DAYS:
            sized = i
            if abs(held / target - 1.0) > RESIZE_TOL:
                pending = target
    return out


def pool(books: List[Dict[int, float]]) -> Dict[int, float]:
    """Equal-weight daily return over the coins that traded that day."""
    days = sorted({d for b in books for d in b})
    return {d: sum(x) / len(x) for d in days for x in [[b[d] for b in books if d in b]]}


def stats(book: Dict[int, float]) -> Dict[str, float]:
    r, bill = list(book.values()), tbills()
    over = [x - bill(d) for d, x in book.items()]
    eq, peak, dd = 1.0, 1.0, 0.0
    for x in r:
        eq *= 1 + x
        peak = max(peak, eq)
        dd = max(dd, 1 - eq / peak)

    def sharpe(x: List[float]) -> float:
        mean = sum(x) / len(x)
        sd = math.sqrt(sum((v - mean) ** 2 for v in x) / (len(x) - 1))
        return round(mean / sd * math.sqrt(365), 2) if sd else 0.0

    return {
        "cagr_pct": round(100 * (eq ** (365 / len(r)) - 1), 2),
        "sharpe": sharpe(r),
        "max_dd_pct": round(100 * dd, 1),
        "sharpe_over_tbills": sharpe(over),
    }


def edge_low(diff: List[float], alpha: float, draws: int = 4000, block: int = 20) -> float:
    """Lower `alpha` bound of the mean yearly gap in percent (block bootstrap)."""
    n, rng = len(diff), random.Random(7)
    run = [0.0]
    for x in diff + diff[:block]:
        run.append(run[-1] + x)
    k = max(1, n // block)
    means = sorted(
        sum(run[s + block] - run[s] for s in (rng.randrange(n) for _ in range(k))) / (k * block)
        for _ in range(draws)
    )
    return 36500 * means[int(alpha * draws)]


def leaks(idea: Idea, bars: Bars, cuts: int = 12) -> bool:
    """True when hiding the future changes a decision already made."""
    full, rng = idea(bars), random.Random(1)
    points = [rng.randrange(WARMUP, len(bars)) for _ in range(cuts)]
    return any(abs(idea(bars[: k + 1])[k] - full[k]) > 1e-9 for k in points)


# ── the verdict ──────────────────────────────────────────────────


def judge(idea: Idea, tape: Dict[str, Bars], tries: int = 0) -> dict:
    """Score `idea` against the live rule. Every bar must be cleared."""

    def books(coins, f):
        return [daily_returns(tape[c], f(tape[c])) for c in coins if c in tape]

    design = [c for c in DESIGN if c in tape]
    held = [c for c in HELD_OUT if c in tape]
    mine, live = books(held, idea), books(held, trend)
    a, b = pool(mine), pool(live)
    against = pool(books(held, lambda bars: [1.0 - w for w in idea(bars)]))
    alpha = 0.05 / (tries + 1)
    wins = sum(stats(x)["cagr_pct"] > 0 for x in mine)
    low = edge_low([a[d] - b[d] for d in a], alpha)
    checks = {
        "uses only past bars": not any(leaks(idea, tape[c]) for c in (design + held)[:2]),
        "makes money on most held-out coins": wins >= math.ceil(0.7 * len(held)),
        "its opposite does worse": stats(against)["sharpe"] < stats(a)["sharpe"],
        "Sharpe beats the live rule on the design coins": (
            stats(pool(books(design, idea)))["sharpe"] > stats(pool(books(design, trend)))["sharpe"]
        ),
        "beats the live rule on held-out coins, not by luck": low > 0,
    }
    return {
        "verdict": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "held_out": stats(a),
        "live_rule": stats(b),
        "yearly_gap_low_pct": round(low, 2),
        "alpha": round(alpha, 4),
    }


def fingerprint(idea: Idea) -> str:
    """Changes when the idea's code changes, so a tweak is a new test."""
    return hashlib.sha256(inspect.getsource(idea).encode()).hexdigest()[:12]


def load_ledger(path: Path = LEDGER) -> List[dict]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def record(name: str, idea: Idea, result: dict, path: Path = LEDGER) -> None:
    entry = {
        "idea": name,
        "what": (inspect.getdoc(idea) or "").split("\n")[0],
        "code": fingerprint(idea),
        "tested": time.strftime("%Y-%m-%d", time.gmtime()),
        **result,
    }
    path.write_text(json.dumps(load_ledger(path) + [entry], indent=1) + "\n", encoding="utf-8")


# ── data ─────────────────────────────────────────────────────────


def _get(url: str, tries: int = 4) -> bytes:
    for n in range(tries):
        try:
            with urllib.request.urlopen(quote(url, safe=":/?=&%"), timeout=60) as r:
                return r.read()
        except OSError:
            if n == tries - 1:
                raise
            time.sleep(2**n)
    return b""


def _listing(folder: str) -> List[str]:
    """Paths directly under a folder of the archive."""
    found, marker = [], ""
    while True:
        page = _get(f"{TAPE_URL}?prefix={KLINES}{folder}&delimiter=/&marker={marker}").decode()
        found += re.findall(r"<(?:Key|CommonPrefixes><Prefix)>([^<]+)<", page)
        more = re.search(r"<NextMarker>([^<]+)<", page)
        if not more:
            return found
        marker = more[1]


def archives(coin: str) -> List[str]:
    """The coin's monthly files, oldest first."""
    return sorted(k for k in _listing(f"{coin}USDT/1d/") if k.endswith(".zip"))


def fetch(coin: str, cache: Path = CACHE, through: str = "9999") -> Bars:
    """Binance spot daily bars, monthly archives. Public; no key."""
    folder = cache / coin
    folder.mkdir(parents=True, exist_ok=True)

    def one(key: str) -> bytes:
        f = folder / Path(key).name
        if not f.exists():
            f.write_bytes(_get(f"{TAPE_URL}/{key}"))
        return f.read_bytes()

    bars = {}
    with ThreadPoolExecutor(24) as ex:
        for blob in ex.map(one, (k for k in archives(coin) if k[-11:-4] <= through)):
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                for line in z.read(z.namelist()[0]).decode().splitlines():
                    p = line.split(",")
                    if p[0].isdigit():
                        ms = int(p[0]) // (1000 if len(p[0]) > 13 else 1)  # 2025+: microseconds
                        bars[ms // 86_400_000] = Bar(ms // 86_400_000, *map(float, p[1:6]))
    return [bars[d] for d in sorted(bars)]


# ── the published tables ─────────────────────────────────────────


def split(bars: Bars) -> List[Bars]:
    """One list per coin. A reused ticker or a redenomination starts a new one.

    Both come back after a gap or open far from the last close. A crash opens at
    the last close, so it stays in: cutting on a big fall would hide the loss.
    """
    coins: List[Bars] = []
    for b in bars:
        last = coins[-1][-1] if coins else None
        if last is None or b.day - last.day > 3 or not 0.5 < b.open / last.close < 2:
            coins.append([])
        coins[-1].append(b)
    return coins


def old_listings(through: str) -> List[Bars]:
    """Every coin listed before 2022 with 575 days of bars, except the ten above."""
    names = [p.split("/")[-2] for p in _listing("")]
    coins = [n[:-4] for n in names if n.endswith("USDT") and n.isascii()]
    skip = PEGGED | set(DESIGN + SURVIVORS)
    coins = [c for c in coins if c not in skip and not re.search("(UP|DOWN|BULL|BEAR)$", c)]
    with ThreadPoolExecutor(24) as ex:
        first = dict(zip(coins, ex.map(lambda c: archives(c)[:1], coins)))
    old = [c for c in coins if first[c] and first[c][0][-11:-4] < "2022-01"]
    with ThreadPoolExecutor(4) as ex:
        tapes = list(ex.map(lambda c: fetch(c, through=through), old))
    return [s for bars in tapes for s in split(bars) if len(s) >= 575]


def evidence(through: str) -> List[str]:
    """The tables in research/EVIDENCE.md, from the archives up to a month."""
    out = []

    def heading(title: str) -> None:
        out.append(f"\n{title}\n{'':30}{'a year':>7}{'Sharpe':>8}{'over T-bills':>14}{'drop':>7}")

    def row(name: str, book: Dict[int, float]) -> None:
        s = stats(book)
        out.append(
            f"{name:30}{s['cagr_pct']:6.1f}%{s['sharpe']:8.2f}"
            f"{s['sharpe_over_tbills']:14.2f}{s['max_dd_pct']:6.1f}%"
        )

    def run(tape: List[Bars], idea: Idea = trend, **how) -> Dict[int, float]:
        return pool([daily_returns(b, idea(b), **how) for b in tape])

    def opposite(bars: Bars) -> List[float]:
        return [1.0 - w for w in trend(bars)]

    seven = [fetch(c, through=through) for c in SURVIVORS]
    heading("Seven unseen coins")
    row("Daily trend", run(seven))
    row("Always in", run(seven, hold))
    row("Opposite", run(seven, opposite))

    cores, bill = [fetch(c, through=through) for c in ("BTC", "ETH")], tbills()
    live = run(cores)
    heading("BTC and ETH, by position cap")
    for cap in (0.3, 0.4, 0.6, 0.8, 1.0):
        row(f"{cap:.0%}", run(cores, cap=cap))
    closes = [[(b.day, b.close) for b in bars[WARMUP - 1 :]] for bars in cores]
    row("Buy and hold", pool([{d: c / p - 1 for (_, p), (d, c) in zip(x, x[1:])} for x in closes]))
    heading("BTC and ETH, where the idle cash sits")
    row("Earns nothing", live)
    row("Earns 2% a year", run(cores, interest=lambda day: 0.02 / 365))
    row("Earns the T-bill rate", run(cores, interest=bill))
    high = run(cores, cap=0.95)
    row("42% at a 95% cap, 58% T-bills", {d: 0.42 * x + 0.58 * bill(d) for d, x in high.items()})

    old = old_listings(through)
    end = max(b[-1].day for b in old)
    gone = [b for b in old if b[-1].day < end - 30]
    for title, coins in (
        (f"{len(old)} coins listed before 2022", old),
        (f"{len(gone)} of them since delisted", gone),
    ):
        heading(title)
        row("Daily trend", run(coins))
        row("Always in", run(coins, hold))

    change = []
    for b in old:
        extra = {d: x for d, x in run([b]).items() if d in live}
        three = {d: (2 * live[d] + x) / 3 for d, x in extra.items()}
        two = {d: live[d] for d in extra}
        change.append(stats(three)["cagr_pct"] - stats(two)["cagr_pct"])
    out.append(
        f"\nOne of them as a third pair beside BTC and ETH: {sum(change) / len(change):+.1f}% a year "
        f"on average, better for {sum(x > 0 for x in change) / len(change):.0%}"
    )
    return out


# ── live fills ───────────────────────────────────────────────────


def review(journal: List[dict]) -> List[str]:
    """What fills cost against the daily close decided on, next to the assumption."""
    rows: Dict[str, List[tuple]] = {}
    unfilled = 0
    for e in journal:
        life, intent = e.get("lifecycle") or {}, e.get("intent") or {}
        if intent.get("paper"):
            continue
        decided = intent.get("daily_close") or intent.get("limit_price")
        vol, px, decided = (
            float(x or 0) for x in (life.get("vol_exec"), life.get("avg_fill_price"), decided)
        )
        if vol <= 0 or px <= 0:
            unfilled += life.get("state") in ("CANCELLED_UNFILLED", "REJECTED")
            continue
        side = 1 if e.get("side") == "BUY" else -1
        slip = side * (px / decided - 1) if decided else 0.0
        rows.setdefault(e.get("pair", "?"), []).append(
            (vol * px, vol * px * slip, float(life.get("fee_quote") or 0))
        )
    lines = [f"{unfilled} live orders ended without a fill"]
    for pair, fills in sorted(rows.items()):
        value, slip, fee = (sum(x) for x in zip(*fills))
        cost = (slip + fee) / value
        note = "above" if cost > COST else "within"
        lines.append(
            f"{pair}: {len(fills)} fills, {1e4 * fee / value:.0f} bps fee + "
            f"{1e4 * slip / value:.0f} bps slippage; {note} the {1e4 * COST:.0f} bps assumed"
        )
    return lines


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("test").add_argument("idea", choices=sorted(IDEAS))
    sub.add_parser("evidence").add_argument("through", nargs="?", default="9999", help="YYYY-MM")
    sub.add_parser("review").add_argument(
        "journal", nargs="?", default=str(ROOT / "hydra_order_journal.json")
    )
    a = ap.parse_args(argv)
    if a.cmd == "review":
        print("\n".join(review(json.loads(Path(a.journal).read_text(encoding="utf-8")))))
        return 0
    if a.cmd == "evidence":
        print("\n".join(evidence(a.through)))
        return 0
    ledger = load_ledger()
    if a.cmd == "list":
        for e in ledger:
            print(f"{e['verdict']:5} {e['tested']}  {e['idea']}: {e['what']}")
        done = {e["code"] for e in ledger}
        for n, f in IDEAS.items():
            if fingerprint(f) not in done:
                print(f"new   ----------  {n}: {(inspect.getdoc(f) or '').splitlines()[0]}")
        return 0
    idea = IDEAS[a.idea]
    old = next((e for e in ledger if e["code"] == fingerprint(idea)), None)
    if old:
        print(f"Already tested on {old['tested']}: {old['verdict']}. Not run again.")
        print(json.dumps(old, indent=1))
        return 1
    tape = {c: fetch(c) for c in DESIGN + HELD_OUT}
    result = judge(idea, tape, tries=len(ledger))
    record(a.idea, idea, result)
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
