"""Technical structure for SPCX in one call: Ichimoku, EMAs, regimes, 4h MAMA/FAMA,
Fibonacci swings, ATR, and the trend-health inputs used by every check.

Usage (inside a Claude Code session, after fetching the bars with TradingView get-ohlcv,
format "columns", intervals 1h, 4h and 1D for NASDAQ:SPCX):

    python3 -I technicals.py --transcript            # read the bars from this session's transcript
    python3 -I technicals.py --files 1h.json 4h.json 1D.json   # or from saved get-ohlcv responses
    add --price 152.10 to classify against a live / on-chain price instead of the last close
    add --json to print machine-readable output only

The transcript mode avoids re-typing the bars: it scans the newest Claude transcript
(~/.claude/projects/**/*.jsonl) for the latest get-ohlcv results per interval.
Method notes: docs/methodology.md (sections 4, 5). Written 21 Dec 2026.
"""
import argparse, glob, json, math, os, sys, urllib.error, urllib.request
from datetime import datetime, timezone

FIB_RALLY = (112.93, 156.97)      # low -> high (updated automatically if a new high forms)
FIB_DECLINE = (176.42, 112.93)    # high -> low
RET = (0.236, 0.382, 0.5, 0.618, 0.786)


# ---------- loading ----------
def _bars_from_obj(o):
    b = o.get('bars') if isinstance(o, dict) else None
    if not isinstance(b, dict) or 'c' not in b:
        return None
    return {k: list(b[k]) for k in ('t', 'o', 'h', 'l', 'c', 'v') if k in b}


def from_files(paths):
    out = {}
    for p in paths:
        o = json.load(open(p))
        iv = o.get('interval') or os.path.basename(p).split('.')[0]
        out[iv] = _bars_from_obj(o)
    return out


def from_transcript(symbol='NASDAQ:SPCX'):
    files = glob.glob(os.path.expanduser('~/.claude/projects/**/*.jsonl'), recursive=True)
    files.sort(key=os.path.getmtime, reverse=True)
    for f in files[:3]:
        found = {}
        for line in open(f, errors='ignore'):
            if '"bars"' not in line or '"interval"' not in line:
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
                        o = json.loads(tx)
                    except Exception:
                        continue
                    if not isinstance(o, dict) or o.get('symbol') != symbol:
                        continue
                    b = _bars_from_obj(o)
                    if b:
                        found[o.get('interval')] = b    # later results overwrite earlier ones
        if found:
            return found
    return {}


# ---------- indicators ----------
def ema(x, n):
    k = 2 / (n + 1); out = []; e = None
    for v in x:
        e = v if e is None else v * k + e * (1 - k)
        out.append(e)
    return out


def mid(h, l, i, n):
    if i - n + 1 < 0:
        return None
    return (max(h[i - n + 1:i + 1]) + min(l[i - n + 1:i + 1])) / 2


def ichimoku(b, price=None):
    h, l, c = b['h'], b['l'], b['c']; i = len(c) - 1
    px = price if price is not None else c[-1]
    tk, kj = mid(h, l, i, 9), mid(h, l, i, 26)
    j = i - 26
    cur = None
    if j >= 51:
        sa = (mid(h, l, j, 9) + mid(h, l, j, 26)) / 2; sb = mid(h, l, j, 52)
        cur = (min(sa, sb), max(sa, sb), sa, sb)
    fut_a = (tk + kj) / 2 if tk and kj else None
    fut_b = mid(h, l, i, 52)
    # Kumo twist ahead: sign change of (A-B) over the projected 26 bars
    twist = None
    if i >= 77:
        prev = None
        for k in range(i - 25, i + 1):
            a = (mid(h, l, k, 9) + mid(h, l, k, 26)) / 2; bb = mid(h, l, k, 52)
            s = 1 if a > bb else -1
            if prev is not None and s != prev:
                twist = {'barsAhead': 26 - (i - k), 'to': 'bullish' if s > 0 else 'bearish'}
            prev = s
    chikou = (c[-1] - c[-27]) if len(c) > 26 else None
    pos = None
    if cur:
        pos = 'above' if px > cur[1] else ('below' if px < cur[0] else 'in')
    return {'tenkan': tk, 'kijun': kj, 'cloudBot': cur[0] if cur else None, 'cloudTop': cur[1] if cur else None,
            'senkouA': cur[2] if cur else None, 'senkouB': cur[3] if cur else None,
            'futureA': fut_a, 'futureB': fut_b, 'futureCloud': ('bullish' if fut_a and fut_b and fut_a > fut_b else 'bearish'),
            'twist': twist, 'chikouVs26': chikou, 'pricePos': pos}


