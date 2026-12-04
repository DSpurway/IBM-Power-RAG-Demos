"""Tests for power_performance_service. Run: python -m unittest test_power_performance_service -v

These run against the generated power_performance.json (workbook v11.2).
"""
import unittest

import power_performance_service as pps


class FindConfigsTest(unittest.TestCase):
    def test_by_model_name_and_sources_style_names(self):
        for ref in ('S924', 'IBM Power System S924-G', 's924'):
            configs, _ = pps.find_configs(ref)
            self.assertTrue(configs, ref)
            self.assertEqual({c['mtm'] for c in configs}, {'9009-42G'}, ref)

    def test_by_mtm(self):
        configs, note = pps.find_configs('9105-42A')
        self.assertEqual({c['nickname'] for c in configs}, {'S1024'})
        self.assertIsNone(note)

    def test_a_models_use_the_g_rows_the_workbook_says_are_identical(self):
        configs, note = pps.find_configs('9009-42A')
        self.assertEqual({c['mtm'] for c in configs}, {'9009-42G'})
        self.assertIn('9009-42G', note)

    def test_s914_a_is_not_aliased_because_the_g_model_has_new_figures(self):
        configs, _ = pps.find_configs('9009-41A')
        self.assertEqual(configs, [])

    def test_l1024_is_under_its_own_mtm_not_the_s1024s(self):
        s1024, _ = pps.find_configs('9105-42A')
        l1024, _ = pps.find_configs('L1024')
        self.assertEqual({c['mtm'] for c in l1024}, {'9786-42H'})
        self.assertNotIn('L1024', {c['nickname'] for c in s1024})

    def test_unknown_server(self):
        self.assertEqual(pps.find_configs('S9999')[0], [])

    def test_s1112_comes_from_facts_and_features(self):
        configs, _ = pps.find_configs('S1112')
        self.assertEqual({c['mtm'] for c in configs}, {'9242-21B', '9242-21T'})
        self.assertEqual({(c['mtm'], c['cores'], c['rperf']) for c in configs},
                         {('9242-21B', 4, 148.8), ('9242-21B', 10, 298.7), ('9242-21T', 4, 148.8)})


