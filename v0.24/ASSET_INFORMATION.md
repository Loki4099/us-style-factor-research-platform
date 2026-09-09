# v0.24 Asset research information

Asset research information is a user-facing explanation layer. It is not a
sixth Contract component, does not extend the Asset runtime identity, and can
never decide data admission, Factor compatibility, an Experiment window, or a
market execution environment.

## Coverage

- Every row in `catalog.security` receives exactly one foreign-keyed row in
  `catalog.asset_information`.
- The 20 US ETF research Assets have curated bilingual exposure and research-use
  notes with issuer or reviewed identity references.
- The 16 approved mainland-China ETF research Assets have curated bilingual
  style or industry notes bound to the reviewed v0.24 selection evidence.
- 503 companies are enriched from the dated 2026-08-24 S&P 500 company
  reference with GICS sector, sub-industry, headquarters, CIK, founding and
  reference index-add fields. This snapshot is descriptive only and is never
  used as historical membership or PIT evidence.
- Historical, renamed, acquired, or delisted stock identities outside that
  dated company reference receive an honest `identity_only` page. Their
  resolved identity, Listing and data interval remain visible without inventing
  a current business description. A retained historical Security with no
  resolved Listing is explicitly documented as `UNRESOLVED`; it is not made
  selectable merely to complete its documentation.

## Deployment

1. Apply the current migration head (currently `20260909_017_release_freeze`).
2. Run `python scripts/publish_v024_asset_information.py`.
3. Run `python scripts/accept_v024_asset_information.py`.

The publisher is idempotent. A repeated publication changes a row only when
its descriptive fingerprint changes. New Securities can be covered by running
the same publisher again; missing descriptive information never blocks their
runtime use.

## UI behavior

The Asset page exposes the directory in both dynamic-pool and strict-subset
modes. Opening or closing a profile does not change the experiment draft.
`curated` and `identity_only` describe documentation completeness only.
