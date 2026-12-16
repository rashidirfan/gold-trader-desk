
import streamlit as st
from datetime import datetime, timezone
import json
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from urllib.request import Request, urlopen

# Exness read-only live tick stream. Credentials are read only from Streamlit Secrets.
import base64
import hashlib
import threading
import time
from urllib.parse import urlsplit
import requests
import websocket
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

def _exness_private_key(value):
    raw = str(value).strip()
    if "BEGIN PRIVATE KEY" in raw:
        key = serialization.load_pem_private_key(raw.encode("utf-8"), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("Exness signing key must be Ed25519.")
        return key
    if len(raw) == 128:
        try:
            return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(raw)[:32])
        except ValueError as exc:
            raise ValueError("EXN_PRIVATE_KEY must be 128 hexadecimal characters or an Ed25519 PEM key.") from exc
    raise ValueError("EXN_PRIVATE_KEY must be the 128-character Exness hex private key or PKCS#8 PEM text.")

def _b64url(raw_bytes):
    return base64.urlsafe_b64encode(raw_bytes).decode("ascii").rstrip("=")

class ExnessTickStream:
    def __init__(self, api_key, private_key, account_id, discovery_base_url, instrument):
        self.api_key = str(api_key).strip()
        self.signing_key = _exness_private_key(private_key)
        self.account_id = str(account_id).strip()
        self.discovery_base_url = str(discovery_base_url).strip().rstrip("/")
        self.instrument = str(instrument).strip()
        self.latest = None
        self.status = "Starting"
        self.error = ""
        self.lock = threading.Lock()
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True, name="exness-gold-ticks")
        self.thread.start()

    def _headers(self, method, path):
        timestamp = int(time.time() * 1000)
        empty_hash = _b64url(hashlib.sha256(b"").digest())
        payload = {
            "api_key": self.api_key,
            "idempotency_key": "",
            "timestamp": timestamp,
            "sign_version": 1,
            "method": method.upper(),
            "path": path,
            "body_hash": empty_hash
        }
        payload_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        signature = self.signing_key.sign(payload_bytes)
        return {
            "EXN-API-KEY": self.api_key,
            "EXN-IDEMPOTENCY-KEY": "",
            "EXN-TIMESTAMP": str(timestamp),
            "EXN-SIGN-VERSION": "1",
            "EXN-DATA": _b64url(payload_bytes),
            "EXN-SIGN": _b64url(signature),
            "User-Agent": "GoldTraderDesk/2.0"
        }

    def _discover_access_point(self):
        path = f"/v1/trading/access-point?account_id={self.account_id}"
        response = requests.get(
            self.discovery_base_url + path,
            headers=self._headers("GET", path),
            timeout=12
        )
        if not response.ok:
            raise RuntimeError(f"Exness access-point discovery failed ({response.status_code}): {response.text[:300]}")
        access_point = response.json().get("access_point")
        if not access_point:
            raise RuntimeError("Exness did not return an account access_point.")
        return access_point.rstrip("/")

    @staticmethod
    def _find_tick(value, wanted):
        if isinstance(value, dict):
            if all(k in value for k in ("instrument", "bid", "ask", "timestamp")):
                if str(value.get("instrument", "")).upper() == wanted.upper():
                    return value
            for child in value.values():
                found = ExnessTickStream._find_tick(child, wanted)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = ExnessTickStream._find_tick(child, wanted)
                if found:
                    return found
        return None

    def _run(self):
        access_point = None
        while self.running:
            ws = None
            try:
                if not access_point:
                    with self.lock:
                        self.status = "Resolving Exness account gateway"
                    access_point = self._discover_access_point()
                parsed = urlsplit(access_point)
                ws_url = f"wss://{parsed.netloc}/v1/server-events/accounts/{self.account_id}/ws/ticks"
                with self.lock:
                    self.status = "Connecting to Exness tick stream"
                    self.error = ""
                ws = websocket.create_connection(
                    ws_url,
                    header=[f"{k}: {v}" for k, v in self._headers("GET", f"/v1/server-events/accounts/{self.account_id}/ws/ticks").items()],
                    timeout=4,
                    enable_multithread=True,
                    suppress_origin=True
                )
                ws.send(json.dumps({
                    "id": "gold-trader-desk-xau-ticks",
                    "subscribe": {
                        "event": "ticks",
                        "instruments": [self.instrument],
                        "send-last-ticks-on-subscribe": True
                    }
                }, separators=(",", ":")))
                with self.lock:
                    self.status = "Connected; waiting for first tick"
                while self.running:
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not raw:
                        raise RuntimeError("Exness WebSocket closed the connection.")
                    message = json.loads(raw)
                    tick = self._find_tick(message, self.instrument)
                    if tick:
                        normalized = {
                            "instrument": str(tick["instrument"]),
                            "bid": float(tick["bid"]),
                            "ask": float(tick["ask"]),
                            "timestamp": str(tick["timestamp"])
                        }
                        with self.lock:
                            self.latest = normalized
                            self.status = "LIVE"
                            self.error = ""
            except Exception as exc:
                message = str(exc)
                with self.lock:
                    self.status = "Reconnecting"
                    self.error = message[:400]
                if "401" in message or "403" in message or "AUTH_" in message or "permission" in message.lower():
                    access_point = None
                    time.sleep(15)
                else:
                    time.sleep(3)
            finally:
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass

    def snapshot(self):
        with self.lock:
            return dict(self.latest) if self.latest else None, self.status, self.error

@st.cache_resource
def get_exness_tick_stream(api_key, private_key, account_id, discovery_base_url, instrument):
    return ExnessTickStream(api_key, private_key, account_id, discovery_base_url, instrument)


@st.cache_data(ttl=1, max_entries=2)
def get_gold_spot():
    url = "https://xaus.com/api/v1/spot?compact=1"
    request = Request(
        url,
        headers={"User-Agent": "GoldTraderDesk/1.0"}
    )

    with urlopen(request, timeout=10) as response:
        data = json.loads(response.read().decode("utf-8"))

    price = data.get("spot_usd_oz")
    if price is None:
        price = data.get("xau", {}).get("price")

    if price is None:
        raise ValueError("Gold price not found in API response")

    state = data.get("data_state", {})

    return (
        float(price),
        data.get("updated_at") or state.get("as_of", "Unknown"),
        state.get("status", "unknown"),
        state.get("age_seconds")
    )


@st.cache_data(ttl=5, max_entries=12)
def get_gold_ohlc(interval, chart_range):
    url = f"https://xaus.com/api/v1/chart?symbol=xau&range={chart_range}&interval={interval}"
    request = Request(url, headers={"User-Agent": "GoldTraderDesk/1.0"})
    with urlopen(request, timeout=15) as response:
        data = json.loads(response.read().decode("utf-8"))

    points = data.get("points", [])
    candles = []
    for point in points:
        candles.append({
            "time": datetime.fromtimestamp(float(point["t"]), tz=timezone.utc),
            "open": float(point["o"]),
            "high": float(point["h"]),
            "low": float(point["l"]),
            "close": float(point["c"])
        })

    state = data.get("data_state", {})
    return candles, data.get("interval", interval), state.get("status", "unknown"), state.get("as_of", "Unknown")


