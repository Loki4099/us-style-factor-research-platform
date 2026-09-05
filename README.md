# MigratoryBird — Reproducible Quantitative Research Platform

MigratoryBird is a local-first, versioned research platform for cross-sectional US equity
signals. It is designed to make the path from market data to a ranked portfolio inspectable and
reproducible—not merely to produce another backtest chart.

Every experiment pins its dataset, historical universe, calendar, feature graph, model state,
strategy, execution assumptions, benchmark, and result evidence. MigratoryBird v0.24 replaces the
accumulated historical contract authorities with one byte-bound contract release. The current
implementation exposes the single v0.24 Asset Pool, factor/signal/model/strategy/experiment runtime
and browser-session API; product runtime remains deliberately fail closed until its later work package.

**Current development release:** MigratoryBird v0.24. Pre-v0.24 contracts are retired and are not
supported as compatibility surfaces.

> **Research software only.** This is not a live-trading system or investment advice. Large market
> datasets and runtime artifacts are deliberately excluded from Git.

## Why this project exists

Many quantitative prototypes mix data cleaning, feature engineering, model fitting, portfolio
construction, and performance reporting in one notebook. That makes it difficult to distinguish a
real result from survivorship bias, look-ahead leakage, mutable data, or a silently changed
configuration.

MigratoryBird treats those concerns as system contracts:

- immutable data, catalog, graph, model, and result identities;
- explicit point-in-time and `known_at` rules for research dependencies;
- frozen weekly and monthly comparison cohorts with identical evaluation boundaries;
- append-only lineage from source observations to each Portfolio Cell result;
- fail-closed compilation and runtime validation instead of silent fallback;
- strict separation between exploratory results and monitored Product candidates.

## Research workflow

```text
Historical universe and governed market data
        ↓
Asset selection
        ↓
Factor Workbench (factor packs, formulas, operators, and dependency closure)
        ↓
Signal Workbench (deterministic views or supervised-model input schema)
        ↓
Deterministic or trainable aggregation model
        ↓
Long-only cross-sectional Top-K strategy
        ↓
Weekly and monthly frozen experiments
        ↓
Leaderboard, diagnostics, charts, lineage, and Product promotion
```

The UI explains each selected input's financial meaning, formula, parameters, output semantics,
and upstream/downstream lineage. Calculations are performed by the backend and are never recomputed
in the browser.

## Historical capability inventory

The following sections describe the capability set that existed before the v0.24 cleanup. They
are retained as migration requirements, not as claims about the currently executable v0.24
runtime. Each capability must be deliberately accepted, adapted to the v0.24 contracts, and
verified in WP2-WP6 before it is exposed again.

### Governed research data

- Historical S&P 500 membership evidence, stable Security identities, ticker aliases, lifecycle
  events, and terminal settlement are represented separately from price observations.
- Split-normalized OHLCV, dividends, corporate actions, calendars, coverage, and quality findings are
  versioned and validated before a research cohort is published.
- Unresolved or unusable Securities are explicitly excluded rather than silently dropped during a
  backtest.
- The current WP2.1 member-stock release freezes source warm-up from **2004-12-31** and research
  eligibility from **2007-01-03 to 2026-06-30**. WP2.2 adds a separately activated US ETF exact20
  pool whose members enter only after their own listing history and 252-session warm-up.
- Asset Pools are identified by market and instrument scope rather than one ambiguous default:
  `research_us_stock_sp500_historical` and `research_us_etf_exact20`. Both pin an exact, passed SPY
  system-total-return binding. WP3.4 implements the shared execution-delay, tradability, terminal
  settlement, and per-side transaction-cost runtime used by weekly and monthly experiments.
- Selected asset histories can be exported as year-partitioned Parquet plus a manifest to the user's
  Downloads directory.

The validated local WP2.1 baseline contains 974 historical Security identities, 687 Listings with
3,186,375 canonical equity daily observations, and 640 time-local selectable intervals. Its current
daily selectable-member coverage averages about 79.0% and falls to about 57.9% at its weakest point;
the release is therefore explicitly `research_grade_reconstructed`, not strict provider-native PIT.
Coverage and exclusion details remain published rather than being hidden from the researcher.

