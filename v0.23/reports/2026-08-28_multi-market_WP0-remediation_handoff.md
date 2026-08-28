# 候鸟多市场数据平面 WP0 remediation handoff

```yaml
handoff_version: v0.23.multi-market.wp0-remediation.v1.1
phase: WP0 remediation
base_commit: 123b08dcfbc6f34cd4e32bbdfa8ed25d7d191be9
successor_commit: 51ae0c55a1c3f085518ef8ae955794198a7e6982
worktree_state: dirty_before_and_after; unrelated user changes preserved and excluded from commit
contract_hash: 453bfd4c36adef02f1230c1a4085aa52d21eada07ff99554281e9b4fe5ec9a3b
superseded_hash: e45f964539d465b4e63a481aabc69b14c3c05b83f9d9d9b5eaf03dda360c1b93
superseded_status: BLOCKED/SUPERSEDED
contract_status: READY_FOR_INDEPENDENT_REVIEW
gate_status: READY
```

## Exact changed files in successor commit

| File | SHA-256 |
|---|---|
| `src/style_rotation/multi_market/__init__.py` | `d42514922d9cf350fa517e20b92acd1b2e3b5b832a56900fab34bc86f6397b95` |
| `src/style_rotation/multi_market/bundle.py` | `d9559f0c4b9fcfe41255fc465fd28a965e3dc5f89da168dacca95be795183445` |
| `src/style_rotation/multi_market/contracts.py` | `9d800a0d92e41d213cbb89890075e84a154190fb5320de1593b051a7cc6c3967` |
| `src/style_rotation/multi_market/routing.py` | `45f5043afed494b41b7d99d8d8795f927be7ba2ec06cb12ea7f030be887b6a23` |
| `tests/unit/test_v023_multi_market_wp0.py` | `11093542756f9b4bd59e0ceb4f95379f0b979464c7628f64497dc9a559f0ebe0` |
| `v0.23/contracts/multi_market_wp0.v0.23.1.json` | `4671c1353944d7a2bb4e8ba11b1c7e73f2e669f535e8a0257620748b675ea6d1` |
| `v0.23/evidence/multi_market_wp0_contract.v0.23.1.20260828.json` | `b4bfa320169a7492944208bc3dbf11b8947a50b43fc330d22cbe415a074c1369` |
| `v0.23/evidence/multi_market_wp0_supersession.20260828.json` | `4d8a59ad5e56175f3e8543f2ef3695a8856270f5f031c45191affefe710473d2` |
| `v0.23/候鸟v0.23_多市场数据平面v1.1_RFC_返修候选.md` | `71281803df27fc26d479239880c6edd99a73aab9343e4add4ed608b88cc5536d` |

## Tests run and exact results

1. `pytest tests/unit/test_v023_multi_market_wp0.py -q` → **32 passed**.
2. `ruff check src/style_rotation/multi_market tests/unit/test_v023_multi_market_wp0.py` → **PASS**.
3. `mypy --no-incremental src/style_rotation/multi_market tests/unit/test_v023_multi_market_wp0.py` → **PASS, 5 source files**.
4. Contract hash in three independent Python processes → same hash `453bfd4c…c9a3b`, **3/3**.
5. Current worktree US/ETF/Product targeted regression → **43 passed**.
6. Clean detached successor commit: WP0 tests **32 passed**, Ruff **PASS**, Mypy **PASS**.
7. Clean detached successor US targeted set → **37 passed, 5 failed**.
8. Clean detached parent commit ran the identical set → **37 passed, the exact same 5 node IDs failed**. The failures are baseline repository-state dependencies: one stale committed current-release manifest hash and four tests requiring untracked ETF raw/canonical artifacts. The successor introduced no new failing node ID.
9. `git diff --cached --check` before commit → **PASS**; commit contains exactly the nine allowlisted successor files above.

## Output artifact IDs

- `git-commit:51ae0c55a1c3f085518ef8ae955794198a7e6982`
- `contract-sha256:453bfd4c36adef02f1230c1a4085aa52d21eada07ff99554281e9b4fe5ec9a3b`
- `supersession:e45f964539d465b4e63a481aabc69b14c3c05b83f9d9d9b5eaf03dda360c1b93`
- `rfc:v0.23.multi-market-data-plane.v1.1`

## Breaking contract corrections

1. `PublicationRef` now contains an independent `PublicationCoordinate`; coordinate uniqueness precedes integrity hashes.
2. Permanent economic Security, listing occurrence and bitemporal code alias are separate contracts; a human code is not permanent security identity.
3. CN Canonical Bar uses `security_sid/listing_sid`, separate raw/HFQ SourceSnapshotRefs and strict Calendar/Cleaning/Adjustment lineage.
4. `qlib_volume_numeric` moved out of Canonical Bar into a post-bar view bound to VolumeNormalizationPolicyRef.
5. BootstrapManifest is immutable; import progression moved to an append-only ImportLedger with manual Research activation.
6. MarketContract no longer contains lifecycle, UI or deployment fields; those are separate contracts.
7. Artifact inventory paths are normalized lowercase POSIX-relative and exact-set/DAG/partition closure is enforced.

## Discovered issues / remaining review items

1. The base commit is not independently green for five pre-existing US tests without the dirty worktree's current-release change and untracked ETF artifacts. Parent/successor node-id parity is exact, but the main task should decide how those pre-existing assets become reproducible in a later authorized repository-cleanup phase; WP0 did not absorb them.
2. The external AETF00 document still places `qlib_volume_numeric` in Canonical Bar. This successor treats that as a breaking correction; the external project should publish its own Amendment after independent review.
3. Actual Baostock license evidence, source snapshots, exchange identity evidence and artifact presence remain future WP4 data-gate inputs; WP0 only freezes their contracts.
4. Real Router connection, credentials, ACL, object availability and wrong-DSN verification remain WP2 by design.

## Safe next actions

1. Main task independently reviews commit `51ae0c55…`, rebuilds the bundle and ACKs or rejects exact hash `453bfd4c…c9a3b`.
2. Main task verifies parent/successor clean test node-id parity and the prohibited-side-effect evidence.
3. Only after independent ACK and a new explicit user approval may WP1 begin.

## Forbidden next actions

- Do not enter WP1 or any later phase.
- Do not create/migrate/connect to the CN database.
- Do not fetch Baostock, exchange or any A-share data.
- Do not connect to or write US active.
- Do not wire runtime/API/UI/migrations/workers.
- Do not run factors, models, strategies, backtests, Experiments or Product.
- Do not clean, reset or absorb unrelated dirty-worktree changes.

## Decision required

1. Independent reviewer must ACK or reject the exact successor contract hash.
2. User must separately authorize WP1 after that ACK.
3. Repository owners should later decide how to make the pre-existing current-release hash and ETF artifact-dependent tests self-contained; this is not permission to fix them in WP0.

## Stop declaration

WP0 remediation is complete and stopped. No database was created or migrated; no A-share data was fetched; no US active database was read or written; no runtime was connected; WP1 was not entered.