def run_sweep_bos_retest_backtest(frame, lookback=10, structure_lookback=5,
                                  retest_bars=5, reward_risk=3.0,
                                  spread_usd=0.30, slippage_usd=0.10,
                                  max_hold=120, start_time_utc=None):
    """Vectorized rolling-level preparation with conservative OHLC trade simulation."""
    import numpy as np
    import pandas as pd

    required = {"open", "high", "low", "close"}
    if not required.issubset(set(frame.columns)):
        raise ValueError("CSV must contain open, high, low and close columns.")
    data = frame.copy()
    for column in ["open", "high", "low", "close", "spread_close"]:
        if column in data.columns:
            data[column] = pd.to_numeric(data[column], errors="coerce")
    data = data.dropna(subset=list(required))
    if "timestamp" in data.columns:
        ts = pd.to_numeric(data["timestamp"], errors="coerce")
        if ts.notna().mean() > 0.95:
            data["_sort_time"] = ts
            data["_display_time"] = pd.to_datetime(ts, unit="ms", utc=True, errors="coerce").astype(str)
        else:
            parsed = pd.to_datetime(data["timestamp"], utc=True, errors="coerce")
            data["_sort_time"] = parsed
            data["_display_time"] = parsed.astype(str)
        data = data.dropna(subset=["_sort_time"]).sort_values("_sort_time")
    elif "time" in data.columns or "datetime" in data.columns or "date" in data.columns:
        time_col = next(col for col in ["time", "datetime", "date"] if col in data.columns)
        parsed = pd.to_datetime(data[time_col], utc=True, errors="coerce")
        data["_sort_time"] = parsed
        data["_display_time"] = parsed.astype(str)
        data = data.dropna(subset=["_sort_time"]).sort_values("_sort_time")
    if start_time_utc:
        if "_display_time" not in data.columns:
            raise ValueError("A timestamp/time column is required to apply the selected UTC start date.")
        cutoff = pd.to_datetime(start_time_utc, utc=True, errors="coerce")
        if pd.isna(cutoff):
            raise ValueError("Start date/time is invalid. Use ISO format, e.g. 2026-02-23 23:33:00+00:00.")
        candle_times = pd.to_datetime(data["_display_time"], utc=True, errors="coerce")
        data = data.loc[candle_times >= cutoff].copy()
    data = data.drop_duplicates(subset=["_sort_time"] if "_sort_time" in data.columns else None)
    data = data.reset_index(drop=True)

    if len(data) < max(lookback, structure_lookback) + 20:
        raise ValueError("Not enough valid candles for this strategy.")
    if (data["high"] < data["low"]).any():
        raise ValueError("CSV contains candles where high is below low.")
    if ((data["high"] < data[["open", "close"]].max(axis=1)) |
        (data["low"] > data[["open", "close"]].min(axis=1))).any():
        raise ValueError("CSV has inconsistent OHLC values: high/low do not contain open and close.")

    op = data["open"].to_numpy(dtype=float)
    hi = data["high"].to_numpy(dtype=float)
    lo = data["low"].to_numpy(dtype=float)
    cl = data["close"].to_numpy(dtype=float)
    n = len(data)
    prior_low = pd.Series(lo).rolling(lookback, min_periods=lookback).min().shift(1).to_numpy()
    prior_high = pd.Series(hi).rolling(lookback, min_periods=lookback).max().shift(1).to_numpy()
    structure_high = pd.Series(hi).rolling(structure_lookback, min_periods=structure_lookback).max().shift(1).to_numpy()
    structure_low = pd.Series(lo).rolling(structure_lookback, min_periods=structure_lookback).min().shift(1).to_numpy()
    spread_arr = data["spread_close"].to_numpy(dtype=float) if "spread_close" in data.columns else np.full(n, np.nan)
    has_spread_data = "spread_close" in data.columns
    manual_cost = max(0.0, spread_usd)
    slippage_cost = 2 * max(0.0, slippage_usd)

    trades = []
    i = lookback
    while i < n - 3:
        side = None
        stop_anchor = None
        if np.isfinite(prior_low[i]) and lo[i] < prior_low[i] and cl[i] > prior_low[i]:
            side, stop_anchor = "LONG", lo[i]
        elif np.isfinite(prior_high[i]) and hi[i] > prior_high[i] and cl[i] < prior_high[i]:
            side, stop_anchor = "SHORT", hi[i]
        if side is None:
            i += 1
            continue

        bos_index = None
        bos_level = None
        for j in range(i + 1, min(i + 11, n)):
            if side == "LONG" and np.isfinite(structure_high[j]) and cl[j] > structure_high[j]:
                bos_index, bos_level = j, structure_high[j]
                break
            if side == "SHORT" and np.isfinite(structure_low[j]) and cl[j] < structure_low[j]:
                bos_index, bos_level = j, structure_low[j]
                break
        if bos_index is None:
            i += 1
            continue

        retest_index = None
        tolerance = max(0.05, abs(float(bos_level)) * 0.00005)
        for j in range(bos_index + 1, min(bos_index + retest_bars + 1, n - 1)):
            if side == "LONG" and lo[j] <= bos_level + tolerance and cl[j] >= bos_level:
                retest_index = j
                break
            if side == "SHORT" and hi[j] >= bos_level - tolerance and cl[j] <= bos_level:
                retest_index = j
                break
        if retest_index is None:
            i += 1
            continue

        entry_index = retest_index + 1
        entry = op[entry_index]
        stop = float(stop_anchor)
        risk_distance = (entry - stop) if side == "LONG" else (stop - entry)
        if risk_distance <= 0:
            i = entry_index + 1
            continue
        target = entry + reward_risk * risk_distance if side == "LONG" else entry - reward_risk * risk_distance
        exit_index = min(entry_index + max_hold, n - 1)
        exit_price = cl[exit_index]
        exit_reason = "TIME"
        for j in range(entry_index, exit_index + 1):
            if side == "LONG":
                stop_hit, target_hit = lo[j] <= stop, hi[j] >= target
            else:
                stop_hit, target_hit = hi[j] >= stop, lo[j] <= target
            if stop_hit:
                exit_index, exit_price, exit_reason = j, stop, "STOP"
                break
            if target_hit:
                exit_index, exit_price, exit_reason = j, target, "TARGET"
                break

        gross = (exit_price - entry) if side == "LONG" else (entry - exit_price)
        entry_spread, exit_spread = spread_arr[entry_index], spread_arr[exit_index]
        if has_spread_data and np.isfinite(entry_spread) and np.isfinite(exit_spread):
            # Mid-price series: half-spread at entry plus half-spread at exit.
            spread_cost = max(0.0, float(entry_spread)) / 2 + max(0.0, float(exit_spread)) / 2
            spread_source = "CSV entry/exit spread"
        else:
            spread_cost = manual_cost
            spread_source = "Manual fallback"
        round_trip_cost = spread_cost + slippage_cost
        net_r = (gross - round_trip_cost) / risk_distance
        trade_time = str(data.iloc[entry_index]["_display_time"]) if "_display_time" in data.columns else str(entry_index)
        trades.append({
            "Entry time (UTC)": trade_time, "Side": side, "Entry": entry, "Stop": stop,
            "Target": target, "Exit": exit_price, "Exit reason": exit_reason,
            "Entry spread": entry_spread, "Exit spread": exit_spread,
            "Spread source": spread_source, "Round-trip cost": round_trip_cost,
            "Gross P/L per oz": gross, "Net R": net_r, "Bars held": exit_index - entry_index
        })
        i = exit_index + 1

    results = pd.DataFrame(trades)
    if results.empty:
        return results, {"trades": 0, "win_rate": 0.0, "profit_factor": 0.0,
                         "expectancy": 0.0, "net_r": 0.0, "max_drawdown_r": 0.0}
    wins = results.loc[results["Net R"] > 0, "Net R"]
    losses = results.loc[results["Net R"] < 0, "Net R"]
    equity = results["Net R"].cumsum()
    drawdown = equity - equity.cummax().clip(lower=0)
    gross_loss = abs(float(losses.sum()))
    metrics = {
        "trades": int(len(results)),
        "win_rate": float((results["Net R"] > 0).mean() * 100),
        "profit_factor": float(wins.sum() / gross_loss) if gross_loss > 0 else float("inf"),
        "expectancy": float(results["Net R"].mean()),
        "net_r": float(results["Net R"].sum()),
        "max_drawdown_r": float(abs(drawdown.min()))
    }
    return results, metrics



