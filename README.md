# vfat-lp-tools

Generic calculation scripts: Ichimoku/EMA/MAMA technicals from TradingView bars, option-chain max pain
and gamma, concentrated-liquidity position maths and barrier-touch probabilities. No data, no keys;
every position-specific value is passed on the command line.

- `scripts/checks/technicals.py` – `python3 -I technicals.py --transcript --price P [--gt-pool ADDR] [--exit E [--closure]]` (`--gt-pool`: fresh 24/7 on-chain 1h regime from GeckoTerminal; `--exit`: ATR trailing-exit suggestion)
- `scripts/checks/options.py` – `python3 -I options.py --transcript --spot S --iv IV --days D`
- `scripts/checks/position.py` – `python3 -I position.py --price P --iv IV --lo LO --hi HI --exit E [--usdc U --spcx X] [--pool ADDR [--no-gecko] [--big USD] [--trail L]]` (with --pool also reads GeckoTerminal: size-weighted buy share, large trades, 5-minute wick checks). On-chain data comes from the CoinGecko on-chain API first (a demo key, if any, is added by a network proxy; none is in the code), falling back to the keyless GeckoTerminal API paced 7 s apart (~10 calls/min)
