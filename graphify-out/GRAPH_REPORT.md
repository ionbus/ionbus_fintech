# Graph Report - ionbus_fintech  (2026-12-17)

## Corpus Check
- Corpus is ~18,994 words - fits in a single context window. You may not need a graph.

## Summary
- 272 nodes · 603 edges · 10 communities (9 shown, 1 thin omitted)
- Extraction: 89% EXTRACTED · 11% INFERRED · 0% AMBIGUOUS · INFERRED: 68 edges (avg confidence: 0.86)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- Roll schedules and adjustments
- Allocator state and restarts
- Whole-share allocation
- Roll rules and market data
- Rolled series tests
- Release automation
- Roll calculation tests
- Proposed position tracking
- Python package versioning
- Package metadata

## God Nodes (most connected - your core abstractions)
1. `FillAllocator` - 50 edges
2. `get_rolled_series()` - 36 edges
3. `FillAllocatorTests` - 30 edges
4. `SeriesTests` - 24 edges
5. `dataset()` - 23 edges
6. `get_roll_info()` - 19 edges
7. `bars()` - 17 edges
8. `calculate_rolling_frame()` - 15 edges
9. `RollTests` - 14 edges
10. `Futures roll guide` - 14 edges

## Surprising Connections (you probably didn't know these)
- `Sequential replay proposal` --references--> `FillAllocator`  [EXTRACTED]
  new_alloc_idea.md → fill_allocator.py
- `Webster apportionment` --conceptually_related_to--> `_apportion()`  [INFERRED]
  docs/allocations.md → fill_allocator.py
- `Fill allocation guide` --references--> `FillAllocator`  [EXTRACTED]
  docs/allocations.md → fill_allocator.py
- `IonBus Fintech` --references--> `FillAllocator`  [EXTRACTED]
  README.md → fill_allocator.py
- `Webster apportionment` --references--> `FillAllocator`  [EXTRACTED]
  docs/allocations.md → fill_allocator.py

## Import Cycles
- None detected.

## Communities (10 total, 1 thin omitted)

### Community 0 - "Roll schedules and adjustments"
Cohesion: 0.07
Nodes (49): Cumulative adjustments, Schedule date anchoring, dataclasses, date, datetime, enum, Compare daily ES 1 closing prices before and after roll adjustment., Build futures roll schedules and apply them to unadjusted bars. (+41 more)

### Community 1 - "Allocator state and restarts"
Cohesion: 0.08
Nodes (14): AllocatorState, Fill, FillAllocator, Use Webster allocation to give the same counts for any batch split. Supply…, One batch, including the actual assignment at its optional price., Return independent copies of all recorded batches., JSON-compatible state. The ordered list preserves tie priority., Export enough information to resume without reassigning fills. (+6 more)

### Community 2 - "Whole-share allocation"
Cohesion: 0.07
Nodes (30): Fill allocation guide, collections_abc, Restart consistency, Decimal, _apportion(), _price(), _quantity(), Allocate whole-share fills across ordered groups, one batch at a time. (+22 more)

### Community 3 - "Roll rules and market data"
Cohesion: 0.08
Nodes (37): DuckDB, External schedules, _calculate_events(), calculate_rolling_frame(), holding_periods_from_events(), CustomBusinessDay, DataFrame, Return the target date before adjusting for nontrading days. (+29 more)

### Community 4 - "Rolled series tests"
Cohesion: 0.19
Nodes (5): Dataset, get_rolled_series(), Apply one holding schedule to daily or intraday bars in trading order. Pass a…, dataset(), SeriesTests

### Community 5 - "Release automation"
Cohesion: 0.24
Nodes (22): all_release(), build_conda_artifacts(), build_pip_artifacts(), build_release(), cleanup_conda_artifacts(), cleanup_pip_artifacts(), ensure_release_context(), get_anaconda_exe() (+14 more)

### Community 6 - "Roll calculation tests"
Cohesion: 0.23
Nodes (4): bars(), CustomBusinessDay, DataFrame, RollTests

### Community 7 - "Proposed position tracking"
Cohesion: 0.31
Nodes (9): Proposed P&L attribution, Proposed PositionBook, GroupKey, Fund and strategy keys, Instrument math proposal, Proposed order netting, Proposed utilities, Proposed portfolio rounding (+1 more)

### Community 8 - "Python package versioning"
Cohesion: 0.25
Nodes (7): os, re, package_version(), Build ionbus-fintech from the repository root., Use the release tag, or the version bundled in a source archive., setuptools, subprocess

## Knowledge Gaps
- **4 isolated node(s):** `ionbus-fintech`, `IonBus Utils`, `Proposed order netting`, `Proposed portfolio rounding`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 69 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **1 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `FillAllocator` connect `Allocator state and restarts` to `Whole-share allocation`, `Roll rules and market data`?**
  _High betweenness centrality (0.325) - this node is a cross-community bridge._
- **Why does `get_rolled_series()` connect `Rolled series tests` to `Roll schedules and adjustments`, `Roll rules and market data`?**
  _High betweenness centrality (0.179) - this node is a cross-community bridge._
- **Why does `Conda package and tests` connect `Roll schedules and adjustments` to `Whole-share allocation`, `Roll rules and market data`?**
  _High betweenness centrality (0.162) - this node is a cross-community bridge._
- **Are the 28 inferred relationships involving `FillAllocator` (e.g. with `.test_batch_independence()` and `.test_batches_and_completion()`) actually correct?**
  _`FillAllocator` has 28 INFERRED edges - model-reasoned connections that need verification._
- **Are the 21 inferred relationships involving `get_rolled_series()` (e.g. with `.test_anchor_is_independent_of_bar_filters()` and `.test_bad_chain_and_invalid_ratios()`) actually correct?**
  _`get_rolled_series()` has 21 INFERRED edges - model-reasoned connections that need verification._
- **What connects `ionbus-fintech`, `IonBus Utils`, `Proposed order netting` to the rest of the system?**
  _4 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Roll schedules and adjustments` be split into smaller, more focused modules?**
  _Cohesion score 0.07477288609364081 - nodes in this community are weakly interconnected._