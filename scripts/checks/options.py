"""Max pain and dealer-gamma profile for the nearest SPCX expiry, from the Nasdaq option-chain page.

Usage (inside a Claude Code session, after Firecrawl-scraping
https://www.nasdaq.com/market-activity/stocks/spcx/option-chain with formats ["markdown"]):

    python3 -I options.py --transcript --spot 152.1 --iv 34 --days 1
    python3 -I options.py --file chain.md --spot 152.1 --iv 34 --days 1   # saved markdown instead
    python3 -I options.py --cboe chain.json[.gz] [--expiry YYYY-MM-DD] [--spot ..] [--iv ..] [--days ..]
        Cboe delayed-quotes JSON (cdn.cboe.com/api/global/delayed_quotes/options/SPCX.json) instead of the Nasdaq page:
        every expiry and strike. Spot, ATM IV and days default to the file's own values (current price, the mean IV of
        the call and put at the strike nearest spot, days to 16:00 ET on the expiry); the nearest expiry by default.
        The result also lists max pain and ATM IV for every expiry ("byExpiry").
    add --json for machine-readable output only

--iv is the ATM IV in % for that expiry (read it from the Cboe quote table); --days is calendar
days to expiry (use 0.5 on expiry day before the close). Gamma uses one IV for every strike – an
estimate from delayed public data, as stated in docs/methodology.md section 6.
Written 21 Dec 2026 against the live page layout:
| | Dec 21 | callLast | chg | bid | ask | callVol | callOI | itm | [strike](url) | putLast | chg | bid | ask | putVol | putOI | itm |
"""
import argparse, glob, json, math, os, re, sys

ROW = re.compile(r'^\|\s*\|\s*([A-Z][a-z]{2} \d{1,2})\s*\|(.*)$')
EXP = re.compile(r'\|\s*([A-Z][a-z]+ \d{1,2}, \d{4})\s*\|')


def num(x):
    x = x.strip().replace(',', '')
    try:
        return float(x)
    except ValueError:
        return None


def parse(md):
    exp = EXP.search(md)
    rows = []
    for line in md.splitlines():
        m = ROW.match(line.strip())
        if not m:
            continue
        cells = [c.strip() for c in m.group(2).split('|')]
        # cells: callLast chg bid ask callVol callOI itm [strike] putLast chg bid ask putVol putOI itm
        if len(cells) < 15:
            continue
        sm = re.search(r'\[([\d.,]+)\]', cells[7]) or re.search(r'([\d.]+)', cells[7])
        if not sm:
            continue
        k = num(sm.group(1))
        rows.append({'strike': k, 'callVol': num(cells[4]) or 0, 'callOI': num(cells[5]) or 0,
                     'putVol': num(cells[12]) or 0, 'putOI': num(cells[13]) or 0})
    return (exp.group(1) if exp else 'unknown'), sorted(rows, key=lambda r: r['strike'])


OCC = re.compile(r'^([A-Z.]+?)(\d{6})([CP])(\d{8})$')


def load_cboe(path):
    import gzip
    raw = (gzip.open if path.endswith('.gz') else open)(path, 'rb').read()
    d = json.loads(raw)
    data = d.get('data', d)
    by = {}
    for o in data.get('options') or []:
        m = OCC.match(o.get('option', ''))
        if not m:
            continue
        exp = '20' + m.group(2)[:2] + '-' + m.group(2)[2:4] + '-' + m.group(2)[4:]
        k = int(m.group(4)) / 1000
        r = by.setdefault(exp, {}).setdefault(k, {'strike': k, 'callVol': 0, 'callOI': 0, 'putVol': 0, 'putOI': 0})
        side = 'call' if m.group(3) == 'C' else 'put'
        r[side + 'Vol'] = float(o.get('volume') or 0)
        r[side + 'OI'] = float(o.get('open_interest') or 0)
        r[side + 'IV'] = float(o.get('iv') or 0)
    spot = data.get('current_price') or data.get('close')
    return {e: sorted(v.values(), key=lambda r: r['strike']) for e, v in sorted(by.items())}, spot


