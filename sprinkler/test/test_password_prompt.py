import unittest
from unittest.mock import patch

from sprinkler.utils import password_prompt


class PasswordPromptTest(unittest.TestCase):
    def setUp(self):
        password_prompt._prompted.clear()

    def tearDown(self):
        password_prompt._prompted.clear()

    def test_noninteractive_context_skips_prompt(self):
        with patch.object(password_prompt.sys.stdin, "isatty", return_value=True), \
                patch.object(password_prompt.getpass, "getpass", return_value="secret") as getpass:
            with password_prompt.noninteractive():
                self.assertEqual(password_prompt.prompt_password("os"), "")
            getpass.assert_not_called()
            self.assertEqual(password_prompt.prompt_password("os"), "secret")

    def test_noninteractive_does_not_cache_empty_password(self):
        with patch.object(password_prompt.sys.stdin, "isatty", return_value=True), \
                patch.object(password_prompt.getpass, "getpass", return_value="secret"):
            with password_prompt.noninteractive():
                self.assertEqual(password_prompt.prompt_password("bmc"), "")
            self.assertEqual(password_prompt.prompt_password("bmc"), "secret")


if __name__ == "__main__":
    unittest.main()