The WP2.2 ETF baseline contains 20 independently dated ETF Listings and 134,365 canonical daily
observations through 2026-08-27. All 20 become eligible after their own warm-up; the first is eligible
on 1994-01-26 and the last joins the usable cross-section on 2004-04-29. Provider adjusted returns are
comparison evidence only: all seven observations beyond the 5 bps reference tolerance coincide with
recorded distributions, and no non-distribution disagreement exceeds the tolerance.

WP2.3 adds two explicit production lanes instead of a shared default: `production_us_etf_exact20`
and `production_us_stock_sp500_current`. The scheduler derives its current computation window from
the frozen factor registry (currently 1,262 XNYS sessions), uses the calendar revision's real close
timestamps plus the safe-delay policy, stores exact Yahoo Chart response bytes, and computes the same
transparent total-return coordinate used by research. Ten earlier sessions form a coordinate-anchor
candidate buffer so an ex-distribution boundary is never silently ignored. A completed target is
idempotent and performs no network request; a failed cleaning retry reuses only an exact request whose
stored bytes still pass their content hash, while later targets use a ten-session overlap and fall
back to a full affected-Listing window when overlap evidence changes.

WP2.4 obtains the 2026-09-02 current stock-membership proxy from State Street's daily SPY holdings
and independently resolves every security against Nasdaq Trader's current Nasdaq-listed and
other-exchange-listed directories captured on 2026-09-03. The immutable membership revision contains 503 securities:
342 NYSE, 160 Nasdaq, and one Cboe BZX Listing, with zero unresolved venues. Cash and explicit
merger-contra rows are disclosed and excluded. This is a reproducible current public proxy, not an
official S&P constituent licence and never historical PIT evidence.

The first ETF and stock production heads are active through 2026-09-02. Yahoo supplied complete
1,262-session history for only 5 of 20 ETF members and 46 of 503 current stock members; 15 ETFs and
457 stocks contained an incomplete 2026-08-28 observation. No row was filled or silently repaired.
Every member remains in its membership snapshot, while only valid Securities are exposed through
the eligible boundary and every exclusion is stored as `insufficient_consecutive_history`. These
are passed but explicitly degraded production Asset Pools, not claims that every current member
passed the data gate.

`style_rotation.data.asset_pool.AssetPoolService` is the single WP2.4 downstream interface. It
resolves either the current head or an exact pinned release, rejects profile/gate/assessment mixing,
loads only the bound Dataset revision, and applies research interval or production snapshot
eligibility. The same interface successfully resolves both stock and ETF lanes for
`research_backtest` and `production_current`; downstream layers must not query raw membership or
market tables to construct a different population.

WP4.1 replaces the former whole-revision loader with an indexed, bounded Dataset Reader. PostgreSQL
prunes immutable partition metadata by revision, date range and subject scope; Parquet reads only the
selected year/bucket objects and requested columns. Component-level attestations allow the current
Data Contract to accept unchanged WP2 data without rewriting its historical release identity. On the
real S&P 500 research revision, a 2025 projection for all 623 historical Listing identities selected
30 of 690 partitions (about 20.1 MB), taking about 2.6 seconds cold and 1.2 seconds warm locally; one
Listing selected one partition and 250 rows. Full payload hashing remains an acceptance path, not the
ordinary bounded experiment read path.

WP4.2 stores each Factor definition as its own long-lived Series. PostgreSQL resolves compatible
immutable revisions by stable universe/definition semantics and the exact Dataset dependency closure,
then advances a profile/channel-specific head only after validation. Request A followed by A+B now
reuses A byte-for-byte and computes only B; shorter experiments crop an existing covering Series.
The global Registry, Feature Pack, request range, and weekly/monthly schedule are not Series identity.

WP4.3-WP4.6 add revision-aware append/correction planning, fixed 8-bucket Security partitions,
shared expression-DAG execution, bounded input reads, object verification, stage diagnostics, retry
classification, cancellation, and exact repeated-run reuse. The final local acceptance keeps one
active 1,937,606-row Factor Series and one signal cache; the retired request-combination manifest,
its unreferenced Dataset revision, and obsolete signal caches have been removed. The only retained
predecessor is the immutable parent required by the active Factor/Dataset lineage and is never used
as a directory-scanned runtime entry point.

