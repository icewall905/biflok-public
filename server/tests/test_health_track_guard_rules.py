"""HB-29a track guard pure rules: boundaries, ED suppression, cool-down, selection, progress."""
from __future__ import annotations
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from biflok.health import track_guard
TODAY = date(2026, 12, 21)


def _days(count: int = 7, **fields) -> list[dict]:
    return [{"date": (TODAY - timedelta(days=i + 1)).isoformat(), "kcal_in": 1800,
             "protein_g": 120, "protein_floor_g": 100, "fiber_g": 40, **fields}
            for i in range(count)]


class TrackGuardRules(unittest.TestCase):
    def test_logging_gap(self):
        found = track_guard.logging_gap({"summaries": [
            {"date": "2026-12-20", "kcal_in": 1800, "partial": True}]}, TODAY)
        assert found and found.id == "logging_gap" and found.severity == 2
        assert found.evidence["window_days"] == 2 and found.evidence["complete_days"] == 0
        assert track_guard.logging_gap({"summaries": [
            {"date": "2026-12-20", "kcal_in": 1800}]}, TODAY) is None
        # 19 Dec complete still covers a 13:00 run on the 21st (today's row is always partial).
        assert track_guard.logging_gap({"summaries": [
            {"date": "2026-12-20", "kcal_in": 1800, "partial": True},
            {"date": "2026-12-19", "kcal_in": 1800}]}, TODAY) is None
        assert track_guard.logging_gap({"summaries": [
            {"date": "2026-12-21", "kcal_in": 1800},
            {"date": "2026-12-20", "kcal_in": 1800, "partial": True},
            {"date": "2026-12-18", "kcal_in": 1800}]}, TODAY)

    def test_trend_off_target(self):
        rows = lambda t, p, t14, p14: [{"date": d.isoformat(), "avg_7d": v} for d, v in (
            (TODAY, t), (TODAY - timedelta(days=7), p),
            (TODAY - timedelta(days=14), t14), (TODAY - timedelta(days=21), p14))]
        profile = {"profile": {"target_rate_kg_wk": 1.0}}
        self.assertIsNone(track_guard.trend_off_target({**profile, "weight": rows(
            70.0, 70.0, 71.0, 71.0)}, TODAY))  # exactly 50% off: not >
        found = track_guard.trend_off_target({**profile, "weight": rows(
            70.0, 70.2, 70.4, 70.6)}, TODAY)
        assert found and found.severity == 2 and found.evidence["rate_14d_kg_wk"] == -0.2
        gain = track_guard.trend_off_target({"profile": {"target_rate_kg_wk": -1.0},
                                             "weight": rows(70.0, 70.2, 69.6, 69.8)}, TODAY)
        assert gain is not None  # signs normalised for a gaining target

    def test_protein_under(self):
        low = lambda n: _days(n, protein_g=99) + _days(7 - n, protein_g=101)
        self.assertIsNone(track_guard.protein_under({"summaries": low(3)}, TODAY))
        found = track_guard.protein_under({"summaries": low(4)}, TODAY)
        assert found and found.severity == 1 and found.evidence["below_days"] == 4
        self.assertIsNone(track_guard.protein_under({"summaries": _days(7, protein_g=100)}, TODAY))
        partial = _days(4, protein_g=99) + [{"date": "2026-12-20", "kcal_in": 500,
                                             "protein_g": 5, "partial": True}]
        assert track_guard.protein_under({"summaries": partial}, TODAY) is None  # <7 complete

    def test_fiber_under_and_target_resolution(self):
        low = lambda n: _days(n, fiber_g=29) + _days(7 - n, fiber_g=30)
        self.assertIsNone(track_guard.fiber_under({"summaries": low(4)}, TODAY, 30))
        found = track_guard.fiber_under({"summaries": low(5)}, TODAY, 30)
        assert found and found.severity == 1 and found.evidence["target_g"] == 30
        self.assertIsNone(track_guard.fiber_under({"summaries": low(7)}, TODAY, None))
        assert track_guard.fiber_target_from_principles([
            (None, {"id": "dash", "targets": {}}),
            (None, {"id": "carb", "targets": {"fiber_g_min": 30}})]) == (30.0, "carb")

    def test_training_spike(self):
        self.assertIsNone(track_guard.training_spike(
            {"training": {"load_7d": 130, "load_prev_7d": 100}}, TODAY))
        found = track_guard.training_spike(
            {"training": {"load_7d": 130.01, "load_prev_7d": 100}}, TODAY)
        assert found and found.severity == 2 and found.evidence["ratio"] == 1.3
        self.assertIsNone(track_guard.training_spike(
            {"training": {"load_7d": 130, "load_prev_7d": None}}, TODAY))
        # The first session after a rest week is not a spike.
        self.assertIsNone(track_guard.training_spike(
            {"training": {"load_7d": 80, "load_prev_7d": 0}}, TODAY))

    def test_training_gap(self):
        fire = {"training": {"days_since_last": 6, "planned_frequency": 3}}
        self.assertIsNone(track_guard.training_gap(
            {"training": {"days_since_last": 5, "planned_frequency": 3}}, TODAY))
        found = track_guard.training_gap(fire, TODAY)
        assert found and found.severity == 1 and found.evidence["threshold_days"] == 6
        plan = {"workout_plan": [
            {"date": TODAY.isoformat(), "status": "planned"},
            {"date": (TODAY + timedelta(days=2)).isoformat(), "status": "planned"},
            {"date": (TODAY + timedelta(days=1)).isoformat(), "status": "done"}]}
        assert track_guard.training_gap({**plan, "training": {"days_since_last": 4}}, TODAY)
        self.assertIsNone(track_guard.training_gap({**plan, "training": {"days_since_last": 3}}, TODAY))

    def test_sleep_debt(self):
        def nights(scores, **extra):
            return [{"date": (TODAY - timedelta(days=i)).isoformat(), "sleep_score": s,
                     "sleep_score_source": "measured", **extra} for i, s in enumerate(scores)]
        self.assertIsNone(track_guard.sleep_debt({"wellness": nights([59, 59, 60, 80, 80])}, TODAY))
        found = track_guard.sleep_debt({"wellness": nights([59, 59, 59, 80, 80])}, TODAY)
        assert found and found.severity == 2 and found.evidence["low_nights"] == 3
        estimated = nights([50, 50, 50, 80, 80]); [r.update(sleep_score_source="estimated") for r in estimated]
        self.assertIsNone(track_guard.sleep_debt({"wellness": estimated}, TODAY))
        mixed = nights([59, 59, 59, 80, 80]);
        for i, r in enumerate(mixed):
            r["sleep_source"] = "garmin" if i != 1 else "pebble"
        assert track_guard.sleep_debt({"wellness": mixed}, TODAY) is None  # not same watch

    def test_bp_raised(self):
        def bp(values):
            return {"bp": [{"date": TODAY.isoformat(),
                            "readings": [{"sys": s, "dia": d} for s, d in values]}]}
        self.assertIsNone(track_guard.bp_raised(bp([(150, 95), (150, 95)]), TODAY))
        self.assertIsNone(track_guard.bp_raised(bp([(134, 84), (134, 84), (134, 84)]), TODAY))
        found = track_guard.bp_raised(bp([(135, 85), (135, 85), (135, 85)]), TODAY)
        assert found and found.severity == 3 and found.evidence["readings_count"] == 3
        assert found.evidence["band"] == "raised" and found.evidence["book_doctor"] is False
        high = track_guard.bp_raised(bp([(180, 110), (180, 110), (160, 100)]), TODAY)
        assert high.evidence["book_doctor"] is True and high.evidence["doctor_today"] is True

    def test_experiment_due(self):
        self.assertIsNone(track_guard.experiment_due({"experiments": [
            {"id": 1, "review_on": TODAY.isoformat(), "status": "worked"}]}, TODAY))
        self.assertIsNone(track_guard.experiment_due({"experiments": [
            {"id": 1, "review_on": (TODAY + timedelta(days=1)).isoformat()}]}, TODAY))
        found = track_guard.experiment_due({"experiments": [
            {"id": 1, "review_on": TODAY.isoformat(), "hypothesis": "Evening walk"},
            {"id": 2, "review_on": (TODAY - timedelta(days=2)).isoformat()}]}, TODAY)
        assert found and found.severity == 1 and found.evidence["count"] == 2
        assert found.evidence["oldest_review_on"] == (TODAY - timedelta(days=2)).isoformat()

    def test_goal_at_risk(self):
        start_on = TODAY - timedelta(days=50)
        goal = {"id": 1, "title": "Lose", "metric": "custom", "status": "active",
                "start_value": 0, "target_value": 115, "current_value": 50,
                "start_on": start_on.isoformat(),
                "target_on": (start_on + timedelta(days=100)).isoformat()}
        self.assertIsNone(track_guard.goal_at_risk({}, TODAY, [goal]))  # exactly 15% late: not >
        fire = {**goal, "target_value": 116}
        found = track_guard.goal_at_risk({}, TODAY, [fire])
        assert found and found.severity == 2 and found.evidence["overrun_pct"] == 16.0
        self.assertIsNone(track_guard.goal_at_risk({}, TODAY, [{**fire, "status": "met"}]))
        stalled = track_guard.goal_at_risk({}, TODAY, [{**goal, "current_value": 0}])
        assert stalled and stalled.evidence["projected_on"] is None

    def test_ed_suppression_selection_cooldown_and_goals_progress(self):
        blocks = {"training": {"days_since_last": 6, "planned_frequency": 3},
                  "summaries": _days(7, protein_g=50)}
        ed = [SimpleNamespace(deleted_at=None, kind="condition", title="Anorexia", detail="")]
        ids = {f.id for f in track_guard.evaluate(blocks, TODAY, facts=ed)}
        assert ids == {"protein_under", "training_gap"}
        assert "logging_gap" in {f.id for f in track_guard.evaluate({"summaries": []}, TODAY)}
        assert track_guard.evaluate({"summaries": []}, TODAY, facts=ed) == []
        trend = {"profile": {"target_rate_kg_wk": 1.0},
                 "summaries": [{"date": (TODAY - timedelta(days=1)).isoformat(), "kcal_in": 1800}], "weight": [
                     {"date": (TODAY - timedelta(days=d)).isoformat(), "avg_7d": v}
                     for d, v in ((0, 70.0), (7, 70.2), (14, 70.4), (21, 70.6))]}
        assert [f.id for f in track_guard.evaluate(trend, TODAY)] == ["trend_off_target"]
        assert track_guard.evaluate(trend, TODAY, facts=ed) == []
        spike = {"summaries": [], "training": {"load_7d": 200, "load_prev_7d": 100},
                 "bp": [{"date": TODAY.isoformat(), "systolic": 150, "diastolic": 95},
                        {"date": TODAY.isoformat(), "systolic": 150, "diastolic": 95},
                        {"date": TODAY.isoformat(), "systolic": 150, "diastolic": 95}]}
        findings = track_guard.evaluate(spike, TODAY)
        assert [f.severity for f in findings] == [3, 2, 2]
        assert [f.id for f in track_guard.select_findings(findings)] == [
            "bp_raised", "logging_gap"]
        only = [track_guard.Finding("logging_gap", 2, {})]
        assert track_guard.apply_cooldown(only, {"logging_gap": TODAY - timedelta(days=2)}, TODAY) == []
        kept = track_guard.apply_cooldown(only, {"logging_gap": TODAY - timedelta(days=3)}, TODAY)
        assert len(kept) == 1 and track_guard.record_fired({"x": "2026-12-01"}, only, TODAY) == {
            "x": "2026-12-01", "logging_gap": TODAY.isoformat()}
        goal = {"title": "Reach 62", "metric": "weight_kg", "start_value": 68,
                "target_value": 62, "start_on": "2026-12-01", "target_on": "2027-03-01",
                "status": "active", "version": 1}
        entries = track_guard.goal_entries([goal], {"weight": [{"date": TODAY.isoformat(),
                                                                "weight_kg": 65}]}, TODAY)
        assert entries[0]["current_value"] == 65.0 and entries[0]["progress_pct"] == 50.0
        assert entries[0]["projected_on"] == "2027-01-10"


if __name__ == "__main__":
    unittest.main()
