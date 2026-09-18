# MigratoryBird — Reproducible Quantitative Research Platform

## Current formal release: v0.25 (2026-09-18)

The formal application is http://127.0.0.1:8000. Start it from this checkout using
`scripts/start-services.ps1`; stop it using `scripts/stop-services.ps1`.
The existing `migratorybird-v025-p1-postgres` Docker container must be running first.
`deployment/active-runtime.json` binds this checkout to the verified database and data directories.
It activates the immutable v0.25 build without rewriting its build-time candidate status or evidence.
The former port 18525 candidate entrypoint is retired. Do not launch a second runtime.

The current workflow is investment assets → enabled strategy frameworks → each framework's explicit
signal sources, factors and aggregation → experiments → products. Cross-sectional Top-K (with optional
rank buffer) and total-exposure timing can run independently or together, with daily/weekly/monthly
frequency combinations. Eleven active products retain their accepted evidence and recorded substitutions.
Product recommendations can be generated from the product page; this release does not start the old
five-minute scheduler. Experiment tasks remain process-local across server restarts.

Data and product evidence now use `%LOCALAPPDATA%/MigratoryBird/data/v025`, outside OneDrive.
Historical records use its `archive` directory; the verified local recovery package is in `backups`.
The database remains PostgreSQL. Read the [storage and recovery guide](docs/data-storage-and-recovery-v025.md)
and [cleanup record](reports/v0.25/cleanup-progress.md) before deleting or relocating data.
The [formal regression](reports/v0.25/formal-regression-summary.md) passed on 2026-09-18.
The sections below describe the historical v0.24 baseline,
not current startup authority.

## Historical v0.24 reference

MigratoryBird is a local-first, versioned research platform for cross-sectional US and mainland
China equity signals. It is designed to make the path from market data to a ranked portfolio inspectable and
reproducible—not merely to produce another backtest chart.

Every experiment pins its dataset, historical universe, calendar, feature graph, model state,
strategy, execution assumptions, benchmark, and result evidence. MigratoryBird v0.24 replaces the
accumulated historical contract authorities with one byte-bound contract release. The current
implementation exposes the single v0.24 Asset Pool, factor/signal/model/strategy/experiment runtime
and browser-session API. The Product-owned PostgreSQL boundary and explicit experiment-promotion API
are now active; recommendation execution and the Product frontend remain later work packages.

