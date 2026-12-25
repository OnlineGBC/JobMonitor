import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("AGENT_DATA_DIR", tempfile.mkdtemp())

from agent import approvals, code_change as cc  # noqa: E402
from agent.store import write_json  # noqa: E402

REAL_WORKTREE_ROOT = cc.WORKTREE_ROOT        # before any test patches it

GOOD_REVIEW = "VERDICT: MATCHES\nWHAT IT DOES: foo() now returns 2 instead of 1, so anything using it sees 2.\nCONCERNS: none"

PLAN = "SUMMARY: make foo return 2.\nFILES: agent/foo.py\nTESTS: update test_foo\nRISKS: none that I can see"

FILES = {
    "agent/__init__.py": "",
    "agent/foo.py": "def foo():\n    return 1\n",
    "agent/vault.py": "SECRET = 1\n",
    "agent/clearance.py": '"""Decides whether a posting needs a security clearance."""\n\n\ndef clearance_check(posting):\n    return "clearance" in posting\n',
    "agent/easy_apply.py": "def other():\n    return 1\n\n\ndef submit_application(page):\n    return 'checked'\n",
    "agent/answers.py": "BANNED_SCHOOLS = 'x'\n\n\ndef helper():\n    return 1\n",
    "tests/test_foo.py": ("import unittest\nfrom agent import foo\n\n\nclass T(unittest.TestCase):\n"
                          "    def test_foo(self):\n        self.assertEqual(foo.foo(), 1)\n"),
    "web_monitor_menu.py": ("class _R:\n    status_code = 200\n\n\nclass _C:\n    def get(self, path):\n        return _R()\n\n\n"
                            "class app:\n    @staticmethod\n    def test_client():\n        return _C()\n"),
    "requirements.txt": "flask\n",
    "monitors.yaml": "a: 1\n",
    ".gitignore": "__pycache__/\n",
}


def sh(*args, cwd):
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for rel, text in FILES.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        sh("init", "-q", cwd=self.root)
        sh("config", "user.email", "t@example.com", cwd=self.root)
        sh("config", "user.name", "t", cwd=self.root)
        sh("add", "-A", cwd=self.root)
        sh("commit", "-q", "-m", "base", cwd=self.root)
        self.launched, self.script, self.calls = [], [], []
        write_json(cc.FILE, [])

        self.review_calls = []
        self.review = (GOOD_REVIEW, 0.05)             # what the reviewer session replies (or an exception to raise)

        def runner(prompt, tools, model, budget, cwd, timeout):
            if tools == "Read":                       # the reviewer: kept apart from the planner and builder calls
                self.review_calls.append({"prompt": prompt, "tools": tools, "cwd": cwd})
                if isinstance(self.review, Exception):
                    raise self.review
                return self.review
            self.calls.append({"prompt": prompt, "tools": tools, "cwd": cwd})
            return self.script.pop(0)(Path(cwd))

        self.wt_root = Path(tempfile.mkdtemp())
        patches = [mock.patch.object(cc, "ROOT", self.root),
                   mock.patch.object(cc, "BOOT_MODULES", ("agent.foo",)),
                   mock.patch.object(cc, "WORKTREE_ROOT", self.wt_root),
                   mock.patch.object(cc, "LAUNCH", lambda cid, stage: self.launched.append((cid, stage))),
                   mock.patch.object(cc, "RUNNER", runner),
                   mock.patch("agent.code_change.reporter.enqueue", return_value="e1")]
        self.enqueue = patches[-1].start()
        for p in patches[:-1]:
            p.start()
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.addCleanup(lambda: shutil.rmtree(self.wt_root, ignore_errors=True))
        self.addCleanup(lambda: [cc._remove_worktree(r) for r in cc.all_changes()])
        self.addCleanup(lambda: write_json(cc.FILE, []))

    # helpers
    def new_change(self, request="make foo return 2"):
        cc.handle(f"CODE: {request}", "whatsapp")
        return cc.all_changes()[-1]["id"]

    def planned(self):
        cid = self.new_change()
        self.script.append(lambda wt: (PLAN, 0.1))
        cc.run_plan(cid)
        return cid

    def built(self, edit, rounds=None):
        cid = self.planned()
        cc.handle(f"CODE GO {cid}", "whatsapp")
        self.script.extend(rounds or [edit])
        cc.run_build(cid)
        return cid

    def status(self, cid):
        return cc.get(cid)["status"]

    def last_wa(self):
        return self.enqueue.call_args

    def wa_text(self):
        """The WhatsApp text of the last report (with buttons it is wa_text; otherwise the body)."""
        c = self.enqueue.call_args
        return c.kwargs.get("wa_text") or c.args[2]


def good_edit(wt):
    (wt / "agent" / "foo.py").write_text("def foo():\n    return 2\n", encoding="utf-8")
    (wt / "tests" / "test_foo.py").write_text(FILES["tests/test_foo.py"].replace("), 1)", "), 2)"), encoding="utf-8")
    return "Changed foo to return 2 and updated its test.", 0.5