def run_video_liquidity_rejection_backtest(frame, lookback=10, reward_risk=2.0,
                                           spread_usd=0.30, slippage_usd=0.10,
                                           max_hold=160, start_time_utc=None):
    """3m sweep/MSS/FVG retest; SL beyond sweep wick, configurable R-multiple TP, closed 30m EMA233 filter."""
    import numpy as np
    import pandas as pd
    required={"open","high","low","close"}
    if not required.issubset(frame.columns):
        raise ValueError("CSV must contain open, high, low and close columns.")
    data=frame.copy()
    for col in ["open","high","low","close","spread_close"]:
        if col in data.columns:
            data[col]=pd.to_numeric(data[col],errors="coerce")
    data=data.dropna(subset=list(required))
    time_col=next((x for x in ["timestamp","time","datetime","date"] if x in data.columns),None)
    if time_col is None:
        raise ValueError("This strategy requires a timestamp/time column.")
    raw_ts=pd.to_numeric(data[time_col],errors="coerce") if time_col=="timestamp" else None
    if raw_ts is not None and raw_ts.notna().mean()>0.95:
        data["_time"]=pd.to_datetime(raw_ts,unit="ms",utc=True,errors="coerce")
    else:
        data["_time"]=pd.to_datetime(data[time_col],utc=True,errors="coerce")
    data=data.dropna(subset=["_time"]).sort_values("_time").drop_duplicates("_time")
    if data.empty:
        raise ValueError("No valid timestamped candles found.")
    data=data.set_index("_time")
    agg={"open":"first","high":"max","low":"min","close":"last"}
    if "spread_close" in data.columns:
        agg["spread_close"]="last"
    bars3=data.resample("3min",label="left",closed="left").agg(agg).dropna(subset=list(required)).reset_index()
    # Use only completed 30m candles; their EMA becomes available at candle close.
    bars30=data.resample("30min",label="left",closed="left").agg(agg).dropna(subset=list(required)).reset_index()
    bars30["_ema30"]=bars30["close"].ewm(span=233,adjust=False,min_periods=233).mean()
    bars30["_available_at"]=bars30["_time"]+pd.Timedelta(minutes=30)
    bars3=pd.merge_asof(bars3.sort_values("_time"),
        bars30[["_available_at","_ema30"]].sort_values("_available_at"),
        left_on="_time",right_on="_available_at",direction="backward")
    if start_time_utc:
        cutoff=pd.to_datetime(start_time_utc,utc=True,errors="coerce")
        if pd.isna(cutoff):
            raise ValueError("Backtest start date/time is invalid.")
        bars3=bars3.loc[bars3["_time"]>=cutoff].reset_index(drop=True)
    if len(bars3)<20:
        raise ValueError("Not enough 3-minute candles for swing and FVG analysis.")
    h,l,cl,o=(bars3[x].to_numpy(float) for x in ["high","low","close","open"])
    spr=bars3["spread_close"].to_numpy(float) if "spread_close" in bars3 else np.full(len(bars3),np.nan)
    times=pd.to_datetime(bars3["_time"],utc=True)
    trades=[]
    diagnostics={"bars_3m":int(len(bars3)),"bars_with_30m_ema":int(bars3["_ema30"].notna().sum()),
        "bars_above_30m_ema":int((bars3["close"]>bars3["_ema30"]).sum()),
        "bars_below_30m_ema":int((bars3["close"]<bars3["_ema30"]).sum()),
        "pivot_pairs":0,"sweep_events":0,"mss_fvg_setups":0,
        "ema_direction_pass":0,"fvg_retests":0,"entries":0,
        "invalidated_before_mss":0,"no_retest_or_ema_reject":0}
    last_exit_time=None
    # Sweep first; allow MSS/FVG to confirm in a later bar (up to 12 bars).
    for j in range(5,len(bars3)-20):
        if last_exit_time is not None and times.iloc[j]<=last_exit_time:
            continue
        sh=next((k for k in range(j-3,max(1,j-50),-1)
            if k+2<j and h[k]>h[k-1] and h[k]>h[k-2] and h[k]>=h[k+1] and h[k]>=h[k+2]),None)
        sl=next((k for k in range(j-3,max(1,j-50),-1)
            if k+2<j and l[k]<l[k-1] and l[k]<l[k-2] and l[k]<=l[k+1] and l[k]<=l[k+2]),None)
        if sh is None or sl is None:
            continue
        diagnostics["pivot_pairs"]+=1
        swept_low,swept_high=float(l[sl]),float(h[sh])
        # Detect either side's liquidity raid on this candle.
        long_sweep = l[j] < swept_low
        short_sweep = h[j] > swept_high
        if not long_sweep and not short_sweep:
            continue
        diagnostics["sweep_events"]+=1

        setup=None
        # After the raid, wait for displacement/MSS and an FVG to form.
        # MSS/FVG must form AFTER the sweep candle. Never evaluate the raid
        # candle itself as a new MSS or as a post-sweep invalidation.
        for q in range(j+1,min(j+13,len(bars3)-max_hold-1)):
            if long_sweep and cl[q] > h[sh] and cl[q] > o[q] and l[q] > h[q-2]:
                setup=("LONG",float(l[j]),float(h[q-2]),float(l[q]),q)
                break
            if short_sweep and cl[q] < l[sl] and cl[q] < o[q] and h[q] < l[q-2]:
                setup=("SHORT",float(h[j]),float(h[q]),float(l[q-2]),q)
                break
            # Only a later candle that takes the swept extreme invalidates the setup.
            if long_sweep and l[q] < swept_low:
                long_sweep=False
            if short_sweep and h[q] > swept_high:
                short_sweep=False
            if not long_sweep and not short_sweep:
                diagnostics["invalidated_before_mss"]+=1
                break
        if setup is None:
            continue
        diagnostics["mss_fvg_setups"]+=1
        side,stop,fvg_bottom,fvg_top,confirm_idx=setup
        if fvg_top<=fvg_bottom:
            continue
        # Enter at the FVG midpoint on its first later retest.
        entry=(fvg_top+fvg_bottom)/2.0
        entry_idx=None
        ema_pass_seen=False
        retest_seen=False
        for q in range(confirm_idx+1,min(confirm_idx+max_hold,len(bars3)-1)):
            ema30=bars3["_ema30"].iloc[q]
            if not np.isfinite(ema30):
                continue
            if side=="LONG" and cl[q]<=ema30:
                continue
            if side=="SHORT" and cl[q]>=ema30:
                continue
            ema_pass_seen=True
            if l[q]<=fvg_top and h[q]>=fvg_bottom:
                retest_seen=True
                diagnostics["fvg_retests"]+=1
                if (side=="LONG" and l[q]<=stop) or (side=="SHORT" and h[q]>=stop):
                    break
                entry_idx=q
                break
            if (side=="LONG" and l[q]<=stop) or (side=="SHORT" and h[q]>=stop):
                break
        if ema_pass_seen:
            diagnostics["ema_direction_pass"]+=1
        if entry_idx is None:
            diagnostics["no_retest_or_ema_reject"]+=1
            continue
        diagnostics["entries"]+=1
        risk=entry-stop if side=="LONG" else stop-entry
        if risk<=0:
            continue
        target=entry+float(reward_risk)*risk if side=="LONG" else entry-float(reward_risk)*risk
        xi=min(entry_idx+max_hold,len(bars3)-1)
        exit_price,reason=float(cl[xi]),"TIME"
        for q in range(entry_idx,xi+1):
            stop_hit,target_hit=((l[q]<=stop,h[q]>=target) if side=="LONG" else (h[q]>=stop,l[q]<=target))
            if stop_hit:
                xi,exit_price,reason=q,stop,"STOP"
                break
            if target_hit:
                xi,exit_price,reason=q,target,"TARGET"
                break
        gross=exit_price-entry if side=="LONG" else entry-exit_price
        es,xs=spr[entry_idx],spr[xi]
        if np.isfinite(es) and np.isfinite(xs):
            cost=max(0.0,es)/2+max(0.0,xs)/2
            source="CSV 3m entry/exit spread"
        else:
            cost=max(0.0,spread_usd)
            source="Manual fallback"
        slip=2*max(0.0,slippage_usd)
        net_r=(gross-cost-slip)/risk
        trades.append({"Entry time (UTC)":str(times.iloc[entry_idx]),"Side":side,
            "Entry":entry,"Stop":stop,"Target":target,"Exit":exit_price,"Exit reason":reason,
            "FVG top":fvg_top,"FVG bottom":fvg_bottom,"Entry spread":es,"Exit spread":xs,
            "Spread source":source,"Round-trip cost":cost+slip,"Gross P/L per oz":gross,
            "Net R":net_r,"Bars held (3m)":xi-entry_idx,
            "30m EMA233":float(bars3["_ema30"].iloc[entry_idx]),
            "Setup":"3m sweep → MSS → FVG retest","EMA filter":"30m EMA233"})
        last_exit_time=times.iloc[xi]
    result=pd.DataFrame(trades)
    if result.empty:
        return result,{"trades":0,"win_rate":0.0,"profit_factor":0.0,"expectancy":0.0,
            "net_r":0.0,"max_drawdown_r":0.0,"candles_3m":int(len(bars3)),
            "bias_filter":"30m EMA233","target_risk_reward":f"1:{reward_risk:g}","diagnostics":diagnostics}
    wins,losses=result.loc[result["Net R"]>0,"Net R"],result.loc[result["Net R"]<0,"Net R"]
    equity=result["Net R"].cumsum()
    drawdown=equity-equity.cummax().clip(lower=0)
    gross_loss=abs(float(losses.sum()))
    metrics={"trades":int(len(result)),"win_rate":float((result["Net R"]>0).mean()*100),
        "profit_factor":float(wins.sum()/gross_loss) if gross_loss else float("inf"),
        "expectancy":float(result["Net R"].mean()),"net_r":float(result["Net R"].sum()),
        "max_drawdown_r":float(abs(drawdown.min())),"candles_3m":int(len(bars3)),
        "bias_filter":"30m EMA233","target_risk_reward":f"1:{reward_risk:g}","diagnostics":diagnostics}
    return result,metrics



