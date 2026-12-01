import unittest

from app.services.risk import assess_login_risk, required_face_matches


class LoginRiskTests(unittest.TestCase):
    def test_normal_login_is_low_and_allows_one_face_match(self):
        result = assess_login_risk(0, False, 0)
        self.assertEqual((result["score"], result["level"], result["action"]),
                         (0, "low", "allow_to_face_verification"))
        self.assertEqual(required_face_matches(result["level"]), 1)

    def test_new_ip_alone_requires_an_extra_face_but_does_not_lock(self):
        result = assess_login_risk(0, True, 0)
        self.assertEqual((result["score"], result["level"]), (25, "medium"))
        self.assertEqual(result["lockout_minutes"], 0)
        self.assertEqual(required_face_matches(result["level"]), 2)

    def test_repeated_failures_escalate_to_temporary_high_or_critical_lockout(self):
        high = assess_login_risk(5, False, 0)
        critical = assess_login_risk(5, True, 10)
        self.assertEqual((high["level"], high["action"], high["lockout_minutes"]),
                         ("high", "deny_and_temporarily_lock", 15))
        self.assertEqual((critical["level"], critical["lockout_minutes"]), ("critical", 30))
        self.assertEqual(required_face_matches(high["level"]), 0)

    def test_ip_volume_is_bounded_and_can_raise_medium_without_single_signal_lockout(self):
        result = assess_login_risk(0, False, 20)
        self.assertEqual(result["score"], 25)
        self.assertEqual(result["level"], "medium")
        self.assertEqual(result["lockout_minutes"], 0)

    def test_trusted_location_change_only_applies_when_true(self):
        baseline = assess_login_risk(0, False, 0)
        self.assertEqual(assess_login_risk(0, False, 0, None), baseline)
        self.assertEqual(assess_login_risk(0, False, 0, False), baseline)
        changed = assess_login_risk(0, False, 0, True)
        self.assertEqual((changed["score"], changed["level"]), (25, "medium"))
        self.assertIn("trusted_location_changed", changed["reasons"])

    def test_combined_signals_escalate_beyond_any_single_signal(self):
        result = assess_login_risk(3, True, 12, True)
        self.assertEqual(result["level"], "critical")
        self.assertEqual(result["lockout_minutes"], 30)


if __name__ == "__main__":
    unittest.main()
