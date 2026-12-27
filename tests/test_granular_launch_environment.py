"""The granular launch must hand Resolve the same environment as the compound one.

`resolve_runtime.launch_environment()` exists because a Resolve started with
this process's environment as-is misbehaves in two measured ways: it loads the
server venv's Python and dies at startup, and on hybrid-graphics Linux it draws
on the integrated GPU, where every viewer frame then fails. `src/server.py`
passed it; `src/granular/common.py`, the launch the `--full` tools reach, did
not, so the same Resolve came up differently depending on which tool opened it.
"""
import unittest
from unittest import mock

from src.granular import common
from src.utils import resolve_runtime


def _real_launch():
    # conftest swaps `_launch_resolve` for a stand-in so no test opens Resolve.
    return getattr(common, "_launch_resolve_unpatched", common._launch_resolve)


class GranularLaunchEnvironmentTest(unittest.TestCase):
    def test_resolve_gets_the_launch_environment_on_every_platform(self):
        prepared = {"PATH": "/usr/bin", "__NV_PRIME_RENDER_OFFLOAD": "1"}
        for system in ("Linux", "Darwin", "Windows"):
            with self.subTest(system=system), \
                    mock.patch.object(resolve_runtime, "launch_environment",
                                      return_value=prepared), \
                    mock.patch.object(common.platform, "system", return_value=system), \
                    mock.patch.object(common.os.path, "exists", return_value=True), \
                    mock.patch.object(common, "_try_connect", return_value=True), \
                    mock.patch.object(common.time, "sleep"), \
                    mock.patch.object(common.subprocess, "Popen") as popen:
                self.assertTrue(_real_launch()())
                popen.assert_called_once()
                self.assertIs(popen.call_args.kwargs.get("env"), prepared)


if __name__ == "__main__":
    unittest.main()