def run_m5_liquidity_rejection_backtest(frame, lookback=10, reward_risk=2.0,
                                           spread_usd=0.30, slippage_usd=0.10,
                                           mt5_point_size=0.0, max_hold=160, start_time_utc=None):
    """5m sweep/MSS/FVG retest; SL beyond sweep wick, configurable R-multiple TP, closed 30m EMA233 filter."""
    import numpy as np
    import pandas as pd
    required={"open","high","low","close"}
    if not required.issubset(frame.columns):
        raise ValueError("CSV must contain open, high, low and close columns.")
    data=frame.copy()
    if "date" in data.columns and "time" in data.columns:
        data["_combined_datetime"]=data["date"].astype(str).str.strip()+" "+data["time"].astype(str).str.strip()
    for col in ["open","high","low","close","spread_close","spread"]:
        if col in data.columns:
            data[col]=pd.to_numeric(data[col],errors="coerce")
    # MT5 CSV spread is quoted in broker points. Convert only when the user
    # supplies the verified SYMBOL_POINT value; never guess BTCUSD# digits.
    if "spread_close" not in data.columns and "spread" in data.columns and float(mt5_point_size)>0:
        data["spread_close"]=data["spread"].clip(lower=0)*float(mt5_point_size)
    data=data.dropna(subset=list(required))
    time_col=next((x for x in ["timestamp","_combined_datetime","datetime","time","date"] if x in data.columns),None)
    if time_col is None:
        raise ValueError("This strategy requires a timestamp/time column.")
    raw_ts=pd.to_numeric(data[time_col],errors="coerce") if time_col=="timestamp" else None
    if raw_ts is not None and raw_ts.notna().mean()>0.95:
        data["_time"]=pd.to_datetime(raw_ts,unit="ms",utc=True,errors="coerce")
    else:
        data["_time"]=pd.to_datetime(data[time_col],utc=True,errors="coerce")
    data=data.dropna(subset=["_time"]).sort_values("_time").drop_duplicates("_time")
    if data.empty:
        raise ValueError("No valid timestamped candles found.")
    data=data.set_index("_time")
    agg={"open":"first","high":"max","low":"min","close":"last"}
    if "spread_close" in data.columns:
        agg["spread_close"]="last"
    bars3=data.resample("5min",label="left",closed="left").agg(agg).dropna(subset=list(required)).reset_index()
    # Use only completed 30m candles; their EMA becomes available at candle close.
    bars30=data.resample("30min",label="left",closed="left").agg(agg).dropna(subset=list(required)).reset_index()
    bars30["_ema30"]=bars30["close"].ewm(span=233,adjust=False,min_periods=233).mean()
    bars30["_available_at"]=bars30["_time"]+pd.Timedelta(minutes=30)
    bars3=pd.merge_asof(bars3.sort_values("_time"),
        bars30[["_available_at","_ema30"]].sort_values("_available_at"),
        left_on="_time",right_on="_available_at",direction="backward")
    if start_time_utc:
        cutoff=pd.to_datetime(start_time_utc,utc=True,errors="coerce")
        if pd.isna(cutoff):
            raise ValueError("Backtest start date/time is invalid.")
        bars3=bars3.loc[bars3["_time"]>=cutoff].reset_index(drop=True)
    if len(bars3)<20:
        raise ValueError("Not enough 5-minute candles for swing and FVG analysis.")
    h,l,cl,o=(bars3[x].to_numpy(float) for x in ["high","low","close","open"])
    spr=bars3["spread_close"].to_numpy(float) if "spread_close" in bars3 else np.full(len(bars3),np.nan)
    times=pd.to_datetime(bars3["_time"],utc=True)
    trades=[]
    diagnostics={"bars_5m":int(len(bars3)),"bars_with_30m_ema":int(bars3["_ema30"].notna().sum()),
        "bars_above_30m_ema":int((bars3["close"]>bars3["_ema30"]).sum()),
        "bars_below_30m_ema":int((bars3["close"]<bars3["_ema30"]).sum()),
        "pivot_pairs":0,"sweep_events":0,"mss_fvg_setups":0,
        "ema_direction_pass":0,"fvg_retests":0,"entries":0,
        "invalidated_before_mss":0,"no_retest_or_ema_reject":0}
    last_exit_time=None
    # Sweep first; allow MSS/FVG to confirm in a later bar (up to 12 bars).
    for j in range(5,len(bars3)-20):
        if last_exit_time is not None and times.iloc[j]<=last_exit_time:
            continue
        sh=next((k for k in range(j-3,max(1,j-50),-1)
            if k+2<j and h[k]>h[k-1] and h[k]>h[k-2] and h[k]>=h[k+1] and h[k]>=h[k+2]),None)
        sl=next((k for k in range(j-3,max(1,j-50),-1)
            if k+2<j and l[k]<l[k-1] and l[k]<l[k-2] and l[k]<=l[k+1] and l[k]<=l[k+2]),None)
        if sh is None or sl is None:
            continue
        diagnostics["pivot_pairs"]+=1
        swept_low,swept_high=float(l[sl]),float(h[sh])
        # Detect either side's liquidity raid on this candle.
        long_sweep = l[j] < swept_low
        short_sweep = h[j] > swept_high
        if not long_sweep and not short_sweep:
            continue
        diagnostics["sweep_events"]+=1

        setup=None
        # After the raid, wait for displacement/MSS and an FVG to form.
        # MSS/FVG must form AFTER the sweep candle. Never evaluate the raid
        # candle itself as a new MSS or as a post-sweep invalidation.
        for q in range(j+1,min(j+13,len(bars3)-max_hold-1)):
            if long_sweep and cl[q] > h[sh] and cl[q] > o[q] and l[q] > h[q-2]:
                setup=("LONG",float(l[j]),float(h[q-2]),float(l[q]),q)
                break
            if short_sweep and cl[q] < l[sl] and cl[q] < o[q] and h[q] < l[q-2]:
                setup=("SHORT",float(h[j]),float(h[q]),float(l[q-2]),q)
                break
            # Only a later candle that takes the swept extreme invalidates the setup.
            if long_sweep and l[q] < swept_low:
                long_sweep=False
            if short_sweep and h[q] > swept_high:
                short_sweep=False
            if not long_sweep and not short_sweep:
                diagnostics["invalidated_before_mss"]+=1
                break
        if setup is None:
            continue
        diagnostics["mss_fvg_setups"]+=1
        side,stop,fvg_bottom,fvg_top,confirm_idx=setup
        if fvg_top<=fvg_bottom:
            continue
        # Enter at the FVG midpoint on its first later retest.
        entry=(fvg_top+fvg_bottom)/2.0
        entry_idx=None
        ema_pass_seen=False
        retest_seen=False
        for q in range(confirm_idx+1,min(confirm_idx+max_hold,len(bars3)-1)):
            ema30=bars3["_ema30"].iloc[q]
            if not np.isfinite(ema30):
                continue
            if side=="LONG" and cl[q]<=ema30:
                continue
            if side=="SHORT" and cl[q]>=ema30:
                continue
            ema_pass_seen=True
            if l[q]<=fvg_top and h[q]>=fvg_bottom:
                retest_seen=True
                diagnostics["fvg_retests"]+=1
                if (side=="LONG" and l[q]<=stop) or (side=="SHORT" and h[q]>=stop):
                    break
                entry_idx=q
                break
            if (side=="LONG" and l[q]<=stop) or (side=="SHORT" and h[q]>=stop):
                break
        if ema_pass_seen:
            diagnostics["ema_direction_pass"]+=1
        if entry_idx is None:
            diagnostics["no_retest_or_ema_reject"]+=1
            continue
        diagnostics["entries"]+=1
        risk=entry-stop if side=="LONG" else stop-entry
        if risk<=0:
            continue
        target=entry+float(reward_risk)*risk if side=="LONG" else entry-float(reward_risk)*risk
        xi=min(entry_idx+max_hold,len(bars3)-1)
        exit_price,reason=float(cl[xi]),"TIME"
        for q in range(entry_idx,xi+1):
            stop_hit,target_hit=((l[q]<=stop,h[q]>=target) if side=="LONG" else (h[q]>=stop,l[q]<=target))
            if stop_hit:
                xi,exit_price,reason=q,stop,"STOP"
                break
            if target_hit:
                xi,exit_price,reason=q,target,"TARGET"
                break
        gross=exit_price-entry if side=="LONG" else entry-exit_price
        es,xs=spr[entry_idx],spr[xi]
        if np.isfinite(es) and np.isfinite(xs):
            cost=max(0.0,es)/2+max(0.0,xs)/2
            source="CSV 5m entry/exit spread"
        else:
            cost=max(0.0,spread_usd)
            source="Manual fallback"
        slip=2*max(0.0,slippage_usd)
        net_r=(gross-cost-slip)/risk
        trades.append({"Entry time (UTC)":str(times.iloc[entry_idx]),"Side":side,
            "Entry":entry,"Stop":stop,"Target":target,"Exit":exit_price,"Exit reason":reason,
            "FVG top":fvg_top,"FVG bottom":fvg_bottom,"Entry spread":es,"Exit spread":xs,
            "Spread source":source,"Round-trip cost":cost+slip,"Gross P/L per oz":gross,
            "Net R":net_r,"Bars held (5m)":xi-entry_idx,
            "30m EMA233":float(bars3["_ema30"].iloc[entry_idx]),
            "Setup":"5m sweep → MSS → FVG retest","EMA filter":"30m EMA233"})
        last_exit_time=times.iloc[xi]
    result=pd.DataFrame(trades)
    if result.empty:
        return result,{"trades":0,"win_rate":0.0,"profit_factor":0.0,"expectancy":0.0,
            "net_r":0.0,"max_drawdown_r":0.0,"candles_5m":int(len(bars3)),
            "bias_filter":"30m EMA233","target_risk_reward":f"1:{reward_risk:g}","diagnostics":diagnostics}
    wins,losses=result.loc[result["Net R"]>0,"Net R"],result.loc[result["Net R"]<0,"Net R"]
    equity=result["Net R"].cumsum()
    drawdown=equity-equity.cummax().clip(lower=0)
    gross_loss=abs(float(losses.sum()))
    metrics={"trades":int(len(result)),"win_rate":float((result["Net R"]>0).mean()*100),
        "profit_factor":float(wins.sum()/gross_loss) if gross_loss else float("inf"),
        "expectancy":float(result["Net R"].mean()),"net_r":float(result["Net R"].sum()),
        "max_drawdown_r":float(abs(drawdown.min())),"candles_5m":int(len(bars3)),
        "bias_filter":"30m EMA233","target_risk_reward":f"1:{reward_risk:g}","diagnostics":diagnostics}
    return result,metrics


