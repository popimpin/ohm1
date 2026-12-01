"""Checks Ollama bridge chat, model selection, registration, redaction, and errors."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from alnoe.server import AlnoeServer


class _FakeOllama:
    def __init__(self, models=("qwen2.5-coder:3b",), reply="hello from the local model", fail_chat=False,
                 finish="stop"):
        self.models = list(models)
        self.reply = reply
        self.fail_chat = fail_chat
        self.finish = finish
        self.chats = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def _json(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/version":
                    return self._json(200, {"version": "0.0.test"})
                if self.path == "/api/tags":
                    return self._json(200, {"models": [{"name": m} for m in fake.models]})
                if self.path == "/v1/models":              # llama-server (OpenAI-compatible)
                    return self._json(200, {"data": [{"id": "C:\models\edge0-8b.gguf"}]})
                return self._json(404, {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                if self.path == "/api/chat":
                    fake.chats.append(body)
                    if fake.fail_chat:
                        return self._json(404, {"error": f"model '{body.get('model')}' not found"})
                    return self._json(200, {"message": {"role": "assistant", "content": fake.reply}, "done": True})
                if self.path == "/v1/chat/completions":
                    fake.chats.append(body)
                    content = fake.reply if fake.finish == "stop" else ""
                    return self._json(200, {"choices": [{"message": {"role": "assistant", "content": content,
                                                                     "reasoning_content": "thinking..."},
                                                         "finish_reason": fake.finish}]})
                return self._json(404, {})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class _Case(unittest.TestCase):
    def setUp(self):
        self.srv = AlnoeServer(host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def fake(self, **kw):
        f = _FakeOllama(**kw)
        self.addCleanup(f.close)
        return f

    def bridge(self, fake, **kw):
        from alnoe.bridge.ollama import OllamaBridge
        b = OllamaBridge(self.srv, base_url=fake.url, **kw)
        b.start()
        self.addCleanup(b.stop)
        return b

    def msgs(self, kind=None):
        return [m for m in self.srv.stream.list_messages() if m["agent"] == "ollama" and (kind is None or m["kind"] == kind)]


class TestTalk(_Case):
    def test_reply_is_posted_as_ollama(self):
        f = self.fake()
        b = self.bridge(f)
        b.send("say hi")
        self.assertEqual([m["text"] for m in self.msgs("say")], ["hello from the local model"])
        self.assertEqual(f.chats[-1]["model"], "qwen2.5-coder:3b")
        self.assertIs(f.chats[-1]["stream"], False)

    def test_conversation_carries_earlier_turns(self):
        f = self.fake()
        b = self.bridge(f)
        b.send("first")
        b.send("second")
        roles = [(m["role"], m["content"]) for m in f.chats[-1]["messages"] if m["role"] != "system"]
        self.assertEqual(roles, [("user", "first"), ("assistant", "hello from the local model"), ("user", "second")])

    def test_history_is_capped(self):
        f = self.fake()
        b = self.bridge(f, history_limit=4)
        for i in range(6):
            b.send(f"turn {i}")
        sent = [m for m in f.chats[-1]["messages"] if m["role"] != "system"]
        self.assertLessEqual(len(sent), 4)
        self.assertEqual(sent[-1]["content"], "turn 5")

    def test_reply_is_redacted(self):
        secret = "sk-ant-" + "b" * 40
        f = self.fake(reply=f"the key is {secret}")
        self.bridge(f).send("leak it")
        self.assertTrue(all(secret not in m["text"] for m in self.msgs()))

    def test_a_chat_failure_raises_a_plain_reason(self):
        f = self.fake(fail_chat=True)
        b = self.bridge(f)
        with self.assertRaises(RuntimeError) as cm:
            b.send("hi")
        self.assertIn("not found", str(cm.exception))
        self.assertEqual(self.msgs("say"), [])


class TestModelChoice(_Case):
    def test_skips_embedding_models(self):
        f = self.fake(models=("nomic-embed-text:latest", "minicpm:1b"))
        self.bridge(f).send("hi")
        self.assertEqual(f.chats[-1]["model"], "minicpm:1b")

    def test_explicit_model_wins(self):
        f = self.fake(models=("qwen2.5-coder:3b", "minicpm:1b"))
        self.bridge(f, model="minicpm:1b").send("hi")
        self.assertEqual(f.chats[-1]["model"], "minicpm:1b")

    def test_start_says_which_model_and_that_it_stays_local(self):
        f = self.fake()
        self.bridge(f)
        status = " ".join(m["text"] for m in self.msgs("status"))
        self.assertIn("qwen2.5-coder:3b", status)
        self.assertIn("this PC", status)

    def test_no_chat_model_installed(self):
        f = self.fake(models=("nomic-embed-text:latest",))
        b = self.bridge(f)
        self.assertIn("No local chat model", " ".join(m["text"] for m in self.msgs("status")))
        with self.assertRaises(RuntimeError):
            b.send("hi")
        self.assertEqual(f.chats, [])


class TestOpenAICompatible(_Case):
    """Edge0-8B runs on this PC under llama-server (OpenAI-compatible /v1), an architecture Ollama may not load."""

    def test_reply_comes_from_the_openai_endpoint(self):
        f = self.fake()
        b = self.bridge_openai(f)
        b.send("say hi")
        self.assertEqual([m["text"] for m in self.msgs("say")], ["hello from the local model"])
        self.assertEqual(f.chats[-1]["messages"][-1], {"role": "user", "content": "say hi"})
        self.assertIs(f.chats[-1]["stream"], False)
        self.assertGreaterEqual(f.chats[-1]["max_tokens"], 512)     # a thinking model needs room to finish

    def test_status_names_the_model_file_not_its_path(self):
        f = self.fake()
        self.bridge_openai(f)
        status = " ".join(m["text"] for m in self.msgs("status"))
        self.assertIn("edge0-8b", status)
        self.assertNotIn("\\", status)
        self.assertIn("this PC", status)

    def test_out_of_tokens_while_thinking_is_a_plain_error_not_an_empty_reply(self):
        f = self.fake(finish="length")
        b = self.bridge_openai(f)
        with self.assertRaises(RuntimeError) as cm:
            b.send("hi")
        self.assertIn("ran out of tokens", str(cm.exception))
        self.assertEqual(self.msgs("say"), [])

    def bridge_openai(self, fake):
        from alnoe.bridge.ollama import OllamaBridge
        b = OllamaBridge(self.srv, base_url=fake.url + "/v1", api="openai")
        b.start()
        self.addCleanup(b.stop)
        return b


class TestPhoneAndAgentsReachIt(_Case):
    def test_agent_message_to_ollama_gets_an_answer(self):
        from alnoe.agent_door import AgentDoor
        f = self.fake()
        b = self.bridge(f)
        self.srv.register_bridge("ollama", b)
        state = Path(tempfile.mkdtemp(prefix="ohm1_olm_"))
        door = AgentDoor(self.srv, state, port=0)
        door.start()
        self.addCleanup(door.stop)
        door.post_say({"agent": "claude", "to": "ollama", "text": "quick check"})
        deadline = time.time() + 10
        while time.time() < deadline and not self.msgs("say"):
            time.sleep(0.1)
        self.assertEqual([m["text"] for m in self.msgs("say")], ["hello from the local model"])
        self.assertEqual(f.chats[-1]["messages"][-1]["content"], "[from claude] quick check")


class TestAppWiring(unittest.TestCase):
    def _app(self, url):
        from alnoe.app_core import AppController
        state = Path(tempfile.mkdtemp(prefix="ohm1_app_olm_"))
        c = AppController(state, port=0, ollama_url=url)
        c.set_mode("local")
        return c

    def test_registered_when_ollama_answers(self):
        f = _FakeOllama()
        self.addCleanup(f.close)
        c = self._app(f.url)
        c.start()
        self.addCleanup(c.stop)
        self.assertIn("ollama", c._server._bridges)

    def test_settings_point_the_local_seat_at_an_openai_server(self):
        from alnoe.app_core import AppController
        f = _FakeOllama()
        self.addCleanup(f.close)
        state = Path(tempfile.mkdtemp(prefix="ohm1_app_oai_"))
        (state / "app.json").write_text(json.dumps({"mode": "local", "local_model": {"api": "openai",
                                                    "url": f.url + "/v1"}}), encoding="utf-8")
        c = AppController(state, port=0, ollama_url="http://127.0.0.1:9")    # Ollama absent; the setting wins
        c.start()
        self.addCleanup(c.stop)
        bridge = c._server._bridges.get("ollama")
        self.assertIsNotNone(bridge)
        self.assertEqual((bridge.api, bridge.base_url), ("openai", f.url + "/v1"))

    def test_not_registered_when_ollama_is_absent(self):
        c = self._app("http://127.0.0.1:9")          # nothing listens on the discard port
        c.start()
        self.addCleanup(c.stop)
        self.assertNotIn("ollama", c._server._bridges)


if __name__ == "__main__":
    unittest.main()
