# 候鸟多市场 WP0 v0.23.2 最小一致性返修 handoff

- `handoff_version`: `v0.23.multi-market.wp0-minimal-remediation.v0.23.2`
- `phase`: `WP0 minimal remediation`
- `gate_status`: `READY_FOR_INDEPENDENT_REVIEW`
- `base_commit`: `5dc60212377e8075f43478babff4e6f70ed5ce72`
- `implementation_commit`: `9e0eedb0a8c2bbffebc500dda3dffc69fc067c28`
- `implementation_parent`: `5dc60212377e8075f43478babff4e6f70ed5ce72`
- `stage_tip_before_handoff_docs_commit`: `9e0eedb0a8c2bbffebc500dda3dffc69fc067c28`
- `stage_tip`: 由提交本 handoff 的仅文档提交确定，并在任务最终 handoff 中报告；实现锚点保持不变。
- `successor_contract_hash`: `c4b970fed3ce2f55f0d4ff9c41d917bacc98599f2e7a4fb81d753908a3d8be6b`
- `successor_contract_hash_algorithm`: `canonical-json-v2-sha256`
- `superseded_candidate_hash`: `453bfd4c36adef02f1230c1a4085aa52d21eada07ff99554281e9b4fe5ec9a3b` (`BLOCKED/SUPERSEDED`)
- `historical_superseded_hash`: `e45f964539d465b4e63a481aabc69b14c3c05b83f9d9d9b5eaf03dda360c1b93` (`BLOCKED/SUPERSEDED`)

## Exact changed files and SHA-256

Implementation commit contains exactly the following five allowlisted files:

| SHA-256 | File |
|---|---|
| `e591e4eeadaf0bcdf33be760bd4511b252127fd6e006056ef2980383499282da` | `src/style_rotation/multi_market/bundle.py` |
| `8b5075279e58bc5e9ef161f33e520975175d182dc7630fca146b1e2243f8b75a` | `src/style_rotation/multi_market/contracts.py` |
| `4ff2db7a655ba4cce033e6f06d8a31cf168c09982c35f662a2a729e323bd9e99` | `tests/unit/test_v023_multi_market_wp0.py` |
| `45c5c330aea6a0cbff1cc2fddff24e61bc18741bf7580d27d4fa3cf33ae7b8e8` | `v0.23/contracts/multi_market_wp0.v0.23.2.json` |
| `e4d4389f5f051987bf0e9893cba90ce92ef5e08f4340eb078da161e6e7f84c83` | `v0.23/evidence/multi_market_wp0_contract.v0.23.2.20260828.json` |

本报告是允许清单内的后续 handoff-only 文档，不属于实现提交。

## Implemented contract corrections

1. `SourceSnapshot` 现在严格约束 MIC、provider symbol、security key、完整 request 参数、字段顺序、时间序及 payload byte count。
2. `SourceSnapshotRef` 新增 `adjustflag/security_sid/listing_sid` 必填合同，并因 breaking schema change 显式升级为 `v0.23.source_snapshot_ref.v1.1`；`canonical_ref()` 原样复制三字段。
3. `CnCanonicalDailyBar` 强制 raw=`adjustflag=3`、HFQ=`adjustflag=1`、两个 exact ref 不同且 SID 与 Bar 一致。
4. `CnDailyBarStatusSidecar` 强制 listing/observation/provider 状态与涨跌停事实自洽，并继续禁止未来交易 mask 字段。
5. `BootstrapManifest` 对 root、market contract、external、policy、publication entry、waiver、activation 的全部 ref 进行全局 coordinate→exact-ref 冲突检查。

## Exact tests run and results

All successful commands below ran in detached clean worktree at implementation commit `9e0eedb0...` using the repository virtual environment and no Docker/WSL/database/network.

1. `python -m pytest -q -p no:cacheprovider tests/unit/test_v023_multi_market_wp0.py`
   - Result: `61 passed in 0.29s`.
2. `python -m ruff check src/style_rotation/multi_market/contracts.py src/style_rotation/multi_market/bundle.py tests/unit/test_v023_multi_market_wp0.py`
   - Result: `All checks passed`.
3. `python -m mypy src/style_rotation/multi_market tests/unit/test_v023_multi_market_wp0.py`
   - Result: `Success: no issues found in 5 source files`.
