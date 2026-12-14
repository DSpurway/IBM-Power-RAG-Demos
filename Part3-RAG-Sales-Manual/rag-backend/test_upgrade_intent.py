"""Golden questions for physical-upgrade intent, generation handling and the physical answer headline.
No network; the LLM is mocked or switched off.
Run from rag-backend/: python -m unittest test_upgrade_intent -v"""
import unittest
from datetime import date
from unittest import mock

import intent_extractor as ie
import server_mtm_mapper as sm
from physical_feature_service import PhysicalFeature, PhysicalFeatureService
from query_classifier import QueryClassifier


def llm_returns(content):
    resp = mock.Mock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {'choices': [{'message': {'content': content}}]}
    return mock.patch.object(ie.requests, 'post', return_value=resp)


class GenerationTest(unittest.TestCase):
    def test_find_generation(self):
        for q, gen in (("Can we still upgrade Power10?", 'POWER10'), ("POWER 11 servers", 'POWER11'),
                       ("anything on P9?", 'POWER9'), ("Power9 withdrawn?", 'POWER9')):
            self.assertEqual(ie.find_generation(q), gen, q)
        for q in ("S1022 memory", "the E980", "9080-HEX", "IBM Power E1080", "no generation here"):
            self.assertIsNone(ie.find_generation(q), q)

    def test_generation_of_model(self):
        cases = {'E1080': 'POWER10', 'S1022': 'POWER10', 'L1024': 'POWER10', 'E1180': 'POWER11',
                 'S1112': 'POWER11', 'L1122': 'POWER11', 'E980': 'POWER9', 'S924-G': 'POWER9',
                 'LC922': 'POWER9', 'IC922': 'POWER9', 'H922': 'POWER9', 'L922': 'POWER9'}
        for model, gen in cases.items():
            self.assertEqual(sm.generation_of(model), gen, model)
        self.assertIsNone(sm.generation_of('X12'))

    def test_every_model_in_sources_has_a_generation(self):
        self.assertTrue(sm.SERVER_MTM_MAP)
        for model in sm.SERVER_MTM_MAP:
            self.assertIsNotNone(sm.generation_of(model), model)

    def test_models_for_generation(self):
        p10 = sm.models_for_generation('POWER10')
        self.assertIn('E1080', p10)
        self.assertIn('S1022', p10)
        self.assertNotIn('E1180', p10)
        self.assertNotIn('E980', p10)
        self.assertEqual(set(sm.models_for_generation()), set(sm.SERVER_MTM_MAP))


class UpgradeIntentTest(unittest.TestCase):
    """Deterministic routing (LLM off)."""

    def setUp(self):
        self.c = QueryClassifier(use_watson=False)
        patch = mock.patch.object(ie, 'LLM_BASE_URL', '')
        patch.start()
        self.addCleanup(patch.stop)

    def intent(self, q):
        i = self.c.get_query_intent(q)
        return i['query_type'], i['server_model'], i['upgrade_kind'], i['generation']

    def test_clear_physical_wording_names_the_kind(self):
        for q in ("Can we still physically upgrade the E980?",
                  "Have MES upgrades for the E980 been withdrawn?",
                  "Can I still order a new CEC for the E980?",
                  "Can we still add more cores to the E980?",
                  "Is extra memory still available for the E980?",
                  "Can we still expand the memory on the E980?"):
            self.assertEqual(self.intent(q), ('physical_feature_lookup', 'E980', 'physical', None), q)

    def test_generation_without_server(self):
        self.assertEqual(self.intent("Can we still physically upgrade Power10?"),
                         ('physical_feature_lookup', None, 'physical', 'POWER10'))

    def test_plain_upgrade_must_be_asked(self):
        self.assertEqual(self.intent("Can we still upgrade the E980?"),
                         ('physical_feature_lookup', 'E980', None, None))
        self.assertEqual(self.intent("Can we still upgrade Power10?"),
                         ('physical_feature_lookup', None, None, 'POWER10'))

    def test_upgrade_questions_that_are_not_about_new_hardware(self):
        for q, expected in (
                ("What PCIe adapters can I order for the S1022?", 'rag'),
                ("Which AIX level do I need to upgrade the S1022?", 'rag'),
                ("Is there an upgrade path from the S922 to the S1022?", 'rag'),
                ("What is the maximum memory of the E980?", 'rag'),
                ("How many cores does the E980 support?", 'rag'),
                ("What processor activation features does the S1022 have?", 'activation_lookup'),
                ("Have processor activations for the E980 been withdrawn?", 'activation_lookup'),
                ("When is the E980 withdrawn?", 'table_lookup')):
            self.assertEqual(self.intent(q)[0], expected, q)

    def test_physical_wording_beats_lifecycle_wording(self):
        # "withdrawn" is a lifecycle word, but the question is about the processor / memory features
        self.assertEqual(self.intent("When were E980 processor upgrades withdrawn? Can I add more cores?")[0],
                         'physical_feature_lookup')