def run_h1_liquidity_rejection_backtest(frame, lookback=10, reward_risk=2.0,
                                           spread_usd=0.30, slippage_usd=0.10,
                                           mt5_point_size=0.0, max_hold=160, start_time_utc=None):
    """1h sweep/MSS/FVG retest; SL beyond sweep wick, configurable R-multiple TP, closed 4h EMA233 filter."""
    import numpy as np
    import pandas as pd
    required={"open","high","low","close"}
    if not required.issubset(frame.columns):
        raise ValueError("CSV must contain open, high, low and close columns.")
    data=frame.copy()
    if "date" in data.columns and "time" in data.columns:
        data["_combined_datetime"]=data["date"].astype(str).str.strip()+" "+data["time"].astype(str).str.strip()
    for col in ["open","high","low","close","spread_close","spread"]:
        if col in data.columns:
            data[col]=pd.to_numeric(data[col],errors="coerce")
    # MT5 CSV spread is quoted in broker points. Convert only when the user
    # supplies the verified SYMBOL_POINT value; never guess BTCUSD# digits.
    if "spread_close" not in data.columns and "spread" in data.columns and float(mt5_point_size)>0:
        data["spread_close"]=data["spread"].clip(lower=0)*float(mt5_point_size)
    data=data.dropna(subset=list(required))
    time_col=next((x for x in ["timestamp","_combined_datetime","datetime","time","date"] if x in data.columns),None)
    if time_col is None:
        raise ValueError("This strategy requires a timestamp/time column.")
    raw_ts=pd.to_numeric(data[time_col],errors="coerce") if time_col=="timestamp" else None
    if raw_ts is not None and raw_ts.notna().mean()>0.95:
        data["_time"]=pd.to_datetime(raw_ts,unit="ms",utc=True,errors="coerce")
    else:
        data["_time"]=pd.to_datetime(data[time_col],utc=True,errors="coerce")
    data=data.dropna(subset=["_time"]).sort_values("_time").drop_duplicates("_time")
    if data.empty:
        raise ValueError("No valid timestamped candles found.")
    data=data.set_index("_time")
    agg={"open":"first","high":"max","low":"min","close":"last"}
    if "spread_close" in data.columns:
        agg["spread_close"]="last"
    bars1h=data.resample("1h",label="left",closed="left").agg(agg).dropna(subset=list(required)).reset_index()
    # Use only completed 4h candles; their EMA becomes available at candle close.
    bars1h0=data.resample("4h",label="left",closed="left").agg(agg).dropna(subset=list(required)).reset_index()
    bars1h0["_ema4h"]=bars1h0["close"].ewm(span=233,adjust=False,min_periods=233).mean()
    bars1h0["_available_at"]=bars1h0["_time"]+pd.Timedelta(hours=4)
    bars1h=pd.merge_asof(bars1h.sort_values("_time"),
        bars1h0[["_available_at","_ema4h"]].sort_values("_available_at"),
        left_on="_time",right_on="_available_at",direction="backward")
    if start_time_utc:
        cutoff=pd.to_datetime(start_time_utc,utc=True,errors="coerce")
        if pd.isna(cutoff):
            raise ValueError("Backtest start date/time is invalid.")
        bars1h=bars1h.loc[bars1h["_time"]>=cutoff].reset_index(drop=True)
    if len(bars1h)<20:
        raise ValueError("Not enough 1-hour candles for swing and FVG analysis.")
    h,l,cl,o=(bars1h[x].to_numpy(float) for x in ["high","low","close","open"])
    spr=bars1h["spread_close"].to_numpy(float) if "spread_close" in bars1h else np.full(len(bars1h),np.nan)
    times=pd.to_datetime(bars1h["_time"],utc=True)
    trades=[]
    diagnostics={"bars_1h":int(len(bars1h)),"bars_with_4h_ema":int(bars1h["_ema4h"].notna().sum()),
        "bars_above_4h_ema":int((bars1h["close"]>bars1h["_ema4h"]).sum()),
        "bars_below_4h_ema":int((bars1h["close"]<bars1h["_ema4h"]).sum()),
        "pivot_pairs":0,"sweep_events":0,"mss_fvg_setups":0,
        "ema_direction_pass":0,"fvg_retests":0,"entries":0,
        "invalidated_before_mss":0,"no_retest_or_ema_reject":0}
    last_exit_time=None
    # Sweep first; allow MSS/FVG to confirm in a later bar (up to 12 bars).
    for j in range(5,len(bars1h)-20):
        if last_exit_time is not None and times.iloc[j]<=last_exit_time:
            continue
        sh=next((k for k in range(j-3,max(1,j-50),-1)
            if k+2<j and h[k]>h[k-1] and h[k]>h[k-2] and h[k]>=h[k+1] and h[k]>=h[k+2]),None)
        sl=next((k for k in range(j-3,max(1,j-50),-1)
            if k+2<j and l[k]<l[k-1] and l[k]<l[k-2] and l[k]<=l[k+1] and l[k]<=l[k+2]),None)
        if sh is None or sl is None:
            continue
        diagnostics["pivot_pairs"]+=1
        swept_low,swept_high=float(l[sl]),float(h[sh])
        # Detect either side's liquidity raid on this candle.
        long_sweep = l[j] < swept_low
        short_sweep = h[j] > swept_high
        if not long_sweep and not short_sweep:
            continue
        diagnostics["sweep_events"]+=1

        setup=None
        # After the raid, wait for displacement/MSS and an FVG to form.
        # MSS/FVG must form AFTER the sweep candle. Never evaluate the raid
        # candle itself as a new MSS or as a post-sweep invalidation.
        for q in range(j+1,min(j+13,len(bars1h)-max_hold-1)):
            if long_sweep and cl[q] > h[sh] and cl[q] > o[q] and l[q] > h[q-2]:
                setup=("LONG",float(l[j]),float(h[q-2]),float(l[q]),q)
                break
            if short_sweep and cl[q] < l[sl] and cl[q] < o[q] and h[q] < l[q-2]:
                setup=("SHORT",float(h[j]),float(h[q]),float(l[q-2]),q)
                break
            # Only a later candle that takes the swept extreme invalidates the setup.
            if long_sweep and l[q] < swept_low:
                long_sweep=False
            if short_sweep and h[q] > swept_high:
                short_sweep=False
            if not long_sweep and not short_sweep:
                diagnostics["invalidated_before_mss"]+=1
                break
        if setup is None:
            continue
        diagnostics["mss_fvg_setups"]+=1
        side,stop,fvg_bottom,fvg_top,confirm_idx=setup
        if fvg_top<=fvg_bottom:
            continue
        # Enter at the FVG midpoint on its first later retest.
        entry=(fvg_top+fvg_bottom)/2.0
        entry_idx=None
        ema_pass_seen=False
        retest_seen=False
        for q in range(confirm_idx+1,min(confirm_idx+max_hold,len(bars1h)-1)):
            ema4h=bars1h["_ema4h"].iloc[q]
            if not np.isfinite(ema4h):
                continue
            if side=="LONG" and cl[q]<=ema4h:
                continue
            if side=="SHORT" and cl[q]>=ema4h:
                continue
            ema_pass_seen=True
            if l[q]<=fvg_top and h[q]>=fvg_bottom:
                retest_seen=True
                diagnostics["fvg_retests"]+=1
                if (side=="LONG" and l[q]<=stop) or (side=="SHORT" and h[q]>=stop):
                    break
                entry_idx=q
                break
            if (side=="LONG" and l[q]<=stop) or (side=="SHORT" and h[q]>=stop):
                break
        if ema_pass_seen:
            diagnostics["ema_direction_pass"]+=1
        if entry_idx is None:
            diagnostics["no_retest_or_ema_reject"]+=1
            continue
        diagnostics["entries"]+=1
        risk=entry-stop if side=="LONG" else stop-entry
        if risk<=0:
            continue
        target=entry+float(reward_risk)*risk if side=="LONG" else entry-float(reward_risk)*risk
        xi=min(entry_idx+max_hold,len(bars1h)-1)
        exit_price,reason=float(cl[xi]),"TIME"
        for q in range(entry_idx,xi+1):
            stop_hit,target_hit=((l[q]<=stop,h[q]>=target) if side=="LONG" else (h[q]>=stop,l[q]<=target))
            if stop_hit:
                xi,exit_price,reason=q,stop,"STOP"
                break
            if target_hit:
                xi,exit_price,reason=q,target,"TARGET"
                break
        gross=exit_price-entry if side=="LONG" else entry-exit_price
        es,xs=spr[entry_idx],spr[xi]
        if np.isfinite(es) and np.isfinite(xs):
            cost=max(0.0,es)/2+max(0.0,xs)/2
            source="CSV H1 entry/exit spread"
        else:
            cost=max(0.0,spread_usd)
            source="Manual fallback"
        slip=2*max(0.0,slippage_usd)
        net_r=(gross-cost-slip)/risk
        trades.append({"Entry time (UTC)":str(times.iloc[entry_idx]),"Side":side,
            "Entry":entry,"Stop":stop,"Target":target,"Exit":exit_price,"Exit reason":reason,
            "FVG top":fvg_top,"FVG bottom":fvg_bottom,"Entry spread":es,"Exit spread":xs,
            "Spread source":source,"Round-trip cost":cost+slip,"Gross P/L per oz":gross,
            "Net R":net_r,"Bars held (1h)":xi-entry_idx,
            "4H EMA233":float(bars1h["_ema4h"].iloc[entry_idx]),
            "Setup":"1H sweep → MSS → FVG retest","EMA filter":"4H EMA233"})
        last_exit_time=times.iloc[xi]
    result=pd.DataFrame(trades)
    if result.empty:
        return result,{"trades":0,"win_rate":0.0,"profit_factor":0.0,"expectancy":0.0,
            "net_r":0.0,"max_drawdown_r":0.0,"candles_5m":int(len(bars1h)),
            "bias_filter":"4H EMA233","target_risk_reward":f"1:{reward_risk:g}","diagnostics":diagnostics}
    wins,losses=result.loc[result["Net R"]>0,"Net R"],result.loc[result["Net R"]<0,"Net R"]
    equity=result["Net R"].cumsum()
    drawdown=equity-equity.cummax().clip(lower=0)
    gross_loss=abs(float(losses.sum()))
    metrics={"trades":int(len(result)),"win_rate":float((result["Net R"]>0).mean()*100),
        "profit_factor":float(wins.sum()/gross_loss) if gross_loss else float("inf"),
        "expectancy":float(result["Net R"].mean()),"net_r":float(result["Net R"].sum()),
        "max_drawdown_r":float(abs(drawdown.min())),"candles_5m":int(len(bars1h)),
        "bias_filter":"4H EMA233","target_risk_reward":f"1:{reward_risk:g}","diagnostics":diagnostics}
    return result,metrics

def calculate_ema(values, period):
    if len(values) < period:
        return []
    alpha = 2 / (period + 1)
    current = sum(values[:period]) / period
    output = [None] * (period - 1) + [current]
    for value in values[period:]:
        current = alpha * value + (1 - alpha) * current
        output.append(current)
    return output


def calculate_rsi(values, period=14):
    if len(values) <= period:
        return []
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(change, 0.0) for change in changes]
    losses = [max(-change, 0.0) for change in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    output = [None] * period

    def rsi_value(gain, loss):
        # Guard against zero and extremely small floating-point losses.
        if loss <= 1e-12:
            return 100.0 if gain > 1e-12 else 50.0
        if gain <= 1e-12:
            return 0.0
        return 100 - (100 / (1 + gain / loss))

    output.append(rsi_value(avg_gain, avg_loss))
    for index in range(period, len(gains)):
        avg_gain = ((avg_gain * (period - 1)) + gains[index]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[index]) / period
        output.append(rsi_value(avg_gain, avg_loss))
    return output


def calculate_macd(values):
    if len(values) < 34:
        return [], [], []
    fast = calculate_ema(values, 12)
    slow = calculate_ema(values, 26)
    macd = [
        fast[i] - slow[i] if fast[i] is not None and slow[i] is not None else None
        for i in range(len(values))
    ]
    valid = [value for value in macd if value is not None]
    signal_valid = calculate_ema(valid, 9)
    signal = [None] * (len(macd) - len(signal_valid)) + signal_valid
    histogram = [
        macd[i] - signal[i] if macd[i] is not None and signal[i] is not None else None
        for i in range(len(macd))
    ]
    return macd, signal, histogram


@st.cache_data(ttl=5)
def get_btc_price():
    # Kraken public ticker is used as an alternative to Binance.
    url = "https://api.kraken.com/0/public/Ticker?pair=XBTUSD"
    request = Request(url, headers={"User-Agent": "GoldTraderDesk/1.0"})
    with urlopen(request, timeout=10) as response:
        data = json.loads(response.read().decode("utf-8"))
    if data.get("error"):
        raise ValueError("; ".join(data["error"]))
    result = data.get("result", {})
    ticker = next(iter(result.values()), {})
    last_trade = ticker.get("c", [])
    if not last_trade:
        raise ValueError("BTC/USD price not found in Kraken response")
    return float(last_trade[0]), datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")


@st.cache_data(ttl=15)
def get_btc_ohlc(interval):
    url = f"https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval={interval}"
    request = Request(url, headers={"User-Agent": "GoldTraderDesk/1.0"})
    with urlopen(request, timeout=15) as response:
        data = json.loads(response.read().decode("utf-8"))
    if data.get("error"):
        raise ValueError("; ".join(data["error"]))
    result = data.get("result", {})
    pair_key = next((key for key in result if key != "last"), None)
    if not pair_key:
        raise ValueError("No BTC/USD candle data returned by Kraken")
    rows = result[pair_key]
    candles = []
    for row in rows:
        candles.append({
            "time": datetime.fromtimestamp(float(row[0]), tz=timezone.utc),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4])
        })
    return candles

