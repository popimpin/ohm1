"""Checks that terminal setup asks for, validates and saves the project folder."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from alnoe import __main__ as cli
from alnoe.app_core import AppController
from alnoe.permissions import ask_project_in_terminal


def _answers(*values):
    it = iter(values)
    return lambda _prompt: next(it)


class TestAskProjectFolder(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="ohm1_proj_")

    def test_a_real_folder_is_returned_as_an_absolute_path(self):
        said = []
        got = ask_project_in_terminal(ask=_answers(self.folder), say=said.append)
        self.assertEqual(Path(got), Path(self.folder).resolve())

    def test_a_missing_folder_is_asked_again(self):
        said = []
        got = ask_project_in_terminal(ask=_answers(os.path.join(self.folder, "nope"), self.folder), say=said.append)
        self.assertEqual(Path(got), Path(self.folder).resolve())
        self.assertTrue(any("not a folder" in s for s in said), said)

    def test_enter_keeps_the_current_folder_or_skips(self):
        self.assertEqual(ask_project_in_terminal(ask=_answers(""), say=lambda s: None, current=self.folder),
                         self.folder)
        self.assertIsNone(ask_project_in_terminal(ask=_answers(""), say=lambda s: None))

    def test_quotes_around_a_pasted_path_are_ignored(self):
        got = ask_project_in_terminal(ask=_answers(f'"{self.folder}"'), say=lambda s: None)
        self.assertEqual(Path(got), Path(self.folder).resolve())


class TestSetupSavesTheFolder(unittest.TestCase):
    def test_setup_command_saves_the_chosen_folder(self):
        state = Path(tempfile.mkdtemp(prefix="ohm1_state_"))
        folder = tempfile.mkdtemp(prefix="ohm1_proj_")
        with mock.patch.object(cli, "ask_in_terminal", return_value={"reach": "this_pc", "chosen": True}), \
                mock.patch.object(cli, "ask_agy_in_terminal", return_value={"use": "off", "freedom": "changes"}), \
                mock.patch.object(cli, "ask_project_in_terminal", return_value=folder):
            self.assertEqual(cli.main(["setup", "--state-dir", str(state)]), 0)
        self.assertEqual(AppController(state).settings()["project_dir"], folder)


if __name__ == "__main__":
    unittest.main()
