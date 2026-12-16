# Exness Read-Only Live Tick Feed Setup

The Gold Trader Desk now supports Exness Trader API WebSocket ticks. It only subscribes to market data; no order-placement code is called.

## 1. Confirm API eligibility

Exness API access is account- and eligibility-dependent. In Exness Personal Area, open Key Management. Create a Trader API key with **Trading Read-only** scope and select the account that should provide quotes. If Key Management does not offer this scope or the account cannot be selected, contact Exness support; do not use MT5 passwords as a workaround.

## 2. Copy the required values

From Key Management, securely save:
- API key identifier
- Private signing key (Exness-generated key is 128 hexadecimal characters; an own-generated Ed25519 key may be PKCS#8 PEM)
- Trading account ID
- Gateway host shown in the DNS widget (this is the discovery base URL, not a guessed URL)

Choose the exact Gold instrument name exposed for that account. The default is `XAUUSD`; if the account uses another symbol, replace it with the exact API instrument name.

## 3. Add Streamlit Secrets

Open the Streamlit Community Cloud app dashboard for this repository, then **Settings → Secrets**. Add the following TOML, replacing every placeholder with your own values:

```toml
[exness]
api_key = "YOUR_EXNESS_API_KEY"
private_key = "YOUR_128_CHARACTER_HEX_PRIVATE_KEY_OR_PEM_TEXT"
account_id = "YOUR_TRADING_ACCOUNT_ID"
discovery_base_url = "https://HOST_FROM_EXNESS_KEY_MANAGEMENT_DNS_WIDGET"
instrument = "XAUUSD"
```

Do not put secrets in GitHub, source code, screenshots, or ChatGPT messages. Do not use your MT5 trading password here. Never paste the private key into a public issue.

If your private key is PEM, paste the full PKCS#8 block as a TOML multiline string, for example:

```toml
private_key = """-----BEGIN PRIVATE KEY-----
YOUR_PRIVATE_KEY_CONTENT
-----END PRIVATE KEY-----"""
```

## 4. Restart and verify

Save Secrets and reboot the Streamlit app. The live panel should show:
- Exness Bid
- Exness Ask
- Spread
- Mid price
- Tick timestamp (UTC)
- LIVE or STALE status

If authentication fails, check the API key, private key format, selected account, allowed IPs, and read-only Trading scope. If the instrument is not found or no quotes arrive, confirm the exact instrument name in the account's instrument list.

The public XAUS quote remains only as an indicative fallback. Historical public candles are separate from the Exness tick stream.

## Safety

The integration is read-only in this dashboard. It does not submit, modify, or close trades. Exness API access may be unavailable for some accounts or regions and is subject to Exness eligibility and permissions.