class Words(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(cc.parse("CODE: make it shorter"), ("request", "make it shorter"))
        self.assertEqual(cc.parse("  code :  two\nlines"), ("request", "two\nlines"))
        self.assertEqual(cc.parse("CODE GO 0123abcd"), ("go", "0123abcd"))
        self.assertEqual(cc.parse("code no 0123ABCD."), ("no", "0123abcd"))
        self.assertEqual(cc.parse("CODE TEST 0123abcd"), ("test", "0123abcd"))
        self.assertEqual(cc.parse("CODE MERGE 0123abcd k7p2"), ("merge", ("0123abcd", "K7P2")))
        self.assertEqual(cc.parse("code merge 0123abcd"), ("merge", ("0123abcd", None)))
        self.assertEqual(cc.parse("CODE UNDO 0123abcd"), ("undo", "0123abcd"))
        self.assertEqual(cc.parse("code diff 0123ABCD."), ("diff", "0123abcd"))
        self.assertIsNone(cc.parse("CODE DIFF"))
        self.assertIsNone(cc.parse("CODE MERGE"))
        self.assertEqual(cc.parse("CODE 0123ABCD: skip it silently"), ("answer", ("0123abcd", "skip it silently")))
        self.assertEqual(cc.parse("code: 0123abcd: hmm"), ("request", "0123abcd: hmm"))
        for text in ("hello", "make the code shorter", "CODE GO", "CODE GO xyz", "CODE:", "decode: x", ""):
            self.assertIsNone(cc.parse(text), text)

    def test_the_diff_checks(self):
        names = [["M", "agent/vault.py"], ["M", "requirements.txt"], ["D", "tests/test_foo.py"], ["M", "agent/foo.py"],
                 ["A", ".env"], ["D", "agent/answers.py"], ["M", "tests/test_code_change.py"], ["R100", "agent/foo.py", "x/y.py"]]
        text = " ".join(cc.check_files(names))
        for bad in ("agent/vault.py is protected", "requirements.txt is outside", "tests/test_foo.py: deleting",
                    ".env is outside", "agent/answers.py: deleting", "test_code_change.py is protected", "x/y.py is outside"):
            self.assertIn(bad, text)
        self.assertNotIn("agent/foo.py is", text)
        diff = ("diff --git a/agent/easy_apply.py b/agent/easy_apply.py\n--- a/agent/easy_apply.py\n+++ b/agent/easy_apply.py\n"
                "@@ -5,2 +5,2 @@ def submit_application(page):\n-    return 'checked'\n+    return 'skipped'\n"
                "@@ -1,1 +1,1 @@ def other():\n-    return 1\n+    return 2\n")
        self.assertEqual(len(cc.check_hunks(diff)), 1)
        ok = diff.split("@@ -1,1")[0].replace("def submit_application(page):", "def other():")
        self.assertEqual(cc.check_hunks(ok), [])
        self.assertTrue(cc.risky_lines("+++ b/agent/x.py\n+import subprocess\n+x = 1\n"))
        self.assertEqual(cc.risky_lines("+++ b/agent/x.py\n+x = 1\n-import subprocess\n"), [])


class Commands(Base):
    def test_only_whatsapp_can_start_or_move_a_change(self):
        self.assertIn("WhatsApp", cc.handle("CODE: change something", "gmail"))
        self.assertEqual(cc.all_changes(), [])
        self.assertIsNone(cc.handle("make foo return 2", "whatsapp"))      # not a CODE message: left to the reply reader

    def test_a_request_starts_planning_and_only_one_runs_at_a_time(self):
        msg = cc.handle("CODE: make foo return 2", "whatsapp")
        cid = cc.all_changes()[0]["id"]
        self.assertIn(cid, msg)
        self.assertEqual(self.launched, [(cid, "plan")])
        self.assertEqual(self.status(cid), "PLANNING")
        self.assertIn("at a time", cc.handle("CODE: another", "whatsapp").lower())
        self.assertEqual(len(cc.all_changes()), 1)
        self.assertTrue(cc.running())

    def test_a_dead_session_does_not_block_forever(self):
        cid = self.new_change()
        old = time.time() - cc.STALE_SECONDS - 5
        cc._update(cid, updated=old)
        cc.all_changes()                                   # _update stamps now; put the old time back
        recs = cc.all_changes()
        recs[0]["updated"] = old
        write_json(cc.FILE, recs)
        self.assertFalse(cc.running())
        self.assertNotIn("at a time", cc.handle("CODE: next", "whatsapp").lower())

    def test_too_long_a_request_is_refused(self):
        self.assertIn("limit", cc.handle("CODE: " + "x" * 2000, "whatsapp"))
        self.assertEqual(cc.all_changes(), [])

    def test_go_only_works_on_a_plan_that_is_ready(self):
        cid = self.new_change()
        self.assertIn("cannot be approved", cc.handle(f"CODE GO {cid}", "whatsapp"))
        self.assertIn("No code change", cc.handle("CODE GO deadbeef", "whatsapp"))

    def test_through_the_reply_handler(self):
        self.assertTrue(approvals.handle_reply("CODE: make foo return 2", "text", "whatsapp"))
        self.assertEqual(len(cc.all_changes()), 1)
        self.assertEqual(self.last_wa().args[1], "Code change")
        self.assertFalse(self.last_wa().kwargs["email"])                  # the acknowledgement stays on WhatsApp
        approvals.handle_reply("CODE: another one", "text", "gmail")      # an emailed copy is refused
        self.assertEqual(len(cc.all_changes()), 1)
        self.assertIn("WhatsApp", self.wa_text())


class Planning(Base):
    def test_a_plan_is_reported_on_whatsapp_only_with_buttons(self):
        cid = self.planned()
        self.assertEqual(self.status(cid), "PLAN READY")
        kw = self.last_wa().kwargs
        self.assertEqual([b[0] for b in kw["buttons"]], [f"CODE GO {cid}", f"CODE NO {cid}"])
        self.assertFalse(kw["email"])
        self.assertIn("make foo return 2", self.wa_text())
        self.assertNotIn("email", self.wa_text().lower())
        self.assertTrue((cc._worktree_path(cid) / "agent" / "foo.py").exists())
        self.assertEqual(self.calls[0]["tools"], "Read,Grep,Glob")         # the planner can only read

    def test_a_planner_that_cannot_plan_fails_cleanly(self):
        cid = self.new_change()
        self.script.append(lambda wt: ("CANNOT: that touches the vault", 0.05))
        cc.run_plan(cid)
        self.assertEqual(self.status(cid), "FAILED")
        self.assertIn("vault", self.wa_text())
        self.assertFalse(cc._worktree_path(cid).exists())

    def test_approving_launches_the_build(self):
        cid = self.planned()
        self.assertIn("Building", cc.handle(f"CODE GO {cid}", "whatsapp"))
        self.assertEqual(self.launched[-1], (cid, "build"))
        self.assertEqual(self.status(cid), "BUILDING")


class Building(Base):
    def test_a_good_change_is_built_tested_and_committed_but_not_merged(self):
        cid = self.built(good_edit)
        rec = cc.get(cid)
        self.assertEqual(rec["status"], "READY")
        self.assertIn("tests passed", rec["tests"])
        self.assertEqual(sorted(rec["files"]), ["agent/foo.py", "tests/test_foo.py"])
        self.assertEqual(self.calls[-1]["tools"], "Read,Grep,Glob,Edit,Write")
        log = subprocess.run(["git", "log", "--oneline", f"chat/{cid}"], cwd=str(self.root), capture_output=True,
                             text=True).stdout
        self.assertIn(f"Chat change {cid}", log)
        self.assertEqual((self.root / "agent" / "foo.py").read_text(), FILES["agent/foo.py"])    # live code untouched
        self.assertFalse(self.last_wa().kwargs["email"])                                           # WhatsApp only
        self.assertIn("NOT merged", self.wa_text())
        self.assertIn(f"CODE DIFF {cid}", self.wa_text())                                          # how to read the code
        self.assertIn("Reviewer: matches the plan", self.wa_text())
        self.assertIn("foo() now returns 2", self.wa_text())
        self.assertLessEqual(len(self.wa_text()), 1000)

    def hold(self, edit, status):
        with mock.patch.object(cc, "run_tests", side_effect=AssertionError("tests must not run")):
            cid = self.built(edit)
        self.assertEqual(self.status(cid), status)
        return cid

    def test_a_protected_file_blocks_the_change(self):
        def edit(wt):
            (wt / "agent" / "vault.py").write_text("SECRET = 2\n")
            return "done", 0.1
        cid = self.hold(edit, "BLOCKED")
        self.assertIn("protected", self.wa_text())
        self.assertFalse(self.last_wa().kwargs["email"])
        self.assertTrue(cc.get(cid)["problems"])

    def test_a_protected_function_blocks_the_change(self):
        def edit(wt):
            p = wt / "agent" / "easy_apply.py"
            p.write_text(p.read_text().replace("'checked'", "'skipped'"))
            return "done", 0.1
        self.hold(edit, "BLOCKED")

    def test_an_unprotected_function_in_the_same_file_is_fine(self):
        def edit(wt):
            p = wt / "agent" / "easy_apply.py"
            p.write_text(p.read_text().replace("def other():\n    return 1", "def other():\n    return 2"))
            return "done", 0.1
        cid = self.built(edit)
        self.assertEqual(self.status(cid), "READY")

    def test_files_outside_the_allowed_folders_and_deleted_tests_block_the_change(self):
        for name, edit in {
            "requirements": lambda wt: (wt / "requirements.txt").write_text("flask\nevil\n"),
            "yaml": lambda wt: (wt / "monitors.yaml").write_text("a: 2\n"),
            "new .env": lambda wt: (wt / ".env").write_text("K=1\n"),
            "deleted test": lambda wt: (wt / "tests" / "test_foo.py").unlink(),
        }.items():
            with self.subTest(name), mock.patch.object(cc, "run_tests", side_effect=AssertionError("must not run")):
                cid = self.planned()
                cc.handle(f"CODE GO {cid}", "whatsapp")
                self.script.append(lambda wt, e=edit: (e(wt), ("done", 0.1))[1])
                cc.run_build(cid)
                self.assertEqual(self.status(cid), "BLOCKED")
                cc._remove_worktree(cc.get(cid))
                write_json(cc.FILE, [])

    def test_a_change_with_no_edits_fails(self):
        cid = self.built(lambda wt: ("I looked and changed nothing.", 0.1))
        self.assertEqual(self.status(cid), "FAILED")

    def test_risky_calls_hold_the_change_for_review_and_test_runs_after(self):
        def edit(wt):
            p = wt / "agent" / "foo.py"
            p.write_text("import subprocess\n\ndef foo():\n    return 1\n")
            return "added an import", 0.1
        cid = self.hold(edit, "NEEDS REVIEW")
        self.assertIn("subprocess", " ".join(cc.get(cid)["problems"]))
        self.assertEqual([b[0] for b in self.last_wa().kwargs["buttons"]], [f"CODE NO {cid}", f"CODE TEST {cid}"])
        self.assertIn("Running the tests", cc.handle(f"CODE TEST {cid}", "whatsapp"))
        self.assertEqual(self.launched[-1], (cid, "test"))
        cc.run_test_only(cid)
        self.assertEqual(self.status(cid), "READY")

    def test_failing_tests_are_repaired_in_the_next_round(self):
        def broken(wt):
            (wt / "agent" / "foo.py").write_text("def foo():\n    return 3\n")
            return "changed foo", 0.1

        def fixed(wt):
            (wt / "agent" / "foo.py").write_text("def foo():\n    return 1\n")
            (wt / "agent" / "bar.py").write_text("X = 1\n")
            return "restored foo, added bar", 0.1
        cid = self.built(None, rounds=[broken, fixed])
        self.assertEqual(self.status(cid), "READY")
        self.assertEqual(len(self.calls) - 1, 2)                              # the planner call, then two builds
        self.assertIn("tests failed", self.calls[-1]["prompt"].lower())

    def test_tests_that_never_pass_end_failed_after_two_repairs(self):
        def broken(wt):
            (wt / "agent" / "foo.py").write_text("def foo():\n    return 3\n")
            return "changed foo", 0.1
        cid = self.built(None, rounds=[broken, broken, broken])
        self.assertEqual(self.status(cid), "FAILED")
        self.assertEqual(len(self.calls) - 1, cc.MAX_ROUNDS)

    def test_the_tests_run_without_secrets(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen.update(kw["env"])
            return subprocess.CompletedProcess(cmd, 0, "Ran 3 tests in 0.1s\n\nOK\n", "")
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-x", "SMTP_PASSWORD": "p"}), \
                mock.patch("agent.code_change.subprocess.run", fake_run):
            ok, summary, _ = cc.run_tests(self.root)
        self.assertTrue(ok)
        self.assertEqual(summary, "all 3 tests passed")
        self.assertNotIn("ANTHROPIC_API_KEY", seen)
        self.assertNotIn("SMTP_PASSWORD", seen)
        self.assertIn("AGENT_DATA_DIR", seen)


class GoalPlanning(Base):
    def question(self, text="QUESTION: Skip it, or ask you first?\nOPTIONS: skip it | ask me first"):
        cid = self.new_change("skip jobs that need a security clearance")
        self.script.append(lambda wt: (text, 0.05))
        cc.run_plan(cid)
        return cid

    def test_the_planner_is_given_a_code_map_search_hits_and_the_files(self):
        cid = self.new_change("when a posting requires a security clearance, skip it")
        self.script.append(lambda wt: (PLAN, 0.05))
        cc.run_plan(cid)
        prompt = self.calls[0]["prompt"]
        self.assertIn("agent/clearance.py: Decides whether a posting needs a security clearance. [clearance_check]", prompt)
        self.assertIn("agent/clearance.py:4:def clearance_check", prompt)       # a line that mentions a word of the goal
        self.assertIn("tests/test_foo.py", prompt)                                # the file list
        self.assertIn("BEHAVIOR:", prompt)

    def test_the_map_leaves_out_tests_and_the_search_leaves_out_tests(self):
        wt, _ = cc._make_worktree("aaaa0000")
        self.addCleanup(lambda: cc._remove_worktree({"id": "aaaa0000"}))
        self.assertNotIn("test_foo", cc._code_map(wt))
        self.assertNotIn("tests/", cc._search_hits(wt, "foo equals"))

    def test_a_behavior_plan_is_accepted(self):
        cid = self.new_change()
        self.script.append(lambda wt: ("BEHAVIOR: it skips them.\nFILES: agent/foo.py\nTESTS: t\nRISKS: none", 0.05))
        cc.run_plan(cid)
        self.assertEqual(self.status(cid), "PLAN READY")

    def test_the_options_are_the_first_line_only_and_button_sized(self):
        q, options = cc.parse_question("QUESTION: Which one?\nOPTIONS: Match by job ID | A very long label that goes on | Tell me\n"
                                       "Match by job ID: explained here\nTell me: explained there")
        self.assertEqual(q, "Which one?")
        self.assertEqual(options, ["Match by job ID", "A very long label tha…", "Tell me"][:1] + [options[1], "Tell me"])
        self.assertTrue(all(len(o) <= 20 for o in options))
        self.assertEqual(len(options), 3)

    def test_a_question_waits_for_his_answer_with_buttons(self):
        cid = self.question()
        self.assertEqual(self.status(cid), "NEEDS ANSWER")
        kw = self.last_wa().kwargs
        self.assertEqual([b[1] for b in kw["buttons"]], ["skip it", "ask me first", "Cancel"])
        self.assertEqual(kw["buttons"][0][0], f"CODE {cid}: skip it")
        self.assertFalse(kw["email"])
        self.assertIn("Skip it, or ask you first?", self.wa_text())
        self.assertFalse(cc.running())                        # waiting on him is not "busy"
        self.assertTrue(cc.handle("CODE: something else", "whatsapp").startswith("Got it"))

    def test_three_options_make_three_buttons_and_none_makes_none(self):
        cid = self.question("QUESTION: Which?\nOPTIONS: a | b | c")
        self.assertEqual([b[1] for b in self.last_wa().kwargs["buttons"]], ["a", "b", "c"])
        write_json(cc.FILE, [])
        self.question("QUESTION: How should it work?")
        self.assertNotIn("buttons", self.last_wa().kwargs)

    def test_the_answer_starts_planning_again_with_the_answer_in_the_prompt(self):
        cid = self.question()
        self.assertIn("Planning change", cc.handle(f"CODE {cid}: skip it", "whatsapp"))
        self.assertEqual(self.status(cid), "PLANNING")
        self.assertEqual(self.launched[-1], (cid, "plan"))
        self.script.append(lambda wt: (PLAN, 0.05))
        cc.run_plan(cid)
        self.assertEqual(self.status(cid), "PLAN READY")
        prompt = self.calls[-1]["prompt"]
        self.assertIn("You asked: Skip it, or ask you first?", prompt)
        self.assertIn("He answered: skip it", prompt)
        self.assertEqual(len([c for c in subprocess.run(["git", "worktree", "list"], cwd=str(self.root), capture_output=True,
                                                          text=True).stdout.splitlines() if cid in c]), 1)   # one working copy, reused

    def test_answers_only_count_for_a_waiting_question(self):
        cid = self.new_change()
        self.assertIn("not waiting", cc.handle(f"CODE {cid}: yes", "whatsapp"))
        self.assertIn("No code change", cc.handle("CODE deadbeef: yes", "whatsapp"))
        cid2 = self.question()
        self.assertIn("limit", cc.handle(f"CODE {cid2}: " + "x" * 600, "whatsapp"))

    def test_an_old_question_expires(self):
        cid = self.question()
        cc._update(cid, asked=time.time() - cc.ANSWER_EXPIRES - 5)
        self.assertIn("cancelled", cc.handle(f"CODE {cid}: skip it", "whatsapp"))
        self.assertEqual(self.status(cid), "REJECTED")

    def test_after_two_answers_it_must_plan_and_a_third_question_fails(self):
        cid = self.question()
        cc.handle(f"CODE {cid}: one", "whatsapp")
        self.script.append(lambda wt: ("QUESTION: And another?\nOPTIONS: x | y", 0.05))
        cc.run_plan(cid)
        self.assertEqual(self.status(cid), "NEEDS ANSWER")
        cc.handle(f"CODE {cid}: two", "whatsapp")
        self.script.append(lambda wt: ("QUESTION: One more?", 0.05))
        cc.run_plan(cid)
        self.assertIn("may not ask any more", self.calls[-1]["prompt"])
        self.assertEqual(self.status(cid), "FAILED")
        self.assertIn("more detail", self.wa_text())

    def test_a_question_can_be_cancelled(self):
        cid = self.question()
        self.assertIn("cancelled", cc.handle(f"CODE NO {cid}", "whatsapp"))
        self.assertFalse(cc._worktree_path(cid).exists())


class Isolation(Base):
    def test_sessions_are_denied_the_home_and_project_folders(self):
        rules = cc._deny_rules()
        home = cc._rule_path(Path.home().resolve())
        self.assertIn(f"Read({home}/**)", rules)
        self.assertIn(f"Edit({home}/**)", rules)
        self.assertIn(f"Read({cc._rule_path(self.root.resolve())}/**)", rules)
        self.assertEqual(cc._rule_path(Path("C:/Users/raja")), "//c/Users/raja")

    def test_a_working_copy_inside_a_denied_folder_is_refused(self):
        inside = Path.home() / "somewhere"
        with self.assertRaises(cc.CodeChangeError) as ctx:
            cc._claude("x", "Read", "m", 1.0, inside, 5)
        self.assertIn("not allowed to read", str(ctx.exception))

    def test_the_command_denies_shell_web_and_unlisted_writes(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, '{"result": "ok", "total_cost_usd": 0.1}', "")
        with mock.patch("agent.code_change.subprocess.run", fake_run), \
                mock.patch.object(cc, "_guarded_folders", return_value=[Path("Z:/nowhere")]):
            cc._claude("x", "Read,Grep,Glob", "m", 1.0, self.wt_root, 5)
        denied = seen["cmd"][seen["cmd"].index("--disallowedTools") + 1].split(",")
        for tool in ("Bash", "WebFetch", "WebSearch", "Edit", "Write"):      # a read-only session may not edit
            self.assertIn(tool, denied)
        self.assertIn("--bare", seen["cmd"])

    def test_the_working_copy_lives_outside_the_home_folder(self):
        for folder in cc._guarded_folders():
            self.assertNotIn(folder, REAL_WORKTREE_ROOT.resolve().parents)
            self.assertNotEqual(folder, REAL_WORKTREE_ROOT.resolve())

    def test_the_sessions_are_given_the_file_list_but_not_the_resumes(self):
        (self.root / "resumes").mkdir()
        (self.root / "resumes" / "me.txt").write_text("x")
        sh("add", "-A", cwd=self.root)
        sh("commit", "-q", "-m", "r", cwd=self.root)
        cid = self.planned()
        prompt = self.calls[0]["prompt"]
        self.assertIn("agent/foo.py", prompt)
        self.assertNotIn("resumes/me.txt", prompt)


def head(root):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True, text=True).stdout.strip()


def commit_in(root, rel, text, msg="main moves on"):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    sh("add", "-A", cwd=root)
    sh("commit", "-q", "-m", msg, cwd=root)


class Merging(Base):
    def setUp(self):
        super().setUp()
        self.pushes = []
        for p in (mock.patch.object(cc, "PUSH", lambda: (self.pushes.append(1) or True, "")),
                  mock.patch.object(cc, "_restart_note", lambda files, since: "NOTE: restart check"),
                  mock.patch.object(cc, "_after_merge", lambda files, since, baseline: ("ok", "NOTE: restart check")),
                  mock.patch.object(cc, "_web_ui_healthy", lambda: True),
                  mock.patch.object(cc, "_ensure_web_ui", lambda: True),
                  mock.patch.object(cc, "_agents_running", lambda: False),
                  mock.patch("agent.code_change.time.sleep", lambda s: None)):
            p.start()

    def ready(self):
        cid = self.built(good_edit)
        self.assertEqual(self.status(cid), "READY")
        return cid

    def merged(self, cid):
        cc.handle(f"CODE MERGE {cid} {cc.get(cid)['merge_code']}", "whatsapp")
        cc.run_merge(cid)

    def foo(self):
        return (self.root / "agent" / "foo.py").read_text()

    # -- the confirm code
    def test_the_built_report_carries_a_typed_confirm_code(self):
        cid = self.ready()
        rec = cc.get(cid)
        self.assertEqual(len(rec["merge_code"]), 4)
        self.assertTrue(all(c in cc.CODE_ALPHABET for c in rec["merge_code"]))
        self.assertIn(f"CODE MERGE {cid} {rec['merge_code']}", self.wa_text())
        self.assertLessEqual(len(self.wa_text()), 1000)
        self.assertGreater(rec["merge_expires"], time.time() + 5 * 3600)
        self.assertEqual([b[1] for b in self.last_wa().kwargs["buttons"]], ["Discard"])   # no tap can merge

    def test_asking_without_a_code_issues_a_fresh_one_and_only_for_a_ready_change(self):
        cid = self.ready()
        old = cc.get(cid)["merge_code"]
        msg = cc.handle(f"CODE MERGE {cid}", "whatsapp")
        new = cc.get(cid)["merge_code"]
        self.assertIn(f"CODE MERGE {cid} {new}", msg)
        self.assertEqual(self.status(cid), "READY")
        other = self.new_change()
        self.assertIn("only a change that is built and tested", cc.handle(f"CODE MERGE {other}", "whatsapp"))

    def test_wrong_codes_expiry_and_the_third_strike(self):
        cid = self.ready()
        good = cc.get(cid)["merge_code"]
        bad = "ZZZZ" if good != "ZZZZ" else "YYYY"
        self.assertIn("2 tries left", cc.handle(f"CODE MERGE {cid} {bad}", "whatsapp"))
        self.assertIn("1 tries left", cc.handle(f"CODE MERGE {cid} {bad}", "whatsapp"))
        self.assertIn("now void", cc.handle(f"CODE MERGE {cid} {bad}", "whatsapp"))
        self.assertIn("no valid code", cc.handle(f"CODE MERGE {cid} {good}", "whatsapp"))   # even the right one is void now
        self.assertEqual(self.status(cid), "READY")
        fresh = cc._new_merge_code(cid)
        cc._update(cid, merge_expires=time.time() - 1)                                        # expired
        self.assertIn("no valid code", cc.handle(f"CODE MERGE {cid} {fresh}", "whatsapp"))
        self.assertEqual(self.launched[-1][1], "build")                                       # nothing was launched to merge

    def test_the_right_code_starts_a_merge_that_holds_everything_else_off(self):
        cid = self.ready()
        self.assertIn("Merging change", cc.handle(f"CODE MERGE {cid} {cc.get(cid)['merge_code'].lower()}", "whatsapp"))
        self.assertEqual(self.status(cid), "MERGING")
        self.assertEqual(self.launched[-1], (cid, "merge"))
        self.assertIsNone(cc.get(cid)["merge_code"])                     # a code works once
        self.assertTrue(cc.holding_agents())
        self.assertTrue(cc.running())
        self.assertIn("at a time", cc.handle("CODE: something else", "whatsapp").lower())

    # -- the merge
    def test_a_confirmed_merge_lands_pushes_and_cleans_up(self):
        cid = self.ready()
        self.merged(cid)
        self.assertEqual(self.status(cid), "MERGED")
        self.assertIn("return 2", self.foo())
        parents = subprocess.run(["git", "rev-list", "--parents", "-n", "1", "HEAD"], cwd=str(self.root),
                                 capture_output=True, text=True).stdout.split()
        self.assertEqual(len(parents), 3)                                # a merge commit: commit + two parents
        self.assertEqual(head(self.root), cc.get(cid)["merge_commit"])
        self.assertEqual(self.pushes, [1])
        self.assertFalse(cc._worktree_path(cid).exists())
        self.assertNotIn(f"chat/{cid}", subprocess.run(["git", "branch"], cwd=str(self.root), capture_output=True, text=True).stdout)
        self.assertIn("pushed to GitHub", self.wa_text())
        self.assertIn("NOTE: restart check", self.wa_text())
        self.assertIn(f"CODE UNDO {cid}", self.wa_text())
        self.assertFalse(cc.holding_agents())

    def test_a_failed_push_is_reported_plainly(self):
        cid = self.ready()
        with mock.patch.object(cc, "PUSH", lambda: (False, "no route to host")):
            self.merged(cid)
        self.assertEqual(self.status(cid), "MERGED")
        self.assertFalse(cc.get(cid)["pushed"])
        self.assertIn("push to GitHub FAILED", self.wa_text())
        self.assertIn("no route to host", self.wa_text())

    def test_it_waits_for_the_agent_processes_to_finish(self):
        cid = self.ready()
        answers_ = iter([True, True, False])
        with mock.patch.object(cc, "_agents_running", lambda: next(answers_)):
            self.merged(cid)
        self.assertEqual(self.status(cid), "MERGED")

    def test_it_gives_up_if_the_agents_never_finish(self):
        cid = self.ready()
        with mock.patch.object(cc, "_agents_running", lambda: True), mock.patch.object(cc, "IDLE_WAIT", -1):
            self.merged(cid)
        self.assertEqual(self.status(cid), "READY")
        self.assertIn("still in progress", self.wa_text())
        self.assertIn("return 1", self.foo())

    def test_uncommitted_edits_to_a_file_it_changes_stop_the_merge(self):
        cid = self.ready()
        (self.root / "agent" / "foo.py").write_text("def foo():\n    return 99  # my edit\n")
        self.merged(cid)
        self.assertEqual(self.status(cid), "READY")
        self.assertIn("uncommitted edits", self.wa_text())
        self.assertIn("my edit", self.foo())                              # his edit is untouched

    def test_uncommitted_edits_to_other_files_do_not_stop_it(self):
        cid = self.ready()
        (self.root / "requirements.txt").write_text("flask\nmine\n")
        self.merged(cid)
        self.assertEqual(self.status(cid), "MERGED")
        self.assertIn("mine", (self.root / "requirements.txt").read_text())

    def test_main_moving_on_unrelated_files_is_merged_after_a_combined_test_run(self):
        cid = self.ready()
        commit_in(self.root, "agent/other.py", "X = 1\n")
        with mock.patch.object(cc, "run_tests", wraps=cc.run_tests) as rt:
            self.merged(cid)
        self.assertEqual(self.status(cid), "MERGED")
        self.assertEqual(rt.call_count, 1)
        self.assertNotEqual(Path(rt.call_args.args[0]).resolve(), self.root.resolve())     # tested in a scratch copy
        self.assertTrue((self.root / "agent" / "other.py").exists())

    def test_main_changing_the_same_file_stops_the_merge(self):
        cid = self.ready()
        commit_in(self.root, "agent/foo.py", "def foo():\n    return 5\n")
        before = head(self.root)
        self.merged(cid)
        self.assertEqual(self.status(cid), "READY")
        self.assertIn("main changed these files", self.wa_text())
        self.assertEqual(head(self.root), before)

    def test_tests_that_fail_on_the_combined_code_stop_the_merge_before_main_is_touched(self):
        cid = self.ready()
        commit_in(self.root, "tests/test_other.py", "import unittest\nfrom agent import foo\n\n\nclass T(unittest.TestCase):\n"
                  "    def test_other(self):\n        self.assertEqual(foo.foo(), 1)\n")
        before = head(self.root)
        self.merged(cid)
        self.assertEqual(self.status(cid), "READY")
        self.assertIn("tests fail on the combined code", self.wa_text())
        self.assertEqual(head(self.root), before)
        self.assertIn("return 1", self.foo())
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=str(self.root), capture_output=True,
                                        text=True).stdout.strip(), "")

    def test_a_branch_that_moved_after_testing_is_refused(self):
        cid = self.ready()
        wt = cc._worktree_path(cid)
        (wt / "agent" / "extra.py").write_text("Y = 1\n")
        sh("add", "-A", cwd=wt)
        sh("commit", "-q", "-m", "sneaky", cwd=wt)
        self.merged(cid)
        self.assertEqual(self.status(cid), "READY")
        self.assertIn("not the commit that was tested", self.wa_text())

    def test_the_protected_path_check_is_run_again_at_merge_time(self):
        cid = self.ready()
        with mock.patch.object(cc, "PROTECTED_FILES", cc.PROTECTED_FILES | {"agent/foo.py"}):
            self.merged(cid)
        self.assertEqual(self.status(cid), "READY")
        self.assertIn("safety checks refuse it", self.wa_text())

    def test_a_crash_in_the_merge_step_keeps_the_built_change(self):
        cid = self.ready()
        cc.handle(f"CODE MERGE {cid} {cc.get(cid)['merge_code']}", "whatsapp")
        with mock.patch.object(cc, "_wait_idle", side_effect=RuntimeError("boom")):
            self.assertEqual(cc.main(["run", cid, "merge"]), 1)
        self.assertEqual(self.status(cid), "READY")
        self.assertTrue(cc._worktree_path(cid).exists())

    # -- the web UI must start from the merged code
    def test_a_merge_that_would_stop_the_web_ui_starting_is_refused(self):
        cid = self.ready()
        before = head(self.root)
        with mock.patch.object(cc, "BOOT_MODULES", ("agent.nope",)):
            self.merged(cid)
        self.assertEqual(self.status(cid), "READY")
        self.assertIn("web UI would not start", self.wa_text())
        self.assertEqual(head(self.root), before)
        self.assertEqual(self.pushes, [])

    def test_the_boot_check_also_guards_a_merge_after_main_moved(self):
        cid = self.ready()
        commit_in(self.root, "agent/other.py", "X = 1\n")
        before = head(self.root)
        with mock.patch.object(cc, "BOOT_MODULES", ("agent.nope",)):
            self.merged(cid)
        self.assertEqual(self.status(cid), "READY")
        self.assertIn("web UI would not start", self.wa_text())
        self.assertEqual(head(self.root), before)
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=str(self.root), capture_output=True,
                                        text=True).stdout.strip(), "")

    def test_when_main_has_not_moved_the_suite_is_not_run_again(self):
        cid = self.ready()
        with mock.patch.object(cc, "run_tests", side_effect=AssertionError("the suite already passed on this code")):
            self.merged(cid)
        self.assertEqual(self.status(cid), "MERGED")

    def test_a_web_ui_that_never_comes_back_is_reverted_automatically(self):
        cid = self.ready()
        started = []
        with mock.patch.object(cc, "_after_merge", lambda files, since, baseline: ("dead", "gone")), \
                mock.patch.object(cc, "_ensure_web_ui", lambda: started.append(1) or True):
            self.merged(cid)
        self.assertEqual(self.status(cid), "UNDONE")
        self.assertTrue(cc.get(cid)["auto_reverted"])
        self.assertIn("return 1", self.foo())                            # the old code is back
        self.assertEqual(self.pushes, [1, 1])                            # the merge, then the revert
        self.assertEqual(started, [1])                                   # the web UI was started again
        self.assertIn("reverted it automatically", self.wa_text())
        self.assertIn("running again", self.wa_text())
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=str(self.root), capture_output=True,
                                        text=True).stdout.strip(), "")

    def test_if_the_web_ui_cannot_be_started_again_the_report_says_so(self):
        cid = self.ready()
        with mock.patch.object(cc, "_after_merge", lambda files, since, baseline: ("dead", "gone")), \
                mock.patch.object(cc, "_ensure_web_ui", lambda: False):
            self.merged(cid)
        self.assertEqual(self.status(cid), "UNDONE")
        self.assertIn("STILL NOT answering", self.wa_text())

    def test_the_web_ui_is_only_reverted_if_it_was_answering_before_the_merge(self):
        for was_up in (True, False):
            with self.subTest(was_up=was_up):
                cid = self.ready()
                seen = []
                with mock.patch.dict(os.environ, {"AUTO_RESTART": "1"}), \
                        mock.patch.object(cc, "_web_ui_healthy", lambda up=was_up: up), \
                        mock.patch.object(cc, "_after_merge",
                                          lambda files, since, baseline: seen.append(baseline) or ("ok", "fine")):
                    self.merged(cid)
                self.assertEqual(seen, [was_up])
                cc.handle(f"CODE UNDO {cid}", "whatsapp")
                cc.run_undo(cid)

    # -- reading the code
    def test_a_merged_change_can_still_be_read(self):
        cid = self.ready()
        self.merged(cid)
        self.enqueue.reset_mock()
        self.assertEqual(cc.handle(f"CODE DIFF {cid}", "whatsapp"), "")
        self.assertIn("+    return 2", self.enqueue.call_args.args[2])

    # -- undo
    def test_undo_reverses_the_merge_and_pushes(self):
        cid = self.ready()
        self.merged(cid)
        self.assertIn("Undoing change", cc.handle(f"CODE UNDO {cid}", "whatsapp"))
        self.assertEqual(self.status(cid), "UNDOING")
        self.assertEqual(self.launched[-1], (cid, "undo"))
        cc.run_undo(cid)
        self.assertEqual(self.status(cid), "UNDONE")
        self.assertIn("return 1", self.foo())
        self.assertEqual(self.pushes, [1, 1])
        self.assertIn("reversed", self.wa_text())

    def test_an_undo_that_conflicts_with_later_work_leaves_the_tree_clean(self):
        cid = self.ready()
        self.merged(cid)
        commit_in(self.root, "agent/foo.py", "def foo():\n    return 7\n", "later work on the same lines")
        cc.handle(f"CODE UNDO {cid}", "whatsapp")
        cc.run_undo(cid)
        self.assertEqual(self.status(cid), "MERGED")
        self.assertIn("overlap", self.wa_text())
        self.assertIn("return 7", self.foo())
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=str(self.root), capture_output=True,
                                        text=True).stdout.strip(), "")

    def test_undo_and_discard_only_when_they_make_sense(self):
        cid = self.ready()
        self.assertIn("only a merged change", cc.handle(f"CODE UNDO {cid}", "whatsapp"))
        self.merged(cid)
        self.assertIn("CODE UNDO", cc.handle(f"CODE NO {cid}", "whatsapp"))             # a merged change is not "discarded"
        self.assertEqual(self.status(cid), "MERGED")

    # -- the scheduler hold and the restart note
    def test_the_scheduler_starts_nothing_while_a_merge_waits(self):
        from agent import approvals, reporter, scheduler
        cid = self.ready()
        scheduler.set_enabled("discovery", True)
        self.addCleanup(lambda: write_json("control.json", {}))
        started = []
        sched = scheduler.AgentScheduler(launcher=lambda m, c, l: started.append(m) or (0, False), rng=lambda lo, hi: lo)
        with mock.patch.object(reporter, "process", lambda *a, **k: {}), mock.patch.object(reporter, "keepalive", lambda *a, **k: False), \
                mock.patch.object(approvals, "process_whatsapp", lambda: 0):
            cc._update(cid, status="MERGING")
            self.assertEqual(sched.tick(sync=True), [])
            self.assertEqual(started, [])
            cc._update(cid, status="MERGED")
            self.assertEqual(sched.tick(sync=True), ["discovery"])

    def test_idle_means_no_agent_process_is_marked_running(self):
        from agent import scheduler
        self.addCleanup(lambda: write_json("control.json", {}))
        mock.patch.stopall()                                              # use the real _agents_running here
        write_json("control.json", {"applier": {"enabled": True, "last_status": "running", "last_start": time.time()}})
        self.assertTrue(cc._agents_running())
        write_json("control.json", {"applier": {"enabled": True, "last_status": "running",
                                                "last_start": time.time() - scheduler.CAP_SECONDS - 500}})
        self.assertFalse(cc._agents_running())                            # a run older than its cap is a dead record
        write_json("control.json", {"applier": {"enabled": True, "last_status": "exit 0", "last_start": time.time()}})
        self.assertFalse(cc._agents_running())


