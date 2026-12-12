# Gold Trader Desk

Free, browser-based XAUUSD market-analysis workspace. The application is **analysis only**: it does not connect to MT5, place orders, or execute trades.

## Modules
- Multi-timeframe analyst notes (D1, H4, H1, M15)
- Indicator scanner (EMA 233, RSI 14, MACD 12/26/9) using the selected public gold chart feed
- In-dashboard price-level monitor (evaluated when Streamlit reruns; no push notifications)
- Manual entry and exit planning
- Illustrative position-risk calculator (verify the broker's contract specification)
- News and macro research notes
- Manual Exness quote panel
- Daily risk-budget tracker
- Historical liquidity-sweep → BOS → retest backtest with CSV trade-log export
- Research notes with confidence and information gaps

## Data sources and limitations
- Gold spot and chart data use the public XAUS endpoint. These are indicative public-market references, **not an exact Exness MT5 Bid/Ask feed**.
- BTC reference prices and candles use Kraken and are not broker quotes.
- Historical backtest CSVs require OHLC columns and may include `spread_close`. When present, the model estimates round-trip spread as half the entry spread plus half the exit spread, then adds configured slippage.
- The midpoint dataset created from Dukascopy Bid/Ask is not an Exness historical execution dataset. Broker-specific spread, commission, swaps, fills, latency, and contract settings can differ.
- The backtest is a simplified OHLC model. If stop and target are both touched in one candle, it assumes the stop was hit first. Results are for research only and do not predict future performance.

## Historical CSV format
Required columns: `open, high, low, close`.
Optional columns: `timestamp` (Unix milliseconds supported), `time`, `datetime`, `date`, and `spread_close`.
In the Backtest tab, upload the CSV, select parameters, and press **Run Backtest**. The app reports valid candles and trade metrics and provides a downloadable trade log.

## Deploy
The app runs on Streamlit Community Cloud from `app.py`. Dependencies are listed in `requirements.txt`. Hosting memory and execution limits still apply to large CSV uploads.

## Safety
Do not commit API keys, broker passwords, MT5 credentials, or other secrets to this public repository. This is not an automated trading system. Always verify broker quotes and contract specifications independently.
