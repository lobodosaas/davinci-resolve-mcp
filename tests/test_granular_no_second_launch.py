"""The granular `get_resolve()` must not launch a Resolve when one is already running.

A Resolve that is still loading is running but does not answer the scripting API
yet. `src/server.py` checks for a running Resolve before it launches; the
granular server went straight from "could not connect" to launching, so a tool
call during those seconds started a second application.
"""
import unittest
from unittest import mock

from src.granular import common


def _real_get_resolve():
    # conftest swaps `get_resolve` for a stand-in that never connects.
    return getattr(common, "_get_resolve_unpatched", common.get_resolve)


class GranularSecondLaunchTest(unittest.TestCase):
    def _ask(self, running):
        with mock.patch.object(common, "resolve", None), \
                mock.patch.object(common, "_try_connect", return_value=None), \
                mock.patch.object(common, "resolve_is_running", return_value=running,
                                  create=True), \
                mock.patch.object(common, "_launch_resolve") as launch:
            result = _real_get_resolve()()
        return result, launch

    def test_a_running_resolve_that_does_not_answer_is_not_launched_again(self):
        result, launch = self._ask(True)
        launch.assert_not_called()
        self.assertIsNone(result)

    def test_nothing_is_launched_when_running_cannot_be_determined(self):
        result, launch = self._ask(None)
        launch.assert_not_called()
        self.assertIsNone(result)

    def test_an_absent_resolve_is_still_launched(self):
        _, launch = self._ask(False)
        launch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