class UpgradeIntentLlmTest(unittest.TestCase):
    def setUp(self):
        self.c = QueryClassifier(use_watson=False)

    def intent(self, q, reply):
        with mock.patch.object(ie, 'LLM_BASE_URL', 'http://x'), llm_returns(reply):
            return self.c.get_query_intent(q)

    def test_llm_finds_generation_and_leaves_kind_to_be_asked(self):
        i = self.intent("Can I still get more oomph for the newest Power machines?",
                        '{"server_model": null, "query_type": "physical_feature_lookup", '
                        '"upgrade_kind": null, "generation": "POWER11"}')
        self.assertEqual((i['query_type'], i['server_model'], i['upgrade_kind'], i['generation']),
                         ('physical_feature_lookup', None, None, 'POWER11'))

    def test_llm_kind_routes_the_question(self):
        for kind, expected in (('physical', 'physical_feature_lookup'), ('activation', 'activation_lookup'),
                               ('adapters', 'rag')):
            i = self.intent("Can I add capacity to the E1080?",
                            '{"server_model": "E1080", "query_type": "physical_feature_lookup", '
                            f'"upgrade_kind": "{kind}"}}')
            self.assertEqual(i['query_type'], expected, kind)

    def test_invented_values_are_dropped(self):
        r = ie.validate_llm_result({'upgrade_kind': 'teleport', 'generation': 'POWER99'})
        self.assertIsNone(r['upgrade_kind'])
        self.assertIsNone(r['generation'])
        r = ie.validate_llm_result({'upgrade_kind': 'physical', 'generation': 'Power 10'})
        self.assertEqual((r['upgrade_kind'], r['generation']), ('physical', 'POWER10'))

    def test_a_named_server_wins_over_the_llm_generation(self):
        i = self.intent("Can we still upgrade the E1080?",
                        '{"server_model": "E1080", "query_type": "physical_feature_lookup", "generation": "POWER10"}')
        self.assertEqual((i['server_model'], i['generation']), ('E1080', None))

    def test_user_choices_map_to_handlers(self):
        self.assertEqual(self.c.UPGRADE_KIND_ROUTES,
                         {'physical': 'physical_feature_lookup', 'activation': 'activation_lookup', 'adapters': 'rag'})


def feature(code, ftype, withdrawn_on=None, today=date(2026, 12, 14)):
    return PhysicalFeature(code, f'{code} desc', ftype, withdrawn_on, today=today)


class PhysicalAnswerTest(unittest.TestCase):
    def setUp(self):
        self.svc = PhysicalFeatureService()

    def test_real_processor_and_memory_descriptions_are_recognised(self):
        # Descriptions copied from the E980 / E1080 indexes on the LPAR
        cases = {
            '(#EFP0) 24-core (4x6) Typical 3.58 to 3.9 GHz (max) POWER9 Processor with 5U system node drawer': 'processor',
            '(#EDP4) 60-core (4x15) 3.55 to 4.00 GHz (max) Power10 Processor with 5U system node drawer': 'processor',
            '(#EHC9) Solution Edition for Healthcare 3.7 GHZ, 60-core Processor (CEC)': 'processor',
            '(#EHC6) Solution Edition for Healthcare typical 3.7 to 3.9 GHz, 40-core Processor with 5U system node drawer': 'processor',
            '(#EMFM) 128 GB (4x32GB) DDR5 Memory DDIMM': 'memory',
            '(#EM8K) 128GB (4X32GB) CDIMMs, 1600 MHz, 4GBIT DDR3 DRAM': 'memory',
            '(#EMC4) 1 TB (4x256GB) DDIMMs, 2933 MHz, 16GBIT DDR4 Memory': 'memory',
            '(#EDPB) 1 core Processor Activation for #EDP2': 'other',
            '(#EFB1) CBU for Power Enterprise Systems Typical 3.9 to 4.0 GHz (max), 32-core POWER9 processor': 'other',
            '(#EPKY) Proc CoD Utility Billing, 100 Proc-mins. for #EFP4/EFP8, AIX/Linux': 'other',
            '(#ED2Z) Single 5250 Enterprise Enablement': 'other',
            '(#9440) New AIX License Core Counter': 'other',
            '(#EPVV) PowerVM - Enterprise Edition': 'other',
            '(#EJ37) PCIe3 Crypto Coprocessor BSC-Gen3 4769': 'other',
            '(#EDFP) Flexible service processor': 'other',
            '(#EC5J) Mainstream 800 GB SSD NVMe U.2 module': 'other',
            '(#EPE0) Static to Mobile Processor Auto Conversion': 'other',
        }
        for text, expected in cases.items():
            self.assertEqual(self.svc.classify_description(text), expected, text)


    def test_component_filter(self):
        f = self.svc.component_filter
        self.assertEqual(f("Can we still add more cores to the E980?"), 'processor')
        self.assertEqual(f("Is extra memory still available?"), 'memory')
        self.assertIsNone(f("Can we still add processors or memory?"))
        self.assertIsNone(f("Can we still physically upgrade the E980?"))

    def test_headline_all_withdrawn(self):
        feats = [feature('EFP0', 'processor', 'January 12, 2024'),
                 feature('EFP1', 'processor', 'March 5, 2024')]
        text = self.svc.headline(feats, 'E980')
        self.assertIn('Physical upgrades for the IBM Power E980', text)
        self.assertIn('Processors:</strong> can no longer be ordered', text)
        self.assertIn('All 2 feature(s) are withdrawn (latest withdrawal: March 5, 2024)', text)

    def test_headline_some_available_and_one_announced(self):
        feats = [feature('EM01', 'memory', 'January 12, 2024'),
                 feature('EM02', 'memory'),
                 feature('EM03', 'memory', 'March 31, 2027')]
        text = self.svc.headline(feats, 'E1080')
        self.assertIn('Memory:</strong> 2 of 3 feature(s) can still be ordered', text)
        self.assertIn('1 with a withdrawal announced (earliest: March 31, 2027)', text)

    def test_answer_starts_with_the_headline(self):
        feats = [feature('EFP0', 'processor', 'January 12, 2024')]
        answer = self.svc.generate_physical_feature_answer(feats, 'q', 'E980')
        self.assertTrue(answer.startswith('<strong>Physical upgrades for the IBM Power E980:</strong>'))
        self.assertEqual(self.svc.headline([], 'E980'), '')


if __name__ == '__main__':
    unittest.main()