st.set_page_config(
    page_title="Gold Trader Desk",
    page_icon="🟡",
    layout="wide"
)

st.title("🟡 Gold Trader Desk")
st.caption("Professional XAUUSD Analysis Dashboard | Analysis Only")
@st.fragment(run_every="1s")
def live_market_panel():
    st.subheader("🌍 Live Market Reference")
    gold_col, btc_col = st.columns(2)

    with gold_col:
        st.markdown("**🟡 Gold — Exness live Bid/Ask ticks**")
        exness_cfg = st.secrets.get("exness", {})
        required = ["api_key", "private_key", "account_id", "discovery_base_url"]
        configured = all(str(exness_cfg.get(k, "")).strip() for k in required)
        if configured:
            instrument = str(exness_cfg.get("instrument", "XAUUSD")).strip()
            try:
                stream = get_exness_tick_stream(
                    str(exness_cfg["api_key"]),
                    str(exness_cfg["private_key"]),
                    str(exness_cfg["account_id"]),
                    str(exness_cfg["discovery_base_url"]),
                    instrument
                )
                tick, feed_status, feed_error = stream.snapshot()
                st.write(f"Instrument: **{instrument}**")
                if tick:
                    bid, ask = tick["bid"], tick["ask"]
                    mid = (bid + ask) / 2
                    c1, c2, c3 = st.columns(3)
                    c1.metric("Bid", f"${bid:,.2f}")
                    c2.metric("Ask", f"${ask:,.2f}")
                    c3.metric("Spread", f"${(ask-bid):.2f}")
                    tick_time = datetime.fromisoformat(tick["timestamp"].replace("Z", "+00:00"))
                    age = max(0.0, (datetime.now(timezone.utc) - tick_time).total_seconds())
                    st.metric("Mid price", f"${mid:,.2f}")
                    st.write(f"Tick time (UTC): **{tick['timestamp']}**")
                    if age <= 5:
                        st.success(f"EXNESS LIVE — tick age {age:.2f}s")
                    else:
                        st.warning(f"EXNESS STALE — last tick age {age:.1f}s")
                    st.session_state.setdefault("exness_gold_history", [])
                    st.session_state.exness_gold_history.append(mid)
                    st.session_state.exness_gold_history = st.session_state.exness_gold_history[-90:]
                    if len(st.session_state.exness_gold_history) > 1:
                        st.line_chart(st.session_state.exness_gold_history, height=140)
                else:
                    st.info(f"Exness feed: {feed_status}. Waiting for first quote.")
                if feed_error:
                    st.error(f"Exness feed detail: {feed_error}")
            except Exception as e:
                st.error(f"Exness feed setup error: {e}")
        else:
            st.warning("Exness API credentials are not configured yet. Add the read-only API values in Streamlit → App settings → Secrets.")
            try:
                spot, updated, status, age = get_gold_spot()
                st.metric("Public indicative spot (not Exness)", f"${spot:,.2f}")
                st.caption(f"XAUS reference only | Updated: {updated} | Feed status: {str(status).upper()}")
            except Exception as e:
                st.error(f"Public fallback feed unavailable: {e}")

    with btc_col:
        st.markdown("**₿ Bitcoin (BTC/USDT)**")
        try:
            btc, btc_updated = get_btc_price()
            st.metric("BTC/USD Reference Price", f"${btc:,.2f}")
            st.write("Market status: **24/7 reference market**")
            st.caption(f"Source: Kraken public ticker | Checked: {btc_updated}")
            st.session_state.setdefault("btc_price_history", [])
            st.session_state.btc_price_history.append(btc)
            st.session_state.btc_price_history = st.session_state.btc_price_history[-60:]
            if len(st.session_state.btc_price_history) > 1:
                st.line_chart(st.session_state.btc_price_history, height=140)
        except Exception as e:
            st.error(f"BTC feed unavailable: {e}")

    st.caption("Gold live panel uses Exness read-only Bid/Ask ticks when configured. Updates are streamed by Exness and the dashboard refreshes every second. Candlestick history remains a separate indicative public feed. No order execution is enabled.")

live_market_panel()



st.divider()
st.subheader("🟡 XAU/USD Gold Candlestick Chart")
st.caption("XAUS public spot-market candles — indicative reference data, not exact Exness MT5 Bid/Ask.")
gold_tf = st.selectbox(
    "Gold chart timeframe",
    options=["5m", "15m", "30m", "1h", "1d"],
    format_func=lambda value: {
        "5m": "5 minutes", "15m": "15 minutes", "30m": "30 minutes",
        "1h": "1 hour", "1d": "1 day"
    }[value],
    key="gold_candle_timeframe"
)
gold_ranges = {"5m": "5d", "15m": "5d", "30m": "1mo", "1h": "3mo", "1d": "2y"}
try:
    gold_candles, returned_interval, gold_status, gold_updated = get_gold_ohlc(
        gold_tf, gold_ranges[gold_tf]
    )
    if gold_candles:
        gold_times = [item["time"] for item in gold_candles]
        gold_closes = [item["close"] for item in gold_candles]
        gold_fig = make_subplots(
            rows=3, cols=1, shared_xaxes=True,
            vertical_spacing=0.05, row_heights=[0.60, 0.20, 0.20]
        )
        gold_fig.add_trace(go.Candlestick(
            x=gold_times,
            open=[item["open"] for item in gold_candles],
            high=[item["high"] for item in gold_candles],
            low=[item["low"] for item in gold_candles],
            close=gold_closes,
            name="XAU/USD"
        ), row=1, col=1)

        # EMA 233: seed with the first 233-candle SMA, then apply the EMA recurrence.
        ema_period = 233
        if len(gold_closes) >= ema_period:
            alpha = 2 / (ema_period + 1)
            ema_values = [None] * (ema_period - 1)
            ema_current = sum(gold_closes[:ema_period]) / ema_period
            ema_values.append(ema_current)
            for close_price in gold_closes[ema_period:]:
                ema_current = alpha * close_price + (1 - alpha) * ema_current
                ema_values.append(ema_current)
            gold_fig.add_trace(go.Scatter(
                x=gold_times,
                y=ema_values,
                mode="lines",
                name="EMA 233",
                line=dict(width=2)
            ), row=1, col=1)
        else:
            st.warning(
                f"EMA 233 needs at least 233 candles; this feed returned {len(gold_closes)}."
            )

        # RSI 14 using Wilder smoothing.
        rsi_period = 14
        if len(gold_closes) > rsi_period:
            changes = [gold_closes[i] - gold_closes[i - 1] for i in range(1, len(gold_closes))]
            gains = [max(change, 0.0) for change in changes]
            losses = [max(-change, 0.0) for change in changes]
            avg_gain = sum(gains[:rsi_period]) / rsi_period
            avg_loss = sum(losses[:rsi_period]) / rsi_period
            rsi_values = [None] * rsi_period

            def calculate_rsi_point(gain, loss):
                # Guard against zero and extremely small floating-point losses.
                if loss <= 1e-12:
                    return 100.0 if gain > 1e-12 else 50.0
                if gain <= 1e-12:
                    return 0.0
                relative_strength = gain / loss
                return 100 - (100 / (1 + relative_strength))

            rsi_values.append(calculate_rsi_point(avg_gain, avg_loss))
            for index in range(rsi_period, len(gains)):
                avg_gain = ((avg_gain * (rsi_period - 1)) + gains[index]) / rsi_period
                avg_loss = ((avg_loss * (rsi_period - 1)) + losses[index]) / rsi_period
                rsi_values.append(calculate_rsi_point(avg_gain, avg_loss))

            gold_fig.add_trace(go.Scatter(
                x=gold_times,
                y=rsi_values,
                mode="lines",
                name="RSI 14",
                line=dict(width=1.6)
            ), row=2, col=1)
            gold_fig.add_hline(y=70, line_dash="dash", row=2, col=1)
            gold_fig.add_hline(y=30, line_dash="dash", row=2, col=1)
        else:
            st.warning("RSI 14 needs at least 15 candles.")

        # MACD (12, 26, 9): EMA12 minus EMA26, with a 9-period signal line.
        def ema_series(values, period):
            alpha = 2 / (period + 1)
            result = [None] * (period - 1)
            current = sum(values[:period]) / period
            result.append(current)
            for value in values[period:]:
                current = alpha * value + (1 - alpha) * current
                result.append(current)
            return result

        if len(gold_closes) >= 34:
            ema12 = ema_series(gold_closes, 12)
            ema26 = ema_series(gold_closes, 26)
            macd_values = [
                (ema12[i] - ema26[i]) if ema12[i] is not None and ema26[i] is not None else None
                for i in range(len(gold_closes))
            ]
            valid_macd = [value for value in macd_values if value is not None]
            signal_valid = ema_series(valid_macd, 9)
            signal_values = [None] * (len(gold_closes) - len(signal_valid)) + signal_valid
            histogram = [
                (macd_values[i] - signal_values[i])
                if macd_values[i] is not None and signal_values[i] is not None else None
                for i in range(len(gold_closes))
            ]
            gold_fig.add_trace(go.Bar(
                x=gold_times, y=histogram, name="MACD Histogram", opacity=0.55
            ), row=3, col=1)
            gold_fig.add_trace(go.Scatter(
                x=gold_times, y=macd_values, mode="lines",
                name="MACD", line=dict(width=1.5)
            ), row=3, col=1)
            gold_fig.add_trace(go.Scatter(
                x=gold_times, y=signal_values, mode="lines",
                name="Signal 9", line=dict(width=1.5)
            ), row=3, col=1)
            gold_fig.add_hline(y=0, line_dash="dash", row=3, col=1)
        else:
            st.warning("MACD 12, 26, 9 needs at least 34 candles.")

        gold_fig.update_layout(
            height=680,
            xaxis_rangeslider_visible=False,
            template="plotly_dark",
            margin=dict(l=10, r=10, t=25, b=10),
            yaxis_title="Price (USD per troy oz)",
            xaxis_title="Time (UTC)",
            showlegend=True
        )
        gold_fig.update_yaxes(title_text="RSI", range=[0, 100], row=2, col=1)
        gold_fig.update_yaxes(title_text="MACD", row=3, col=1)
        st.plotly_chart(gold_fig, use_container_width=True, config={"displayModeBar": True})
        st.caption(
            f"Showing {len(gold_candles)} candles | Feed: {str(gold_status).upper()} | "
            f"Last source update: {gold_updated} | Refresh cache: 30 seconds."
        )
    else:
        st.warning("XAUS did not return Gold candles for this timeframe.")
