"""Checks git from the phone: status, commit and push with stale-state refusal and no force."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from alnoe.server import AlnoeServer

GIT = shutil.which("git")


def _git(cwd, *args, check=True):
    cp = subprocess.run([GIT, *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8")
    if check and cp.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {cp.stderr}")
    return cp.stdout.strip()


def _repo(with_remote=True, upstream=True):
    """A working repo with one commit on 'main'; optionally a bare remote 'origin' it tracks."""
    root = Path(tempfile.mkdtemp(prefix="s31_"))
    work = root / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _git(work, "config", "user.name", "Ohm1 Test")
    _git(work, "config", "user.email", "test@example.invalid")
    _git(work, "config", "commit.gpgsign", "false")
    (work / "readme.txt").write_text("hello\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "first")
    bare = None
    if with_remote:
        bare = root / "remote.git"
        _git(root, "init", "-q", "--bare", "-b", "main", str(bare))
        _git(work, "remote", "add", "origin", str(bare))
        if upstream:
            _git(work, "push", "-q", "-u", "origin", "main")
    return work, bare


def _commit(work, name, text, msg):
    (work / name).write_text(text, encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", msg)


@unittest.skipUnless(GIT, "needs git on PATH")
class TestStatus(unittest.TestCase):
    def setUp(self):
        from alnoe.workspace import git_ops
        self.g = git_ops

    def test_no_project_and_not_a_repo(self):
        self.assertEqual(self.g.status(None)["error"], "no_project")
        plain = Path(tempfile.mkdtemp(prefix="s31_plain_"))
        r = self.g.status(plain)
        self.assertEqual((r["ok"], r["error"]), (False, "not_a_repo"))
        self.assertTrue(r["message"].strip())

    def test_clean_repo(self):
        work, _ = _repo()
        r = self.g.status(work)
        self.assertTrue(r["ok"])
        self.assertEqual((r["branch"], r["upstream"], r["ahead"], r["behind"]), ("main", "origin/main", 0, 0))
        self.assertEqual(r["files"], [])
        self.assertIs(r["clean"], True)
        self.assertTrue(r["token"])

    def test_every_kind_of_change_is_listed_sorted(self):
        work, _ = _repo()
        _commit(work, "gone.txt", "x\n", "add gone")      # first: _commit's `git add -A` would sweep up the rest
        (work / "readme.txt").write_text("changed\n", encoding="utf-8")
        (work / "b_new.txt").write_text("new\n", encoding="utf-8")
        (work / "sub").mkdir()
        (work / "sub" / "a_new.txt").write_text("new\n", encoding="utf-8")
        (work / "gone.txt").unlink()
        r = self.g.status(work)
        got = {f["path"]: f["status"] for f in r["files"]}
        self.assertEqual(got, {"b_new.txt": "untracked", "gone.txt": "deleted", "readme.txt": "modified",
                               "sub/a_new.txt": "untracked"})
        self.assertEqual([f["path"] for f in r["files"]], sorted(got))
        self.assertIs(r["clean"], False)
        self.assertEqual(r["ahead"], 1)

    def test_token_changes_when_content_changes_but_the_list_does_not(self):
        work, _ = _repo()
        (work / "readme.txt").write_text("one\n", encoding="utf-8")
        t1 = self.g.status(work)["token"]
        self.assertEqual(self.g.status(work)["token"], t1, "same state, same token")
        (work / "readme.txt").write_text("two\n", encoding="utf-8")
        t2 = self.g.status(work)
        self.assertEqual([f["path"] for f in t2["files"]], ["readme.txt"])
        self.assertNotEqual(t2["token"], t1)

    def test_token_sees_edits_to_a_file_whose_name_looks_like_a_key(self):
        # Found by Claude reviewing the build: the name is scrubbed for display, and the token was hashing the file at
        # the scrubbed path (which does not exist), so an edit after looking went unnoticed.
        work, _ = _repo()
        f = work / ("sk-" + "a" * 20 + ".txt")
        f.write_text("seen\n", encoding="utf-8")
        t1 = self.g.status(work)
        self.assertNotIn("sk-" + "a" * 20, json.dumps(t1), "the key-looking name is still scrubbed for display")
        f.write_text("changed after looking\n", encoding="utf-8")
        self.assertNotEqual(self.g.status(work)["token"], t1["token"])

    def test_more_than_200_files_are_counted_not_listed(self):
        work, _ = _repo()
        for i in range(205):
            (work / f"f{i:03d}.txt").write_text("x", encoding="utf-8")
        r = self.g.status(work)
        self.assertEqual(len(r["files"]), 200)
        self.assertEqual(r["more_files"], 5)

    def test_detached_head_still_reports(self):
        work, _ = _repo()
        _git(work, "checkout", "-q", "--detach")
        r = self.g.status(work)
        self.assertTrue(r["ok"])
        self.assertIsNone(r["branch"])

    def test_git_never_waits_for_a_login_prompt(self):
        work, _ = _repo()
        real = subprocess.run
        envs = []

        def spy(*a, **kw):
            envs.append(kw.get("env"))
            return real(*a, **kw)
        with mock.patch("subprocess.run", side_effect=spy):
            self.g.status(work)
            self.g.push_preview(work)
        self.assertTrue(envs, "git_ops did not call git through subprocess.run")
        for env in envs:
            self.assertIsNotNone(env, "git must get an explicit environment")
            self.assertEqual(env.get("GIT_TERMINAL_PROMPT"), "0")
            self.assertEqual(env.get("GCM_INTERACTIVE"), "never")


@unittest.skipUnless(GIT, "needs git on PATH")
class TestCommit(unittest.TestCase):
    def setUp(self):
        from alnoe.workspace import git_ops
        self.g = git_ops

    def test_commits_everything_the_list_showed(self):
        work, _ = _repo()
        (work / "readme.txt").write_text("changed\n", encoding="utf-8")
        (work / "new.txt").write_text("new\n", encoding="utf-8")
        tok = self.g.status(work)["token"]
        r = self.g.commit(work, "Ship it\n\nfrom the phone", tok)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["subject"], "Ship it")
        self.assertEqual(r["files"], 2)
        self.assertEqual(r["short"], r["commit"][:7])
        self.assertEqual(_git(work, "log", "-1", "--format=%s"), "Ship it")
        self.assertEqual(_git(work, "status", "--porcelain"), "", "untracked files must be committed too")

    def test_stale_token_is_refused_and_nothing_is_committed(self):
        work, _ = _repo()
        (work / "readme.txt").write_text("seen\n", encoding="utf-8")
        tok = self.g.status(work)["token"]
        (work / "readme.txt").write_text("changed after looking\n", encoding="utf-8")
        head = _git(work, "rev-parse", "HEAD")
        r = self.g.commit(work, "msg", tok)
        self.assertEqual((r["ok"], r["error"]), (False, "changed"))
        self.assertIn("files", r["status"], "the fresh status comes back with the refusal")
        self.assertEqual(_git(work, "rev-parse", "HEAD"), head)

    def test_blank_message_is_refused(self):
        work, _ = _repo()
        (work / "x.txt").write_text("x", encoding="utf-8")
        tok = self.g.status(work)["token"]
        self.assertEqual(self.g.commit(work, "   \n ", tok)["error"], "empty_message")

    def test_nothing_to_commit(self):
        work, _ = _repo()
        tok = self.g.status(work)["token"]
        self.assertEqual(self.g.commit(work, "msg", tok)["error"], "nothing_to_commit")

    def test_message_is_never_run_as_shell(self):
        work, _ = _repo()
        (work / "x.txt").write_text("x", encoding="utf-8")
        tok = self.g.status(work)["token"]
        evil = 'fix"; echo pwned > pwned.txt; echo "'
        r = self.g.commit(work, evil, tok)
        self.assertTrue(r["ok"], r)
        self.assertFalse((work / "pwned.txt").exists())
        self.assertEqual(_git(work, "log", "-1", "--format=%s"), evil)

    def test_long_message_is_cut_not_refused(self):
        work, _ = _repo()
        (work / "x.txt").write_text("x", encoding="utf-8")
        tok = self.g.status(work)["token"]
        r = self.g.commit(work, "a" * 5000, tok)
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(_git(work, "log", "-1", "--format=%B").strip()), 2000)

    def test_hooks_still_run_and_can_refuse(self):
        work, _ = _repo()
        hook = work / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho 'hook says no' >&2\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        (work / "x.txt").write_text("x", encoding="utf-8")
        tok = self.g.status(work)["token"]
        head = _git(work, "rev-parse", "HEAD")
        r = self.g.commit(work, "msg", tok)
        self.assertEqual((r["ok"], r["error"]), (False, "git_failed"))
        self.assertIn("hook says no", r["message"])
        self.assertEqual(_git(work, "rev-parse", "HEAD"), head, "--no-verify must never be used")

    def test_detached_head_cannot_commit(self):
        work, _ = _repo()
        _git(work, "checkout", "-q", "--detach")
        (work / "x.txt").write_text("x", encoding="utf-8")
        tok = self.g.status(work)["token"]
        self.assertEqual(self.g.commit(work, "msg", tok)["error"], "detached")


@unittest.skipUnless(GIT, "needs git on PATH")
class TestPush(unittest.TestCase):
    def setUp(self):
        from alnoe.workspace import git_ops
        self.g = git_ops

    def test_preview_lists_the_commits_and_the_exact_command(self):
        work, _ = _repo()
        _commit(work, "a.txt", "a", "second")
        _commit(work, "b.txt", "b", "third")
        p = self.g.push_preview(work)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["command"], ["git", "push", "origin", "main"])
        self.assertEqual(p["command_text"], "git push origin main")
        self.assertEqual([c["subject"] for c in p["commits"]], ["third", "second"])
        self.assertEqual((p["branch"], p["remote"], p["upstream"]), ("main", "origin", "origin/main"))

    def test_push_sends_exactly_the_preview(self):
        work, bare = _repo()
        _commit(work, "a.txt", "a", "second")
        p = self.g.push_preview(work)
        r = self.g.push(work, p["token"])
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["pushed"], 1)
        self.assertEqual(_git(bare, "rev-parse", "main"), _git(work, "rev-parse", "HEAD"))

    def test_a_new_commit_after_the_preview_is_refused(self):
        work, bare = _repo()
        _commit(work, "a.txt", "a", "second")
        p = self.g.push_preview(work)
        _commit(work, "b.txt", "b", "unseen")
        remote_before = _git(bare, "rev-parse", "main")
        r = self.g.push(work, p["token"])
        self.assertEqual((r["ok"], r["error"]), (False, "changed"))
        self.assertIn("commits", r["preview"])
        self.assertEqual(_git(bare, "rev-parse", "main"), remote_before)

    def test_no_upstream_sets_it(self):
        work, bare = _repo(upstream=False)
        p = self.g.push_preview(work)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["command"], ["git", "push", "-u", "origin", "main"])
        self.assertIsNone(p["upstream"])
        self.assertEqual([c["subject"] for c in p["commits"]], ["first"])
        self.assertTrue(self.g.push(work, p["token"])["ok"])
        self.assertEqual(self.g.status(work)["upstream"], "origin/main")

    def test_nothing_to_push_no_remote_detached(self):
        work, _ = _repo()
        self.assertEqual(self.g.push_preview(work)["error"], "nothing_to_push")
        lonely, _ = _repo(with_remote=False)
        self.assertEqual(self.g.push_preview(lonely)["error"], "no_remote")
        _git(work, "checkout", "-q", "--detach")
        self.assertEqual(self.g.push_preview(work)["error"], "detached")

    def test_never_forces_a_rejected_push(self):
        work, bare = _repo()
        other = Path(tempfile.mkdtemp(prefix="s31_other_")) / "o"
        _git(other.parent, "clone", "-q", str(bare), str(other))
        _git(other, "config", "user.name", "Other")
        _git(other, "config", "user.email", "o@example.invalid")
        _commit(other, "theirs.txt", "t", "theirs")
        _git(other, "push", "-q", "origin", "main")
        theirs = _git(bare, "rev-parse", "main")
        _commit(work, "mine.txt", "m", "mine")
        p = self.g.push_preview(work)
        r = self.g.push(work, p["token"])
        self.assertEqual((r["ok"], r["error"]), (False, "git_failed"))
        self.assertTrue(r["message"].strip())
        self.assertEqual(_git(bare, "rev-parse", "main"), theirs, "their commit must survive")

    def test_preview_command_never_has_force_flags(self):
        work, _ = _repo()
        _commit(work, "a.txt", "a", "second")
        cmd = " ".join(self.g.push_preview(work)["command"])
        for bad in ("--force", "-f ", "--force-with-lease", "+", "--mirror", "--all", "--tags", "--delete"):
            self.assertNotIn(bad, cmd + " ")


# ---------------------------------------------------------------- routes


def _auth_headers(claim, method, path, body):
    ts = int(time.time())
    nonce = secrets.token_urlsafe(18)
    sign_key = hmac.new(claim["device_key"].encode("utf-8"), b"ohm1-sign-v1", hashlib.sha256).digest()
    body_hash = hashlib.sha256(body).hexdigest()
    message = f"{method}\n{path}\n{ts}\n{nonce}\n{body_hash}".encode("utf-8")
    signature = hmac.new(sign_key, message, hashlib.sha256).hexdigest()
    return {"X-Ohm-Device": claim["device_id"], "X-Ohm-Ts": str(ts), "X-Ohm-Nonce": nonce, "X-Ohm-Sig": signature}


@unittest.skipUnless(GIT, "needs git on PATH")
class TestRoutes(unittest.TestCase):
    def setUp(self):
        self.work, self.bare = _repo()
        self.srv = AlnoeServer(host="127.0.0.1", port=0, project_dir=str(self.work))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        qr = json.loads(self.srv.qr_store.issue_qr_payload("http://x", server_id=self.srv.server_id))
        req = urllib.request.Request(self.url("/pair/claim"), data=json.dumps(
            {"bootstrap_nonce": qr["bootstrap_nonce"], "device_name": "t"}).encode(),
            headers={"Content-Type": "application/json"})
        self.claim = json.loads(urllib.request.urlopen(req).read())

    def url(self, path):
        return f"http://127.0.0.1:{self.srv.server_port}{path}"

    def call(self, method, path, body=None, signed=True):
        data = json.dumps(body).encode() if body is not None else b""
        headers = {"Content-Type": "application/json"}
        if signed:
            headers.update(_auth_headers(self.claim, method, path, data))
        req = urllib.request.Request(self.url(path), data=data if method == "POST" else None, headers=headers,
                                     method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def person_lines(self):
        return [m["text"] for m in self.srv.stream.list_messages()
                if m.get("agent") == "person" and m.get("kind") == "status"]

    def test_unsigned_requests_are_refused(self):
        for method, path, body in (("GET", "/git/status", None), ("POST", "/git/commit", {"message": "m", "expect": "x"}),
                                   ("GET", "/git/push_preview", None), ("POST", "/git/push", {"expect": "x"})):
            code, body_ = self.call(method, path, body, signed=False)
            # Exactly 401 "unauthorized": a missing route (404) must not pass this check.
            self.assertEqual((code, body_.get("error")), (401, "unauthorized"), path)

    def test_status_commit_push_end_to_end(self):
        (self.work / "phone.txt").write_text("from the phone\n", encoding="utf-8")
        code, st = self.call("GET", "/git/status")
        self.assertEqual(code, 200)
        self.assertEqual([f["path"] for f in st["files"]], ["phone.txt"])
        self.assertEqual(st["busy_agents"], [])
        code, c = self.call("POST", "/git/commit", {"message": "From the phone", "expect": st["token"]})
        self.assertEqual(code, 200, c)
        self.assertTrue(any(t.startswith(f"Committed {c['short']} (phone): From the phone") for t in self.person_lines()),
                        self.person_lines())
        code, p = self.call("GET", "/git/push_preview")
        self.assertEqual(code, 200, p)
        code, r = self.call("POST", "/git/push", {"expect": p["token"]})
        self.assertEqual(code, 200, r)
        self.assertEqual(_git(self.bare, "rev-parse", "main"), _git(self.work, "rev-parse", "HEAD"))
        self.assertTrue(any(t.startswith("Pushed 1 commit") and "git push origin main" in t
                            for t in self.person_lines()), self.person_lines())

    def test_status_codes_for_refusals(self):
        (self.work / "a.txt").write_text("a", encoding="utf-8")
        _, st = self.call("GET", "/git/status")
        (self.work / "a.txt").write_text("changed", encoding="utf-8")
        self.assertEqual(self.call("POST", "/git/commit", {"message": "m", "expect": st["token"]})[0], 409)
        _, st = self.call("GET", "/git/status")
        self.assertEqual(self.call("POST", "/git/commit", {"message": " ", "expect": st["token"]})[0], 400)
        self.assertEqual(self.call("GET", "/git/push_preview")[0], 422)          # nothing to push yet
        self.assertEqual(self.person_lines(), [], "refusals are not recorded")

    def test_not_a_repo_is_422(self):
        self.srv.project_dir = str(Path(tempfile.mkdtemp(prefix="s31_plain_")))
        code, body = self.call("GET", "/git/status")
        self.assertEqual((code, body.get("error")), (422, "not_a_repo"))

    def test_busy_agents_are_named(self):
        class Busy:
            busy = True

            def send(self, text):
                pass
        self.srv.register_bridge("codex", Busy())
        _, st = self.call("GET", "/git/status")
        self.assertEqual(st["busy_agents"], ["codex"])


if __name__ == "__main__":
    unittest.main()