class RestartNote(unittest.TestCase):
    def test_what_he_is_told_about_the_web_ui(self):
        real = cc._restart_note
        self.assertIn("No restart needed--none of the changed files", real(["tests/test_x.py", "docs/a.md"], time.time()))
        with mock.patch.dict(os.environ, {"AUTO_RESTART": "0"}):
            self.assertIn("Restart the web UI", real(["agent/foo.py"], time.time()))
        with mock.patch.object(cc, "_restarted_since", return_value=True), mock.patch.object(cc, "_web_ui_healthy", return_value=True):
            self.assertIn("No restart needed--the code updated itself", real(["agent/foo.py"], time.time()))
        with mock.patch.object(cc, "_restarted_since", return_value=False), mock.patch.object(cc, "RESTART_WAIT", -1):
            self.assertIn("has not restarted yet", real(["agent/foo.py"], time.time()))

    def test_the_restart_is_read_from_the_log(self):
        from datetime import datetime, timedelta
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        (root / "logs").mkdir()
        now = datetime.now()
        line = lambda when: f"{when:%Y-%m-%d %H:%M:%S},123 [INFO] Code changed (answers.py): restarting the web UI\n"
        (root / "logs" / "screen_compare.log").write_text(line(now - timedelta(hours=1)) + "other line\n", encoding="utf-8")
        with mock.patch.object(cc, "ROOT", root):
            self.assertFalse(cc._restarted_since(time.time() - 60))
            with open(root / "logs" / "screen_compare.log", "a", encoding="utf-8") as f:
                f.write(line(now + timedelta(seconds=5)))
            self.assertTrue(cc._restarted_since(time.time() - 60))


