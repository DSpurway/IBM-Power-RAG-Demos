"""Tests for rpq_service. Run: python -m unittest test_rpq_service -v"""
import unittest

import rpq_service as rpq

# Result cards as the scraper returns them (text from IBM Documentation, 2026-12-14)
CARD_8A2966 = {
    'title': '8A2966 - 1x 32 DDR5 DIMM on S1112',
    'url': 'https://www.ibm.com/docs/en/announcements/8a2966-1x-32-ddr-ddim-s1112',
    'last_updated': '2026-12-04',
    'summary': 'RPQ Number: 8A2966 Created: 12/04/2026 Revised: 12/04/2026 RPQ/PRPQ Machine Type and Model '
               'Market AP, Canada, EMEA, Japan, LA, US Machine 9242-21B,9242-21T Lead time 1 Ordering I-listed '
               'Detailed description This I-Listed RPQ allows an 1x32GB DDR5 memory DIMM (MFI BoM, Include a DUMMY DIMM feature...',
}
CARD_8A2965 = {
    'title': '8A2965 - S1112 rack model w/EAPE adpt',
    'url': 'https://www.ibm.com/docs/en/announcements/8a2965-s1112-rack-model-weape-adpt',
    'summary': 'RPQ Number: 8A2965 Created: 09/29/2026 Revised: 10/13/2026 RPQ/PRPQ Machine Type and Model '
               'Market AP, Canada, EMEA, Japan, LA, US Machine 9242-21B Lead time 1 Ordering I-listed Detailed description ...',
}
CARD_WITHDRAWN = {
    'title': '8A2393 - Shipping Rack RPQ',
    'url': 'https://www.ibm.com/docs/en/announcements/8a2393-shipping-rack-rpq',
    'summary': 'RPQ Number: 8A2393 Created: 12/13/2016 Revised: 02/18/2025 Withdrawal 02/18/2025 RPQ/PRPQ Machine Type '
               'and Model Market US Machine type model 9080-M9S,9080-MHE,9080-MME Lead time 1 Ordering I-Listed Detailed ...',
}
# Variants seen in live results on 2026-12-14
CARD_9Q = {
    'title': '9Q9400 - Mem Cap Reset P9-P11 MR Gen',
    'url': 'https://www.ibm.com/docs/en/announcements/9q9400-mem-cap-reset-p9-p11-mr-gen-2026-08-18',
    'summary': 'RPQ Number: 9Q9400 Created: 08/18/2026 Revised: 08/18/2026 RPQ /PRPQ Machine Type and Model Market AP, '
               'Canada, EMEA, Japan, LA, US Machine 9043-MRU Lead time 0 Ordering I-listed Detailed description ...',
}
CARD_COLON_WITHDRAWAL = {
    'title': '8A2139 - PS701 for zBX-Clients',
    'url': 'https://www.ibm.com/docs/en/announcements/8a2139-ps701-zbx-clients',
    'summary': 'RPQ Number: 8A2139 Created: 12/17/2013 Revised: 03/03/2026 Withdrawal: 03/03/2026 RPQ /PRPQ Machine Type '
               'and Model Market EMEA, LA, AP, Canada, US Machine type model 8406-71Y Lead time 0 Ordering I-listed Detailed ...',
}
CARD_SPACED_LISTED = {
    'title': '8A2909 - PVS ToolKit E1180 Datacenter',
    'url': 'https://www.ibm.com/docs/en/announcements/8a2909-pvs-toolkit-e1180-datacenter',
    'summary': 'RPQ Number: 8A2909 Created: 07/08/2025 Revised: 07/15/2025 RPQ /PRPQ Machine Type and Model Market AP, '
               'Canada, EMEA, Japan, LA, US Machine 9080-HEU, 9080-HEX Lead time 1 Ordering I- listed Detailed description ...',
}
CARD_BODY_SNIPPET = {   # IBM sometimes shows body text instead of the header fields
    'title': '8A2970 - Bracket for EM6W 4U',
    'url': 'https://www.ibm.com/docs/en/announcements/8a2970-bracket-em6w-4u',
    'summary': 'Prior to submitting the order, it must be manually modified as follows: - Add RPQ 8A2970 to match the quantity ...',
}
CARD_NOT_RPQ = {
    'title': 'IBM Power S1112 (9825-22A) hardware announcement',
    'url': 'https://www.ibm.com/docs/en/announcements/x',
    'summary': 'IBM Power S1112 offers new Power11 servers with ...',
}