**Historical development release:** MigratoryBird v0.24. Pre-v0.24 contracts are retired and are not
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
Session results, diagnostics, charts, and lineage
```

The UI explains each selected input's financial meaning, formula, parameters, output semantics,
and upstream/downstream lineage. Calculations are performed by the backend and are never recomputed
in the browser.

## MigratoryBird v0.24 capability inventory

The following sections describe the accepted v0.24 implementation. Product definitions, immutable
versions, research-evidence manifests, deployments, model states, recommendations, heads, and run
records now have one dedicated persistence baseline. A completed experiment can promote one exact
schedule with both cost profiles into Product ownership; live recommendation execution remains
unavailable rather than falling back to retired implementations.

### Governed research data

- Historical S&P 500 membership evidence, stable Security identities, ticker aliases, lifecycle
  events, and terminal settlement are represented separately from price observations.
- Split-normalized OHLCV, dividends, corporate actions, calendars, coverage, and quality findings are
  versioned and validated before a research cohort is published.
- Unresolved or unusable Securities are explicitly excluded rather than silently dropped during a
  backtest.
- Research Asset Pools preserve objective history from each bound revision and publish time-local
  membership plus usable market-data state without a fixed warm-up. The experiment runtime—not the
  Asset layer—derives warm-up and the legal start from the exact assets, factors, models, and strategy.
- Asset Pools are identified by market and instrument scope rather than one ambiguous default:
  `research_us_stock_sp500_historical` and `research_us_etf_exact20`. Both pin an exact, passed SPY
  system-total-return binding. WP3.4 implements the shared execution-delay, tradability, terminal
  settlement, and per-side transaction-cost runtime used by weekly and monthly experiments.
- Each research pool publishes a selectable Security catalog. A browser draft may use the dynamic
  full pool (`dynamic_time_local_pool_v1`) or an explicit Security subset
  (`strict_fixed_subset_v1`). Selecting every catalog row still creates a fixed whitelist; it is not
  an alias for the dynamic pool. The subset is part of the immutable run identity and only its rows
  enter Factor, Model, Strategy, and Experiment execution. The backend generates legal start choices
  from the exact asset/factor/model/strategy readiness and keeps pre-start warm-up separate from the
  requested evaluation window. Factor-history Dataset roles must cover the warm-up interval, while
  benchmark/cash-only roles begin at the requested evaluation start; every required role shares one
  common result end. Backtest paths start on that requested date with cash, strategy NAV, and SPY
  benchmark normalized to one, before the first next-session execution.
- The public Research Method catalog is requested for one exact Asset Pool. The API resolves its
  market, instrument family, currency, calendars, universe and execution environment from the
  active database release, then returns only compatible Strategies, presets and Defenses. The
  browser never infers compatibility from activation-channel or method-name substrings; the
  experiment compiler repeats the same checks and rejects cross-pool Security IDs.
- Selected asset histories can be exported as year-partitioned Parquet plus a manifest to the user's
  Downloads directory.

The accepted historical S&P 500 evidence is explicitly `research_grade_reconstructed`, not strict
provider-native PIT. Observed coverage, unavailable member intervals, and reconstruction limitations
remain published rather than being hidden from the researcher; counts and dates are revision facts,
not admission constants.

The WP2.2 ETF baseline contains independently dated ETF Listings. Each listing becomes objectively
available only after it exists and has usable market data; configuration-specific warm-up is resolved
by the experiment or Product runtime. Provider adjusted returns are
comparison evidence only: all seven observations beyond the 5 bps reference tolerance coincide with
recorded distributions, and no non-distribution disagreement exceeds the tolerance.

WP2.3 adds two explicit production lanes instead of a shared default: `production_us_etf_exact20`
and `production_us_stock_sp500_current`. The refresh scheduler preserves the available valid history,
while each exact Product Version derives its own computation window. Refresh uses the calendar revision's real close
timestamps plus the safe-delay policy, stores exact Yahoo Chart response bytes, and computes the same
transparent total-return coordinate used by research. Ten earlier sessions form a coordinate-anchor
candidate buffer so an ex-distribution boundary is never silently ignored. A completed target is
idempotent and performs no network request; a failed cleaning retry reuses only an exact request whose
stored bytes still pass their content hash, while later targets use a ten-session overlap and fall
back to a full affected-Listing window when overlap evidence changes.

The mainland ETF extension adds separate style (`style9 + optional STAR1`) and industry (`6`)
research pools plus matching production heads. Historical research uses the user's curated baseline;
its limited Wind comparison is disclosed only for four representative close series. Production uses
AkShare's reviewed decoder over exact captured Sina history and corporate-action responses, then
recomputes MigratoryBird's own total-return coordinate. The ordered daily entry point refreshes the
style lane first so its 510300 observation can be bound as the industry benchmark. A failed quality
gate never advances either production head, and an already-current target performs zero network
requests.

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

- The Product promotion service atomically promotes one accepted schedule cohort with both required
  cost profiles and copies the immutable evidence into Product ownership rather than pointing at
  ephemeral session state.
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
- Every promoted Product inherits these warnings; this software is not intended for
  capital deployment.

A fresh clone can run the code and tests, but reproducing the full local research database requires
publishing an independently obtained data baseline under the same contracts.

## Architecture

| Area | Technology / design |
| --- | --- |
| Backend | Python 3.12, FastAPI, Pydantic, SQLAlchemy |
| Persistence | PostgreSQL 16, Alembic, append-only immutable identities |
| Analytics | NumPy, pandas, PyArrow/Parquet, scikit-learn, LightGBM, XGBoost |
| Frontend | React 19, TypeScript, Vite, TanStack Query, bilingual UI |
| Runtime | One API process with session-scoped serial research tasks plus an idempotent scheduler for active Product recommendations |
| Local infrastructure | Docker Compose and controlled PowerShell service scripts |
| Evidence | Content fingerprints, manifests, configuration snapshots, and lineage DAGs |

```text
src/style_rotation/       Current backend implementation
frontend/                 React research workspace and result UI
migrations/               Current v0.24 PostgreSQL/Alembic schema
v0.24/                    The only executable contract release
tests/                    Unit and PostgreSQL integration tests
scripts/                  Current publication, services, backup, recovery, and acceptance tools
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

