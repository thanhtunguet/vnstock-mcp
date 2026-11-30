# FHSC data fields - S0 survey

Dated: 2026-11-29

## Live findings

- Commodity catalog exposes `XAU` with `name=Gold` and `unit=ounce`.
- The package supports the FHSC source through `vnstock_oapi.source("fhsc")`.
- A `1D` commodity OHLC call accepted the request and returned `data.resolution=1D` with a `series` array.
- On 2026-11-27, the live response returned an empty `series` array.
- A `30m` commodity OHLC call was rejected with HTTP 400: `resolution must be one of: 1D`.
- Therefore, the current implementation does not claim `5m`, `15m`, `30m`, or `1H` support for FHSC.
- Gold derived `1W`/`1M` bars can be resampled from `1D` bars in server code.
- Daily OHLC timestamps and the exact 17:00 New York close boundary still require a successful non-empty historical fixture.

## Effective scope for this release

- Allowed gold intervals: `1D`, `1W`, `1M`.
- Unsupported intraday gold intervals return `UNSUPPORTED_INTERVAL`.
- Catalog allowlist: only `XAU`.
- Price unit: `usd_per_troy_ounce`.
- Venue: `OTC`.
- Source: `fhsc`.

## Key lifecycle

- `vnstock-oapi` loads credentials from `FHSC_API_KEY` and `FHSC_API_SECRET`.
- Key issuance time is not exposed by the adapter in this package version; deployments should set `FHSC_KEY_ISSUED_AT` later if key-expiry warnings are enabled.

## Timestamp normalisation (adapter)

`sources/fhsc.py:parse_bar_time` treats a daily stamp at exactly 00:00 UTC (or a date-only string) as the *trading date* and keeps that calendar date (00:00 New York), instead of shifting it to the previous New York evening. Other stamps are absolute instants converted to New York. Epoch values may be seconds or milliseconds. This is an assumption until a non-empty `1D` fixture confirms the real close boundary.
