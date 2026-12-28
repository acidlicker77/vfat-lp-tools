"""Concentrated-liquidity position maths, on-chain flow and barrier-touch probabilities, in one call.

    python3 -I position.py --price P --iv IV --lo LO --hi HI --exit EXIT \
        [--usdc U --spcx X --pending-aero-usd A] [--start-usdc SU --start-spcx SX --start-value SV --goal G] \
        [--pool BASE_POOL_ADDRESS] [--hours H | --clock-hours C [--window-iv W]] [--red R] [--amber M] [--json]

--price        current price of the volatile token in the stablecoin
--iv           the "normal" annualised IV in % (252-trading-day convention, as quoted)
--lo/--hi      the position's range; --exit an auto-exit price (all required, nothing is stored here)
--usdc/--spcx  the position's current stablecoin / volatile-token amounts
--start-*      the starting amounts and value used for value-vs-holding-only; --goal a target value
--pool         Base pool address for DexScreener flow (omit to skip the fetch)
--hours        trading hours left in the session window (6.5 before the open; 0 after the close)
--clock-hours  instead of --hours: a window of C clock hours on the 24/7 on-chain market (e.g. 7.5 from
               the 6am check to the pre-open check), timed on a 365-day year like TradingCalc's
               daysToExpiry = C/24
--window-iv    IV in % for that window only (e.g. half the normal IV overnight); default --iv.
               The next-24 h figure always uses --iv over one trading day.

Prints: DexScreener flow (price, momentum, buy share 1h/6h, volume pace, liquidity), value vs
holding-only, progress to the goal, distances to the edges/auto-exit/levels, and touch
probabilities for the session and the next 24 h, plus the DATA-line fields.

--gecko        on by default with --pool (--no-gecko to skip): also read GeckoTerminal data (3 calls; keyed CoinGecko
               on-chain API first, keyless GeckoTerminal fallback paced 7 s apart):
               size-weighted buy share of the last 300 swaps, large trades (--big USD, default 10000),
               the busiest wallet's share, and 5-minute wick checks: how often the price HELD 5 minutes
               below the auto-exit / bottom edge / RED / --trail levels (1-min bars ~21 h: runs of 5+ closes
               below; 5-min bars ~3.5 days: whole bars below), the closest approach to each level, and the
               deepest drop below the prior-24 h high close that held a full 5 minutes (dd5m).
--trail        a trailing-exit candidate level to wick-check as well

Touch probability: driftless-in-price GBM (log drift -sigma^2/2) with the reflection formula,
time in trading years (session hours / 6.5 / 252; 24 h = 1/252), or for --clock-hours C / 24 / 365.
"""
import argparse, json, math, sys, time, urllib.error, urllib.request



def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def p_touch(s, b, sigma, t):
    """Probability that price starting at s touches barrier b within t years (trading)."""
    if t <= 0 or sigma <= 0:
        return 0.0
    if b == s:
        return 1.0
    x = math.log(b / s)
    nu = -0.5 * sigma ** 2
    st = sigma * math.sqrt(t)
    if x > 0:
        p = ncdf((-x + nu * t) / st) + math.exp(2 * nu * x / sigma ** 2) * ncdf((-x - nu * t) / st)
    else:
        p = ncdf((x - nu * t) / st) + math.exp(2 * nu * x / sigma ** 2) * ncdf((x + nu * t) / st)
    return max(0.0, min(1.0, p))


def dex(pool):
    req = urllib.request.Request(f'https://api.dexscreener.com/latest/dex/pairs/base/{pool}', headers={'User-Agent': 'lp-tools/1.0'})
    d = json.load(urllib.request.urlopen(req, timeout=20))
    p = (d.get('pairs') or [d.get('pair')])[0]
    tx, vol = p['txns'], p['volume']
    share = lambda k: round(100 * tx[k]['buys'] / max(1, tx[k]['buys'] + tx[k]['sells']))
    pace = vol['h1'] / (vol['h24'] / 24) if vol.get('h24') else None
    return {'dexPrice': float(p['priceUsd']), 'chg': p.get('priceChange', {}), 'buy1h': share('h1'), 'buy6h': share('h6'),
            'buy24h': share('h24'), 'volPace': round(pace, 2) if pace else None, 'vol24h': round(vol['h24']),
            'dexLiq': round((p.get('liquidity') or {}).get('usd') or 0)}