class CompareTest(unittest.TestCase):
    def test_rperf_ratio(self):
        r = pps.compare('S924', 'S1124', 'rperf', old_cores=24, new_cores=48)
        self.assertTrue(r['success'])
        self.assertAlmostEqual(r['ratio'], 1529.0 / 583.1, places=6)
        self.assertAlmostEqual(r['per_core_ratio'], (1529.0 / 48) / (583.1 / 24), places=6)
        self.assertIn('2.62x', r['answer'])
        self.assertIn('best efforts', r['answer'])

    def test_older_generation_to_newer(self):
        r = pps.compare('E880C', 'E1180', 'rperf', old_cores=48, new_cores=48)
        self.assertTrue(r['success'])
        self.assertGreater(r['ratio'], 1.5)

    def test_slower_target_is_stated_plainly(self):
        r = pps.compare('E1180', 'S924', 'rperf', old_cores=48, new_cores=8)
        self.assertTrue(r['success'])
        self.assertLess(r['ratio'], 1)
        self.assertIn('only', r['answer'])

    def test_cpw_whole_server_figures(self):
        r = pps.compare('S924', 'S1124', 'cpw', old_cores=24, new_cores=32)
        self.assertTrue(r['success'])
        self.assertAlmostEqual(r['ratio'], 823000 / 370700, places=6)
        self.assertFalse(r['estimated'])

    def test_server_that_cannot_run_ibm_i_has_no_cpw(self):
        r = pps.compare('S924', 'E1050', 'cpw', old_cores=24)
        self.assertFalse(r['success'])
        self.assertIn("can't run IBM i", r['answer'])

    def test_partition_limited_cpw_is_estimated_from_the_per_partition_figure(self):
        # S1022 publishes 106,300 CPW at 12, 24 and 32 cores: one IBM i partition is limited to 4 cores,
        # and a 24-core server hosts 6 of them.
        r = pps.compare('S924', 'S1022', 'cpw', old_cores=24, new_cores=24)
        self.assertTrue(r['success'])
        self.assertTrue(r['estimated'])
        self.assertAlmostEqual(r['ratio'], (106300 * 6) / 370700, places=6)
        self.assertIn('6 partitions x 106,300', r['answer'])

    def test_a_single_partition_that_is_too_small_is_called_out(self):
        r = pps.compare('S924', 'S1022', 'cpw', old_cores=24, new_cores=24)
        self.assertIn('would have to be split', r['answer'])
        ok = pps.compare('S1022', 'S1124', 'cpw', old_cores=24, new_cores=32)
        self.assertNotIn('would have to be split', ok['answer'])

    def test_a_server_whose_partition_is_as_big_as_the_server_is_not_estimated(self):
        r = pps.compare('S924', 'S1122', 'cpw', old_cores=8, new_cores=8)    # "LPAR size = 8 cores" on 8 cores
        self.assertTrue(r['success'])
        self.assertFalse(r['estimated'])

    def test_s1014_8_core_is_a_whole_server_figure(self):
        # the workbook's "LPAR size = 4 cores" comment on this row is wrong (4-core S1014 is 106,300)
        r = pps.compare('S924', 'S1014', 'cpw', old_cores=8, new_cores=8)
        self.assertTrue(r['success'])
        self.assertFalse(r['estimated'])
        self.assertAlmostEqual(r['new']['cpw'], 205300)

    def test_s1112_four_core_is_the_same_rack_or_tower(self):
        r = pps.compare('S924', 'S1112', 'cpw', old_cores=8, new_cores=4)
        self.assertTrue(r['success'])
        self.assertAlmostEqual(r['ratio'], 117300 / 145500, places=6)
        self.assertIn('also sold as', r['answer'])

    def test_unknown_metric(self):
        self.assertFalse(pps.compare('S924', 'S1124', 'speed')['success'])

    def test_unknown_server_is_reported_for_the_right_side(self):
        r = pps.compare('S924', 'S9999', 'rperf', old_cores=24)
        self.assertFalse(r['success'])
        self.assertEqual(r['which'], 'new')


class ClarificationTest(unittest.TestCase):
    def test_several_core_configurations(self):
        r = pps.compare('S924', 'S1124', 'rperf', new_cores=48)
        self.assertFalse(r['success'])
        self.assertEqual((r['needs'], r['which']), ('cores', 'old'))
        self.assertTrue(all('cores' in o and 'ghz' in o for o in r['options']))

    def test_same_cores_different_clock_speed_asks_which(self):
        r = pps.compare('9117-570', 'S1124', 'rperf', old_cores=8, new_cores=32)
        self.assertEqual(r['needs'], 'cores')
        self.assertGreater(len({o['ghz'] for o in r['options']}), 1)

    def test_answering_with_the_clock_speed_resolves_it(self):
        r = pps.compare('9117-570', 'S1124', 'rperf', old_cores=8, old_ghz='2.2', new_cores=32)
        self.assertTrue(r['success'])

    def test_clock_speed_shared_by_two_architectures_still_asks(self):
        # 1.9 GHz exists on both p5 and p5+ for the 8-core 570
        r = pps.compare('9117-570', 'S1124', 'rperf', old_cores=8, old_ghz='1.9', new_cores=32)
        self.assertFalse(r['success'])
        self.assertEqual(r['needs'], 'cores')

    def test_nickname_shared_by_several_mtms_asks_which_server(self):
        r = pps.size_replacement('710', 'rperf', old_cores=8)
        self.assertEqual(r['needs'], 'server')
        self.assertIn('8231-E2B', [o['value'] for o in r['options']])

    def test_wrong_core_count_lists_what_exists(self):
        r = pps.compare('S924', 'S1124', 'rperf', old_cores=7)
        self.assertFalse(r['success'])
        self.assertIn('Available core counts', r['answer'])