### Historical v0.24 governance runtime (not the current launch configuration)

```powershell
.\.venv\Scripts\python.exe scripts\validate_current_contract_release.py
powershell -ExecutionPolicy Bypass -File scripts/start-services.ps1
```

The current launcher validates the byte-bound v0.24 contract release, builds the frontend, and starts
the PostgreSQL-backed v0.24 research API. Its only research path is `AssetPoolService -> Factor ->
Signal -> Model -> Schedule -> Strategy -> Backtest -> Evaluation`; experiment drafts, progress, and
results remain session-scoped. WP2.1 and WP2.2 activate separate canonical US member-stock and ETF
research Asset Pools, while WP2.3-WP2.4 activate the independently gated ETF and current-stock
production heads described above. Product promotion, lifecycle management, Product-owned research
evidence, scheduled production recommendations, recommendation history, and the Product management
page are active. The process-local Product scheduler scans active Products every five minutes by
default; weekly/monthly schedule identity makes repeated scans idempotent, so a Product publishes at
most one complete recommendation for each due decision session. Before compiling a target, Product
execution asks the canonical production refresh boundary to advance its bound Asset Pool to the latest
safe completed market session; a failed refresh never replaces the last complete recommendation. A
completed weekly close may publish a target for the next known exchange session without inventing that
future session's Bar. Do not run the retired Alembic chain against a v0.24 database.

Preview or run one production lane directly:

```powershell
.\.venv\Scripts\python.exe scripts\refresh_v024_production_asset_pool.py `
  --database-url postgresql+psycopg://style_rotation:style_rotation@localhost:5432/style_rotation_v024 `
  --lane us_etf_exact20 --dry-run
```

Run the complete ordered mainland ETF production refresh (the command is idempotent and is suitable
for one post-close daily scheduler invocation):

```powershell
.\.venv\Scripts\python.exe scripts\refresh_v024_cn_etf_production.py `
  --database-url postgresql+psycopg://style_rotation:style_rotation@localhost:5432/style_rotation_v024
```

To stop the recorded API process:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/stop-services.ps1
```

Open <http://127.0.0.1:8000>. The runtime-status and capabilities endpoints describe the current
contract and research runtime; the launcher uses the existing v0.24 PostgreSQL baseline and starts no
legacy worker.

The Product catalog at <http://127.0.0.1:8000/products> opens one complete detail page per Product.
Each detail exposes metadata and lifecycle controls, the exact promoted 10/20 bps research evidence,
all four evaluation windows including drawdown, factor/model/strategy documentation, current target
weights, the complete scored candidate population, and recommendation/run/version history. “Generate
now” runs the same production compiler and current-data refresh used by the scheduler. This remains an
advisory target-allocation system: it does not connect to a broker, persist actual account positions, or
emit trade quantities.

The reviewed identity, membership, lifecycle, price, and corporate-action evidence imported during
WP2 is now represented by the content-addressed v0.24 baseline. Migration-only readers and legacy
version directories have been retired. WP2.1 recomputes canonical member-stock prices from
split-normalized OHLC plus distributions; provider `Adj Close` values are comparison evidence and
never enter the canonical coordinate. WP2.2 applies the same coordinate to ETF history without
requiring every ETF to share one artificial start date.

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

The v0.24 database integration test verifies the current baseline, immutable qualified imports,
profile-specific quality gates, and compare-and-swap Asset Pool activation. The final acceptance
also validates the complete current source tree, OpenAPI/frontend binding, and browser-session
experiment journey.

## Documentation

Current authority:

- [v0.24 total data contract](v0.24/CONTRACTS.md)
- [v0.24 contract release manifest](v0.24/contract_release.v0.24.0.json)
- [v0.24 final acceptance](v0.24/FINAL_ACCEPTANCE.md)
- [v0.24 Product management](v0.24/PRODUCT_MANAGEMENT.md)

## Disclaimer

This codebase is an educational and research portfolio project. Backtested performance is
hypothetical and may be affected by data limitations, transaction-cost assumptions, model risk, and
residual bias. Nothing in this repository is financial advice.