def days_to(exp):
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    y, m, dd = map(int, exp.split('-'))
    t = datetime(y, m, dd, 16, 0, tzinfo=ZoneInfo('America/New_York'))
    return max((t - datetime.now(timezone.utc)).total_seconds() / 86400, 0.02)


def atm_iv(rows, spot):
    r = min(rows, key=lambda r: abs(r['strike'] - spot))
    ivs = [r.get(x) for x in ('callIV', 'putIV') if r.get(x)]
    return round(100 * sum(ivs) / len(ivs), 1) if ivs else None


def max_pain(rows):
    strikes = [r['strike'] for r in rows]
    pain = {P: sum(r['callOI'] * max(P - r['strike'], 0) + r['putOI'] * max(r['strike'] - P, 0) for r in rows) for P in strikes}
    return min(pain, key=pain.get) if pain else None


def from_transcript():
    files = sorted(glob.glob(os.path.expanduser('~/.claude/projects/**/*.jsonl'), recursive=True),
                   key=os.path.getmtime, reverse=True)
    for f in files[:3]:
        best = None
        for line in open(f, errors='ignore'):
            if 'Option Chain' not in line or 'Open Int' not in line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            msg = d.get('message') if isinstance(d, dict) else None
            content = msg.get('content') if isinstance(msg, dict) else None
            if not isinstance(content, list):
                continue
            for blk in content:
                if not isinstance(blk, dict) or blk.get('type') != 'tool_result':
                    continue
                c = blk.get('content')
                texts = [x.get('text', '') for x in c if isinstance(x, dict)] if isinstance(c, list) else [c or '']
                for tx in texts:
                    try:
                        md = json.loads(tx).get('markdown', '')
                    except Exception:
                        md = tx
                    if 'Open Int' in md and 'option-chain' in md:
                        best = md
        if best:
            return best
    return None


def bs_gamma(S, K, iv, T):
    if T <= 0 or iv <= 0:
        return 0.0
    d1 = (math.log(S / K) + 0.5 * iv * iv * T) / (iv * math.sqrt(T))
    return math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (S * iv * math.sqrt(T))


