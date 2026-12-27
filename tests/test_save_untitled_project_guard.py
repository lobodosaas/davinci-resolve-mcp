"""Saving the never-saved default project must not reach Resolve.

`ProjectManager.SaveProject()` on "Untitled Project" cannot succeed: the
project has no location. With the GUI open Resolve answers with a Save-As
dialog that waits for the person at the screen (seen on Studio 21.1.1, Linux);
headless it never returns (api_truth). `project_cleanup.save_project_if_safe`
already guards internal callers. The two save tools did not use it.
"""
import unittest
from unittest import mock

import src.granular.project as gproject
from src import server
from src.utils.project_cleanup import UNSAVED_DEFAULT_PROJECT


def _pm(project_name):
    project = mock.Mock()
    project.GetName.return_value = project_name
    pm = mock.Mock()
    pm.GetCurrentProject.return_value = project
    pm.SaveProject.return_value = True
    return pm, project


class ProjectManagerSaveActionTest(unittest.TestCase):
    def _save(self, project_name):
        pm, project = _pm(project_name)
        with mock.patch.object(server, "_pm_check", create=True), \
             mock.patch.object(server, "get_resolve") as get_resolve:
            resolve = mock.Mock()
            resolve.GetProjectManager.return_value = pm
            get_resolve.return_value = resolve
            return server.project_manager("save"), pm

    def test_untitled_project_is_refused_without_calling_resolve(self):
        result, pm = self._save(UNSAVED_DEFAULT_PROJECT)
        self.assertIn("error", result)
        pm.SaveProject.assert_not_called()
        self.assertIn(UNSAVED_DEFAULT_PROJECT, result["error"]["message"])
        self.assertIn("project_manager", result["error"]["remediation"])

    def test_named_project_is_still_saved(self):
        result, pm = self._save("jundrun")
        self.assertIs(result.get("success"), True)
        pm.SaveProject.assert_called_once()

    def test_a_failed_save_is_still_reported_as_failed(self):
        pm, _ = _pm("jundrun")
        pm.SaveProject.return_value = False
        with mock.patch.object(server, "_pm_check", create=True), \
             mock.patch.object(server, "get_resolve") as get_resolve:
            resolve = mock.Mock()
            resolve.GetProjectManager.return_value = pm
            get_resolve.return_value = resolve
            result = server.project_manager("save")
        self.assertIs(result.get("success"), False)
        self.assertNotIn("error", result)


class GranularSaveProjectTest(unittest.TestCase):
    def _save(self, project_name):
        pm, project = _pm(project_name)
        with mock.patch.object(gproject, "get_current_project", return_value=(pm, project)):
            return gproject.save_project(), pm, project

    def test_untitled_project_is_refused_without_calling_resolve(self):
        out, pm, project = self._save(UNSAVED_DEFAULT_PROJECT)
        self.assertTrue(out.startswith("Error"), out)
        self.assertIn(UNSAVED_DEFAULT_PROJECT, out)
        project.SaveProject.assert_not_called()
        pm.SaveProject.assert_not_called()
        pm.ExportProject.assert_not_called()

    def test_named_project_is_still_saved(self):
        out, _, project = self._save("jundrun")
        self.assertIn("Successfully saved", out)
        project.SaveProject.assert_called_once()


if __name__ == "__main__":
    unittest.main()