# ---------- GeckoTerminal on-chain data: keyed CoinGecko API first, keyless fallback ----------
# The keyed source needs a CoinGecko (demo) API key; none is stored here. In the check environment a
# network proxy adds it to requests for api.coingecko.com. Without a key that source fails (401) and the
# keyless GeckoTerminal API is used, paced to ~10 calls/min (7 s apart, shared across scripts by a stamp file).
GT_SOURCES = (('coingecko', 'https://api.coingecko.com/api/v3/onchain/networks/base/', 2.2, 2),
              ('geckoterminal', 'https://api.geckoterminal.com/api/v2/networks/base/', 7.0, 4))
GT_USED = []


def _gt_pace(name, gap):
    import os, tempfile, time
    stamp = os.path.join(tempfile.gettempdir(), f'lp-tools-{name}-last')
    try:
        wait = float(open(stamp).read()) + gap - time.time()
    except Exception:
        wait = 0
    if wait > 0:
        time.sleep(wait)
    try:
        open(stamp, 'w').write(repr(time.time()))
    except Exception:
        pass


def gt_fetch(path):
    """path under networks/base/, e.g. 'pools/<addr>/trades'. Returns the parsed JSON."""
    import json, time, urllib.error, urllib.request
    err = None
    for name, base, gap, tries in GT_SOURCES:
        for attempt in range(tries):
            _gt_pace(name, gap)
            try:
                req = urllib.request.Request(base + path, headers={'Accept': 'application/json', 'User-Agent': 'lp-tools/1.0'})
                data = json.load(urllib.request.urlopen(req, timeout=25))
                GT_USED.append(name)
                return data
            except urllib.error.HTTPError as e:
                err = e
                if e.code == 429 and attempt < tries - 1:
                    time.sleep(20 if name == 'geckoterminal' else 5)
                    continue
                break
            except Exception as e:
                err = e
                break
    raise err


def gt_get(path):
    return gt_fetch('pools/' + path)


def gecko_flow(pool, big=10000.0):
    rows = [x['attributes'] for x in gt_get(f'{pool}/trades')['data']]
    vol = lambda r: float(r.get('volume_in_usd') or 0)
    buy = sum(vol(r) for r in rows if r['kind'] == 'buy'); sell = sum(vol(r) for r in rows if r['kind'] == 'sell')
    ts = sorted(r['block_timestamp'] for r in rows)
    from datetime import datetime
    span = (datetime.fromisoformat(ts[-1].replace('Z', '+00:00')) - datetime.fromisoformat(ts[0].replace('Z', '+00:00'))).total_seconds() / 60
    bigb = [vol(r) for r in rows if r['kind'] == 'buy' and vol(r) >= big]
    bigs = [vol(r) for r in rows if r['kind'] == 'sell' and vol(r) >= big]
    w = {}
    for r in rows:
        k = (r.get('tx_from_address') or '').lower(); w[k] = w.get(k, 0) + vol(r)
    tot = buy + sell
    return {'buyUsd': round(100 * buy / tot) if tot else None, 'buyCnt': round(100 * sum(r['kind'] == 'buy' for r in rows) / len(rows)),
            'flowMin': round(span), 'flowVol': round(tot), 'flowTo': ts[-1][:16].replace('T', ' '),
            'bigBuys': len(bigb), 'bigSells': len(bigs), 'bigNet': round(sum(bigb) - sum(bigs)),
            'topWal': round(100 * max(w.values()) / tot) if tot else None}


def _filled(rows, step):
    rows = sorted(rows, key=lambda r: r[0]); out = []
    for r in rows:
        while out and r[0] - out[-1][0] > step:          # no swaps in a bar: price unchanged
            c = out[-1][4]; out.append([out[-1][0] + step, c, c, c, c])
        out.append(r[:5])
    return out


