import unittest
from software_lifecycle_service import (
    extract_version_from_query,
    match_version,
    detect_lifecycle_field,
    is_software_lifecycle_query,
    SoftwareLifecycleService,
    software_collection_name,
    generate_index_name,
)

SAMPLE_TABLE = """Applies to: IBM i 7.6 (5770-SS1)

Product life cycle dates
| Program Number | VRM | Announced | Available | Marketing Withdrawn | Service Discontinued |
|---|---|---|---|---|---|
| 5770-SS1 | 07.06.00 | 2025-04-08 | 2025-04-18 | - | - |
| 5770-SS1 | 07.05.00 | 2022-05-03 | 2022-05-10 | - | - |
| 5770-SS1 | 07.04.00 | 2019-04-23 | 2019-06-21 | 2026-04-30 | 2026-09-30 |
| 5770-SS1 | 07.03.00 | 2016-04-12 | 2016-04-15 | 2023-04-28 | 2023-09-30 |
| 5770-SS1 | 07.02.00 | 2014-10-06 | 2014-11-11 | 2020-04-30 | 2021-04-30 |
| 5770-SS1 | 07.01.00 | 2010-04-13 | 2010-04-23 | 2017-09-30 | 2018-04-30 |
"""

class SoftwareLifecycleServiceTest(unittest.TestCase):

    def test_version_extraction(self):
        self.assertEqual(extract_version_from_query("When was IBM i 7.4 withdrawn?"), "7.4")
        self.assertEqual(extract_version_from_query("Lifecycle for 5770-SS1 V7R4"), "7.4")
        self.assertEqual(extract_version_from_query("PowerHA 7.2.10 dates"), "7.2.10")
        self.assertEqual(extract_version_from_query("What is the status of AIX 7.3?"), "7.3")
        self.assertIsNone(extract_version_from_query("When was IBM i announced?"))

    def test_version_matching(self):
        self.assertTrue(match_version("7.4", "07.04.00"))
        self.assertTrue(match_version("7.4.0", "07.04.00"))
        self.assertTrue(match_version("7.2.10", "07.02.10"))
        self.assertFalse(match_version("7.4", "07.05.00"))
        self.assertFalse(match_version("1.2", "01.20.00"))
        self.assertTrue(match_version("1.20", "01.20.00"))

    def test_lifecycle_field_detection(self):
        self.assertEqual(detect_lifecycle_field("When is IBM i 7.4 withdrawn from marketing?"), "withdrawn")
        self.assertEqual(detect_lifecycle_field("When was 5770-SS1 7.6 announced?"), "announced")
        self.assertEqual(detect_lifecycle_field("When did AIX 7.3 become available?"), "available")
        self.assertEqual(detect_lifecycle_field("When is end of support for IBM i 7.4?"), "discontinued")
        self.assertEqual(detect_lifecycle_field("Is IBM i 7.4 still supported?"), "discontinued")
        self.assertIsNone(detect_lifecycle_field("What are the hardware requirements for IBM i?"))

    def test_short_terms_match_whole_words_only(self):
        # 'ga' is inside 'again', 'eos' inside 'videos': not lifecycle questions
        self.assertIsNone(detect_lifecycle_field("Can you explain the AIX requirements again?"))
        self.assertIsNone(detect_lifecycle_field("Are there videos about PowerVM?"))
        self.assertEqual(detect_lifecycle_field("What is the GA date for AIX 7.3?"), "available")
        self.assertEqual(detect_lifecycle_field("EOS date for AIX 7.2"), "discontinued")
        self.assertEqual(detect_lifecycle_field("EOM for PowerHA 7.2?"), "withdrawn")

    def test_is_software_lifecycle_query(self):
        self.assertTrue(is_software_lifecycle_query("What is the lifecycle of 5770-SS1?"))
        self.assertTrue(is_software_lifecycle_query("When was IBM i 7.4 withdrawn?"))
        self.assertTrue(is_software_lifecycle_query("Is IBM i 7.3 supported?"))
        self.assertFalse(is_software_lifecycle_query("How do I configure PowerHA clustering?"))

    def test_version_list_question_uses_lifecycle_table(self):
        self.assertTrue(is_software_lifecycle_query("What versions of PowerSC are there?"))
        self.assertTrue(is_software_lifecycle_query("Which releases of PowerHA exist?"))
        self.assertTrue(is_software_lifecycle_query("List all versions of IBM i"))
        self.assertFalse(is_software_lifecycle_query("Which versions of PowerSC need AIX 7.3?"))
        self.assertFalse(is_software_lifecycle_query("What versions work with Red Hat 9?"))

    def test_parse_lifecycle_table(self):
        service = SoftwareLifecycleService()
        rows, headers, raw_table = service.parse_lifecycle_table(SAMPLE_TABLE)
        self.assertEqual(len(rows), 6)
        self.assertIn("Program Number", headers)
        self.assertIn("VRM", headers)
        self.assertEqual(rows[0]['vrm'], '07.06.00')
        self.assertEqual(rows[0]['announced'], '2025-04-08')
        self.assertEqual(rows[2]['vrm'], '07.04.00')
        self.assertEqual(rows[2]['withdrawn'], '2026-04-30')
        self.assertEqual(rows[2]['discontinued'], '2026-09-30')

    def test_format_answer_specific_version_field(self):
        service = SoftwareLifecycleService()
        rows, _, _ = service.parse_lifecycle_table(SAMPLE_TABLE)
        
        # Withdrawn for 7.4
        ans = service._format_answer(
            pid="5770-SS1",
            product_name="IBM i Operating System",
            rows=rows,
            target_version="7.4",
            target_field="withdrawn",
            query="When is IBM i 7.4 withdrawn?",
            announcement_notes=[]
        )
        self.assertIn("2026-04-30", ans)
        self.assertIn("withdrawn from marketing", ans)

        # End of support for 7.4
        ans = service._format_answer(
            pid="5770-SS1",
            product_name="IBM i Operating System",
            rows=rows,
            target_version="7.4",
            target_field="discontinued",
            query="When is end of support for IBM i 7.4?",
            announcement_notes=[]
        )
        self.assertIn("2026-09-30", ans)

        # Active version (7.6) with no withdrawal date
        ans = service._format_answer(
            pid="5770-SS1",
            product_name="IBM i Operating System",
            rows=rows,
            target_version="7.6",
            target_field="withdrawn",
            query="When is IBM i 7.6 withdrawn?",
            announcement_notes=[]
        )
        self.assertIn("no marketing withdrawal date", ans)

    def test_format_answer_all_versions(self):
        service = SoftwareLifecycleService()
        rows, _, _ = service.parse_lifecycle_table(SAMPLE_TABLE)
        
        ans = service._format_answer(
            pid="5770-SS1",
            product_name="IBM i Operating System",
            rows=rows,
            target_version=None,
            target_field=None,
            query="5770-SS1 lifecycle",
            announcement_notes=[]
        )
        self.assertIn("07.06.00", ans)
        self.assertIn("07.04.00", ans)
        self.assertIn("2026-04-30", ans)

    def test_collection_naming(self):
        self.assertEqual(software_collection_name("5770-SS1"), "rag_software_5770_ss1")
        self.assertEqual(software_collection_name("5765-H39"), "rag_software_5765_h39")
        self.assertTrue(generate_index_name("rag_software_5770_ss1").startswith("rag_"))

if __name__ == '__main__':
    unittest.main()
