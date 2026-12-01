import unittest

from software_licence_service import is_licence_move_query, lookup_move


class LicenceMoveQueryTest(unittest.TestCase):
    def test_move_questions(self):
        for q in ("Can you move PowerHA between servers in an enterprise?",
                  "Can I transfer AIX to another server?",
                  "Is IBM i licence movable to a different LPAR?",
                  "Can we relocate 5765-H37 to another machine"):
            self.assertTrue(is_licence_move_query(q), q)

    def test_other_questions(self):
        for q in ("When is IBM i 7.4 withdrawn from marketing?",
                  "What is the life cycle of 5770-SS1?",
                  "What are the features of PowerHA 7.2?"):
            self.assertFalse(is_licence_move_query(q), q)


class LicenceLookupTest(unittest.TestCase):
    def test_powerha_is_movable_within_enterprise(self):
        res = lookup_move('5765-H37')
        self.assertTrue(res['success'])
        self.assertEqual(res['transfer_class'], 'movable_within_enterprise')
        self.assertIn('Yes, within your Enterprise', res['answer'])
        self.assertIn("another machine within Licensee's Enterprise", res['answer'])
        self.assertEqual(res['licence_id'], 'L-KWJB-XKEU5M')
        self.assertIn('L-KWJB-XKEU5M', res['source_url'])

    def test_sharing_pid_uses_same_licence(self):
        self.assertEqual(lookup_move('5765-H44')['licence_id'], lookup_move('5765-H37')['licence_id'])

    def test_no_clause_falls_back_to_standard_terms(self):
        res = lookup_move('5639-SPY')
        self.assertEqual(res['transfer_class'], 'no_clause')
        self.assertIn('Z126-6556', res['answer'])
        self.assertIn('Enterprise only', res['answer'])

    def test_duration_sku_uses_base_licence(self):
        self.assertTrue(lookup_move('5771-SPY')['success'])

    def test_unknown_pid(self):
        self.assertFalse(lookup_move('0000-XXX')['success'])


if __name__ == '__main__':
    unittest.main()
