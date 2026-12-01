"""Checks agent session entries, states, rename persistence, and usage reporting."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path


class _Bridge:
    def __init__(self, busy=False):
        self.busy = busy

    def send(self, text):
        pass

    def stop(self):
        pass


class Sessions(unittest.TestCase):
    def make(self, sessions_path=None):
        from alnoe.server import AlnoeServer
        srv = AlnoeServer(host="127.0.0.1", port=0, sessions_path=sessions_path)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv

    def by_agent(self, srv):
        return {s["agent"]: s for s in srv.sessions()}

    def test_s1_one_entry_per_registered_agent_with_label_names(self):
        from alnoe.workspace.stream import load_agents
        srv = self.make()
        agents = load_agents()
        s = self.by_agent(srv)
        self.assertEqual(set(s), set(agents))
        for a, entry in s.items():
            self.assertEqual(entry["name"], agents[a]["label"])
            self.assertEqual(set(entry), {"agent", "name", "state", "last_ts", "usage"})
            self.assertIsNone(entry["usage"])

    def test_s1_states(self):
        srv = self.make()
        self.assertEqual(self.by_agent(srv)["codex"]["state"], "offline", "no bridge, no message")
        m = srv.post_agent("codex", kind="say", text="hi", sender="codex")
        e = self.by_agent(srv)["codex"]
        self.assertEqual((e["state"], e["last_ts"]), ("idle", m["ts"]))
        b = _Bridge(busy=False)
        srv.register_bridge("codex", b)
        self.assertEqual(self.by_agent(srv)["codex"]["state"], "ready")
        b.busy = True
        self.assertEqual(self.by_agent(srv)["codex"]["state"], "working")

    def test_s2_rename_validates_and_persists_across_restart(self):
        path = Path(tempfile.mkdtemp()) / "sessions.json"
        srv = self.make(sessions_path=path)
        srv.rename_session("claude", "  Lead reviewer  ")
        self.assertEqual(self.by_agent(srv)["claude"]["name"], "Lead reviewer")
        for bad in ("", "   ", "x" * 41, "two\nlines"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                srv.rename_session("claude", bad)
        with self.assertRaises(KeyError):
            srv.rename_session("nobody", "x")
        self.assertTrue(path.exists())
        json.loads(path.read_text(encoding="utf-8"))
        srv2 = self.make(sessions_path=path)
        self.assertEqual(self.by_agent(srv2)["claude"]["name"], "Lead reviewer", "survives a restart")
        self.assertEqual(self.by_agent(srv2)["codex"]["name"], "Codex", "others keep their label")

    def test_s3_usage_percent_only_with_a_window(self):
        srv = self.make()
        srv.report_usage("claude", model="claude-opus", context_tokens=84000, turn_tokens=1200)
        u = self.by_agent(srv)["claude"]["usage"]
        self.assertEqual((u["model"], u["context_tokens"], u["context_window"], u["percent"], u["turn_tokens"]),
                         ("claude-opus", 84000, None, None, 1200), "no window reported -> no percent, never guessed")
        self.assertLessEqual(abs(u["ts"] - time.time()), 5)
        srv.report_usage("codex", model="gpt-x", context_tokens=62000, context_window=200000)
        self.assertEqual(self.by_agent(srv)["codex"]["usage"]["percent"], 31)

    def test_s3_usage_rejects_bad_input(self):
        srv = self.make()
        for kw in ({"context_tokens": -1}, {"context_tokens": 1.5}, {"context_tokens": 10, "context_window": 0},
                   {"context_tokens": 10, "turn_tokens": -3}):
            with self.assertRaises(ValueError, msg=str(kw)):
                srv.report_usage("claude", model="m", **kw)
        with self.assertRaises(KeyError):
            srv.report_usage("nobody", model="m", context_tokens=1)
        self.assertIsNone(self.by_agent(srv)["claude"]["usage"], "a rejected report changes nothing")


if __name__ == "__main__":
    unittest.main()
