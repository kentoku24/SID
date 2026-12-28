import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sid"))

from agent import Agent


class AgentDataTest(unittest.TestCase):
    def test_emit_writes_history_under_configured_data_dir(self):
        with tempfile.TemporaryDirectory() as d:
            with patch("agent.DATA_DIR", Path(d)):
                Agent(None, None).emit("info", "hello")
                events = (Path(d) / "history.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(events[0])["text"], "hello")


if __name__ == "__main__":
    unittest.main()
