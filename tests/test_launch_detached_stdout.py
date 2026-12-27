"""Resolve must not inherit the standard output of the process that opens it.

Seen live on Studio 21.1.1 (Linux): a Resolve opened by `_launch_resolve` and
its `fuscript -s` child both kept the caller's stdout open (`/proc/<pid>/fd/1`
was the caller's pipe) for as long as Resolve ran. A command of the form
`python script.py | filter` then never ended, because the pipe only closes
when Resolve quits. For the MCP server itself that descriptor is the JSON-RPC
channel to the client, which a second writer must never share.

Standard error is left alone: Resolve points it at its own log on startup, and
until then it carries loader errors worth seeing.
"""
import subprocess
import unittest
from unittest import mock

from src import server
from src.granular import common


def _real(module):
    # conftest swaps `_launch_resolve` for a stand-in so no test opens Resolve;
    # the original is kept beside it. The fallback covers plain unittest.
    return getattr(module, "_launch_resolve_unpatched", module._launch_resolve)


class ServerLaunchTest(unittest.TestCase):
    def test_resolve_does_not_inherit_stdout(self):
        with mock.patch.object(server, "_bridge_requested", return_value=False), \
                mock.patch.object(server._resolve_runtime, "prefers_headless", return_value=False), \
                mock.patch.object(server._resolve_runtime, "launch_command",
                                  return_value=["/opt/resolve/bin/resolve"]), \
                mock.patch.object(server._resolve_runtime, "launch_environment", return_value={}), \
                mock.patch.object(server, "_try_connect", return_value=True), \
                mock.patch.object(server.time, "sleep"), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            self.assertTrue(_real(server)())
        popen.assert_called_once()
        self.assertIs(popen.call_args.kwargs.get("stdout"), subprocess.DEVNULL)
        self.assertIs(popen.call_args.kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertNotIn("stderr", popen.call_args.kwargs)


class GranularLaunchTest(unittest.TestCase):
    def _launch_on(self, system):
        with mock.patch.object(common.platform, "system", return_value=system), \
                mock.patch.object(common.os.path, "exists", return_value=True), \
                mock.patch.object(common, "_try_connect", return_value=True), \
                mock.patch.object(common.time, "sleep"), \
                mock.patch.object(common.subprocess, "Popen") as popen:
            self.assertTrue(_real(common)())
        popen.assert_called_once()
        return popen.call_args.kwargs

    def test_resolve_does_not_inherit_stdout_on_any_platform(self):
        for system in ("Linux", "Darwin", "Windows"):
            with self.subTest(system=system):
                kwargs = self._launch_on(system)
                self.assertIs(kwargs.get("stdout"), subprocess.DEVNULL)
                self.assertIs(kwargs.get("stdin"), subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