def fake_fetch(results, total=1295):
    return lambda term: {'success': True, 'results': results, 'total': total}


class DetectionTest(unittest.TestCase):
    def test_rpq_word_or_number(self):
        for q in ('rpq 8A2966', 'Is there an RPQ for a DIMM on S1112?', 'what is a PRPQ',
                  'request for price quotation for E1180', '8a2966', 'RPQs for the E1180'):
            self.assertTrue(rpq.is_rpq_query(q), q)

    def test_other_questions_are_not_rpq(self):
        for q in ('What is feature code #6669 on the E1180?', 'When was the S1022 withdrawn?',
                  'rPerf of the S1024', 'How much memory does the E1180 take for 9080-HEU', 'Which adapters fit the S1112'):
            self.assertFalse(rpq.is_rpq_query(q), q)


class SearchTermTest(unittest.TestCase):
    def test_number_wins(self):
        self.assertEqual(rpq.search_term('rpq 8a2966'), '8A2966')
        self.assertEqual(rpq.search_term('Tell me about RPQ 8A2966 for the S1112'), '8A2966')

    def test_words_and_server(self):
        self.assertEqual(rpq.search_term('Is there an RPQ for a DIMM on the S1112?'), 'RPQ DIMM S1112')
        self.assertEqual(rpq.search_term('RPQ 32GB DIMM S1112'), 'RPQ 32GB DIMM S1112')

    def test_nothing_to_search_for(self):
        self.assertEqual(rpq.search_term('what is an RPQ?'), '')
        self.assertEqual(rpq.search_term('RPQ'), '')

    def test_link_is_encoded(self):
        self.assertEqual(rpq.search_link('RPQ DIMM S1112'),
                         'https://www.ibm.com/docs/en/search/RPQ%20DIMM%20S1112?type=announcement')


class ParseCardTest(unittest.TestCase):
    def test_fields(self):
        r = rpq.parse_card(CARD_8A2966)
        self.assertEqual(r['number'], '8A2966')
        self.assertEqual(r['title'], '1x 32 DDR5 DIMM on S1112')
        self.assertEqual(r['machines'], ['9242-21B', '9242-21T'])
        self.assertEqual((r['revised'], r['lead_time'], r['ordering']), ('12/04/2026', '1', 'I-listed'))
        self.assertIsNone(r['withdrawn'])

    def test_withdrawn_and_machine_type_model_wording(self):
        r = rpq.parse_card(CARD_WITHDRAWN)
        self.assertEqual(r['withdrawn'], '02/18/2025')
        self.assertEqual(r['machines'], ['9080-M9S', '9080-MHE', '9080-MME'])
        self.assertEqual(r['ordering'], 'I-Listed')

    def test_other_number_prefixes(self):
        r = rpq.parse_card(CARD_9Q)
        self.assertEqual((r['number'], r['title'], r['machines']), ('9Q9400', 'Mem Cap Reset P9-P11 MR Gen', ['9043-MRU']))

    def test_withdrawal_with_colon(self):
        self.assertEqual(rpq.parse_card(CARD_COLON_WITHDRAWAL)['withdrawn'], '03/03/2026')

    def test_ordering_with_space(self):
        r = rpq.parse_card(CARD_SPACED_LISTED)
        self.assertEqual((r['ordering'], r['machines']), ('I-listed', ['9080-HEU', '9080-HEX']))

    def test_card_without_header_fields_still_listed(self):
        r = rpq.parse_card(CARD_BODY_SNIPPET)
        self.assertEqual((r['number'], r['title']), ('8A2970', 'Bracket for EM6W 4U'))
        self.assertEqual(r['machines'], [])
        self.assertIn('[8A2970]', rpq._line(r))

    def test_question_number_pattern_ignores_quarters(self):
        self.assertFalse(rpq.is_rpq_query('Is 4Q2026 a good time to order an S1022?'))
        self.assertTrue(rpq.is_rpq_query('9Q9400'))

    def test_non_rpq_is_none(self):
        self.assertIsNone(rpq.parse_card(CARD_NOT_RPQ))

    def test_rpq_number_only_in_snippet(self):
        r = rpq.parse_card({'title': 'Shipping rack', 'summary': 'RPQ Number: 8B1234 Created: 01/01/2020'})
        self.assertEqual(r['number'], '8B1234')

    def test_searched_number_is_listed_first(self):
        found = rpq.rpqs_from_cards([CARD_NOT_RPQ, CARD_8A2965, CARD_8A2966], '8a2966')
        self.assertEqual([r['number'] for r in found], ['8A2966', '8A2965'])