except Exception as e:
    st.error(f"Gold candlestick feed unavailable: {e}")

st.divider()
st.subheader("₿ BTC/USD Candlestick Chart")
st.caption("Kraken exchange candles — reference market data, not Exness pricing.")
timeframe = st.selectbox(
    "BTC chart timeframe",
    options=[1, 5, 15, 60],
    format_func=lambda value: {1: "1 minute", 5: "5 minutes", 15: "15 minutes", 60: "1 hour"}[value],
    key="btc_candle_timeframe"
)
try:
    candles = get_btc_ohlc(timeframe)
    if candles:
        fig = go.Figure(data=[go.Candlestick(
            x=[item["time"] for item in candles],
            open=[item["open"] for item in candles],
            high=[item["high"] for item in candles],
            low=[item["low"] for item in candles],
            close=[item["close"] for item in candles],
            name="BTC/USD"
        )])
        fig.update_layout(
            height=520,
            xaxis_rangeslider_visible=False,
            template="plotly_dark",
            margin=dict(l=10, r=10, t=25, b=10),
            yaxis_title="Price (USD)",
            xaxis_title="Time (UTC)"
        )
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": True})
        st.caption(f"Showing up to {len(candles)} candles. Data refreshes from Kraken every 15 seconds.")
    else:
        st.warning("No BTC candle data returned.")
except Exception as e:
    st.error(f"BTC candlestick feed unavailable: {e}")

st.sidebar.title("Workspace")
st.sidebar.write("Instrument: XAUUSD")
st.sidebar.write("Broker: Exness MT5")
st.sidebar.info("Manual price input only. No trading execution.")

st.sidebar.subheader("Exness Market Quote")
bid = st.sidebar.number_input("Bid Price", min_value=0.0, value=0.0)
ask = st.sidebar.number_input("Ask Price", min_value=0.0, value=0.0)

if bid > 0 and ask >= bid and ask > 0:
    st.metric("Current Spread", f"{ask-bid:.2f}")
elif bid > 0 or ask > 0:
    st.warning("Please enter valid Bid and Ask prices.")

if bid > 0 and ask >= bid and ask > 0:
    a, b, c = st.columns(3)
    a.metric("Bid", f"{bid:,.2f}")
    b.metric("Ask", f"{ask:,.2f}")
    c.metric("Spread", f"{ask-bid:.2f}")
else:
    st.warning("Enter your Exness MT5 quote to display the market snapshot.")

st.divider()
st.subheader("11 Analysis Modules")

tabs = st.tabs([
    "Analyst", "Scanner", "Alerts", "Entry", "Exit",
    "Risk", "News", "Broker", "Budget", "Backtest", "Research"
])

with tabs[0]:
    st.header("Multi-Timeframe Analysis")
    for tf in ["D1", "H4", "H1", "M15"]:
        with st.expander(f"{tf} Market Structure"):
            st.selectbox(
                f"{tf} Trend",
                ["Not assessed", "Bullish", "Bearish", "Sideways"],
                key=f"trend_{tf}"
            )
            st.text_area("Structure, BOS / CHoCH and liquidity observations",
                         key=f"structure_{tf}")

with tabs[1]:
    st.header("XAUUSD Indicator Scanner")
    if "gold_candles" in globals() and gold_candles:
        scan_closes = [item["close"] for item in gold_candles]
        scan_price = scan_closes[-1]
        scan_ema = calculate_ema(scan_closes, 233)
        scan_rsi = calculate_rsi(scan_closes, 14)
        scan_macd, scan_signal, scan_hist = calculate_macd(scan_closes)
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("Latest candle close", f"${scan_price:,.2f}")
        s2.metric("EMA 233", f"${scan_ema[-1]:,.2f}" if scan_ema and scan_ema[-1] is not None else "Not enough candles")
        s3.metric("RSI 14", f"{scan_rsi[-1]:.2f}" if scan_rsi and scan_rsi[-1] is not None else "Not enough candles")
        s4.metric("MACD histogram", f"{scan_hist[-1]:.4f}" if scan_hist and scan_hist[-1] is not None else "Not enough candles")
        if scan_ema and scan_ema[-1] is not None:
            trend = "Bullish bias" if scan_price > scan_ema[-1] else "Bearish bias"
            st.write(f"**EMA 233 trend filter:** {trend}")
        if scan_rsi and scan_rsi[-1] is not None:
            rsi_now = scan_rsi[-1]
            st.write("**RSI condition:** " + ("Overbought reference zone" if rsi_now >= 70 else "Oversold reference zone" if rsi_now <= 30 else "Neutral zone"))
        if scan_hist and scan_hist[-1] is not None:
            st.write("**MACD momentum:** " + ("Positive" if scan_hist[-1] > 0 else "Negative" if scan_hist[-1] < 0 else "Flat"))
        st.caption("Rule-based indicator snapshot only. It is not a trade signal and does not account for spread, news, or higher-timeframe structure.")
    else:
        st.warning("Gold candle data is unavailable. Check the Gold chart feed and selected timeframe.")
    st.text_area("Analyst observations", key="scanner_observations")

with tabs[2]:
    st.header("Price Alert Monitor")
    upper = st.number_input("Upper price alert (USD)", min_value=0.0, value=0.0, step=0.1)
    lower = st.number_input("Lower price alert (USD)", min_value=0.0, value=0.0, step=0.1)
    if upper > 0 and lower > 0 and lower >= upper:
        st.error("Lower alert must be below the upper alert.")
    elif "gold_candles" in globals() and gold_candles:
        alert_price = gold_candles[-1]["close"]
        st.metric("Latest Gold candle close", f"${alert_price:,.2f}")
        if upper > 0 and alert_price >= upper:
            st.success(f"Upper level reached: {upper:,.2f}")
        elif lower > 0 and alert_price <= lower:
            st.warning(f"Lower level reached: {lower:,.2f}")
        else:
            st.info("No configured price level has been reached on the latest candle.")
    else:
        st.warning("Gold candle feed unavailable; price alerts cannot be evaluated.")
    st.caption("In-dashboard condition checks only. Browser push, email and mobile notifications are not configured. Alerts are evaluated when the app reruns.")

with tabs[3]:
    st.header("Entry Conditions")
    st.checkbox("Liquidity sweep confirmed")
    st.checkbox("BOS / CHoCH confirmed")
    st.checkbox("Retest confirmed")
    st.checkbox("Risk-to-reward checked")
    st.text_area("Entry thesis and invalidation")

with tabs[4]:
    st.header("Exit Planning")
    st.text_area("Take-profit levels")
    st.text_area("Stop-loss and invalidation conditions")

with tabs[5]:
    st.header("Risk Calculator")
    balance = st.number_input("Account balance (USD)", min_value=0.0, value=1000.0)
    risk = st.number_input("Risk percentage", min_value=0.0, max_value=100.0, value=1.0)
    stop = st.number_input("Stop distance (USD)", min_value=0.0, value=5.0)
    contract = st.number_input("Contract size (oz per lot)", min_value=0.0, value=100.0)

    cash_risk = balance * risk / 100
    st.metric("Risk Amount", f"${cash_risk:.2f}")

    if stop > 0 and contract > 0:
        lots = cash_risk / (stop * contract)
        st.metric("Illustrative Lot Size", f"{lots:.3f}")

    st.caption("Verify Exness contract specifications before using this estimate.")

with tabs[6]:
    st.header("News & Macro Analysis")
    st.text_area("Fed, USD, inflation, yields and geopolitical developments")

with tabs[7]:
    st.header("Broker Monitor")
    st.write("Broker: Exness MT5")
    st.write("Mode: Manual quote entry")
    st.write("No MT5 login or order execution.")

with tabs[8]:
    st.header("Trading Budget")
    daily_limit = st.number_input("Daily loss limit (USD)", min_value=0.0, value=30.0)
    daily_loss = st.number_input("Today's loss (USD)", min_value=0.0, value=0.0)
    remaining = max(0, daily_limit - daily_loss)
    st.metric("Remaining Risk Budget", f"${remaining:.2f}")

    if daily_limit > 0 and daily_loss >= daily_limit:
        st.error("Daily loss limit reached.")