class SizeReplacementTest(unittest.TestCase):
    def test_every_match_meets_the_requirement_and_is_the_tightest_fit(self):
        r = pps.size_replacement('E880C', 'rperf', old_cores=48)
        self.assertTrue(r['success'])
        self.assertTrue(r['matches'])
        for c in r['matches']:
            self.assertGreaterEqual(c['rperf'], r['required'])
            smaller = [x for x in pps._load()['configs']
                       if x['mtm'] == c['mtm'] and x['rperf'] and r['required'] <= x['rperf'] < c['rperf']]
            self.assertEqual(smaller, [], c['mtm'])

    def test_defaults_to_newest_generation(self):
        r = pps.size_replacement('S924', 'rperf', old_cores=24)
        self.assertEqual({c['gen'] for c in r['matches']}, {11})

    def test_linux_only_models_are_not_offered_as_aix_replacements(self):
        r = pps.size_replacement('E880C', 'rperf', old_cores=48)
        names = {c['nickname'] for c in r['matches']}
        self.assertFalse({'L1122', 'L1124'} & names)
        self.assertIn('S1124', names)

    def test_headroom_raises_the_target(self):
        base = pps.size_replacement('S924', 'rperf', old_cores=24)
        more = pps.size_replacement('S924', 'rperf', old_cores=24, headroom_pct=50)
        self.assertAlmostEqual(more['required'], base['required'] * 1.5, places=6)
        self.assertIn('50% headroom', more['answer'])
        self.assertGreaterEqual(min(c['cores'] for c in more['matches']), min(c['cores'] for c in base['matches']))

    def test_negative_headroom_is_rejected(self):
        self.assertFalse(pps.size_replacement('S924', 'rperf', old_cores=24, headroom_pct=-5)['success'])

    def test_cpw_sizing_skips_servers_that_cannot_run_ibm_i_and_says_so(self):
        r = pps.size_replacement('S924', 'cpw', old_cores=24)
        self.assertTrue(r['success'])
        self.assertEqual({c['nickname'] for c in r['matches']} & {'E1150', 'L1122', 'L1124'}, set())
        self.assertIn("can't run IBM i", r['answer'])


class LookupPerformanceTest(unittest.TestCase):
    def test_lookup_rperf(self):
        r = pps.lookup_performance('S924', metric='rperf')
        self.assertTrue(r['success'])
        self.assertIn('rPerf (AIX) Performance', r['answer'])
        self.assertIn('9009-42G', r['answer'])
        self.assertIn('SMT8', r['answer'])

    def test_lookup_cpw(self):
        r = pps.lookup_performance('S924', metric='cpw')
        self.assertTrue(r['success'])
        self.assertIn('CPW (IBM i) Performance', r['answer'])
        self.assertIn('145,500', r['answer'])

    def test_lookup_both_metrics(self):
        r = pps.lookup_performance('S924')
        self.assertTrue(r['success'])
        self.assertIn('Performance Summary', r['answer'])
        self.assertIn('rPerf (AIX)', r['answer'])
        self.assertIn('CPW (IBM i)', r['answer'])

    def test_lookup_with_cores_filter(self):
        r = pps.lookup_performance('S924', metric='rperf', cores=24)
        self.assertTrue(r['success'])
        self.assertEqual(len(r['configs']), 1)
        self.assertEqual(r['configs'][0]['cores'], 24)

    def test_lookup_partitioned_server_mentions_partitions(self):
        r = pps.lookup_performance('S1022', metric='cpw')
        self.assertTrue(r['success'])
        self.assertTrue(r['estimated'])
        self.assertIn('LPAR max 4 cores', r['answer'])

    def test_lookup_server_without_cpw(self):
        r = pps.lookup_performance('L1024', metric='cpw')
        self.assertFalse(r['success'])
        self.assertIn("can't run IBM i", r['answer'])

    def test_lookup_ambiguous_server_asks_which(self):
        r = pps.lookup_performance('710')
        self.assertFalse(r['success'])
        self.assertEqual(r['needs'], 'server')
        self.assertIn('8231-E2B', [o['value'] for o in r['options']])