### Layered factor research

- A persistent Workspace captures the exact asset universe, processing selections, aggregation
  configuration, strategy, and frequency.
- Three processing layers preserve the full path from governed inputs to aggregation-ready signals.
- The catalog covers momentum/trend, reversal, volatility, downside risk, drawdown, skewness,
  kurtosis, liquidity, relative strength, and technical-event families.
- Inputs only pass to later layers when the catalog explicitly permits that path; upstream values are
  not automatically treated as valid final signals.

### Aggregation and modelling

- Deterministic aggregation includes single-signal identity, flat equal-weight means,
  taxonomy-aware hierarchical weighting, and directional voting.
- Trainable cross-sectional regression supports OLS, Ridge, Random Forest, XGBoost, and LightGBM.
- H5, H10, and H21 forward-rank targets, expanding walk-forward folds, mature-label purging, exact
  feature schemas, fitted-model artifacts, and out-of-fold predictions are frozen into model identity.
- Multiple hyperparameter presets within one model family can form a controlled two-level ensemble;
  different model families remain independent experiment branches.

### Reproducible experiments

- Review and server-side compile validate the exact asset, factor, signal, model, strategy, cost, and
  window selection before an experiment can launch.
- Weekly and monthly are schedule branches of one shared daily upstream run; Factor, Signal, and Model
  work is not recomputed merely because decision frequency changes.
- One process-local serial scheduler keeps progress alive across browser navigation. It exposes exact
  stage timings, safe cancellation, bounded retries for transient infrastructure failures, and a
  session-scoped exact Run Input cache.
- Experiment drafts, intermediate state, and results are ephemeral until explicitly released or the
  API process ends; v0.24 does not present them as a durable experiment-history database.
- Session results expose strategy NAV versus SPY, drawdown, core metrics, lineage identities, and
  weekly/monthly cost-sensitivity branches.

### Research-to-Product boundary

- A later Product implementation may atomically promote one accepted experiment branch; it must copy
  the required immutable evidence into Product ownership rather than point at ephemeral session state.
- Product identity pins the originating result evidence and preserves free-data quality warnings.
- Production recommendations and sample-out monitoring remain separate from frozen historical tests
  and fail closed when a required production input has not been published.
- The current research defense option is the frozen RSP/SPY63 relative-strength defense with DGS3MO
  reserve-rate evidence; retired prototype names are rejected rather than silently reinterpreted.

## Free-data limitations

The local research baseline uses governed Yahoo Finance observations plus source-backed historical
membership and lifecycle evidence. It corrects known split-normalization errors, requires continuous
usable warm-up data, and records exclusions and unresolved events. It is **not equivalent to a
licensed institutional point-in-time database**.

- Historical prices are retrospective, back-adjusted snapshots.
- Some unavailable or irreparable former constituents are excluded, so residual survivorship and
  data-availability bias remain possible.
- Extreme adjusted daily returns above 50% are retained for review when they cannot be proven wrong.
- Product pages inherit these warnings; the software is not intended for capital deployment.

A fresh clone can run the code and tests, but reproducing the full local research database requires
publishing an independently obtained data baseline under the same contracts.

## Architecture

| Area | Technology / design |
| --- | --- |
| Backend | Python 3.12, FastAPI, Pydantic, SQLAlchemy |
| Persistence | PostgreSQL 16, Alembic, append-only immutable identities |
| Analytics | NumPy, pandas, PyArrow/Parquet, scikit-learn, LightGBM, XGBoost |
| Frontend | React 19, TypeScript, Vite, TanStack Query, bilingual UI |
| Runtime | One API process with session-scoped serial research tasks; Product workers remain inactive until rebuilt |
| Local infrastructure | Docker Compose and controlled PowerShell service scripts |
| Evidence | Content fingerprints, manifests, configuration snapshots, and lineage DAGs |