with tabs[9]:
    st.header("Historical Backtesting")
    st.write("Choose a strategy to backtest.")
    bt_strategy = st.selectbox("Backtest strategy", ["3m: Sweep + MSS + FVG Retest", "5m: Sweep + MSS + FVG Retest", "1h: Sweep + MSS + FVG Retest", "Existing: Sweep + BOS + Retest"], index=0)
    if bt_strategy.startswith("3m:"):
        st.caption("3m sweep → MSS → FVG midpoint retest. SL at the actual sweep wick; default TP is 1:3. Direction filter: last CLOSED 30m EMA233.")
    elif bt_strategy.startswith("5m:"):
        st.caption("5m sweep → MSS → FVG midpoint retest. SL at the actual sweep wick; default TP is 1:3. Direction filter: last CLOSED 30m EMA233. Use M5 candles or M1 data resampled to M5.")
    elif bt_strategy.startswith("1h:"):
        st.caption("H1 sweep → MSS → FVG midpoint retest. SL at actual sweep wick; default TP 1:3. Direction filter: last CLOSED 4H EMA233. Upload Exness M5/M1 data; it will be resampled to H1.")
    else:
        st.caption("Existing model: Liquidity sweep → BOS → retest → next-candle-open entry.")
    st.caption("Upload OHLC CSV data. Required columns: open, high, low, close. Optional: timestamp/time and spread_close. When spread_close is present, entry and exit spread are applied automatically.")
    backtest_file = st.file_uploader("Upload historical candles (CSV)", type=["csv"], key="backtest_csv")
    bt1, bt2, bt3, bt4 = st.columns(4)
    with bt1:
        bt_lookback = st.number_input("Sweep lookback", min_value=3, max_value=100, value=10, step=1)
    with bt2:
        bt_rr = st.number_input("Target R multiple", min_value=0.5, max_value=10.0, value=3.0, step=0.5)
    with bt3:
        bt_spread = st.number_input("Fallback round-trip spread cost (price units)", min_value=0.0, value=0.30, step=0.05)
    with bt4:
        bt_slippage = st.number_input("Slippage per side (price units)", min_value=0.0, value=0.10, step=0.05)
    bt_mt5_point_size = 0.0
    if bt_strategy.startswith(("5m:", "1h:")):
        bt_mt5_point_size = st.number_input(
            "MT5 SYMBOL_POINT (price units per point)", min_value=0.0, value=0.0,
            format="%.8f", help="Enter the exact Point value shown in Exness MT5 BTCUSD# Specification. Example only: if Point is 0.01, enter 0.01. Do not guess."
        )
        if bt_mt5_point_size <= 0:
            st.info("MT5 spread column will NOT be converted yet. Backtest will use the fallback spread cost above. Enter the verified BTCUSD# SYMBOL_POINT to apply historical MT5 spread.")

    bt_start_utc = st.text_input("Backtest start (UTC)", value="", help="Leave blank (default) to test the FULL uploaded CSV. Enter a UTC timestamp only if you intentionally want a partial-period test.")
    if backtest_file is not None:
        st.info(f"CSV selected: {backtest_file.name} | Size: {backtest_file.size / (1024*1024):.1f} MB")
        if st.button("Run 70/30 Train-Validation", type="primary", key="run_strategy_backtest"):
            try:
                import pandas as pd
                with st.spinner("Splitting historical data and running train/validation tests..."):
                    import io
                    raw_csv = backtest_file.getvalue()
                    # MT5 exports may be comma-, semicolon- or tab-delimited.
                    # Sniffing can mistake a tab-separated header for one column, so
                    # explicitly retry with the delimiter that occurs most often.
                    bt_frame = pd.read_csv(io.BytesIO(raw_csv), sep=None, engine="python")
                    if len(bt_frame.columns) == 1:
                        first_line = raw_csv.decode("utf-8-sig", errors="replace").splitlines()[0]
                        delimiters = ["\\t", ";", ","]
                        delimiter = max(delimiters, key=lambda d: first_line.count(d))
                        if first_line.count(delimiter) > 0:
                            bt_frame = pd.read_csv(io.BytesIO(raw_csv), sep=delimiter, engine="python")
                    bt_frame.columns = [str(col).replace("\\ufeff", "").strip().strip("<>").strip().lower() for col in bt_frame.columns]
                    # Normalize common MT5 date/time header variants.
                    if "date" in bt_frame.columns and "time" in bt_frame.columns:
                        bt_frame["_combined_datetime"] = bt_frame["date"].astype(str).str.strip() + " " + bt_frame["time"].astype(str).str.strip()
                    elif "gmt time" in bt_frame.columns:
                        bt_frame["_combined_datetime"] = bt_frame["gmt time"].astype(str).str.strip()
                    time_col = next((x for x in ["timestamp", "_combined_datetime", "datetime", "time", "date"] if x in bt_frame.columns), None)
                    if time_col is None:
                        raise ValueError("Could not identify a time column. Detected CSV columns: " + ", ".join(map(str, bt_frame.columns)))
                    if time_col == "timestamp" and pd.to_numeric(bt_frame[time_col], errors="coerce").notna().mean() > 0.95:
                        bt_frame["_split_time"] = pd.to_datetime(pd.to_numeric(bt_frame[time_col], errors="coerce"), unit="ms", utc=True, errors="coerce")
                    else:
                        bt_frame["_split_time"] = pd.to_datetime(bt_frame[time_col], utc=True, errors="coerce")
                    bt_frame = bt_frame.dropna(subset=["_split_time"]).sort_values("_split_time").drop_duplicates("_split_time").reset_index(drop=True)
                    if bt_start_utc.strip():
                        cutoff = pd.to_datetime(bt_start_utc.strip(), utc=True, errors="coerce")
                        if pd.isna(cutoff):
                            raise ValueError("Backtest start date/time is invalid.")
                        bt_frame = bt_frame.loc[bt_frame["_split_time"] >= cutoff].reset_index(drop=True)
                    if len(bt_frame) < 100:
                        raise ValueError("Not enough timestamped candles for a 70/30 split.")
                    split_idx = int(len(bt_frame) * 0.70)
                    split_time = bt_frame["_split_time"].iloc[split_idx]
                    train_frame = bt_frame.iloc[:split_idx].drop(columns=["_split_time"])
                    # Include seven days of pre-validation candles to warm up the 30m EMA233.
                    warmup_days = 45 if bt_strategy.startswith("1h:") else 7
                    warmup_time = split_time - pd.Timedelta(days=warmup_days)
                    validation_context = bt_frame.loc[bt_frame["_split_time"] >= warmup_time].drop(columns=["_split_time"])
                    backtest_fn = (run_video_liquidity_rejection_backtest if bt_strategy.startswith("3m:") else run_m5_liquidity_rejection_backtest if bt_strategy.startswith("5m:") else run_h1_liquidity_rejection_backtest if bt_strategy.startswith("1h:") else run_sweep_bos_retest_backtest)
                    common = dict(lookback=int(bt_lookback), reward_risk=float(bt_rr),
                                  spread_usd=float(bt_spread), slippage_usd=float(bt_slippage))
                    if bt_strategy.startswith(("5m:", "1h:")):
                        common["mt5_point_size"] = float(bt_mt5_point_size)
                    train_trades, train_metrics = backtest_fn(train_frame, **common)
                    validation_trades, validation_metrics = backtest_fn(
                        validation_context, start_time_utc=split_time.isoformat(), **common
                    )
                    if not train_trades.empty:
                        train_trades.insert(0, "Period", "Train (70%)")
                    if not validation_trades.empty:
                        validation_trades.insert(0, "Period", "Validation (30%)")
                    all_trades = pd.concat([train_trades, validation_trades], ignore_index=True)
                    st.session_state["xau_bt_split"] = {
                        "train_metrics": train_metrics, "validation_metrics": validation_metrics,
                        "trades": all_trades, "train_rows": len(train_frame),
                        "validation_rows": len(bt_frame) - split_idx, "split_time": split_time.isoformat()
                    }
                    st.session_state["xau_bt_filename"] = backtest_file.name
                    st.session_state["xau_bt_settings"] = {
                        "strategy": bt_strategy, "lookback": int(bt_lookback), "rr": float(bt_rr),
                        "slippage": float(bt_slippage), "split": "70/30 chronological",
                        "validation_start_utc": split_time.isoformat()
                    }
            except Exception as e:
                st.error(f"Backtest could not run: {e}")
        if "xau_bt_split" in st.session_state:
            split_result = st.session_state["xau_bt_split"]
            st.caption(f"Last run: {st.session_state.get('xau_bt_filename', 'CSV')} | Settings: {st.session_state.get('xau_bt_settings', {})}")
            st.write(f"Chronological split: 70% training ({split_result['train_rows']:,} source candles) / 30% validation ({split_result['validation_rows']:,} source candles).")
            st.caption(f"Validation trading begins: {split_result['split_time']}")
            for period_name, metric_key in [("Training — first 70%", "train_metrics"), ("Validation — final 30% (unseen)", "validation_metrics")]:
                metrics = split_result[metric_key]
                st.subheader(period_name)
                if metrics["trades"] == 0:
                    st.warning("No qualifying trades in this period.")
                    st.json(metrics.get("diagnostics", {}))
                    continue
                m1, m2, m3, m4, m5 = st.columns(5)
                m1.metric("Trades", metrics["trades"])
                m2.metric("Win rate", f'{metrics["win_rate"]:.1f}%')
                pf = "∞" if metrics["profit_factor"] == float("inf") else f'{metrics["profit_factor"]:.2f}'
                m3.metric("Profit factor", pf)
                m4.metric("Expectancy", f'{metrics["expectancy"]:.3f} R')
                m5.metric("Net result", f'{metrics["net_r"]:.2f} R')
                st.metric("Maximum drawdown", f'{metrics["max_drawdown_r"]:.2f} R')
            if not split_result["trades"].empty:
                st.dataframe(split_result["trades"], use_container_width=True, hide_index=True)
                st.download_button("Download train + validation trade log CSV", split_result["trades"].to_csv(index=False).encode("utf-8"),
                                   file_name="xauusd_train_validation_trade_log.csv", mime="text/csv")
        else:
            st.caption("Upload complete. Press Run 70/30 Train-Validation when ready.")
    st.warning("Research tool only. H1 mode resamples uploaded lower-timeframe OHLC data to H1 and uses the last completed 4H EMA233. When MT5 SYMBOL_POINT is supplied, raw MT5 spread points are converted into price units; otherwise the configured fallback spread is used. Slippage is applied per side. The model assumes stop-first when stop and target are touched in one candle. It is not an exact Exness execution simulation.")

with tabs[10]:
    st.header("Research & Intelligence")
    st.text_input("Source URL")
    st.text_area("Confirmed facts and source claims")
    st.text_area("Alternative explanations")
    st.text_area("Information gaps")
    st.selectbox("Assessment Confidence", ["Low", "Moderate", "High"])

st.divider()
st.caption("Gold Trader Desk | Analysis only | No automatic trading")

