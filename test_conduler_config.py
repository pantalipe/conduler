import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import config


class DotenvTests(unittest.TestCase):
    def test_shared_loader_keeps_overrides_and_handles_bom(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, clear=True):
            source = Path(folder) / ".env"
            source.write_text("# settings\nYOUTUBE_CLIENT_ID=file\nYOUTUBE_CLIENT_SECRET='example'\n=invalid\n", encoding="utf-8-sig")
            os.environ["YOUTUBE_CLIENT_ID"] = "explicit"
            config._load_dotenv(source)
            self.assertEqual(os.environ["YOUTUBE_CLIENT_ID"], "explicit")
            self.assertEqual(os.environ["YOUTUBE_CLIENT_SECRET"], "example")

    def test_missing_file_does_not_change_environment(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"KEPT": "value"}, clear=True):
            config._load_dotenv(Path(folder) / "missing")
            self.assertEqual(dict(os.environ), {"KEPT": "value"})