```text
src/style_rotation/       Backend implementation and quarantined migration inventory
frontend/                 React research workspace and result UI
migrations/               PostgreSQL/Alembic schema history
v0.24/                    The only executable contract release
v0.2-v0.23/               Historical plans, reports, and non-authoritative evidence only
tests/                    Unit and PostgreSQL integration tests
scripts/                  Publication, services, backup, recovery, and migration tools
```

## Local development

### Install and build

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"

cd frontend
corepack enable
pnpm install --frozen-lockfile
pnpm run build
cd ..
```

### Current v0.24 governance runtime

```powershell
.\.venv\Scripts\python.exe scripts\validate_current_contract_release.py
powershell -ExecutionPolicy Bypass -File scripts/start-services.ps1
```

The current launcher validates the byte-bound v0.24 contract release, builds the frontend, and starts
the PostgreSQL-backed v0.24 research API. Its only research path is `AssetPoolService -> Factor ->
Signal -> Model -> Schedule -> Strategy -> Backtest -> Evaluation`; experiment drafts, progress, and
results remain session-scoped. WP2.1 and WP2.2 activate separate canonical US member-stock and ETF
research Asset Pools, while WP2.3-WP2.4 activate the independently gated ETF and current-stock
production heads described above. Product execution remains fail-closed until its later dedicated
work package. Do not run the retired Alembic chain against a v0.24 database.

Preview or run one production lane directly:

```powershell
.\.venv\Scripts\python.exe scripts\refresh_v024_production_asset_pool.py `
  --database-url postgresql+psycopg://style_rotation:style_rotation@localhost:5432/style_rotation_v024 `
  --lane us_etf_exact20 --dry-run
```

To stop the recorded API process:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/stop-services.ps1
```

Open <http://127.0.0.1:8000>. The runtime-status and capabilities endpoints describe the current
contract and research runtime; the launcher uses the existing v0.24 PostgreSQL baseline and starts no
legacy worker.

The retained historical database is a read-only migration source. Its reviewed identity,
membership, lifecycle, price, and corporate-action evidence is exported into a content-addressed
qualified import. WP2.1 recomputes the active canonical member-stock prices from split-normalized
OHLC plus distributions; old provider `Adj Close` values remain comparison evidence and never enter
the canonical v0.24 schema. WP2.2 applies the same coordinate to ETF history without requiring every
ETF to share one artificial start date.

## Verification

```powershell
python -m ruff check src tests
python -m mypy
python -m pytest tests/unit

cd frontend
pnpm run lint
pnpm run typecheck
pnpm run test
pnpm run build
```

Legacy runtime and PostgreSQL integration tests are historical migration inventory and are not the
current acceptance suite. The v0.24 database integration test builds the replacement baseline,
verifies immutable qualified imports and profile-specific quality gates, and exercises
compare-and-swap asset-pool activation.

## Documentation

Current authority:

- [v0.24 total data contract](v0.24/CONTRACTS.md)
- [v0.24 contract release manifest](v0.24/contract_release.v0.24.0.json)

Historical archives below explain past decisions but are not executable contracts or compatibility
surfaces:

- [v0.22 implemented release status](v0.22/RELEASE.md)
- [Original frozen v0.22 documentation index](v0.22/README.md)
- [Frozen v0.22 development plan](v0.22/候鸟v0.22最终开发计划.md)
- [Workspace information architecture](v0.22/候鸟v0.22_Workspace前端信息架构与交互协议.md)
- [Physical schema and compiler contracts](v0.22/候鸟v0.22物理Schema_编译契约与Workspace_API协议.md)
- [Historical S&P 500 and frozen experiment environment](v0.22/v0.22历史标普数据_统一实验环境与实验结果前端更新计划.md)
- [Post-freeze amendments](v0.22/post-freeze-amendments/README.md)
- [M8 release runbook](v0.22/m8/M8_RELEASE_RUNBOOK.md)
- [Local operation and frontend acceptance](v0.22/v0.22本地运行与前端验收手册.md)

## Disclaimer

This codebase is an educational and research portfolio project. Backtested performance is
hypothetical and may be affected by data limitations, transaction-cost assumptions, model risk, and
residual bias. Nothing in this repository is financial advice.
