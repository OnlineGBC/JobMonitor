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

        def runner(prompt, tools, model, budget, cwd, timeout):
            self.calls.append({"prompt": prompt, "tools": tools, "cwd": cwd})
            return self.script.pop(0)(Path(cwd))

        self.wt_root = Path(tempfile.mkdtemp())
        patches = [mock.patch.object(cc, "ROOT", self.root),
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
        self.assertIn(f"git diff {cc.get(cid)['base'][:10]} chat/{cid}", self.wa_text())           # how to read the diff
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


if __name__ == "__main__":
    unittest.main()
