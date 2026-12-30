"""Chains, loops, orders and visible rows of a source plan."""

from django.test import SimpleTestCase, TestCase

from netbox_timing.analysis.chain import SourcePlan, closes_loop, downstream_first, walk
from netbox_timing.models import ClockNode, TimingPort, TimingSource
from netbox_timing.tests.base import TimingObjectsMixin

VIEW_ALL = ("netbox_timing.view_clocknode", "netbox_timing.view_timingport", "netbox_timing.view_timingsource")


class WalkTest(SimpleTestCase):
    """``walk`` follows a step function to its end."""

    def test_ends_without_a_next_row(self) -> None:
        """The walk ends where the step gives None."""
        self.assertEqual(walk(1, {1: 2, 2: 3}.get), [1, 2, 3])

    def test_ends_on_a_loop(self) -> None:
        """The walk ends before the first ID it has met already."""
        self.assertEqual(walk(1, {1: 2, 2: 3, 3: 2}.get), [1, 2, 3])

    def test_start_alone(self) -> None:
        """A start without a next row is the whole walk."""
        self.assertEqual(walk(7, lambda _: None), [7])


class DownstreamFirstTest(SimpleTestCase):
    """``downstream_first`` puts every row before its upstream rows."""

    def test_chain_in_both_given_orders(self) -> None:
        """A chain is turned to downstream first whatever order it is given in."""
        upstreams = {3: [2], 2: [1]}
        self.assertEqual(downstream_first([1, 2, 3], upstreams), [3, 2, 1])
        self.assertEqual(downstream_first([3, 2, 1], upstreams), [3, 2, 1])

    def test_all_upstreams_count(self) -> None:
        """A row with several upstream rows stands before all of them."""
        self.assertEqual(downstream_first([1, 2, 3], {2: [1, 3], 3: [1]}), [2, 3, 1])

    def test_rows_outside_the_selection_are_ignored(self) -> None:
        """An upstream row that was not given changes nothing and is not returned."""
        self.assertEqual(downstream_first([1, 2], {1: [9], 2: [9]}), [1, 2])

    def test_repeated_ids_and_upstreams_count_once(self) -> None:
        """Each row is returned once."""
        self.assertEqual(downstream_first([1, 2, 1], {2: [1, 1]}), [2, 1])

    def test_loop_follows_at_the_end(self) -> None:
        """Rows on a loop keep their given order behind the rows that can be ordered."""
        self.assertEqual(downstream_first([1, 2, 3], {1: [2], 2: [1], 3: [1]}), [3, 1, 2])


class PrimaryChainTest(TimingObjectsMixin, TestCase):
    """The primary chain follows rank 1 sources up to a reference or the last clock."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the rows the tests read."""
        cls.domain = cls.make_domain()
        cls.ring = cls.make_ring(cls.domain)
        cls.gm, cls.a, cls.b, cls.c = cls.ring.clocks

    def test_ends_at_reference(self) -> None:
        """The chain runs over all rank 1 sources to the clock with the reference."""
        chain = SourcePlan.for_domain(self.domain).primary_chain(self.c.pk)
        self.assertEqual(chain.clocks, (self.c, self.b, self.a, self.gm))
        self.assertEqual(chain.sources, tuple(self.ring.sources[key] for key in ((4, 1), (3, 1), (2, 1))))
        self.assertEqual(chain.end, self.gm)
        self.assertEqual(chain.reference, "prtc-a")

    def test_ends_without_rank1(self) -> None:
        """A clock that has only a rank 2 source ends the chain, without a reference."""
        self.ring.sources[2, 1].delete()
        chain = SourcePlan.for_domain(self.domain).primary_chain(self.c.pk)
        self.assertEqual(chain.clocks, (self.c, self.b, self.a))
        self.assertIsNone(chain.reference)

    def test_reference_before_sources(self) -> None:
        """A clock's own reference is used before its sources."""
        self.b.primary_reference = "prtc-b"
        self.store(self.b)
        plan = SourcePlan.for_domain(self.domain)
        chain = plan.primary_chain(self.c.pk)
        self.assertEqual(chain.clocks, (self.c, self.b))
        self.assertEqual(chain.reference, "prtc-b")
        self.assertEqual(plan.primary_chain(self.b.pk).sources, ())

    def test_ranks_are_the_source_plan(self) -> None:
        """The sources of a clock are its source plan, ordered by rank."""
        plan = SourcePlan.for_domain(self.domain)
        self.assertEqual([source.rank for source in plan.sources[self.a.pk]], [1, 2])
        self.assertEqual(plan.sources[self.a.pk], list(self.a.sources.all()))
        self.assertEqual(plan.primary_source(self.a.pk), self.ring.sources[2, 1])
        self.assertEqual(plan.sources[self.gm.pk], [])
        self.assertIsNone(plan.primary_source(self.gm.pk))

    def test_other_domains_are_not_read(self) -> None:
        """A plan holds the clocks of its own domain only."""
        other = self.make_domain("Other")
        clock = self.make_clock(other, "X", "t-bc")
        self.assertNotIn(clock.pk, SourcePlan.for_domain(self.domain).clocks)
        self.assertEqual(list(SourcePlan.for_domain(other.pk).clocks), [clock.pk])

    def test_following_a_plan_makes_no_queries(self) -> None:
        """One query per table and relation reads the plan; following and showing it needs no more."""
        with self.assertNumQueries(15):
            plan = SourcePlan.for_domain(self.domain)
            chain = plan.primary_chain(self.c.pk)
            [str(row) for row in (*chain.clocks, *chain.sources)]
            [str(source.upstream) for source in chain.sources]


