"""Tests for make_power_performance row conversion. Run: python -m unittest test_make_power_performance -v

No workbook needed: rows are built in the Consolidated sheet's column order.
"""
import unittest

import make_power_performance as m


def row(mtm='9105-22A', nick='S1022', arch='p10', sockets=2, cps=12, cores=24, ghz='2.9 - 4.0', cpw=None,
        smt1=None, smt2=None, smt4=None, smt8=None, comment=None):
    r = [None] * 19
    r[m.C_MTM], r[m.C_NICK], r[m.C_ARCH] = mtm, nick, arch
    r[m.C_SOCKETS], r[m.C_CPS], r[m.C_CORES], r[m.C_GHZ] = sockets, cps, cores, ghz
    r[m.C_CPW] = cpw
    r[m.C_SMT1], r[m.C_SMT2], r[m.C_SMT4], r[m.C_SMT8] = smt1, smt2, smt4, smt8
    r[m.C_COMMENT] = comment
    return r


class ConvertRowTest(unittest.TestCase):
    def test_native_top_smt_mode_is_used(self):
        self.assertEqual((m.convert_row(row(smt8=699.2))['rperf'], m.convert_row(row(smt8=699.2))['rperf_smt']), (699.2, 8))
        p7 = m.convert_row(row(arch='p7_', smt1=10, smt2=20, smt4=40))
        self.assertEqual((p7['rperf'], p7['rperf_smt']), (40.0, 4))
        p5 = m.convert_row(row(arch='p5+', smt2=9.13))
        self.assertEqual((p5['rperf'], p5['rperf_smt']), (9.13, 2))

    def test_placeholders_are_not_numbers(self):
        for junk in ('-', 'n/a', 'N/A', '--', '', '? 136 ', None):
            rec = m.convert_row(row(smt8=500.0, cpw=junk))
            self.assertIsNone(rec['cpw'], junk)
            self.assertIsNone(rec['cpw_scope'], junk)

    def test_numeric_text_is_accepted(self):
        self.assertEqual(m.convert_row(row(arch='p7_', smt4='94.5'))['rperf'], 94.5)

    def test_lpar_sized_cpw_is_marked_not_whole_server(self):
        rec = m.convert_row(row(cores=24, cpw=106300, smt8=699.2, comment='IBM i LPAR size = 4 cores'))
        self.assertEqual((rec['cpw_scope'], rec['cpw_lpar_cores']), ('lpar', 4))

    def test_s1014_8_core_comment_is_corrected_to_whole_server(self):
        rec = m.convert_row(row(mtm='9105-41B', nick='S1014', cores=8, cpw=205300, smt8=254.2,
                                comment='IBM i LPAR size = 4 cores'))
        self.assertEqual((rec['cpw_scope'], rec['cpw_lpar_cores']), ('server', None))
        other = m.convert_row(row(mtm='9105-22A', nick='S1022', cores=24, cpw=106300, smt8=699.2,
                                  comment='IBM i LPAR size = 4 cores'))
        self.assertEqual(other['cpw_scope'], 'lpar')

    def test_lpar_as_big_as_the_server_is_whole_server(self):
        rec = m.convert_row(row(cores=24, cpw=585100, smt8=810.6, comment='IBM i LPAR size = 24 cores'))
        self.assertEqual((rec['cpw_scope'], rec['cpw_lpar_cores']), ('server', None))

    def test_l1024_mtm_is_corrected(self):
        self.assertEqual(m.convert_row(row(mtm='9105-42A', nick='L1024', smt8=415.7))['mtm'], '9786-42H')
        self.assertEqual(m.convert_row(row(mtm='9105-42A', nick='S1024', smt8=415.7))['mtm'], '9105-42A')

    def test_rows_with_no_figures_or_no_cores_are_dropped(self):
        self.assertIsNone(m.convert_row(row(smt8='n/a', cpw='-')))
        self.assertIsNone(m.convert_row(row(cores='n/a', smt8=5.0)))

    def test_architecture_and_generation(self):
        self.assertEqual(m._arch('p7_'), ('p7', 7))
        self.assertEqual(m._arch('p7+'), ('p7+', 7))
        self.assertEqual(m._arch('970_'), ('970', None))
        self.assertEqual(m._arch('n/a'), (None, None))

    def test_iseries_row_uses_its_i_series_mtm(self):
        r = row(mtm='n/a', nick='810', arch='n/a', sockets='n/a', cps='n/a', cores=1, ghz=0.75, cpw=1470)
        r[m.C_IMTM] = '9406-810'
        rec = m.convert_row(r)
        self.assertEqual((rec['mtm'], rec['cpw'], rec['rperf']), ('9406-810', 1470.0, None))

    def test_extra_records_replace_workbook_records_with_the_same_identity(self):
        base = [{'mtm': 'A', 'cores': 4, 'ghz': '3', 'rperf': 1.0}, {'mtm': 'B', 'cores': 4, 'ghz': '3', 'rperf': 2.0}]
        extra = [{'mtm': 'A', 'cores': 4, 'ghz': '3', 'rperf': 9.0}, {'mtm': 'C', 'cores': 8, 'ghz': '3', 'rperf': 3.0}]
        merged = {(r['mtm'], r['rperf']) for r in m.merge_extra(base, extra)}
        self.assertEqual(merged, {('A', 9.0), ('B', 2.0), ('C', 3.0)})


if __name__ == '__main__':
    unittest.main()
