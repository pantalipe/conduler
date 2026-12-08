"""Run all offline checks without loading the operator's queue or credentials.

    panda py run-project conduler test_offline.py

Only the existing HTTP handler tests use a temporary loopback server; no watcher,
scheduler loop, OAuth browser, Google request or real queue is started.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from auth import oauth_flow


def run():
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        with patch.object(config, "JOBS_FILE", str(root / "jobs.json")), \
             patch.object(config, "WATCH_FOLDER", str(root / "watch")), \
             patch.object(config, "YOUTUBE_TOKENS_DIR", str(root / "youtube")), \
             patch.object(oauth_flow, "TOKENS_FILE", str(root / "tokens.json")):
            # main's import-time Scheduler is isolated before importing any test.
            import test_shorts_report
            import test_approval_gate
            import test_jobs_channel
            import test_utm
            import test_youtube_privacy
            import test_youtube_auth
            suite = unittest.TestSuite()
            for module in (test_jobs_channel, test_utm):
                suite.addTests(unittest.FunctionTestCase(test) for test in module.ALL_TESTS)
            for module in (test_youtube_privacy, test_youtube_auth, test_approval_gate, test_shorts_report):
                suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))
            return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if run() else 1)