class LoopTest(TimingObjectsMixin, TestCase):
    """``closes_loop`` answers for a rank 1 source that is about to be stored."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the rows the tests read."""
        cls.domain = cls.make_domain()
        cls.gm, cls.a, cls.b, cls.c = cls.make_ring(cls.domain).clocks

    def test_loop_over_several_clocks(self) -> None:
        """A new source from a clock further down closes a loop."""
        self.assertTrue(closes_loop(self.a.pk, self.c.pk))
        self.assertTrue(closes_loop(self.a.pk, self.b.pk))

    def test_own_clock_is_a_loop(self) -> None:
        """A clock cannot follow itself."""
        self.assertTrue(closes_loop(self.a.pk, self.a.pk))

    def test_present_source_of_the_clock_is_replaced(self) -> None:
        """The last clock may move to a clock further up."""
        self.assertFalse(closes_loop(self.c.pk, self.a.pk))

    def test_source_of_a_clock_with_a_reference_counts(self) -> None:
        """A reference on the way does not open the loop."""
        self.b.primary_reference = "prtc-b"
        self.store(self.b)
        self.assertTrue(closes_loop(self.a.pk, self.c.pk))

    def test_other_ends(self) -> None:
        """No loop closes from a clock without sources, from another branch or over a fallback."""
        other = self.make_clock(self.domain, "Other", "t-bc")
        self.assertFalse(closes_loop(self.a.pk, other.pk))
        self.assertFalse(closes_loop(self.a.pk, self.gm.pk))
        self.make_source(self.make_port(other), self.make_port(self.c, "other"), rank=2)
        self.assertFalse(closes_loop(self.a.pk, other.pk))
        self.make_source(self.make_port(other, "first"), self.make_port(self.gm, "other"))
        self.assertFalse(closes_loop(self.a.pk, other.pk))

    def test_ends_on_a_stored_loop(self) -> None:
        """A loop that was stored without the rules ends the walk, and only its own clocks lead back to themselves."""
        TimingSource.objects.filter(clock=self.a, rank=1).update(upstream=self.make_port(self.c, "loop"))
        below = self.make_clock(self.domain, "Below", "t-bc")
        self.make_source(self.make_port(self.make_clock(self.domain, "Last", "t-bc")), self.make_port(below, "last"))
        self.assertTrue(closes_loop(self.a.pk, self.b.pk))
        self.assertFalse(closes_loop(below.pk, self.b.pk))


class OrderTest(TimingObjectsMixin, TestCase):
    """The tree and the order of activation."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the rows the tests read."""
        cls.domain = cls.make_domain()
        cls.gm, cls.a, cls.b, cls.c = cls.make_ring(cls.domain, names=("Z", "Y", "X", "W")).clocks
        cls.alone = cls.make_clock(cls.domain, "Alone", "t-bc")

    def test_tree(self) -> None:
        """The grandmaster and the clock without sources stand at the top, the others under their upstream."""
        plan = SourcePlan.for_domain(self.domain)
        self.assertEqual(plan.top_clocks(), [self.alone, self.gm])
        self.assertEqual(plan.clocks_below(self.gm.pk), [self.a])
        self.assertEqual(plan.clocks_below(self.a.pk), [self.b])
        self.assertEqual(plan.clocks_below(self.c.pk), [])

    def test_clock_with_reference_stands_at_the_top(self) -> None:
        """A clock with a reference is not shown under its rank 1 upstream."""
        self.b.primary_reference = "prtc-b"
        self.store(self.b)
        plan = SourcePlan.for_domain(self.domain)
        self.assertEqual(plan.top_clocks(), [self.alone, self.b, self.gm])
        self.assertEqual(plan.clocks_below(self.a.pk), [])

    def test_upstream_first(self) -> None:
        """Upstream clocks come first whatever order the clocks are given in."""
        plan = SourcePlan.for_domain(self.domain)
        expected = [self.gm.pk, self.a.pk, self.b.pk, self.c.pk]
        self.assertEqual(plan.upstream_first(expected), expected)
        self.assertEqual(plan.upstream_first(expected[::-1]), expected)
        self.assertEqual(plan.upstream_first([self.c.pk, self.b.pk]), [self.b.pk, self.c.pk])