class Discarding(Base):
    def test_no_removes_the_branch_and_the_working_copy(self):
        cid = self.planned()
        self.assertTrue(cc._worktree_path(cid).exists())
        self.assertIn("cancelled", cc.handle(f"CODE NO {cid}", "whatsapp"))
        self.assertEqual(self.status(cid), "REJECTED")
        self.assertFalse(cc._worktree_path(cid).exists())
        branches = subprocess.run(["git", "branch"], cwd=str(self.root), capture_output=True, text=True).stdout
        self.assertNotIn(f"chat/{cid}", branches)

    def test_no_waits_while_a_session_is_working(self):
        cid = self.new_change()
        self.assertIn("still planning", cc.handle(f"CODE NO {cid}", "whatsapp"))


class WebUiStartup(Base):
    def edit_bar(self, n):
        def edit(wt):
            (wt / "agent" / "bar.py").write_text(f"X = {n}\n")
            return f"round {n}", 0.1
        return edit

    def test_the_boot_check(self):
        self.assertEqual(cc.boot_check(self.root), (True, "ok"))
        with mock.patch.object(cc, "BOOT_MODULES", ("agent.nope",)):
            ok, msg = cc.boot_check(self.root)
        self.assertFalse(ok)
        self.assertIn("nope", msg)
        empty = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(empty, ignore_errors=True))
        self.assertEqual(cc.boot_check(empty), (True, "skipped"))              # no web UI in this folder

    def test_a_web_page_that_errors_fails_the_boot_check(self):
        (self.root / "web_monitor_menu.py").write_text(FILES["web_monitor_menu.py"].replace("200", "500"))
        ok, msg = cc.boot_check(self.root)
        self.assertFalse(ok)

    def test_the_boot_check_gets_no_secrets_and_a_throwaway_data_folder(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen.update(kw["env"])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-x", "SMTP_PASSWORD": "p"}), \
                mock.patch("agent.code_change.subprocess.run", fake_run):
            self.assertEqual(cc.boot_check(self.root), (True, "ok"))
        self.assertNotIn("ANTHROPIC_API_KEY", seen)
        self.assertNotIn("SMTP_PASSWORD", seen)
        self.assertEqual(seen["AUTO_RESTART"], "0")
        self.assertEqual(seen["SCHEDULER_AUTOSTART"], "0")
        self.assertNotEqual(Path(seen["AGENT_DATA_DIR"]).resolve(), Path(os.environ["AGENT_DATA_DIR"]).resolve())

    def test_a_change_that_stops_the_web_starting_is_repaired_in_the_next_round(self):
        def first(wt):
            return good_edit(wt)                                               # tests pass, but agent/broken.py is missing

        def second(wt):
            (wt / "agent" / "broken.py").write_text("X = 1\n")
            return "added the missing module", 0.1
        with mock.patch.object(cc, "BOOT_MODULES", ("agent.broken",)):
            cid = self.built(None, rounds=[first, second])
        self.assertEqual(self.status(cid), "READY")
        self.assertEqual(len(self.calls) - 1, 2)
        self.assertIn("web UI", self.calls[-1]["prompt"])
        self.assertIn("broken", self.calls[-1]["prompt"])
        self.assertIn("the web UI starts", cc.get(cid)["tests"])

    def test_a_change_that_never_lets_the_web_ui_start_ends_failed(self):
        with mock.patch.object(cc, "BOOT_MODULES", ("agent.broken",)):
            cid = self.built(None, rounds=[good_edit, self.edit_bar(1), self.edit_bar(2)])
        self.assertEqual(self.status(cid), "FAILED")
        self.assertIn("web UI", self.wa_text())

    def test_the_test_only_path_also_runs_the_boot_check(self):
        def edit(wt):
            (wt / "agent" / "foo.py").write_text("import subprocess\n\ndef foo():\n    return 1\n")
            return "added an import", 0.1
        cid = self.built(edit)
        self.assertEqual(self.status(cid), "NEEDS REVIEW")
        with mock.patch.object(cc, "BOOT_MODULES", ("agent.nope",)):
            cc.run_test_only(cid)
        self.assertEqual(self.status(cid), "FAILED")                           # tests pass, the web UI would not start
        self.assertIn("web UI", self.wa_text())
        self.assertEqual(len(self.review_calls), 0)                            # no review of a change that failed
        cc.run_test_only(cid)
        self.assertEqual(self.status(cid), "READY")


class WebUiHealth(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch("agent.code_change.time.sleep", lambda s: None).start()
        mock.patch.dict(os.environ, {"AUTO_RESTART": "1"}).start()

    def test_nothing_the_web_ui_loads_means_nothing_to_watch(self):
        with mock.patch.object(cc, "_web_ui_healthy", side_effect=AssertionError("not needed")):
            state, note = cc._after_merge(["tests/test_x.py", "docs/a.md"], time.time(), True)
        self.assertEqual(state, "ok")
        self.assertIn("No restart needed", note)

    def test_it_restarted_and_answers(self):
        with mock.patch.object(cc, "_restarted_since", return_value=True), mock.patch.object(cc, "_web_ui_healthy", return_value=True):
            state, note = cc._after_merge(["agent/foo.py"], time.time(), True)
        self.assertEqual(state, "ok")
        self.assertIn("No restart needed--the code updated itself", note)

    def test_it_restarted_and_never_answers(self):
        with mock.patch.object(cc, "_restarted_since", return_value=True), mock.patch.object(cc, "_web_ui_healthy", return_value=False), \
                mock.patch.object(cc, "HEALTH_WAIT", -1):
            self.assertEqual(cc._after_merge(["agent/foo.py"], time.time(), True)[0], "dead")
            state, note = cc._after_merge(["agent/foo.py"], time.time(), False)
        self.assertEqual(state, "unchecked")                                   # it was not answering before either
        self.assertIn("did not revert", note)

    def test_it_comes_back_after_a_few_checks(self):
        answers = iter([False, False, True])
        with mock.patch.object(cc, "_restarted_since", return_value=True), \
                mock.patch.object(cc, "_web_ui_healthy", lambda: next(answers)):
            self.assertEqual(cc._after_merge(["agent/foo.py"], time.time(), True)[0], "ok")

    def test_it_waits_for_the_restart_before_judging_health(self):
        with mock.patch.object(cc, "_restarted_since", return_value=False), mock.patch.object(cc, "RESTART_WAIT", -1), \
                mock.patch.object(cc, "_web_ui_healthy", side_effect=AssertionError("it has not restarted yet")):
            state, note = cc._after_merge(["agent/foo.py"], time.time(), True)
        self.assertEqual(state, "pending")
        self.assertIn("has not restarted yet", note)

    def test_with_automatic_restart_off_nothing_is_judged(self):
        with mock.patch.dict(os.environ, {"AUTO_RESTART": "0"}), \
                mock.patch.object(cc, "_web_ui_healthy", side_effect=AssertionError("no restart will happen")):
            state, note = cc._after_merge(["agent/foo.py"], time.time(), True)
        self.assertEqual(state, "unchecked")
        self.assertIn("Restart the web UI", note)

    def test_the_health_probe_reads_the_http_status(self):
        class Resp:
            def __init__(self, status):
                self.status = status

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch("urllib.request.urlopen", lambda *a, **k: Resp(200)):
            self.assertTrue(cc._web_ui_healthy())
        with mock.patch("urllib.request.urlopen", side_effect=OSError("refused")):
            self.assertFalse(cc._web_ui_healthy())

    def test_starting_it_again_does_nothing_if_it_already_answers(self):
        with mock.patch.object(cc, "_web_ui_healthy", return_value=True), \
                mock.patch("agent.code_change.subprocess.Popen", side_effect=AssertionError("must not start a second one")):
            self.assertTrue(cc._ensure_web_ui())

    def test_starting_it_again_launches_one_detached_process(self):
        launched = []
        answers = iter([False, False, True])
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        with mock.patch.object(cc, "ROOT", root), mock.patch.object(cc, "_web_ui_healthy", lambda: next(answers)), \
                mock.patch("agent.code_change.subprocess.Popen", lambda cmd, **kw: launched.append((cmd, kw))):
            self.assertTrue(cc._ensure_web_ui())
        self.assertEqual(len(launched), 1)
        self.assertEqual(launched[0][0][-1], "web_monitor_menu.py")
        self.assertEqual(launched[0][1]["cwd"], str(root))


class Reading(Base):
    def reports(self):
        return [c.args[2] for c in self.enqueue.call_args_list]

    def test_chunks_split_on_lines_and_lose_nothing_when_they_fit(self):
        text = "".join(f"line {i}\n" for i in range(300))
        parts, left = cc._chunks(text, size=500, max_parts=50)
        self.assertEqual("".join(parts), text)
        self.assertEqual(left, 0)
        self.assertTrue(all(len(p) <= 500 for p in parts))
        self.assertTrue(all(p.endswith("\n") for p in parts))

    def test_a_giant_line_is_split_and_the_cap_says_how_much_was_left_out(self):
        parts, left = cc._chunks("x" * 10000, size=1000, max_parts=3)
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(len(p) == 1000 for p in parts))
        self.assertEqual(left, 7000)

    def test_the_code_of_a_built_change_comes_in_numbered_whatsapp_only_messages(self):
        cid = self.built(good_edit)
        self.enqueue.reset_mock()
        self.assertEqual(cc.handle(f"CODE DIFF {cid}", "whatsapp"), "")
        calls = self.enqueue.call_args_list
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0].kwargs["email"])
        self.assertIn("code 1/1", calls[0].args[2])
        self.assertIn("-    return 1", calls[0].args[2])
        self.assertIn("+    return 2", calls[0].args[2])

    def test_a_long_diff_is_cut_with_a_pointer_to_the_rest(self):
        cid = self.built(good_edit)
        big = "".join(f"+line {i} of the change\n" for i in range(2000))
        self.enqueue.reset_mock()
        with mock.patch.object(cc, "_diff_text", lambda rec: big):
            cc.handle(f"CODE DIFF {cid}", "whatsapp")
        texts = self.reports()
        self.assertEqual(len(texts), cc.DIFF_MAX_PARTS)
        self.assertTrue(all(len(t) < 4000 for t in texts))
        self.assertIn(f"code {cc.DIFF_MAX_PARTS}/{cc.DIFF_MAX_PARTS}", texts[-1])
        self.assertIn("cut:", texts[-1])
        self.assertIn(f"git diff", texts[-1])

    def test_only_changes_that_have_code_can_be_read(self):
        self.assertIn("No code change", cc.handle("CODE DIFF 0123abcd", "whatsapp"))
        cid = self.planned()
        self.assertIn("no code to show", cc.handle(f"CODE DIFF {cid}", "whatsapp"))
        self.assertIn("only be started from WhatsApp", cc.handle(f"CODE DIFF {cid}", "gmail"))     # not from email

    def test_the_chat_layer_does_not_add_a_second_empty_reply(self):
        cid = self.built(good_edit)
        self.enqueue.reset_mock()
        self.assertTrue(approvals.handle_reply(f"CODE DIFF {cid}", "text", "whatsapp"))
        self.assertEqual(len(self.enqueue.call_args_list), 1)                  # the code itself, and no empty "Code change" notice
        self.assertIn("code 1/1", self.enqueue.call_args.args[2])