def gecko_wicks(pool, levels):
    m1 = _filled(gt_get(f'{pool}/ohlcv/minute?aggregate=1&limit=1000&currency=token')['data']['attributes']['ohlcv_list'], 60)
    m5 = _filled(gt_get(f'{pool}/ohlcv/minute?aggregate=5&limit=1000&currency=token')['data']['attributes']['ohlcv_list'], 300)
    res = {'m1Hours': round((m1[-1][0] - m1[0][0]) / 3600, 1), 'm5Days': round((m5[-1][0] - m5[0][0]) / 86400, 1)}
    for name, lv in levels.items():
        runs, run = 0, 0
        for r in m1:
            run = run + 1 if r[4] < lv else 0
            if run == 5:
                runs += 1
        held5 = sum(1 for r in m5 if r[2] < lv)
        lo = min(r[3] for r in m5)
        res[name] = {'level': round(lv, 2), 'holds1m': runs, 'holds5m': held5, 'minLow': round(lo, 2), 'gapPct': round((lo / lv - 1) * 100, 2)}
    dd, at = 0.0, None
    for i in range(1, len(m5)):
        ref = max(r[4] for r in m5[max(0, i - 288):i])
        d = (ref - m5[i][2]) / ref
        if d > dd:
            dd, at = d, m5[i][0]
    res['dd5mPct'] = round(dd * 100, 2)
    from datetime import datetime, timezone
    res['dd5mAt'] = datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%d %H:%M') if at else None
    return res


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--price', type=float, required=True)
    a.add_argument('--usdc', type=float)
    a.add_argument('--spcx', type=float)
    a.add_argument('--pending-aero-usd', type=float, default=0.0)
    a.add_argument('--iv', type=float, required=True)
    a.add_argument('--hours', type=float, default=6.5)
    a.add_argument('--clock-hours', type=float)
    a.add_argument('--window-iv', type=float)
    a.add_argument('--lo', type=float, required=True)
    a.add_argument('--hi', type=float, required=True)
    a.add_argument('--exit', type=float, required=True)
    a.add_argument('--start-usdc', type=float)
    a.add_argument('--start-spcx', type=float)
    a.add_argument('--start-value', type=float)
    a.add_argument('--goal', type=float)
    a.add_argument('--pool')
    a.add_argument('--red', type=float)
    a.add_argument('--amber', type=float)
    a.add_argument('--no-dex', action='store_true')
    a.add_argument('--gecko', action='store_true', help='kept for compatibility; on by default with --pool')
    a.add_argument('--no-gecko', action='store_true')
    a.add_argument('--big', type=float, default=10000.0)
    a.add_argument('--trail', type=float)
    a.add_argument('--json', action='store_true')
    o = a.parse_args()
    S, sig = o.price, o.iv / 100
    out = {}
    if o.pool and not o.no_dex:
        try:
            out.update(dex(o.pool))
        except Exception as e:
            out['dexError'] = str(e)[:120]
    if o.pool and not o.no_gecko:
        try:
            out['gecko'] = gecko_flow(o.pool, o.big)
        except Exception as e:
            out['geckoError'] = 'trades: ' + str(e)[:100]
        lvls = {'Exit': o.exit, 'BotEdge': o.lo}
        if o.red:
            lvls['Red'] = o.red
        if o.trail:
            lvls['Trail'] = o.trail
        try:
            out['wicks'] = gecko_wicks(o.pool, lvls)
        except Exception as e:
            out['geckoError'] = (out.get('geckoError', '') + ' bars: ' + str(e)[:100]).strip()
    inr = o.lo <= S <= o.hi
    out.update(inRange='yes' if inr else 'no',
               distTop=round((o.hi / S - 1) * 100, 2), distBot=round((o.lo / S - 1) * 100, 2), distExit=round((o.exit / S - 1) * 100, 2))
    if o.usdc is not None and o.spcx is not None:
        val = o.usdc + o.spcx * S + o.pending_aero_usd
        out.update(value=round(val), spcxShare=round(100 * o.spcx * S / max(1e-9, o.usdc + o.spcx * S)))
        if o.start_usdc is not None and o.start_spcx is not None:
            hold = o.start_usdc + o.start_spcx * S
            out.update(hold=round(hold), vsHold=round(val - hold), vsHoldPct=round((val / hold - 1) * 100, 2))
        if o.start_value:
            out['vsStart'] = round(val - o.start_value)
            if o.goal and o.goal > o.start_value:
                out.update(toGoal=round(o.goal - val), goalPct=round((val - o.start_value) / (o.goal - o.start_value) * 100, 1))
    ts, t24 = o.hours / 6.5 / 252, 1 / 252
    sigw = (o.window_iv if o.window_iv is not None else o.iv) / 100
    if o.clock_hours is not None:
        ts = o.clock_hours / 24 / 365
        wlabel = f"window {o.clock_hours}h clock at IV {o.window_iv if o.window_iv is not None else o.iv}%"
    else:
        wlabel = f"session {o.hours}h at IV {o.window_iv if o.window_iv is not None else o.iv}%"
    out['window'] = wlabel
    out['asOf'] = time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime())
    out['pWinH'] = o.clock_hours if o.clock_hours is not None else o.hours
    lv = {'TopEdge': o.hi, 'BotEdge': o.lo, 'Exit': o.exit}
    if o.red:
        lv['Red'] = o.red
    if o.amber:
        lv['Amber'] = o.amber
    probs = {}
    for k, b in lv.items():
        hit_now = (S >= b) if k == 'TopEdge' else (S <= b)
        ps = 100.0 if hit_now else 100 * p_touch(S, b, sigw, ts)
        p24 = 100.0 if hit_now else 100 * p_touch(S, b, sig, t24)
        probs[k] = (round(ps), round(p24))
        out[f'p{k}'] = round(ps)
    sd1 = S * sig / math.sqrt(252)
    out['sigma1d'] = round(sd1, 2)
    out['band68_1d'] = f'{S - sd1:.2f}-{S + sd1:.2f}'
    out['band90_1d'] = f'{S - 1.645 * sd1:.2f}-{S + 1.645 * sd1:.2f}'
    if o.json:
        print(json.dumps(out))
        return
    if 'dexPrice' in out:
        c = out['chg']
        print(f"DexScreener: ${out['dexPrice']:.2f} | 5m {c.get('m5')}% 1h {c.get('h1')}% 6h {c.get('h6')}% 24h {c.get('h24')}% | "
              f"buy share 1h {out['buy1h']}% 6h {out['buy6h']}% 24h {out['buy24h']}% | vol pace {out['volPace']} | vol24h ${out['vol24h']:,} | liq ${out['dexLiq']:,}")
    elif 'dexError' in out:
        print('DexScreener failed:', out['dexError'])
    if 'gecko' in out:
        g = out['gecko']
        print(f"GeckoTerminal flow via {'/'.join(dict.fromkeys(GT_USED))} (last 300 swaps, {g['flowMin']} min to {g['flowTo']} UTC, ${g['flowVol']:,}): buy share by SIZE {g['buyUsd']}% "
              f"(by count {g['buyCnt']}%) | trades >= ${o.big:,.0f}: {g['bigBuys']} buys / {g['bigSells']} sells, net ${g['bigNet']:+,} | busiest wallet {g['topWal']}% of volume")
    if 'wicks' in out:
        w = out['wicks']
        print(f"5-minute wick check (1-min bars {w['m1Hours']} h, 5-min bars {w['m5Days']} d):")
        for k, v in w.items():
            if isinstance(v, dict):
                print(f"  {k:8} ${v['level']:.2f}: held 5 min below {v['holds1m']}x (1-min, last {w['m1Hours']} h) / {v['holds5m']} whole 5-min bars below "
                      f"(last {w['m5Days']} d) | lowest ${v['minLow']:.2f} ({v['gapPct']:+.2f}% vs level)")
        print(f"  deepest 5-min-held drop below the prior-24 h high close: {w['dd5mPct']}% (at {w['dd5mAt']} UTC)")
        print("  Read: 'held 5 min below' = a 5-minute-delay auto-exit at that level WOULD have fired in that window. "
              "Buy share by size beats trade counts but covers only the last ~300 swaps (~2 h).")
    if 'geckoError' in out:
        print('GeckoTerminal failed:', out['geckoError'])
    print(f"Price ${S:.2f}: in range {out['inRange']} | top ${o.hi} ({out['distTop']:+.2f}%) | bottom ${o.lo} ({out['distBot']:+.2f}%) | auto-exit ${o.exit} ({out['distExit']:+.2f}%)")
    if 'value' in out:
        line = f"Value ${out['value']:,}"
        if 'hold' in out:
            line += f" vs holding-only ${out['hold']:,} ({out['vsHold']:+,} / {out['vsHoldPct']:+.2f}%)"
        if 'vsStart' in out:
            line += f" | vs start ${out['vsStart']:+,}"
        if 'toGoal' in out:
            line += f" | to goal ${o.goal:,.0f}: ${out['toGoal']:,} ({out['goalPct']}% of the way)"
        print(line + f" | volatile-token share {out['spcxShare']}%")
    print(f"1-day 1σ at IV {o.iv}%: ±${sd1:.2f} → 68% {out['band68_1d']} | 90% {out['band90_1d']}")
    print(f"Touch probability ({wlabel} / next 24h at IV {o.iv}%):")
    for k, (ps, p24) in probs.items():
        print(f"  {k:8} ${lv[k]:.2f}: {ps}% / {p24}%")
    f = [f"{k}={out[k]}" for k in ('asOf', 'pWinH', 'dexPrice', 'buy1h', 'buy6h', 'volPace', 'dexLiq', 'pTopEdge', 'pBotEdge', 'pExit', 'pRed', 'value', 'hold', 'inRange') if k in out]
    if 'gecko' in out:
        g = out['gecko']; f += [f"buyUsd={g['buyUsd']}%", f"bigNet={g['bigNet']}", f"topWal={g['topWal']}%"]
    if 'wicks' in out:
        w = out['wicks']
        f += [f"wick{k}={v['holds1m']}/{v['holds5m']}" for k, v in w.items() if isinstance(v, dict)]
        f += [f"gapExit={w['Exit']['gapPct']}%", f"dd5m={w['dd5mPct']}%"]
    print('DATA fields:', '|'.join(x.replace('buy1h=', 'buy1h=').rstrip() for x in f))


if __name__ == '__main__':
    main()