def analyse(rows, spot, iv, days):
    strikes = [r['strike'] for r in rows]
    # max pain: strike (as settlement price) that minimises total intrinsic value paid to holders
    pain = {}
    for P in strikes:
        pain[P] = sum(r['callOI'] * max(P - r['strike'], 0) + r['putOI'] * max(r['strike'] - P, 0) for r in rows) * 100
    mp = min(pain, key=pain.get)
    T = max(days, 0.05) / 365; s = iv / 100
    def net_gex(S):
        return sum((r['callOI'] - r['putOI']) * bs_gamma(S, r['strike'], s, T) for r in rows) * 100 * S * S * 0.01
    per = sorted(((r['strike'], (r['callOI'] - r['putOI']) * bs_gamma(spot, r['strike'], s, T) * 100 * spot * spot * 0.01)
                  for r in rows), key=lambda x: -x[1])
    lo, hi = min(strikes), max(strikes)
    grid = [lo + (hi - lo) * i / 400 for i in range(401)]
    vals = [net_gex(S) for S in grid]
    flips = [round((grid[i] + grid[i + 1]) / 2, 2) for i in range(400) if vals[i] * vals[i + 1] < 0]
    flip_below = max([f for f in flips if f <= spot], default=None)
    flip_above = min([f for f in flips if f > spot], default=None)
    top_call = sorted(rows, key=lambda r: -r['callOI'])[:5]
    top_put = sorted(rows, key=lambda r: -r['putOI'])[:5]
    return {
        'spot': spot, 'ivUsed': iv, 'daysToExpiry': days, 'strikes': len(rows),
        'strikeRange': [lo, hi], 'chainCutOffAbove': hi < spot * 1.08,
        'totalCallOI': int(sum(r['callOI'] for r in rows)), 'totalPutOI': int(sum(r['putOI'] for r in rows)),
        'maxPain': mp,
        'topCallOI': [(r['strike'], int(r['callOI'])) for r in top_call],
        'topPutOI': [(r['strike'], int(r['putOI'])) for r in top_put],
        'netGexAtSpot_$perPct': round(net_gex(spot)),
        'regimeAtSpot': 'positive (dealers damp moves)' if net_gex(spot) > 0 else 'negative (dealers amplify moves)',
        'largestPositiveGammaStrikes': [(k, round(v)) for k, v in per[:3] if v > 0],
        'largestNegativeGammaStrikes': [(k, round(v)) for k, v in per[::-1][:3] if v < 0],
        'gammaFlipBelowSpot': flip_below, 'gammaFlipAboveSpot': flip_above, 'allFlips': flips,
    }


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--transcript', action='store_true')
    ap.add_argument('--file')
    ap.add_argument('--cboe', help='Cboe delayed-quotes JSON file (optionally .gz) instead of the Nasdaq page')
    ap.add_argument('--expiry', help='with --cboe: YYYY-MM-DD (default: the nearest expiry with open interest)')
    ap.add_argument('--spot', type=float)
    ap.add_argument('--iv', type=float, help='ATM IV in percent')
    ap.add_argument('--days', type=float, help='calendar days to expiry')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--pack-chain', help='check pack JSON (its "options" block: open interest from Yahoo, fetched on the '
                                         'host) instead of the Nasdaq page; needs --spot and --iv')
    a = ap.parse_args()
    if a.pack_chain:
        o = (json.load(open(a.pack_chain)).get('options') or {})
        live = [x for x in o.get('expiries', []) if days_to(x['expiry']) > 0.02 and (x['callOI'] or x['putOI'])]
        if not live or a.spot is None or a.iv is None:
            sys.exit('pack has no live options expiry' if not live else '--spot and --iv are required with --pack-chain')
        x = min(live, key=lambda e: e['expiry'])
        rows = [{'strike': float(k), 'callOI': float(c), 'putOI': float(p)} for k, c, p in x['chain']]
        days = a.days or round(days_to(x['expiry']), 2)
        res = {'expiry': x['expiry'], 'source': f"pack ({o.get('source')}, fetched {o.get('fetched_utc')}, "
                                                  f"{o.get('age_h')} h before the pack)", **analyse(rows, a.spot, a.iv, days),
               'byExpiry': [{'expiry': e['expiry'], 'maxPain': e['maxPain'], 'callOI': e['callOI'], 'putOI': e['putOI']}
                            for e in live]}
        print(json.dumps(res, default=str, indent=None if a.json else 1))
        sys.exit(0)
    if a.cboe:
        chains, fspot = load_cboe(a.cboe)
        live = {e: r for e, r in chains.items() if sum(x['callOI'] + x['putOI'] for x in r) > 0 and days_to(e) > 0.02}
        if not live:
            sys.exit('Cboe file has no options with open interest.')
        exp = a.expiry or min(live)
        if exp not in chains:
            sys.exit(f'expiry {exp} not in the file; have {", ".join(chains)}')
        spot = a.spot or float(fspot)
        rows = chains[exp]
        iv = a.iv or atm_iv(rows, spot)
        days = a.days or round(days_to(exp), 2)
        res = {'expiry': exp, 'source': 'cboe', **analyse(rows, spot, iv, days),
               'byExpiry': [{'expiry': e, 'maxPain': max_pain(r), 'atmIV': atm_iv(r, spot),
                             'callOI': int(sum(x['callOI'] for x in r)), 'putOI': int(sum(x['putOI'] for x in r))}
                            for e, r in live.items()]}
        print(json.dumps(res, default=str, indent=None if a.json else 1))
        sys.exit(0)
    if a.spot is None or a.iv is None or a.days is None:
        sys.exit('--spot, --iv and --days are required with the Nasdaq page')
    md = open(a.file).read() if a.file else from_transcript()
    if not md:
        sys.exit('No Nasdaq option-chain page found. Scrape it with Firecrawl (formats ["markdown"]) first, or pass --file.')
    exp, rows = parse(md)
    if not rows:
        sys.exit('Option-chain table not recognised (page layout may have changed) – compute by hand and fix this parser.')
    res = {'expiry': exp, **analyse(rows, a.spot, a.iv, a.days)}
    print(json.dumps(res, default=str, indent=None if a.json else 1))
