import unittest

from answer_guard import degenerate_reason

CONTEXT = (
    "PowerHA SystemMirror 7.2 for AIX offers the following features and benefits:\n"
    "- Enables automation that eliminates the need for an operator to conduct manual steps to perform a "
    "Live Partition Mobility move or AIX Live Update.\n"
    "- Automatically replaces failed repository disk."
)

GARBLED = (
    'Yes. Cited from the context:\n- "PowerHA SystemMirror 7.2 for AIX offers the following features and benefits: ... '
    'Enables automation that eliminates the need for an operator to conduct manual steps to perform a Live Partition '
    'Mobility move Plydeen \u00f6(newState dependent-de scr sting_STYLE` variations website Help#"'
)


class AnswerGuardTest(unittest.TestCase):
    def test_clean_answer_passes(self):
        self.assertIsNone(degenerate_reason("PowerHA 7.2 automates Live Partition Mobility moves.", CONTEXT))

    def test_faithful_quote_with_ellipsis_passes(self):
        ans = ('It says "PowerHA SystemMirror 7.2 for AIX offers the following features and benefits: ... '
               'Automatically replaces failed repository disk."')
        self.assertIsNone(degenerate_reason(ans, CONTEXT))

    def test_quote_that_derails_is_rejected(self):
        self.assertIn('quoted text not found', degenerate_reason(GARBLED, CONTEXT))

    def test_foreign_letters_rejected(self):
        self.assertIn('non-Latin', degenerate_reason("Yes. \u0434\u043b\u044f \u043f\u043e\u043b\u044c\u0437\u043e\u0432\u0430\u0442\u0435\u043b\u044f \u6807", CONTEXT))

    def test_replacement_char_rejected(self):
        self.assertIn('replacement', degenerate_reason("Yes \ufffd installdecl", CONTEXT))

    def test_replacement_char_in_context_is_tolerated(self):
        self.assertIsNone(degenerate_reason("VM Recovery Manager\ufffd HA is covered.", "VM Recovery Manager\ufffd HA"))

    def test_empty_rejected(self):
        self.assertEqual(degenerate_reason("  ", CONTEXT), 'empty answer')


if __name__ == '__main__':
    unittest.main()
