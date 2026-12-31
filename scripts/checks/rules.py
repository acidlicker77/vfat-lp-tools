#!/usr/bin/env python3
"""Strategy rules 22-24 for the scheduled checks (stdlib only). Observation, not advice. Generic: the range,
price and trend come from the command line; bars from this session's transcript (technicals.py's loader).

  python3 -I rules.py --transcript --price P --lo RANGE_BOTTOM [--trend green|amber|red] [--pack PATH]
                      [--levels 148.19,140.75] [--files 1h.json 4h.json 1D.json] [--now 2026-12-31T15:40Z]

Rule 22 – re-entry at support: support/resistance zones where two or more different sources agree within 0.5%
  (1h Kijun, 4h Kijun, Fibonacci levels of the last two 5% swings on 1h, swing highs/lows of the last 15 sessions,
  the pack's put/call walls and biggest OI strikes, --levels). A support is HOLDING when today a completed 1h bar
  reached it (low within 0.5%) and a later completed 1h bar closed above it. Gap-up opens (>1%) and breakouts
  without a retest are flagged.
Rule 23 – upper-wick exhaustion at resistance (SHADOW): a completed 1h or 4h bar of the last 5 sessions whose
  high is within 0.5% of a zone, upper wick >= 2x body and >= 50% of its range, volume above its 20-bar average
  (skipped, and said, when the bars carry no volume). Two at one zone on different bars = candidate.
Rule 24 – time stop: fires when the previous session ended below the range bottom with trend AMBER or worse
  (--trend: the check's call from the last completed closes), today opened below it and the price is still below.
"""
import argparse, json, os, sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import technicals  # noqa: E402

NY = ZoneInfo("America/New_York")
TOL = 0.005
DEFAULT_PACK = os.path.join(os.path.dirname(HERE), "..", "pack", "latest.json")


def rows(b):
    v = b.get("v") or [None] * len(b["c"])
    return [(datetime.fromtimestamp(t, timezone.utc).astimezone(NY), o, h, l, c, vv)
            for t, o, h, l, c, vv in zip(b["t"], b["o"], b["h"], b["l"], b["c"], v)]


def done(bars, hours, now):
    """Completed bars: ended by now, or the session closed (16:00 ET) for that bar's day."""
    out = []
    for x in bars:
        end = x[0] + timedelta(hours=hours)
        close = x[0].replace(hour=16, minute=0, second=0, microsecond=0)
        if end <= now or (now >= close and x[0] < close):
            out.append(x)
    return out


def sessions(b):
    s = []
    for x in b:
        if s and x[0].date() == s[-1][-1][0].date():
            s[-1].append(x)
        else:
            s.append([x])
    return s


def zigzag(b, pct):
    piv, d = [], 0
    hi, lo = (0, b[0][2]), (0, b[0][3])
    for i, x in enumerate(b):
        h, l = x[2], x[3]
        if d >= 0:
            if h >= hi[1]:
                hi = (i, h)
            if l <= hi[1] * (1 - pct) and (d == 1 or hi[1] / lo[1] - 1 >= pct):
                if d == 0:
                    piv.append((lo[0], lo[1], "L"))
                piv.append((hi[0], hi[1], "H")); d = -1; lo = (i, l); continue
        if d <= 0:
            if l <= lo[1]:
                lo = (i, l)
            if h >= lo[1] * (1 + pct) and (d == -1 or hi[1] / lo[1] - 1 >= pct):
                if d == 0:
                    piv.append((hi[0], hi[1], "H"))
                piv.append((lo[0], lo[1], "L")); d = 1; hi = (i, h)
    piv.append((hi[0], hi[1], "H") if d == 1 else (lo[0], lo[1], "L"))
    return piv


def kijun(b, n=26):
    w = b[-n:]
    return (max(x[2] for x in w) + min(x[3] for x in w)) / 2


def pack_levels(path, spot):
    try:
        pk = json.load(open(path))
        exps = (pk.get("options") or {}).get("expiries") or []
    except Exception:
        return [], "no pack options"
    oi = {}
    for e in exps:
        for k, c, p in e.get("chain") or []:
            if abs(k / spot - 1) <= 0.10:
                a = oi.setdefault(k, [0, 0]); a[0] += c or 0; a[1] += p or 0
    if not oi:
        return [], "pack has no chain near the price"
    lv = []
    calls = {k: v[0] for k, v in oi.items() if k >= spot}
    puts = {k: v[1] for k, v in oi.items() if k <= spot}
    if calls:
        lv.append((max(calls, key=calls.get), "call wall", "options"))
    if puts:
        lv.append((max(puts, key=puts.get), "put wall", "options"))
    for k in sorted(oi, key=lambda k: -sum(oi[k]))[:3]:
        lv.append((k, "big strike %g" % k, "options"))
    return lv, "pack options (%s, %d expiries)" % ((pk.get("options") or {}).get("fetched_utc"), len(exps))