def regime(ich, emas, px):
    up = (ich['pricePos'] == 'above' and ich['tenkan'] > ich['kijun'] and (ich['chikouVs26'] or 0) > 0
          and emas[9] > emas[20] > emas[50])
    dn = (ich['pricePos'] == 'below' and ich['tenkan'] < ich['kijun'] and (ich['chikouVs26'] or 0) < 0
          and emas[9] < emas[20] < emas[50])
    return 'up' if up else ('down' if dn else 'range')


def atr(b, n=14):
    h, l, c = b['h'], b['l'], b['c']
    tr = [max(h[j] - l[j], abs(h[j] - c[j - 1]), abs(l[j] - c[j - 1])) for j in range(1, len(c))]
    return sum(tr[-n:]) / n if len(tr) >= n else None


def mama_fama(b):
    hl2 = [(a + z) / 2 for a, z in zip(b['h'], b['l'])]
    try:
        import numpy as np, talib  # noqa
        M, F = talib.MAMA(np.array(hl2, float), 0.5, 0.05); M, F = list(M), list(F); src = 'talib'
    except Exception:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'analysis'))
        from mama import mama as _m
        res = _m(hl2); M, F = list(res[0]), list(res[1]); src = 'scripts/analysis/mama.py'
    n = len(hl2); start = 80
    last = None
    for k in range(max(start, 1), n):
        if M[k - 1] is None or F[k - 1] is None:
            continue
        if (M[k - 1] - F[k - 1]) * (M[k] - F[k]) < 0:
            last = {'t': b['t'][k], 'dir': 'bull' if M[k] > F[k] else 'bear', 'price': b['c'][k]}
    if last:
        last['date'] = datetime.fromtimestamp(last['t'], timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    return {'mama': M[-1], 'fama': F[-1], 'state': 'bull' if M[-1] > F[-1] else 'bear', 'lastCross': last,
            'bars': n, 'warmupOk': n > start, 'source': src}


def fib(daily):
    lo, hi = FIB_RALLY
    newhigh = max(daily['h'][-30:]) if daily else hi
    if newhigh > hi:
        hi = newhigh
    rally = {f'{int(r*1000)/10:g}': round(hi - (hi - lo) * r, 2) for r in RET}
    dh, dl = FIB_DECLINE
    decline = {f'{int(r*1000)/10:g}': round(dl + (dh - dl) * r, 2) for r in RET}
    return {'rallySwing': [lo, round(hi, 2)], 'rally': rally, 'declineSwing': [dh, dl], 'decline': decline,
            'ext': {'rally127.2': round(lo + (hi - lo) * 1.272, 2), 'rally161.8': round(lo + (hi - lo) * 1.618, 2)}}


def analyse(bars, price=None):
    out = {'generatedUtc': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M'), 'tf': {}}
    for tf in ('1h', '4h', '1D'):
        b = bars.get(tf)
        if not b:
            out['tf'][tf] = {'error': 'no bars'}; continue
        px = price if price is not None else b['c'][-1]
        ich = ichimoku(b, px)
        e = {n: ema(b['c'], n)[-1] for n in (9, 20, 50, 200) if len(b['c']) >= n}
        r = regime(ich, e, px) if all(k in e for k in (9, 20, 50)) and ich['cloudTop'] else 'na'
        out['tf'][tf] = {'bars': len(b['c']), 'lastClose': b['c'][-1],
                         'lastBarUtc': datetime.fromtimestamp(b['t'][-1], timezone.utc).strftime('%Y-%m-%d %H:%M'),
                         **{k: (round(v, 2) if isinstance(v, float) else v) for k, v in ich.items()},
                         'ema': {k: round(v, 2) for k, v in e.items()}, 'regime': r}
    if bars.get('4h'):
        mf = mama_fama(bars['4h'])
        out['mama4h'] = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in mf.items()}
    if bars.get('1D'):
        d = bars['1D']; a = atr(d)
        rets = [math.log(d['c'][k] / d['c'][k - 1]) for k in range(1, len(d['c']))]
        def sd(x):
            m = sum(x) / len(x); return math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1))
        out['daily'] = {'atr14': round(a, 2) if a else None, 'atrPct': round(a / d['c'][-1] * 100, 2) if a else None,
                        'rv20': round(sd(rets[-20:]) * math.sqrt(252) * 100, 1) if len(rets) >= 20 else None,
                        'last5Ranges': [round(d['h'][k] - d['l'][k], 2) for k in range(-5, 0)],
                        'lowerHighLowerLow': d['h'][-1] < d['h'][-2] and d['l'][-1] < d['l'][-2]}
        out['fib'] = fib(d)
    # trend-health inputs (the model still makes the call)
    t = out['tf']
    try:
        out['trendInputs'] = {
            'dailyPricePos': t['1D']['pricePos'], 'dailyCloudTop': t['1D']['cloudTop'],
            'regime1h': t['1h']['regime'], 'regime4h': t['4h']['regime'], 'regimeD': t['1D']['regime'],
            'priceVs4hKijun': 'above' if (price or t['4h']['lastClose']) > t['4h']['kijun'] else 'below',
            'tenkanBelowKijun4h': t['4h']['tenkan'] < t['4h']['kijun'],
            'dailyCloseBelowTenkan': t['1D']['lastClose'] < t['1D']['tenkan'],
            'dailyEma9BelowEma20': t['1D']['ema'][9] < t['1D']['ema'][20],
            'mamaBearActive': out.get('mama4h', {}).get('state') == 'bear',
            'kijun4hWithin2pct': abs((price or t['4h']['lastClose']) / t['4h']['kijun'] - 1) <= 0.02,
        }
    except Exception as ex:
        out['trendInputs'] = {'error': str(ex)}
    return out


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