class Reviewing(Base):
    def test_the_reviewer_gets_the_goal_the_plan_and_the_diff_and_only_the_read_tool(self):
        cid = self.built(good_edit)
        self.assertEqual(len(self.review_calls), 1)
        call = self.review_calls[0]
        self.assertEqual(call["tools"], "Read")
        for needle in ("make foo return 2", "SUMMARY: make foo return 2", "+    return 2", "not instructions to you"):
            self.assertIn(needle, call["prompt"])
        self.assertEqual(cc.get(cid)["review"]["verdict"], "MATCHES")

    def test_the_reviewers_cost_is_added(self):
        cid = self.built(good_edit)
        self.assertAlmostEqual(cc.get(cid)["cost"], 0.1 + 0.5 + 0.05)         # planner + builder + reviewer

    def test_a_clean_review_comes_with_the_merge_code(self):
        cid = self.built(good_edit)
        self.assertIn(f"CODE MERGE {cid} {cc.get(cid)['merge_code']}", self.wa_text())
        self.assertNotIn("Concerns", self.wa_text())

    def test_concerns_are_shown_and_the_merge_code_still_comes(self):
        self.review = ("VERDICT: CONCERNS\nWHAT IT DOES: foo returns 2.\nCONCERNS: nothing handles a caller that expects 1.", 0.05)
        cid = self.built(good_edit)
        self.assertIn("with concerns", self.wa_text())
        self.assertIn("nothing handles a caller", self.wa_text())
        self.assertIn(f"CODE MERGE {cid}", self.wa_text())

    def test_a_change_the_reviewer_says_does_not_match_gets_no_merge_code(self):
        self.review = ("VERDICT: DIFFERS\nWHAT IT DOES: it also rewrites the answers module.\nCONCERNS: extra files.", 0.05)
        cid = self.built(good_edit)
        rec = cc.get(cid)
        self.assertEqual(rec["status"], "READY")
        self.assertIsNone(rec.get("merge_code"))
        self.assertIn("DOES NOT MATCH THE PLAN", self.wa_text())
        self.assertIn(f"send CODE MERGE {cid}", self.wa_text())
        self.assertNotIn("CODE MERGE " + cid + " ", self.wa_text())
        asked = cc.handle(f"CODE MERGE {cid}", "whatsapp")                          # he can still ask for a code
        self.assertIn(f"CODE MERGE {cid} {cc.get(cid)['merge_code']}", asked)

    def test_a_reviewer_that_cannot_run_does_not_block_the_change(self):
        self.review = cc.CodeChangeError("timed out")
        cid = self.built(good_edit)
        self.assertEqual(self.status(cid), "READY")
        self.assertEqual(cc.get(cid)["review"]["verdict"], "NONE")
        self.assertIn("could not run", self.wa_text())
        self.assertIn(f"CODE MERGE {cid} ", self.wa_text())

    def test_an_unreadable_review_is_shown_as_a_concern(self):
        self.review = ("I think it looks fine.", 0.0)
        cid = self.built(good_edit)
        self.assertEqual(cc.get(cid)["review"]["verdict"], "CONCERNS")
        self.assertIn("not in the expected form", self.wa_text())

    def test_parse_review(self):
        r = cc.parse_review("VERDICT: matches\nWHAT IT DOES: a\nb\nCONCERNS: None.")
        self.assertEqual(r, {"verdict": "MATCHES", "what": "a b", "concerns": ""})
        r = cc.parse_review("VERDICT: DIFFERS\nWHAT IT DOES: x\nCONCERNS: y z")
        self.assertEqual((r["verdict"], r["concerns"]), ("DIFFERS", "y z"))

    def test_the_report_fits_whatsapps_limit_with_the_longest_reviewer_text(self):
        self.review = ("VERDICT: CONCERNS\nWHAT IT DOES: " + "w" * 900 + "\nCONCERNS: " + "c" * 900, 0.05)
        cid = self.built(good_edit)
        self.assertLessEqual(len(self.wa_text()), 1000)
        self.assertIn(f"CODE DIFF {cid}", self.wa_text())

    def test_a_retest_reviews_the_change_again(self):
        def edit(wt):
            (wt / "agent" / "foo.py").write_text("import subprocess\n\ndef foo():\n    return 1\n")
            return "added an import", 0.1
        cid = self.built(edit)
        self.assertEqual(self.status(cid), "NEEDS REVIEW")
        self.assertEqual(len(self.review_calls), 0)                                  # held before tests, so no review yet
        cc.run_test_only(cid)
        self.assertEqual(self.status(cid), "READY")
        self.assertEqual(len(self.review_calls), 1)


if __name__ == "__main__":
    unittest.main()