4. Four concurrent independent Python processes each evaluated `sha256_hexdigest(build_wp0_contract_bundle())`.
   - Result in all four processes: `c4b970fed3ce2f55f0d4ff9c41d917bacc98599f2e7a4fb81d753908a3d8be6b`.
5. Base and implementation ran the identical US targeted node set:
   - `tests/unit/test_architecture.py`
   - `tests/unit/test_database_foundation.py`
   - `tests/unit/test_canonical.py`
   - `tests/unit/test_canonical_data.py`
   - `tests/unit/test_v023_etf_manifest.py`
   - `tests/unit/test_v023_etf_canonical.py`
   - `tests/unit/test_v023_dataset_consumer_resolver.py`
   - `tests/unit/test_v022_model_parity.py`
   - `tests/unit/test_v022_strategy_product_parity.py`
   - `tests/unit/test_v022_native_aggregation_catalog.py`
   - Base result: `37 passed, 5 failed in 3.10s`.
   - Implementation result: `37 passed, 5 failed in 3.02s`.
   - Node IDs and failure reasons are identical; no new failure was introduced.

The five identical pre-existing failures are:

- `tests/unit/test_architecture.py::ArchitectureTests::test_current_release_manifest_is_the_validated_version_source` — frozen base has an existing factor manifest binding hash drift.
- Three parameter cases of `tests/unit/test_v023_etf_canonical.py::test_frozen_raw_split_golden_direction` — tracked clean tree lacks the external/untracked `etf_exact20_raw_wp1` payload.
- `tests/unit/test_v023_etf_canonical.py::test_formal_old_five_raw_actions_and_pnl_have_resolutions` — tracked clean tree lacks the external/untracked canonical ETF payload.

An initial clean-worktree shell invocation omitted the PowerShell call operator around the Python path containing parentheses, so PowerShell rejected the command before Python or tests started. It caused no repository or runtime action; the corrected exact commands above are the executed verification record.

## Breaking changes

- `SourceSnapshotRef.schema_version` advances from `v0.23.source_snapshot_ref.v1` to `v0.23.source_snapshot_ref.v1.1` because `adjustflag`, `security_sid`, and `listing_sid` are now required.
- Source snapshots, CN bars/status records, and bootstrap manifests that violate the newly frozen consistency rules now fail closed.
- Candidate contract hash `453bfd...c9a3b` is not accepted and is explicitly superseded; `e45f...c1b93` remains historical blocked evidence.

## Discovered issues

- The frozen US targeted baseline is not fully green for the five pre-existing reasons above. Exact base/implementation parity proves this WP0 patch did not add them.
- The main worktree contains many unrelated changes from other tasks. They were neither cleaned nor staged nor included in either WP0 implementation or handoff staging.

## Forbidden-action attestation

- 未创建或迁移 CN database。
- 未运行 migration。
- 未访问 Baostock、交易所或任何 provider；未抓取 A 股数据。
- 未启动或重启 Docker Desktop、WSL 或 compose。
- 未连接、读取或写入 US active database。
- 未修改 routing、runtime、API、UI、worker、provider、US、因子、模型、策略、回测或 Product。
- 未接线 runtime，未进入 WP1。

## Output artifact IDs

- `implementation-commit:9e0eedb0a8c2bbffebc500dda3dffc69fc067c28`
- `contract-sha256:c4b970fed3ce2f55f0d4ff9c41d917bacc98599f2e7a4fb81d753908a3d8be6b`
- `contract-file:v0.23/contracts/multi_market_wp0.v0.23.2.json`
- `evidence-file:v0.23/evidence/multi_market_wp0_contract.v0.23.2.20260828.json`

## Gate and next actions

- `gate_status`: `READY_FOR_INDEPENDENT_REVIEW`，不是 `PASS`、`ACCEPTED` 或 `FROZEN`。
- `safe_next_actions`: 主任务在实现提交上独立复验 F1–F4、精确 successor hash、allowlist、US parity 与禁止项，并 ACK 精确 hash。
- `forbidden_next_actions`: 在独立复验 PASS/ACK 之前，不得启动 WP1、建库、抓数、migration、runtime 接线、因子/模型/策略/回测/Product。
- `decision_required`: 独立复验任务必须决定是否对 `c4b970fe...d8be6b` 给出 PASS/ACK；在此之前没有需要开发任务自行判断的设计歧义。
