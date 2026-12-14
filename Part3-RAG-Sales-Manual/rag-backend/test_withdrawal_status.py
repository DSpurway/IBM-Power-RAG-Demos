"""Tests for withdrawal_status and its use in the feature services. Run: python -m unittest test_withdrawal_status -v"""
import unittest
from datetime import date

from withdrawal_status import (parse_withdrawal_date, withdrawal_state, AVAILABLE, ANNOUNCED, WITHDRAWN)
from physical_feature_service import PhysicalFeature, PhysicalFeatureService
from activation_feature_service import ActivationFeature, ActivationFeatureService

TODAY = date(2026, 12, 10)

EFP4 = """(#EFP4) 44-core (4x11) Typical 3.58 to 3.9 GHz (max) POWER9 Processor with 5U system node drawer
(No longer available as of {when})

Forty-four core Typical 3.58 to 3.9 GHz (max) POWER9 processor planar containing four eleven-core processor SCMs.
"""


class ParseTest(unittest.TestCase):
    def test_full_and_abbreviated_month(self):
        self.assertEqual(parse_withdrawal_date("January 12, 2024"), date(2024, 1, 12))
        self.assertEqual(parse_withdrawal_date("Jan 12, 2024"), date(2024, 1, 12))
        self.assertEqual(parse_withdrawal_date("Sep. 1, 2026"), date(2026, 9, 1))

    def test_unreadable_is_none(self):
        self.assertIsNone(parse_withdrawal_date("12/01/2024"))
        self.assertIsNone(parse_withdrawal_date(None))


class StateTest(unittest.TestCase):
    def test_no_date_is_available(self):
        self.assertEqual(withdrawal_state(None, TODAY), AVAILABLE)

    def test_past_date_is_withdrawn(self):
        self.assertEqual(withdrawal_state("January 12, 2024", TODAY), WITHDRAWN)

    def test_future_date_is_announced(self):
        self.assertEqual(withdrawal_state("March 31, 2027", TODAY), ANNOUNCED)

    def test_the_day_itself_is_withdrawn(self):
        self.assertEqual(withdrawal_state("December 10, 2026", TODAY), WITHDRAWN)
        self.assertEqual(withdrawal_state("December 11, 2026", TODAY), ANNOUNCED)

    def test_unreadable_date_is_withdrawn(self):
        self.assertEqual(withdrawal_state("sometime soon", TODAY), WITHDRAWN)


class FeatureTest(unittest.TestCase):
    def check(self, cls, **extra):
        past = cls("EFP4", "d", discontinued_date="January 12, 2024", today=TODAY, **extra)
        soon = cls("EFP4", "d", discontinued_date="March 31, 2027", today=TODAY, **extra)
        none = cls("EFP4", "d", today=TODAY, **extra)
        self.assertEqual((past.is_available, past.withdrawal_announced), (False, False))
        self.assertEqual((soon.is_available, soon.withdrawal_announced), (True, True))
        self.assertEqual((none.is_available, none.withdrawal_announced), (True, False))
        self.assertTrue(past.status.startswith('Discontinued'))
        self.assertIn('withdrawal announced', soon.status)
        self.assertEqual(none.status, 'Available')
        self.assertTrue(soon.to_dict()['withdrawal_announced'])

    def test_physical(self):
        self.check(PhysicalFeature, feature_type='processor')

    def test_activation(self):
        self.check(ActivationFeature)


class PhysicalAnswerTest(unittest.TestCase):
    def extract(self, when):
        return PhysicalFeatureService().extract_feature_from_chunk(EFP4.format(when=when))

    def test_withdrawn_processor_is_listed_as_discontinued(self):
        f = self.extract("January 12, 2024")
        self.assertEqual((f.feature_code, f.feature_type, f.is_available), ('EFP4', 'processor', False))
        answer = PhysicalFeatureService().generate_physical_feature_answer([f])
        self.assertIn("all are discontinued", answer)

    def test_future_withdrawal_is_available_with_a_note(self):
        f = self.extract("December 31, 2099")
        self.assertTrue(f.is_available and f.withdrawal_announced)
        answer = PhysicalFeatureService().generate_physical_feature_answer([f])
        self.assertNotIn("Discontinued:", answer)
        self.assertIn("Currently Available", answer)
        self.assertIn("withdrawal announced: no longer available as of December 31, 2099", answer)


class ActivationAnswerTest(unittest.TestCase):
    def test_future_withdrawal_is_available_with_a_note(self):
        f = ActivationFeature("EDAT", "(#EDAT) 1 GB Base Memory activation", discontinued_date="March 31, 2027",
                              today=TODAY)
        service = ActivationFeatureService(use_llm_descriptions=False)
        answer = service.generate_activation_answer([f])
        self.assertNotIn("Discontinued:", answer)
        self.assertIn("withdrawal announced: no longer available as of March 31, 2027", answer)
        self.assertEqual(service.format_activation_summary([f])['summary']['withdrawal_announced'], 1)


if __name__ == '__main__':
    unittest.main()
