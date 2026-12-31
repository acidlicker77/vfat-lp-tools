# vfat-lp-tools

Generic calculation scripts: Ichimoku/EMA/MAMA technicals from TradingView bars, option-chain max pain
and gamma, concentrated-liquidity position maths and barrier-touch probabilities. No data, no keys;
every position-specific value is passed on the command line.

- `scripts/checks/technicals.py` – `python3 -I technicals.py --transcript --price P [--gt-pool ADDR] [--exit E [--closure]]` (`--gt-pool`: fresh 24/7 on-chain 1h regime from GeckoTerminal; `--exit`: ATR trailing-exit suggestion)
- `scripts/checks/options.py` – `python3 -I options.py --transcript --spot S --iv IV --days D`, or `--pack-chain pack/latest.json --spot S --iv IV` (open interest from the pack's options block, nearest live expiry)
- `scripts/checks/position.py` – `python3 -I position.py --price P --iv IV --lo LO --hi HI --exit E [--usdc U --spcx X] [--pool ADDR [--no-gecko] [--big USD] [--trail L]]` (with --pool also reads GeckoTerminal: size-weighted buy share, large trades, 5-minute wick checks). On-chain data comes from the CoinGecko on-chain API first (a demo key, if any, is added by a network proxy; none is in the code), falling back to the keyless GeckoTerminal API paced 7 s apart (~10 calls/min)
- `scripts/checks/run_check.py` – `python3 -I run_check.py --price P --iv IV --lo LO --hi HI --exit E [position.py options] [--pool ADDR] [--trail-exit E [--closure]] [--opt-iv IV [--opt-days D]] [--pack PATH | --no-pack]`: runs the three scripts above in one call and prints one combined DATA fields line; with a fresh `pack/latest.json` (under 30 min old) it takes the on-chain 1h regime, flow, 5-minute wick checks and the options chain from the pack instead of fetching or scraping them (the Nasdaq page, with `--opt-days`, is the fallback)
- `pack/latest.json` – a precomputed pool-level summary (swap-tick price path, 5-minute holds on a price grid, on-chain 1h regime, flow, and SPCX open interest per strike for the next two expiries from Yahoo Finance) refreshed before each check by a separate job; `run_check.py` uses it while it is under 30 minutes old
