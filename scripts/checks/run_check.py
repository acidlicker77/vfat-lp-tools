"""One-call wrapper for the scheduled checks: runs technicals.py, options.py and position.py and prints one combined
DATA fields line. Generic: every pool address, range, level and amount comes from the command line.

    python3 -I run_check.py --price P --iv IV --lo LO --hi HI --exit E [position.py options ...]
        [--pool ADDR] [--trail-exit E [--closure]] [--opt-iv IV --opt-days D] [--pack PATH | --no-pack]

- technicals.py --transcript (the TradingView bars already fetched in this session); with --trail-exit it adds the
  trailing-exit suggestion.
- rules.py: strategy rules 22-24 (support zones and re-entry, upper wicks in shadow, the time stop); pass --trend.
- options.py with --opt-iv: on the pack's options chain (open interest fetched from Yahoo on the host, nearest live
  expiry) when the pack is fresh and carries one; otherwise --transcript (the scraped Nasdaq page), which needs
  --opt-days too.
- position.py with every position option passed through (--usdc, --spcx, --pending-aero-usd, --hours or
  --clock-hours/--window-iv, --red, --amber, --start-*, --goal, --pool ...).
- PACK: if a fresh precomputed pack exists (default ../../pack/latest.json, i.e. pack/latest.json at the root of this
  repo's clone; fresh = generated under 30 minutes ago), the on-chain 1h regime, the flow (size-weighted buy share,
  large trades, busiest wallet) and the 5-minute wick checks come from it instead of separate GeckoTerminal fetches,
  and the output says "pack". A stale or missing pack falls back to the live fetches and says why.
Stdlib only.
"""
import argparse, datetime as dt, json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PACK = os.path.join(os.path.dirname(os.path.dirname(HERE)), "pack", "latest.json")
FRESH_S = 30 * 60
SCHEMA = 1
POS_FLAGS = ("usdc", "spcx", "pending-aero-usd", "hours", "clock-hours", "window-iv", "red", "amber", "start-usdc",
             "start-spcx", "start-value", "goal", "big", "trail")


