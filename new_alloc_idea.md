# Batch-independent fill allocation with a short sequential replay

**Design proposal.** The [current allocator](docs/allocations.md) optimizes
each incoming batch. This proposal would make cumulative share counts
independent of how the caller divides fills into batches.

Suppose a 10-million-share order has filled 5 million shares. Could we jump
to 4,950,000 and allocate just the last 50,000 shares sequentially? Yes,
provided we can establish that the answer is independent of the rounding
decisions we skipped. In the four-group prototype, a lookback of just 16
shares was enough for the median test case.

The key is to start with **every plausible allocation at the jump point**.
Replay the same one-share rule from each one, merging identical results.
If all paths agree at 5 million, we have the exact sequential answer.
If they disagree, start farther back.

## What counts as the right answer?

Fix the integer targets and group order when the order starts. For each
new share, give it to the eligible group that minimizes the sum of squared
differences between group fill percentages and the overall fill percentage.
Break ties in favor of the first group in the original order. Never take
back an assigned share.

For an 11-share order with targets of 3, 3 and 5, the distinction matters.

| Total filled | Best split considered in isolation | Sequential split |
| ---: | --- | --- |
| 4 | 1 / 1 / 2 | 1 / 1 / 2 |
| 5 | 1 / 1 / 3 | 1 / 1 / 3 |
| 6 | 2 / 2 / 2 | 2 / 1 / 3 |
| 7 | 2 / 2 / 3 | 2 / 2 / 3 |

At six shares, reaching 2 / 2 / 2 would require taking a share back from
the third group. Under this proposal, both `add(6)` and `add(5)` followed
by `add(1)` end at **2 / 1 / 3**. In the second case, the last call returns
only 1 / 0 / 0. The tradeoff is that a particular total can have a slightly
higher error than the best split for that total alone.

## The one-share reference rule

Let $q_i$ be group $i$'s integer target, $Q$ the sum of the targets,
$x_i$ the shares already assigned, and $t$ the total **after** the next
share. Exclude zero-target groups and skip any group already at its cap.

At the new overall fill fraction $t/Q$, the change in squared error from
giving the next share to group $i$ is

$$
\Delta_i =
\left(\frac{x_i+1}{q_i}-\frac{t}{Q}\right)^2 -
\left(\frac{x_i}{q_i}-\frac{t}{Q}\right)^2
= \frac{Q(2x_i+1)-2tq_i}{Qq_i^2}.
$$

All other terms are the same across candidates. Choose the smallest
$\Delta_i$. Drop the common positive factor $Q$ from the denominator
and compare fractions by cross multiplication with Python integers.
Scan groups in order and replace the winner only on a strict improvement.
This keeps ties exact without floating-point tolerances.

## How to jump safely

### Bound the counts at the jump point

For $n$ positive-target groups and $k$ shares allocated from zero, the
ideal count for group $i$ is $kq_i/Q$. Its actual count is bounded above by

$$
U_i(k) = \min\left(q_i,\left\lfloor
\frac{kq_i}{Q} + \frac{n-1}{2}\right\rfloor\right).
$$

For four groups, no group can be more than 1.5 shares ahead of its ideal.
The bound follows from the one-share rule.

1. At zero fills the bound holds. A group that receives no share sees its
   ideal increase, so its lead can only shrink.
2. Consider the winner at step $t$. If another group is at least half a
   share below its new ideal, giving that group a share would have zero or
   negative cost. The winner's cost must be at least as good. By the
   formula above, it ends at most half a share ahead of its ideal.
3. Otherwise, every other group is less than half a share behind. Since
   all deviations sum to zero after the assignment, the winner's lead is
   less than $(n-1)/2$ shares.

For one group the allocation is immediate. For two or more groups, these
cases prove the bound by induction. A group already at its cap cannot be
behind its ideal while $t \le Q$.

### Enumerate and merge candidates

