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

Touch probability: driftless-in-price GBM (log drift -sigma^2/2) with the reflection formula,
time in trading years (session hours / 6.5 / 252; 24 h = 1/252), or for --clock-hours C / 24 / 365.
"""
import argparse, json, math, sys, urllib.request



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
    a.add_argument('--json', action='store_true')
    o = a.parse_args()
    S, sig = o.price, o.iv / 100
    out = {}
    if o.pool and not o.no_dex:
        try:
            out.update(dex(o.pool))
        except Exception as e:
            out['dexError'] = str(e)[:120]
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
    f = [f"{k}={out[k]}" for k in ('dexPrice', 'buy1h', 'buy6h', 'volPace', 'dexLiq', 'pTopEdge', 'pBotEdge', 'pExit', 'pRed', 'value', 'hold', 'inRange') if k in out]
    print('DATA fields:', '|'.join(x.replace('buy1h=', 'buy1h=').rstrip() for x in f))


if __name__ == '__main__':
    main()