def cluster(levels):
    zs, cur = [], []
    for lv in sorted(levels):
        if cur and lv[0] > cur[0][0] * (1 + TOL):
            zs.append(cur); cur = []
        cur.append(lv)
    if cur:
        zs.append(cur)
    out = []
    for z in zs:
        if len({x[2] for x in z}) >= 2:
            ps = [x[0] for x in z]
            out.append({"mid": round(sum(ps) / len(ps), 2), "lo": min(ps), "hi": max(ps),
                        "sources": sorted({x[1] for x in z})})
    return out


def analyse(bars, price, lo, trend, pack, extra, now):
    h1 = done(rows(bars["1h"]), 1, now)
    h4 = done(rows(bars["4h"]), 4, now) if bars.get("4h") else []
    if len(h1) < 40:
        raise SystemExit("rules.py: need at least 40 completed 1h bars")
    sess = sessions(h1)
    today_d = now.date()
    today = sess[-1] if sess[-1][0][0].date() == today_d else []
    prev = sess[-2] if today else sess[-1]
    allbars = rows(bars["1h"])
    open_today = next((x[1] for x in allbars if x[0].date() == today_d), None)
    lines, f = [], {}

    lv = [(kijun(h1), "1h Kijun", "kijun")]
    if len(h4) >= 26:
        lv.append((kijun(h4), "4h Kijun", "kijun"))
    big = zigzag(h1, 0.05)
    for (_, p0, _), (_, p1, _) in ([(big[-3], big[-2]), (big[-2], big[-1])] if len(big) >= 3 else []):
        for r in (0.236, 0.382, 0.5, 0.618, 0.786):
            lv.append((p1 + (p0 - p1) * r, "Fib %.1f%% %.2f-%.2f" % (r * 100, min(p0, p1), max(p0, p1)), "fib"))
    recent = [x for s in sess[-15:] for x in s]
    for i, p, s in zigzag(recent, 0.015)[:-1]:
        lv.append((p, "swing %s %.2f %s" % ("high" if s == "H" else "low", p, recent[i][0].strftime("%d %b")), "swing"))
    ol, onote = pack_levels(pack, price)
    lv += ol
    lv += [(float(x), "level %s" % x, "given") for x in extra]
    zones = cluster(lv)
    sup = sorted([z for z in zones if z["mid"] <= price * (1 + TOL)], key=lambda z: -z["mid"])[:3]
    res = sorted([z for z in zones if z["mid"] > price * (1 + TOL)], key=lambda z: z["mid"])[:3]

    # ---- rule 22
    lines.append("RULE 22 – re-entry at support (%s)" % onote)
    held = None
    for z in sup:
        k = next((i for i, x in enumerate(today) if x[3] <= z["hi"] * (1 + TOL)), None)
        st = "not tested today"
        if today and today[-1][4] < z["lo"]:
            st = "broken (last 1h close below)"
        elif k is not None:
            st = "HOLDING" if any(x[4] > z["hi"] for x in today[k:]) else "touched, no 1h close above yet"
        if st == "HOLDING" and price < z["lo"]:
            st = "was holding, price now below"
        if st == "HOLDING" and held is None:
            held = z
        lines.append("  support %.2f (%.2f-%.2f, %+.1f%%): %s – %s" % (z["mid"], z["lo"], z["hi"],
                     (z["mid"] / price - 1) * 100, st, "; ".join(z["sources"])))
    if not sup:
        lines.append("  no support zone within reach")
    gap = open_today / prev[-1][4] - 1 if open_today else 0.0
    f["r22gap"] = "y" if gap > 0.01 else "n"
    if gap > 0.01:
        lines.append("  today opened %+.1f%% (gap up): the open is not a re-entry bar" % (gap * 100))
    brk = "n"
    for z in res + [z for z in zones if z["hi"] < price and prev[-1][4] < z["lo"]]:
        if today and prev[-1][4] < z["lo"] and today[-1][4] > z["hi"]:
            rt = any(x[3] <= z["hi"] * 1.003 for x in today[1:])
            brk = "retest" if rt else "noretest"
            lines.append("  broke above %.2f today – %s" % (z["mid"], "retest held" if rt else "no retest yet: wait"))
    f["r22brk"] = brk
    f["r22"] = "met" if held and gap <= 0.01 and brk != "noretest" else "not"
    f["r22zone"] = "%.2f" % held["mid"] if held else (("%.2f" % sup[0]["mid"]) if sup else "na")
    lines.append("  => rule 22 %s%s" % ("MET at %.2f" % held["mid"] if f["r22"] == "met" else "not met",
                 "" if f["r22"] == "met" else (" (nearest support %s)" % f["r22zone"])))

    # ---- rule 23 (shadow)
    lines.append("RULE 23 – upper wicks at resistance (SHADOW, report only)")
    since = sess[-5][0][0] if len(sess) >= 5 else sess[0][0][0]
    novol = not any(x[5] for x in h1)
    ev = []
    for tf, b in (("1h", h1), ("4h", h4)):
        for i, x in enumerate(b):
            if x[0] < since or i < 20:
                continue
            _, o, h, l, c, v = x
            rng, body, wick = h - l, abs(c - o), h - max(o, c)
            if rng <= 0 or wick < 2 * body or wick < 0.5 * rng:
                continue
            if not novol:
                avg = sum((y[5] or 0) for y in b[i - 20:i]) / 20
                if not v or v <= avg:
                    continue
            z = next((z for z in zones if abs(h / z["mid"] - 1) <= TOL), None)
            if z:
                ev.append((tf, x[0], h, wick / rng, z["mid"]))
    per = {}
    for tf, t, h, wr, zm in ev:
        lines.append("  %s bar %s ET: high %.2f, wick %.0f%% of range, at zone %.2f" % (tf, t.strftime("%d %b %H:%M"), h, wr * 100, zm))
        per.setdefault(zm, set()).add((t.date(), t.hour >= 13))
    cand = [zm for zm, s in per.items() if len(s) >= 2]
    f["r23"] = "cand" if cand else ("note" if ev else "none")
    f["r23zone"] = "%.2f" % (cand[0] if cand else ev[-1][4]) if ev else "na"
    if novol:
        lines.append("  (bars carry no volume: volume filter skipped)")
    lines.append("  => %s" % ("EXIT-OR-TRIM CANDIDATE at %s (shadow; the user decides)" % f["r23zone"] if cand else
                              "a note at %s" % f["r23zone"] if ev else "no qualifying wick in 5 sessions"))

    # ---- rule 24
    lines.append("RULE 24 – time stop when out of range below")
    pc = prev[-1][4]
    c1 = pc < lo and trend in ("amber", "red")
    c2 = open_today is not None and open_today < lo
    c3 = price < lo
    lines.append("  previous session close %.2f %s range bottom %.2f, trend %s: %s" % (pc, "<" if pc < lo else ">=", lo, trend, "y" if c1 else "n"))
    lines.append("  today's open %s: %s" % ("%.2f" % open_today if open_today else "not yet", "y" if c2 else "n"))
    lines.append("  price now %.2f: %s" % (price, "below" if c3 else "not below"))
    f["r24"] = "fire" if (c1 and c2 and c3) else "no"
    f["r24arm"] = "y" if (price < lo and trend in ("amber", "red")) else "n"
    lines.append("  => %s" % ("FIRES: decision point – exit to USDC, or hold with a stated reason (the user decides)"
                              if f["r24"] == "fire" else "does not fire"))
    lines.append("resistance zones: " + ("; ".join("%.2f (%s)" % (z["mid"], ", ".join(z["sources"])) for z in res) or "none"))
    return lines, f


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--transcript", action="store_true")
    ap.add_argument("--files", nargs="*")
    ap.add_argument("--symbol", default="NASDAQ:SPCX")
    ap.add_argument("--price", type=float, required=True)
    ap.add_argument("--lo", type=float, required=True, help="range bottom")
    ap.add_argument("--trend", default="na", help="the check's trend call from the last completed closes")
    ap.add_argument("--pack", default=DEFAULT_PACK)
    ap.add_argument("--levels", default="")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    bars = technicals.from_files(a.files) if a.files else technicals.from_transcript(a.symbol)
    if not bars.get("1h"):
        print("rules.py: no 1h bars found"); return 1
    now = (datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)).astimezone(NY)
    lines, f = analyse(bars, a.price, a.lo, a.trend.lower(), a.pack,
                       [x for x in a.levels.split(",") if x.strip()], now)
    print("\n".join(lines))
    print("DATA fields:", "|".join("%s=%s" % kv for kv in f.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