class ExplainMetricTest(unittest.TestCase):
    def test_explain_cpw(self):
        r = pps.explain_metric('cpw')
        self.assertTrue(r['success'])
        self.assertIn('Commercial Processing Workload', r['answer'])
        self.assertIn('IBM i', r['answer'])

    def test_explain_rperf(self):
        r = pps.explain_metric('rperf')
        self.assertTrue(r['success'])
        self.assertIn('Relative Performance', r['answer'])
        self.assertIn('AIX', r['answer'])

    def test_explain_both(self):
        r = pps.explain_metric()
        self.assertTrue(r['success'])
        self.assertIn('rPerf', r['answer'])
        self.assertIn('CPW', r['answer'])


class EntityAndIntentTest(unittest.TestCase):
    def test_extract_server_entities(self):
        ents = pps.extract_server_entities('How much faster is a 24-core S1024 than an S924 with 48 cores at 3.8 GHz?')
        self.assertEqual(len(ents), 2)
        self.assertEqual(ents[0]['ref'], 'S1024')
        self.assertEqual(ents[0]['cores'], 24)
        self.assertEqual(ents[1]['ref'], 'S924')
        self.assertEqual(ents[1]['cores'], 48)
        self.assertEqual(ents[1]['ghz'], '3.8')

    def test_is_performance_query(self):
        self.assertTrue(pps.is_performance_query('What is the CPW of S1024?'))
        self.assertTrue(pps.is_performance_query('What is the rperf for S924?'))
        self.assertTrue(pps.is_performance_query('How much faster is S1024 than S924?'))
        self.assertTrue(pps.is_performance_query('How many cores of Power10 to replace my S824?'))
        self.assertTrue(pps.is_performance_query('What is CPW?'))
        self.assertTrue(pps.is_performance_query('Compare S924 and S1024'))
        self.assertFalse(pps.is_performance_query('What is the maximum memory of the E980?'))
        self.assertFalse(pps.is_performance_query('When was the S924 announced?'))

    def test_handle_query_concept(self):
        res = pps.handle_query('What is CPW?')
        self.assertIsNotNone(res)
        self.assertTrue(res['success'])
        self.assertEqual(res['query_type'], 'perf_lookup')
        self.assertIn('Commercial Processing Workload', res['content'])

    def test_handle_query_comparison(self):
        res = pps.handle_query('How much faster is a 48-core S1124 than a 24-core S924 on rperf?')
        self.assertIsNotNone(res)
        self.assertTrue(res['success'])
        self.assertEqual(res['query_type'], 'perf_compare')
        self.assertIn('2.62x', res['content'])

    def test_handle_query_sizing(self):
        res = pps.handle_query('How many cores of Power10 to replace my 24-core S924 with 20% headroom?')
        self.assertIsNotNone(res)
        self.assertTrue(res['success'])
        self.assertEqual(res['query_type'], 'perf_sizing')
        self.assertIn('20% headroom', res['content'])

    def test_handle_query_lookup(self):
        res = pps.handle_query('What is the CPW of S1024?')
        self.assertIsNotNone(res)
        self.assertTrue(res['success'])
        self.assertEqual(res['query_type'], 'perf_lookup')
        self.assertIn('CPW', res['content'])

    def test_handle_query_clarification(self):
        res = pps.handle_query('What is the rperf of 710?')
        self.assertIsNotNone(res)
        self.assertEqual(res['query_type'], 'perf_server_clarification_needed')
        self.assertTrue(len(res['clarification_options']) > 1)

    def test_cpw_sizing_uses_several_partitions_where_one_is_limited(self):
        r = pps.size_replacement('S924', 'cpw', old_cores=24)
        s1122 = next(c for c in r['matches'] if c['nickname'] == 'S1122')
        # 8 cores = 236,400 is short of 370,700; 20 cores = 5 partitions x 123,400 = 617,000 is enough
        self.assertEqual(s1122['cores'], 20)
        self.assertTrue(r['estimated'])
        self.assertIn('split across at least 4 IBM i partitions', r['answer'])
        self.assertIn('assumes the workload can be split', r['answer'])

    def test_a_single_partition_big_enough_is_said_to_fit(self):
        r = pps.size_replacement('S1022', 'cpw', old_cores=12, target_ref='S1124')    # 3 x 106,300 = 318,900
        s1124 = r['matches'][0]
        self.assertEqual(s1124['nickname'], 'S1124')
        small = pps.size_replacement('S1112', 'cpw', old_cores=4, target_ref='S1122')  # 117,300 CPW
        self.assertTrue(small['success'])
        self.assertEqual(small['matches'][0]['cores'], 8)   # the 8-core server figure, no partition limit
        self.assertNotIn('IBM i partitions', small['answer'])

    def test_a_model_that_cannot_reach_it_is_reported_not_hidden(self):
        r = pps.size_replacement('E980', 'cpw', old_cores=192)
        self.assertTrue(r['success'])
        self.assertIn("can't reach", r['answer'])

    def test_specific_target_model(self):
        r = pps.size_replacement('E880C', 'rperf', old_cores=48, target_ref='S1124')
        self.assertEqual({c['nickname'] for c in r['matches']}, {'S1124'})

    def test_old_server_needs_to_be_specific(self):
        r = pps.size_replacement('S924', 'rperf')
        self.assertEqual((r['success'], r['needs']), (False, 'cores'))

    def test_rack_and_tower_of_the_same_model_are_not_repeated_or_called_short(self):
        # S1112 rack (9242-21B) has a 10-core that fits; the 4-core-only tower must not be listed as "can't reach"
        r = pps.size_replacement('S924', 'rperf', old_cores=8, target_ref='S1112')
        self.assertEqual([c['mtm'] for c in r['matches']], ['9242-21B'])
        self.assertEqual(r['short'], [])
        self.assertNotIn("Can't reach", r['answer'])
        # both are short for CPW (4 cores, 117,300): listed once
        r = pps.size_replacement('S924', 'cpw', old_cores=8, target_ref='S1112')
        self.assertEqual(len(r['short']), 1)

    def test_source_line_mentions_facts_and_features_only_when_s1112_is_involved(self):
        with_s1112 = pps.compare('S924', 'S1112', 'rperf', old_cores=8, new_cores=4)
        without = pps.compare('S924', 'S1124', 'rperf', old_cores=24, new_cores=48)
        self.assertIn('Facts and Features', with_s1112['answer'])
        self.assertNotIn('Facts and Features', without['answer'])

    def test_approx_cores_to_match_is_the_fewest_cores_that_reach_the_target(self):
        r = pps.size_replacement('E950', 'rperf', old_cores=16, target_gen=11)
        for c in r['matches']:
            needed = pps._cores_to_match(c, 'rperf', r['required'])
            per_core = c['rperf'] / c['cores']
            self.assertLessEqual(needed, c['cores'])
            self.assertGreaterEqual(needed * per_core, r['required'] - 1e-6)
            self.assertLess((needed - 1) * per_core, r['required'])
        self.assertIn('Approx. cores to match', r['answer'])

    def test_short_models_are_listed_once_with_their_largest_configuration(self):
        r = pps.size_replacement('E950', 'rperf', old_cores=16, target_ref='S1112')
        self.assertEqual(len(r['short']), 1)
        self.assertEqual(r['short'][0]['cores'], 10)

    def test_licence_note_is_present_and_hedged(self):
        r = pps.size_replacement('E880C', 'rperf', old_cores=48)
        self.assertIn('usually', r['answer'])
        self.assertIn('licence', r['answer'])

    def test_get_table_data_returns_all_configs_with_credit_and_per_core_metrics(self):
        data = pps.get_table_data()
        self.assertIn('configs', data)
        self.assertGreater(data['count'], 100)
        self.assertIn('Stuart Cunliffe', data['credit'])
        first = data['configs'][0]
        self.assertIn('rperf_per_core', first)
        self.assertIn('cpw_per_core', first)
        self.assertIn('cpw_total', first)
        self.assertIn('is_partitioned', first)


if __name__ == '__main__':
    unittest.main()
