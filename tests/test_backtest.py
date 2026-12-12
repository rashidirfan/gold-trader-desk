import ast
from pathlib import Path

import pandas as pd
import pytest


def load_backtest_function():
    source = Path(__file__).resolve().parents[1].joinpath("app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(item for item in tree.body
                if isinstance(item, ast.FunctionDef)
                and item.name == "run_sweep_bos_retest_backtest")
    isolated = ast.Module(body=[node], type_ignores=[])
    namespace = {}
    exec(compile(isolated, "app.py", "exec"), namespace)
    return namespace[node.name]


run_backtest = load_backtest_function()


def test_flat_market_returns_zero_trades_and_metrics():
    frame = pd.DataFrame({
        "timestamp": [1704067200000 + i * 60000 for i in range(300)],
        "open": [2000.0] * 300,
        "high": [2000.0] * 300,
        "low": [2000.0] * 300,
        "close": [2000.0] * 300,
        "spread_close": [0.5] * 300,
    })
    trades, metrics = run_backtest(frame)
    assert trades.empty
    assert metrics["trades"] == 0


def test_rejects_inconsistent_ohlc():
    frame = pd.DataFrame({
        "open": [2001.0] * 40,
        "high": [2000.0] * 40,
        "low": [1999.0] * 40,
        "close": [2000.0] * 40,
    })
    with pytest.raises(ValueError, match="inconsistent OHLC"):
        run_backtest(frame)


def test_rejects_missing_required_columns():
    with pytest.raises(ValueError, match="must contain open"):
        run_backtest(pd.DataFrame({"open": [1], "close": [1]}))