Start with the vector of upper bounds $U$. It contains
$D = \sum_i U_i - k$ excess shares. Enumerate all ways of removing exactly
$D$ shares without making any count negative. This includes every possible
sequential state, along with some states that may be unreachable.

For a requested total $T$ between zero and $Q$, the prototype uses the
following procedure.

```text
lookback = 8
repeat:
    k = max(0, T - lookback)
    states = all candidate count vectors at k
    for t from k + 1 through T:
        states = {advance_one_share(state, t) for state in states}
    if there is exactly one state:
        return it
    lookback = 2 * lookback
```

The set removes duplicates after every step. Once two paths agree, the
deterministic rule keeps them together. The true path is always included,
so a single remaining state proves the answer. If necessary, the search
reaches zero, where only the all-zero state is possible.

### A small example of convergence

Use the same 3 / 3 / 5 targets and request six shares. For illustration,
start just two shares back, at $k=4$. The upper bounds are 2 / 2 / 2.
Removing two shares in every possible way gives six candidate states.

| Jump point | Starting candidates | States remaining at six shares |
| ---: | ---: | --- |
| 4 | 6 | 2 / 1 / 3 and 2 / 2 / 2 |
| 2 | 3 | 2 / 1 / 3 |

The first attempt is inconclusive. Doubling the lookback resolves it.
This is why a fixed lookback with a single guessed starting allocation
cannot by itself certify batch independence.

## Prototype measurements

Each case below allocated 5,000,000 of 10,000,000 shares on an Apple
Silicon Mac using Python 3.12. Timings are the best of three runs of
100 calls each, divided by 100. They include retries and candidate
generation. They exclude price tracking, history and serialization.

| Integer targets in group order | Successful lookback | Time per call |
| --- | ---: | ---: |
| 4,000,000 / 3,000,000 / 2,000,000 / 1,000,000 | 8 | 0.051 ms |
| 4,000,001 / 3,000,000 / 2,000,000 / 999,999 | 16 | 0.109 ms |
| 4,210,987 / 2,812,345 / 1,923,456 / 1,053,212 | 8 | 0.028 ms |
| 6,900,011 / 2,240,999 / 750,001 / 108,989 | 128 | 0.429 ms |

A separate run generated 1,000 four-group orders by drawing three
distinct cut points from 1 through 9,999,999 with Python's
`random.Random(38)` and taking the four successive lengths. At 5 million
fills, the median successful lookback was **16**, the 95th percentile
was **128**, and the largest observed was **8,192**. The first 100 cases
matched a full five-million-step C++ replay exactly.

Lookback measures the length of the final replay. Several states can
advance at each step, and earlier attempts also cost time. These figures
describe a temporary prototype, not production performance guarantees.

## Integrating with FillAllocator

- **Small batches.** Replay directly from the current counts when that
  takes less work. For larger batches, never search earlier than the
  last known exact state. Return the difference between the final and
  previous counts. A batch completing the order can return the remaining
  targets directly.
- **Restarts.** A saved state from the same sequential rule and unchanged
  targets can resume directly. Arbitrary historical allocations may violate
  the bound. Replay from those supplied counts until a safe bound has been
  established. Never retroactively change assignments.
- **Many groups.** Before enforcing nonnegativity, the number of ways to
  distribute the removals is $\binom{D+n-1}{n-1}$. For four groups,
  $D \le 6$, giving at most 84 candidates. With more groups the count
  can grow rapidly. Estimate it before enumeration, impose a work budget
  and fall back to direct replay when needed.
- **Overfills and amendments.** The proof assumes fixed targets and
  $T \le Q$. Define a separate sequential policy for overfills and for
  changes to quantity or weights before extending the guarantee.
- **Prices.** Batch independence applies to cumulative share counts.
  Preserve execution boundaries when recording prices. Combining fills
  at different prices can change group averages.
- **Validation.** Compare every prefix of small orders with direct replay.
  Include ordered ties, skewed targets, zero targets, random batch splits,
  restarts and cases that force the fallback. Benchmark larger group counts
  before choosing a production cutoff.