# ---------- fresh on-chain 1h bars (24/7) ----------
def gt_hourly(pool, network='base'):
    """Hourly OHLCV for a Base pool (quote-token prices), via gt_fetch."""
    rows = gt_fetch(f'pools/{pool}/ohlcv/hour?aggregate=1&limit=1000&currency=token')['data']['attributes']['ohlcv_list']
    rows.sort(key=lambda r: r[0])
    return {'t': [r[0] for r in rows], 'o': [r[1] for r in rows], 'h': [r[2] for r in rows],
            'l': [r[3] for r in rows], 'c': [r[4] for r in rows], 'v': [r[5] for r in rows]}


def onchain_1h(pool, price=None):
    try:
        b = gt_hourly(pool)
    except Exception as ex:
        return {'error': f'GeckoTerminal fetch failed: {ex}'}
    px = price if price is not None else b['c'][-1]
    ich = ichimoku(b, px)
    e = {n: ema(b['c'], n)[-1] for n in (9, 20, 50, 200)}
    return {'bars': len(b['c']), 'lastBarUtc': datetime.fromtimestamp(b['t'][-1], timezone.utc).strftime('%Y-%m-%d %H:%M'),
            'lastClose': round(b['c'][-1], 2), 'tenkan': round(ich['tenkan'], 2), 'kijun': round(ich['kijun'], 2),
            'cloudBot': round(ich['cloudBot'], 2), 'cloudTop': round(ich['cloudTop'], 2), 'pricePos': ich['pricePos'],
            'ema': {k: round(v, 2) for k, v in e.items()}, 'regime': regime(ich, e, px),
            'note': '24h/day bars: 26 bars = ~1 day, faster than session bars'}


