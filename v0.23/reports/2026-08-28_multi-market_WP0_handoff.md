# 候鸟多市场数据平面 WP0 Handoff

```yaml
handoff_version: v0.23.multi-market.wp0.v1
phase: WP0
base_commit: 123b08dcfbc6f34cd4e32bbdfa8ed25d7d191be9
worktree_state: dirty_before_wp0_and_dirty_after_wp0; existing unrelated changes preserved
contract_hash: e45f964539d465b4e63a481aabc69b14c3c05b83f9d9d9b5eaf03dda360c1b93
contract_hash_algorithm: canonical-json-v2-sha256
gate_status: READY
output_artifact_ids:
  - contract-sha256:e45f964539d465b4e63a481aabc69b14c3c05b83f9d9d9b5eaf03dda360c1b93
breaking_changes: []
decision_required:
  - 主任务独立验收并 ACK 精确 contract_hash 后，由用户决定是否授权 WP1。
  - AETF00 在 G2/G3 前必须用交易所主表 snapshot 证明 510050 的 first_listed_date 和 identity_source_basis；WP0 fixture 使用 2005-02-23 仅验证 occurrence identity，不是数据 publication 证据。
```

## Changed files

- `src/style_rotation/multi_market/__init__.py`
- `src/style_rotation/multi_market/contracts.py`
- `src/style_rotation/multi_market/routing.py`
- `src/style_rotation/multi_market/bundle.py`
- `tests/unit/test_v023_multi_market_wp0.py`
- `v0.23/contracts/multi_market_wp0.v0.23.0.json`
- `v0.23/evidence/multi_market_wp0_contract.20260828.json`
- `v0.23/候鸟v0.23_多市场数据平面v1_RFC与兼容性门冻结计划.md`
- `v0.23/reports/2026-08-28_multi-market_WP0_handoff.md`

## Tests run

| Check | Result |
|---|---|
| Ruff: `src/style_rotation/multi_market` + WP0 tests | PASS |
| Mypy strict: `src/style_rotation/multi_market` | PASS, 4 source files |
| WP0 contracts + architecture + ETF manifest + Dataset Resolver + result/Product policy + canonical/data contract tests | PASS, 43 |
| Existing US parity/model parity/strategy-Product parity/catalog/defense/native aggregation tests | PASS, 29 |
| Total final selected tests | PASS, 72 |
| Machine-readable bundle equals generated Pydantic schema bundle | PASS |
| US parity file SHA-256 baseline | PASS, 3/3 unchanged |
| WP0 package DB/network dependency scan | PASS; no SQLAlchemy, psycopg, HTTP, Yahoo or Baostock import |

## Frozen contract outcomes

- `market_key` is mandatory; no default-US fallback exists.
- Logical `MarketProfile` contains no database name/profile/DSN/local UUID.
- Physical database name, principal and allowed planes exist only in explicit read-only `RouterTarget`.
- CN Router target is `style_rotation_cn_etf_jobsearch` + `cn_landing_reader` + `research` only.
- Global `PublicationRef` contains market business identity and hashes, never physical database name or local UUID.
- Same object suffix and same local UUID in US/CN do not collide or cross-resolve.
- Unknown market, plane, schema, publication type/ref, semantic hash and content hash fail closed.
- v1 mixed-market Universe/Experiment/Result/Product closures are rejected.
- `cn:xshg:510050`, XSHG/XSHE, CNY and Asia/Shanghai are frozen in the machine-readable fixture.
- CN provider-HFQ semantics are explicitly `BAOSTOCK_PROVIDER_HFQ_NOT_DISTRIBUTION_TOTAL_RETURN`.
- CN bar preserves raw preclose/amount and provider tradestatus/pctChg/turn.
- Canonical status distinguishes normal trade, suspension, zero-turnover provider row, provider missing, quarantine, not listed and terminated.
- Canonical bar/status reject `tradable_next_open`, `can_enter`, `can_exit` and `is_selectable`; these are future Execution Adapter derivations.
- Listing SID binds `security_sid + MIC + first_listed_date`; identical code with a different listing occurrence produces a different listing SID.
- Canonical serialization uses uppercase `US/CN` market keys and lowercase namespaced business/security keys; aliases are rejected.

## Discovered issues

1. The original RFC used “total-return 后复权轴”, which overstated Baostock HFQ semantics. It is corrected in the RFC and executable schema.
2. The original logical MarketProfile example included a physical database name. It is now separated from RouterTarget and relocation parity is tested.
3. The first draft generated listing SID from human-readable listing key only. It now includes first listing date and has a code-reuse collision test.
4. The RFC status vocabulary and AETF00 vocabulary differed. WP0 freezes the AETF00 canonical enum and only permits lossless legacy aliases.
5. Official asset-master evidence for the 510050 listing occurrence is still an upstream AETF00 responsibility; no source snapshot exists in WP0.

## Safe next actions

1. Main task independently validates the machine-readable bundle and ACKs the exact contract hash.
2. User explicitly approves or rejects WP1.
3. If approved, WP1 may add an explicit `market_key=US` compatibility projection while preserving the frozen US parity hashes/results.

## Forbidden next actions

- Do not enter WP1 without the user confirmation following independent acceptance.
- Do not create or migrate `style_rotation_cn_etf_jobsearch`.
- Do not fetch, clean, import or publish A-share data.
- Do not connect to or write the US active database for this handoff.
- Do not run factor, model, strategy, backtest, Experiment or Product workflows.
- Do not activate CN Product or any CN active channel.
- Do not delete, reset or clean the existing dirty worktree.

## Stop declaration

WP0 is complete and stopped. WP1 was not entered. No database was created, no A-share data was fetched, and no US active database write was performed.