def run(args, timeout=240):
    p = subprocess.run([sys.executable, "-I"] + args, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def data_fields(text):
    """k=v pairs from every 'DATA fields:' line in a script's output (later lines win)."""
    out = {}
    for line in text.splitlines():
        if line.startswith("DATA fields:"):
            for kv in line.split(":", 1)[1].strip().split("|"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    out[k.strip()] = v.strip()
    return out


def trailing_json(text):
    """The JSON object technicals.py prints after its table (last line that starts a JSON block)."""
    i = text.rfind("\n{")
    if i < 0:
        return None
    try:
        return json.loads(text[i + 1:])
    except ValueError:
        return None


def load_pack(path, now=None):
    """(pack, None) if usable, else (None, reason)."""
    if not path or not os.path.exists(path):
        return None, "no pack file"
    try:
        with open(path) as fh:
            pk = json.load(fh)
    except (OSError, ValueError) as e:
        return None, f"pack unreadable ({e})"
    if pk.get("schema") != SCHEMA:
        return None, f"pack schema {pk.get('schema')} (want {SCHEMA})"
    try:
        gen = dt.datetime.strptime(pk["generated_utc"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc).timestamp()
    except (KeyError, ValueError):
        return None, "pack has no generated_utc"
    age = (now or time.time()) - gen
    if age > FRESH_S or age < -300:
        return None, f"pack stale ({age / 60:.0f} min old)"
    return pk, None


def grid_at(block, key, level):
    """Value of a per-level grid list at the grid point at or just above the level (conservative for 'below')."""
    if not block or key not in block or level is None:
        return None
    i = int(-(-(level - block["from"]) // block["step"]))      # ceil
    vals = block[key]
    return vals[i] if 0 <= i < len(vals) else None


def pack_fields(pk, levels):
    """DATA fields and readable lines from a pack, in the same field names position.py/technicals.py use."""
    f, lines = {}, []
    oc = pk.get("onchain1h") or {}
    if "regime" in oc:
        f["regime1hOC"] = oc["regime"]
        lines.append(f"1h ON-CHAIN (pack, pool swap ticks to {oc.get('last_bar_utc')}): vs cloud {oc.get('pricePos')}, "
                     f"Tenkan {oc.get('tenkan')}, Kijun {oc.get('kijun')}, cloud {oc.get('cloudBot')}-{oc.get('cloudTop')}, "
                     f"EMA9/20/50 {oc.get('ema9')}/{oc.get('ema20')}/{oc.get('ema50')}, regime {oc['regime']}")
    fl = pk.get("flow") or {}
    if fl.get("buyShareUsd") is not None:
        f.update(buyUsd=f"{round(fl['buyShareUsd'])}%", bigNet=str(fl["bigNetUsd"]), topWal=f"{round(fl['topWalletShare'])}%")
        lines.append(f"Flow (pack, last {fl['swaps']} swaps over {fl['hours']} h, ${fl['volumeUsd']:,}): buy share by SIZE "
                     f"{fl['buyShareUsd']}% (by count {fl['buyShareCount']}%) | trades >= $10,000: {fl['bigTrades']}, net "
                     f"${fl['bigNetUsd']:+,} | busiest wallet {fl['topWalletShare']}% of volume")
    pr, ho = pk.get("price") or {}, pk.get("holds") or {}
    if ho:
        lines.append(f"5-minute wick check (pack, swap ticks; separate 5-minute holds below each level, last 21 h / "
                     f"{ho.get('lookback_h')} h; level rounded up to the ${ho.get('step')} grid):")
        for name, lv in levels.items():
            if lv is None:
                continue
            a, b = grid_at(ho, "n21", lv), grid_at(ho, "n84", lv)
            if a is None or b is None:
                lines.append(f"  {name:8} ${lv:.2f}: outside the pack grid (unchecked)")
                continue
            f[f"wick{name}"] = f"{a}/{b}"
            lo = pr.get("minLookback")
            gap = round((lo / lv - 1) * 100, 2) if lo else None
            lines.append(f"  {name:8} ${lv:.2f}: held 5 min below {a}x (21 h) / {b}x ({ho.get('lookback_h')} h) | lowest "
                         f"${lo} ({gap:+.2f}% vs level)" if gap is not None else f"  {name:8} ${lv:.2f}: {a}/{b}")
            if name == "Exit" and gap is not None:
                f["gapExit"] = f"{gap}%"
        if pr.get("dd5m_pct") is not None:
            f["dd5m"] = f"{abs(pr['dd5m_pct'])}%"
            lines.append(f"  deepest 5-min-held drop below the prior-24 h high: {abs(pr['dd5m_pct'])}%; lowest 5-min-held "
                         f"price ${pr.get('min5held')}")
    pot = pk.get("pot") or {}
    if "chainAero24h" in pot:
        lines.append(f"On-chain AERO rate (pack, cross-check only; the pot stays vfat weeklyRewards): last hour "
                     f"{pot['chainAeroLastHour']} AERO (x168 = {round(pot['chainAeroLastHour'] * 168):,}/wk), 24 h "
                     f"{pot['chainAero24h']:,} (x7 = {pot['chainAero24h'] * 7:,}/wk) to {pot.get('asof_utc')}")
    vol = (pk.get("vol") or {}).get("ratios")
    if vol:
        lines.append("Window vol / normal IV (pack, information only): "
                     + ", ".join(f"{k} {v}" for k, v in vol.items() if v is not None))
    return f, lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    for k in ("price", "iv", "lo", "hi", "exit"):
        ap.add_argument(f"--{k}", type=float, required=True)
    for k in POS_FLAGS:
        ap.add_argument(f"--{k}", type=float)
    ap.add_argument("--pool")
    ap.add_argument("--trail-exit", type=float, help="current auto-exit: add technicals.py's trailing-exit suggestion")
    ap.add_argument("--closure", action="store_true")
    ap.add_argument("--opt-iv", type=float, help="ATM IV of the scraped expiry: run options.py")
    ap.add_argument("--opt-days", type=float)
    ap.add_argument("--pack", default=DEFAULT_PACK)
    ap.add_argument("--no-pack", action="store_true")
    ap.add_argument("--no-dex", action="store_true")
    ap.add_argument("--trend", help="the check's trend call (green/amber/red) from the last completed closes: rules 22-24")
    a = ap.parse_args(argv)

    pk, why = (None, "pack disabled") if a.no_pack else load_pack(a.pack)
    use_pack = pk is not None and a.pool is not None
    merged, notes = {}, [f"PACK: used ({pk['generated_utc']})" if use_pack else f"PACK: not used – {why}; live fetches"]

    # 1. technicals
    t = [os.path.join(HERE, "technicals.py"), "--transcript", "--price", str(a.price)]
    if a.pool and not use_pack:
        t += ["--gt-pool", a.pool]
    if a.trail_exit:
        t += ["--exit", str(a.trail_exit)] + (["--closure"] if a.closure else [])
    rc, out, err = run(t)
    print("=== technicals.py ===\n" + (out if rc == 0 else f"FAILED ({rc}): {err.strip()[-300:]}"))
    if rc == 0:
        merged.update(data_fields(out))
        tj = trailing_json(out) or {}
        tr = tj.get("trailExit") or {}
        if use_pack and tr.get("action") == "raise":   # the wick check technicals.py does with --gt-pool, from the pack
            n84 = grid_at(pk.get("holds"), "n84", tr.get("suggested"))
            if n84:
                merged["trailStop"], merged["trailAction"] = str(a.trail_exit), "hold"
                notes.append(f"trail: pack shows {n84} 5-minute hold(s) below ${tr['suggested']} in "
                             f"{pk['holds']['lookback_h']} h, so a 5-minute-delay exit there would have fired; keep ${a.trail_exit:.2f}")
            elif n84 is None:
                notes.append(f"trail: ${tr.get('suggested')} is outside the pack grid (wick check unchecked)")

    # 2. options: the pack's chain (Yahoo open interest fetched on the host; days counted to its own expiry) when the
    #    pack is fresh and has one, else the scraped Nasdaq page from this session's transcript
    if a.opt_iv is not None:
        o = (pk or {}).get("options") or {}
        rc = None
        if o.get("expiries"):
            rc, out, err = run([os.path.join(HERE, "options.py"), "--pack-chain", a.pack, "--spot", str(a.price),
                                "--iv", str(a.opt_iv)])
            if rc == 0:
                notes.append(f"options: from the pack ({o.get('source')}, fetched {o.get('fetched_utc')}); "
                             "no Nasdaq scrape needed")
            else:
                notes.append(f"options: pack chain not usable ({err.strip()[-120:]})")
        if rc != 0 and a.opt_days is not None:
            rc, out, err = run([os.path.join(HERE, "options.py"), "--transcript", "--spot", str(a.price),
                                "--iv", str(a.opt_iv), "--days", str(a.opt_days)])
            notes.append("options: from the scraped Nasdaq page")
        if rc is None:
            notes.append("options: no pack chain and no --opt-days; options skipped")
        else:
            print("=== options.py ===\n" + (out if rc == 0 else f"FAILED ({rc}): {err.strip()[-300:]}"))

    # 3. position
    p = [os.path.join(HERE, "position.py"), "--price", str(a.price), "--iv", str(a.iv), "--lo", str(a.lo),
         "--hi", str(a.hi), "--exit", str(a.exit)]
    for k in POS_FLAGS:
        v = getattr(a, k.replace("-", "_"))
        if v is not None:
            p += [f"--{k}", str(v)]
    if a.pool:
        p += ["--pool", a.pool] + (["--no-gecko"] if use_pack else [])
    if a.no_dex:
        p += ["--no-dex"]
    rc, out, err = run(p)
    print("=== position.py ===\n" + (out if rc == 0 else f"FAILED ({rc}): {err.strip()[-300:]}"))
    if rc == 0:
        merged.update(data_fields(out))

    # 3b. strategy rules 22-24 (re-entry at support, upper-wick shadow, time stop) from the same transcript bars
    #     (only with --trend: rule 24 needs the check's trend call; the checks can also run rules.py on its own after it)
    if a.trend:
        r = [os.path.join(HERE, "rules.py"), "--transcript", "--price", str(a.price), "--lo", str(a.lo),
             "--trend", a.trend, "--pack", a.pack]
        rc, out, err = run(r)
        print("=== rules.py (22-24) ===\n" + (out if rc == 0 else f"FAILED ({rc}): {(err or out).strip()[-300:]}"))
        if rc == 0:
            merged.update(data_fields(out))
        else:
            notes.append("rules 22-24: rules.py failed – apply them by hand from the strategy rules")

    # 4. pack blocks
    if use_pack:
        f, lines = pack_fields(pk, {"Exit": a.exit, "BotEdge": a.lo, "Red": a.red, "Trail": a.trail})
        merged.update(f)
        print("=== pack ===\n" + "\n".join(lines))

    print("=== summary ===")
    for n in notes:
        print(n)
    print("DATA fields:", "|".join(f"{k}={v}" for k, v in merged.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