class VisibleRowsTest(TimingObjectsMixin, TestCase):
    """A plan read for a user holds all rows and says which of them the user may view."""

    @classmethod
    def setUpTestData(cls) -> None:
        """Create the rows the tests read."""
        cls.domain = cls.make_domain()
        cls.plan_rows = cls.make_chain(cls.domain)
        cls.gm, cls.bc1, cls.bc2, cls.tsc = cls.plan_rows.clocks

    def user_without(self, model: type, pk: int):
        """Return a user who may view every row of the plugin but one."""
        user = self.make_user(f"viewer {model.__name__} {pk}")
        for row_model in (ClockNode, TimingPort, TimingSource):
            hidden = [{"id__lt": pk}, {"id__gt": pk}] if row_model is model else None
            self.grant(user, f"netbox_timing.view_{row_model._meta.model_name}", hidden)
        return user

    def test_everything_is_visible_without_a_user(self) -> None:
        """A plan that was read without a user hides nothing."""
        plan = SourcePlan.for_domain(self.domain)
        self.assertFalse(plan.has_hidden_rows)
        self.assertEqual(plan.primary_chain(self.tsc.pk).hidden, ())

    def test_everything_is_visible_with_all_permissions(self) -> None:
        """A user with every view permission sees the whole tree."""
        plan = SourcePlan.for_domain(self.domain, self.make_user("all", *VIEW_ALL))
        self.assertFalse(plan.has_hidden_rows)
        self.assertEqual(plan.top_clocks(), [self.gm])
        self.assertEqual(plan.primary_chain(self.tsc.pk).hidden, ())

    def test_user_without_permissions_sees_nothing(self) -> None:
        """The plan is complete, but nothing in it may be shown."""
        plan = SourcePlan.for_domain(self.domain, self.make_user("none"))
        self.assertTrue(plan.has_hidden_rows)
        self.assertEqual(len(plan.clocks), 4)
        self.assertEqual(plan.top_clocks(), [])

    def test_hidden_clock(self) -> None:
        """A hidden clock is on the chain, is named as hidden, and moves the clock under it to the top."""
        plan = SourcePlan.for_domain(self.domain, self.user_without(ClockNode, self.bc1.pk))
        self.assertTrue(plan.has_hidden_rows)
        self.assertEqual(plan.primary_chain(self.tsc.pk).clocks, (self.tsc, self.bc2, self.bc1, self.gm))
        self.assertEqual(plan.primary_chain(self.tsc.pk).hidden, (self.bc1,))
        self.assertEqual(plan.primary_chain(self.gm.pk).hidden, ())
        self.assertEqual(plan.top_clocks(), [self.bc2, self.gm])
        self.assertTrue(plan.upstream_hidden(self.bc2.pk))
        self.assertFalse(plan.upstream_hidden(self.gm.pk))
        self.assertFalse(plan.upstream_hidden(self.tsc.pk))
        self.assertEqual(plan.clocks_below(self.gm.pk), [])
        self.assertEqual(plan.clocks_below(self.bc2.pk), [self.tsc])

    def test_hidden_source_and_port(self) -> None:
        """A hidden source, or a hidden port at either end, hides the link."""
        source = self.plan_rows.sources[4, 1]
        for row in (source, source.port, source.upstream):
            with self.subTest(row=row):
                plan = SourcePlan.for_domain(self.domain, self.user_without(type(row), row.pk))
                self.assertTrue(plan.has_hidden_rows)
                self.assertFalse(plan.is_visible(row))
                self.assertEqual(plan.primary_chain(self.tsc.pk).hidden, (row,))
                self.assertTrue(plan.upstream_hidden(self.tsc.pk))
