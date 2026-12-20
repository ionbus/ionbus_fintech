# Graph Report - ionbus_fintech  (2026-12-20)

## Corpus Check
- Corpus is ~22,673 words - fits in a single context window. You may not need a graph.

## Summary
- 352 nodes · 739 edges · 11 communities (7 shown, 4 thin omitted)
- Extraction: 99% EXTRACTED · 1% INFERRED · 0% AMBIGUOUS · INFERRED: 9 edges (avg confidence: 0.79)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- Whole-share allocation
- Continuous futures pricing
- Instrument math
- Roll and series tests
- Packaging and releases
- Test and notebook imports
- Allocator restart tests
- Roll schedule generation
- Instrument tests
- Proposed position tracking
- Package metadata

## God Nodes (most connected - your core abstractions)
1. `FillAllocatorTests` - 30 edges
2. `dataset()` - 25 edges
3. `SeriesTests` - 24 edges
4. `FillAllocator` - 23 edges
5. `bars()` - 18 edges
6. `get_rolled_series()` - 17 edges
7. `Instrument` - 16 edges
8. `Futures roll guide` - 15 edges
9. `get_roll_info()` - 14 edges
10. `RollTests` - 14 edges

## Surprising Connections (you probably didn't know these)
- `Historical instrument definitions` --references--> `Instrument`  [EXTRACTED]
  docs/proposed_next_steps.md → instrument.py
- `Webster apportionment` --conceptually_related_to--> `_apportion()`  [INFERRED]
  docs/allocations.md → fill_allocator.py
- `Futures roll guide` --references--> `RollRule`  [EXTRACTED]
  docs/futures-rolls.md → futures_roll.py
- `Named roll rules` --references--> `RollRule`  [EXTRACTED]
  docs/futures-rolls.md → futures_roll.py
- `Holding schedule` --references--> `calculate_rolling_frame()`  [EXTRACTED]
  docs/futures-rolls.md → futures_roll.py

## Import Cycles
- None detected.

## Communities (11 total, 4 thin omitted)

### Community 0 - "Whole-share allocation"
Cohesion: 0.07
Nodes (18): Fintech agent guide, Fill allocation guide, Restart consistency, AllocatorState, _apportion(), Fill, FillAllocator, _price() (+10 more)

### Community 1 - "Continuous futures pricing"
Cohesion: 0.10
Nodes (30): Cumulative adjustments, Schedule date anchoring, DuckDB, External schedules, IonBus Parquet Cache, Common price lookback, NumPy, pandas (+22 more)

### Community 2 - "Instrument math"
Cohesion: 0.10
Nodes (13): Lazy Decimal output, Fixed ticks and lots, Instrument math guide, _count(), _decimal(), _default_as_decimal(), Instrument, _output() (+5 more)

### Community 3 - "Roll and series tests"
Cohesion: 0.09
Nodes (4): bars(), dataset(), RollTests, SeriesTests

### Community 4 - "Packaging and releases"
Cohesion: 0.11
Nodes (26): all_release(), build_conda_artifacts(), build_pip_artifacts(), build_release(), cleanup_conda_artifacts(), cleanup_pip_artifacts(), ensure_release_context(), get_anaconda_exe() (+18 more)

### Community 7 - "Roll schedule generation"
Cohesion: 0.12
Nodes (7): _calculate_events(), calculate_rolling_frame(), holding_periods_from_events(), RollBreakWarning, RollRule, update_rolling_frame(), Incremental roll updates

### Community 9 - "Proposed position tracking"
Cohesion: 0.24
Nodes (10): Proposed P&L attribution, Proposed PositionBook, Fund and strategy keys, Historical instrument definitions, Vectorized instrument math proposal, Proposed order netting, Proposed utilities, Proposed roll orders (+2 more)

## Knowledge Gaps
- **3 isolated node(s):** `ionbus-fintech`, `Proposed order netting`, `Proposed portfolio rounding`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 119 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **4 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `NumPy` connect `Continuous futures pricing` to `Whole-share allocation`, `Instrument math`, `Test and notebook imports`, `Roll schedule generation`?**
  _High betweenness centrality (0.149) - this node is a cross-community bridge._
- **What connects `ionbus-fintech`, `Proposed order netting`, `Proposed portfolio rounding` to the rest of the system?**
  _3 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Whole-share allocation` be split into smaller, more focused modules?**
  _Cohesion score 0.07402031930333818 - nodes in this community are weakly interconnected._
- **Why does `FillAllocator` connect `Whole-share allocation` to `Allocator restart tests`, `Roll schedule generation`?**
  _High betweenness centrality (0.135) - this node is a cross-community bridge._
- **Should `Continuous futures pricing` be split into smaller, more focused modules?**
  _Cohesion score 0.10040816326530612 - nodes in this community are weakly interconnected._
- **Why does `FillAllocatorTests` connect `Allocator restart tests` to `Test and notebook imports`?**
  _High betweenness centrality (0.126) - this node is a cross-community bridge._
- **Should `Instrument math` be split into smaller, more focused modules?**
  _Cohesion score 0.10465116279069768 - nodes in this community are weakly interconnected._