# ---------- trailing auto-exit suggestion (shadow, user rule 26 Dec 2026) ----------
def trail(bars, exit_now, closure=False, k=2.0, lookback=22):
    d, f = bars.get('1D'), bars.get('4h')
    if not d or not f or len(d['c']) < 78 or len(f['c']) < 90:
        return {'error': 'need 1D (>=78) and 4h (>=90) bars'}
    a = atr(d); close = d['c'][-1]
    ichd = ichimoku(d); ich4 = ichimoku(f)
    e9, e20 = ema(d['c'], 9)[-1], ema(d['c'], 20)[-1]
    e4 = {n: ema(f['c'], n)[-1] for n in (9, 20, 50)}
    reg4 = regime(ich4, e4, f['c'][-1])
    kij4 = ich4['kijun']; kij4_prev = mid(f['h'], f['l'], len(f['c']) - 7, 26)
    mama = mama_fama(f).get('state') == 'bull'
    core = {'aboveDailyCloud': close > ichd['cloudTop'], 'reg4hNotDown': reg4 in ('up', 'range'),
            'above4hKijun': close > kij4}
    extra = {'kijun4hRising': kij4 >= kij4_prev, 'dailyEma9AboveEma20': e9 > e20, 'mama4hBull': mama}
    confirmed = all(core.values()) and any(extra.values())
    hh = max(d['c'][-lookback:])
    cand = hh - k * a
    cap = close - (2.0 if closure else 1.5) * a
    level = min(cand, cap)
    tick = math.ceil(math.log(100 / level) / math.log(1.0001))
    level_t = 100 / 1.0001 ** tick
    step_min = max(1.0, 0.25 * a)
    if not confirmed:
        action, why = 'hold', 'not confirmed: ' + ', '.join([k_ for k_, v in {**core, **extra}.items() if not v])
    elif level_t < exit_now + step_min:
        action, why = 'hold', f'level ${level_t:.2f} is less than ${step_min:.2f} above the current ${exit_now:.2f}'
    else:
        action, why = 'raise', f'confirmed; highest close {lookback}d ${hh:.2f} - {k}xATR ${a:.2f}'
    return {'action': action, 'suggested': round(level_t, 2) if action == 'raise' else round(exit_now, 2),
            'tick': tick if action == 'raise' else None, 'candidate': round(level_t, 2), 'why': why,
            'highestClose': round(hh, 2), 'atr14': round(a, 2), 'cap': round(cap, 2), 'closureMode': closure,
            'dailyCloudTop': round(ichd['cloudTop'], 2), 'aboveRedLevel': level_t > ichd['cloudTop'],
            'core': core, 'extra': extra}


