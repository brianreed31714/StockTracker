import unittest
from unittest.mock import patch
import safe_summary_publish as publisher


class Confirmation(unittest.TestCase):
    def exercise(self, replies, count, allowed="file"):
        def git(argv, **kwargs):
            import subprocess
            reply = next(values)
            return subprocess.CompletedProcess(argv, int(reply is None), reply or "")
        values = iter(["child", "parent", "file", *replies])
        with patch("subprocess.run", side_effect=git) as run, patch("time.sleep"):
            try:
                publisher.publish_commit("parent", {allowed})
            finally:
                pushes = [c.args[0] for c in run.call_args_list if c.args[0][1] == "push"]
                self.assertEqual(pushes, [["git", "push", "origin", "child:refs/heads/main"]] * count)

    def test_lost_ack(self):
        self.exercise(["parent refs/heads/main", None, "child refs/heads/main"], 1)

    def test_retry(self):
        self.exercise(["parent refs/heads/main", None, "parent refs/heads/main", "", "child refs/heads/main"], 2)

    def test_diverged_or_offline(self):
        for responses in [["other refs/heads/main"], [None]*4]:
            with self.assertRaises(RuntimeError):
                self.exercise(responses, 0)

    def test_unexpected_file(self):
        with self.assertRaises(RuntimeError):
            self.exercise([], 0, "other")