class HandleQueryTest(unittest.TestCase):
    def test_answer_lists_rpqs_with_links_and_caveat(self):
        res = rpq.handle_query('RPQ DIMM S1112', fetch=fake_fetch([CARD_8A2966, CARD_NOT_RPQ, CARD_8A2965]))
        self.assertTrue(res['success'])
        self.assertEqual(res['query_type'], 'rpq_lookup')
        self.assertEqual(res['rpq_count'], 2)
        text = res['content']
        self.assertIn('[8A2966](https://www.ibm.com/docs/en/announcements/8a2966-1x-32-ddr-ddim-s1112)', text)
        self.assertIn('machines 9242-21B, 9242-21T', text)
        self.assertIn('1,295 announcement letters', text)
        self.assertIn('not a complete list', text)
        self.assertNotIn('hardware announcement', text)
        self.assertEqual(res['source_url'], 'https://www.ibm.com/docs/en/search/RPQ%20DIMM%20S1112?type=announcement')

    def test_withdrawn_is_flagged(self):
        res = rpq.handle_query('rpq 8A2393', fetch=fake_fetch([CARD_WITHDRAWN]))
        self.assertIn('**withdrawn 02/18/2025**', res['content'])

    def test_no_rpq_in_results(self):
        res = rpq.handle_query('RPQ widget S1112', fetch=fake_fetch([CARD_NOT_RPQ]))
        self.assertEqual(res['rpq_count'], 0)
        self.assertIn('none of the top results is an RPQ', res['content'])

    def test_scraper_failure_gives_search_link(self):
        def boom(term):
            raise RuntimeError('scraper down')
        res = rpq.handle_query('rpq 8A2966', fetch=boom)
        self.assertTrue(res['success'])
        self.assertEqual(res['processing_method'], 'rpq_search_link')
        self.assertIn('https://www.ibm.com/docs/en/search/8A2966?type=announcement', res['content'])

    def test_no_search_term_explains_rpq_without_fetching(self):
        def must_not_fetch(term):
            raise AssertionError('fetched')
        res = rpq.handle_query('RPQ', fetch=must_not_fetch)
        self.assertIn('Request for Price Quotation', res['content'])

    def test_only_shows_first_eight(self):
        cards = [{**CARD_8A2965, 'title': f'8A29{i:02d} - option {i}', 'url': f'https://x/{i}',
                  'summary': CARD_8A2965['summary'].replace('8A2965', f'8A29{i:02d}')} for i in range(12)]
        res = rpq.handle_query('RPQ option', fetch=fake_fetch(cards))
        self.assertEqual(res['content'].count('- **['), 8)
        self.assertIn('and 4 more', res['content'])


if __name__ == '__main__':
    unittest.main()