def table(o):
    rows = ['| TF | last bar (UTC) | vs cloud | Tenkan | Kijun | cloud bot–top | EMA9/20/50/200 | regime |', '|---|---|---|---|---|---|---|---|']
    for tf, x in o['tf'].items():
        if 'error' in x:
            rows.append(f'| {tf} | – | {x["error"]} |||||'); continue
        e = x['ema']; es = ' / '.join(str(e.get(k, 'na')) for k in (9, 20, 50, 200))
        rows.append(f"| {tf} | {x['lastBarUtc']} | {x['pricePos']} | {x['tenkan']:.2f} | {x['kijun']:.2f} | "
                    f"{x['cloudBot']:.2f}–{x['cloudTop']:.2f} | {es} | {x['regime']} |")
    m = o.get('mama4h')
    if m:
        lc = m.get('lastCross') or {}
        rows.append(f"\n4h MAMA/FAMA ({m['source']}): MAMA {m['mama']} / FAMA {m['fama']} – {m['state']}"
                    f"ish since {lc.get('date','na')} at {lc.get('price','na')}")
    return '\n'.join(rows)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--transcript', action='store_true')
    ap.add_argument('--files', nargs='*')
    ap.add_argument('--price', type=float)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--gt-pool', help='pool address: add the fresh on-chain 1h regime from GeckoTerminal')
    ap.add_argument('--exit', type=float, help='current auto-exit price: add the trailing-exit suggestion')
    ap.add_argument('--closure', action='store_true', help='next session follows a weekend/holiday (2 ATR cap)')
    a = ap.parse_args()
    bars = from_files(a.files) if a.files else from_transcript()
    if not bars:
        sys.exit('No bars found. Fetch NASDAQ:SPCX 1h/4h/1D with get-ohlcv (format columns) first, or pass --files.')
    res = analyse(bars, a.price)
    data = []
    if a.gt_pool:
        res['onchain1h'] = oc = onchain_1h(a.gt_pool, a.price)
        data.append(f"regime1hOC={oc.get('regime', 'na')}")
    if a.exit:
        res['trailExit'] = tr = trail(bars, a.exit, a.closure)
        if a.gt_pool and tr.get('action') == 'raise':
            try:   # wick check: would the suggested floor have been held below for 5 min in the last ~3.5 days?
                m5 = gt_fetch(f'pools/{a.gt_pool}/ohlcv/minute?aggregate=5&limit=1000&currency=token')['data']['attributes']['ohlcv_list']
                held = sum(1 for r in m5 if r[2] < tr['suggested']); lo5 = min(r[3] for r in m5)
                tr['wick5m'] = {'barsHeldBelow': held, 'lowest': round(lo5, 2), 'days': round((max(r[0] for r in m5) - min(r[0] for r in m5)) / 86400, 1)}
                if held:
                    tr['action'] = 'hold'
                    tr['why'] = (f"wick check: the price held below ${tr['suggested']} for {held} whole 5-min bar(s) in the last "
                                 f"{tr['wick5m']['days']} d, so a 5-minute-delay exit there would have fired; keep ${a.exit:.2f}")
                    tr['suggested'], tr['tick'] = a.exit, None
            except Exception as e:
                tr['wick5m'] = {'error': str(e)[:100]}
                tr['why'] += ' (5-min wick check unavailable: unchecked)'
        data.append(f"trailStop={tr.get('suggested', 'na')}|trailAction={tr.get('action', 'na')}")
    if data:
        res['dataFields'] = '|'.join(data)
    if a.json:
        print(json.dumps(res, default=str))
    else:
        print(table(res))
        if res.get('onchain1h') and 'error' not in res['onchain1h']:
            x = res['onchain1h']
            print(f"\n1h ON-CHAIN ({'/'.join(dict.fromkeys(GT_USED)) or 'GeckoTerminal'} data, fresh to {x['lastBarUtc']} UTC): vs cloud {x['pricePos']}, Tenkan {x['tenkan']}, "
                  f"Kijun {x['kijun']}, cloud {x['cloudBot']}-{x['cloudTop']}, EMA9/20/50 {x['ema'][9]}/{x['ema'][20]}/{x['ema'][50]}, regime {x['regime']}")
        if res.get('trailExit') and 'error' not in res['trailExit']:
            x = res['trailExit']
            print(f"\nTrailing exit (shadow): {x['action'].upper()} – suggested ${x['suggested']}"
                  + (f" (tick {x['tick']})" if x['tick'] else '') + f"; {x['why']}")
            w = x.get('wick5m')
            if w:
                print('  5-min wick check: ' + (f"failed ({w['error']})" if 'error' in w else
                      f"{w['barsHeldBelow']} whole 5-min bars below the level in {w['days']} d, lowest ${w['lowest']}"))
        if res.get('dataFields'):
            print('DATA fields:', res['dataFields'])
        print(); print(json.dumps({k: v for k, v in res.items() if k != 'tf'}, default=str, indent=1))
