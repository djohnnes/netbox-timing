# Failure question

The page `failure/` below a domain answers what happens when one clock fails. Choose one active clock
of the domain. Any other input is refused. Nothing is changed.

The question is about a whole clock. The failure of a single link or port cannot be asked, and neither can the
failure of several clocks at once.

The answer comes from the source plan. It does not simulate the best-master algorithm, and priorities
and quality values do not change it.

## The answer

| Group | Clocks |
| --- | --- |
| Keep their primary source | Clocks that stay on their rank 1 source, clocks with their own reference, and grandmasters |
| Move to a fallback | Clocks that take a source with a higher rank; the rank is shown |
| Go into holdover | Clocks that have no supplied source left |

The failed clock is in none of the groups. An active `grandmaster` without a reference, and every clock
it supplies, is marked as free running.

## How it is found

Only active clocks take part. The failed clock has no time and gives none.

1. **Start.** Every clock with a primary reference and every `grandmaster` clock has time.
2. **Spread.** A clock without time can take it from a source whose upstream clock has time.
    - First, all clocks that can do so at rank 1 take it. They can now give time to others, so this is
      repeated until no further clock gets time at rank 1.
    - Then the lowest rank at which any clock can take time is used, once, for all clocks that can take it at that
      rank. After that, rank 1 is tried again.
3. **Improve.** A clock on a fallback may now have a source with a lower rank whose upstream clock has time. It
   moves there, unless that upstream clock itself gets its time through this clock. The clocks are looked at
   one after the other, by the name of the device, until none moves.
4. **Result.** A clock that still has no time goes into holdover.

**Example.** Four clocks form a ring. All are active, and only the T-GM has a reference.

| Clock | Rank 1 | Rank 2 |
| --- | --- | --- |
| A | T-GM | B |
| B | A | C |
| C | B | T-GM |

Clock A fails:

1. The T-GM has time.
2. At rank 1, B would need A, which has failed, and C would need B, which has no time. At rank 2, C takes time
   from the T-GM. Rank 1 is tried again: B still needs A. At rank 2, B takes time from C.
3. C would now prefer B at rank 1. But B gets its time through C, so C stays.
4. No clock is left without time.

The answer: the T-GM keeps its reference, and B and C move to a fallback, both with rank 2.

## Rows you may not view

The answer is computed over all rows of the domain, because an answer from a part of them would be
wrong. It lists only clocks you may view and says when rows you may not view took part. The failed clock
has to be one you may view.
