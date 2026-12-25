import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("AGENT_DATA_DIR", tempfile.mkdtemp())

from agent import approvals, easy_apply, questions, reporter, resumes, router, submit_drafts, tracker, whatsapp  # noqa: E402
from agent.store import write_json  # noqa: E402
from tests.test_router import Base, client  # noqa: E402
from tests.test_reply_to import Session  # noqa: E402


ON_LINKEDIN = ["RajaGopalanChiefAI_DataOfficer.pdf", "RajaGopalanDir-SystemArchitectEnterpriseAI.pdf",
               "RajaGopalanVPEnterpriseAI_DataScience.pdf", "RajaGopalanVPEnterpriseAI_DataScience_Healthcare.pdf",
               "RajaGopalanExecDirEnterpriseAI_DataScience.pdf", "RajaGopalan-FDE-AI-Architect.pdf",
               "RajaGopalanCTO.pdf"]


def form(title, company=None, names=ON_LINKEDIN):
    """Run the form against a first page whose resume list is `names`, as LinkedIn shows it at that moment."""
    group = {"kind": "radio", "resume": True, "label": "Resume",
             "options": [{"id": f"r{i}", "aria": n, "en": n, "checked": False} for i, n in enumerate(names)]}
    step = {"page": [2, 5], "errors": [], "buttons_info": [], "fields": [group], "text": ""}
    with mock.patch.object(easy_apply, "read_step", return_value=step):
        return easy_apply._run_form(None, title, False, None, company, {"steps": [], "stage": ""})


class ResumeRules(unittest.TestCase):
    def setUp(self):
        write_json(resumes.RULES_FILE, {})
        self.addCleanup(lambda: write_json(resumes.RULES_FILE, {}))

    def test_director_and_executive_director_titles_choose_automatically(self):
        self.assertEqual(resumes.resume_name("Director of AI", "Acme"), resumes.DIRECTOR)
        self.assertEqual(resumes.resume_name("Senior Director, Machine Learning", "Acme"), resumes.DIRECTOR)
        self.assertEqual(resumes.resume_name("Executive Director, AI", "Acme"), resumes.EXEC_DIR)
        for t in ("VP / Director of AI", "Head of AI", "Chief AI Officer", "Sr. Manager of RPA"):
            self.assertIsNone(resumes.resume_name(t, "Acme"), t)       # anything else is asked

    def test_the_form_offers_the_resumes_that_are_on_linkedin_right_now(self):
        r = form("Sr. Manager of RPA", "Acme")
        self.assertEqual((r["status"], r["qtype"]), ("paused", "resume"))
        self.assertEqual(r["options"], ON_LINKEDIN)
        self.assertIn("Sr. Manager of RPA", r["question"])
        r = form("Sr. Manager of RPA", "Acme", ON_LINKEDIN[:2])          # one removed on LinkedIn: gone from the list
        self.assertEqual(r["options"], ON_LINKEDIN[:2])

    def test_a_director_title_whose_resume_is_on_linkedin_is_not_asked(self):
        with mock.patch.object(easy_apply, "choose_resume", side_effect=RuntimeError("chose it")):
            with self.assertRaisesRegex(RuntimeError, "chose it"):
                form("Director of AI", "Acme")

    def test_a_director_title_asks_when_its_resume_has_left_linkedin(self):
        r = form("Director of AI", "Acme", [n for n in ON_LINKEDIN if "Dir-System" not in n])
        self.assertEqual(r["qtype"], "resume")
        self.assertNotIn(resumes.DIRECTOR, r["options"])

    def test_a_pick_is_used_once_then_cleared(self):
        resumes.set_title_rule("VP of AI", ON_LINKEDIN[0])
        self.assertEqual(resumes.resume_name("VP of AI"), ON_LINKEDIN[0])
        resumes.clear_choice("VP of AI")
        self.assertIsNone(resumes.resume_name("VP of AI"))

    def test_a_pick_for_a_resume_no_longer_on_linkedin_asks_again(self):
        resumes.set_title_rule("Head of AI", "RajaGopalanOld.docx", "Acme")
        r = form("Head of AI", "Acme")
        self.assertEqual(r["options"], ON_LINKEDIN)

    def test_a_pick_belongs_to_one_company(self):
        resumes.set_title_rule("VP of AI", ON_LINKEDIN[0], "Acme")
        self.assertEqual(resumes.resume_name("VP of AI", "Acme"), ON_LINKEDIN[0])
        self.assertEqual(resumes.resume_name("VP of AI", "acme, inc"), None)
        self.assertIsNone(resumes.resume_name("VP of AI", "Globex"))
        resumes.clear_choice("VP of AI", "Acme")
        self.assertIsNone(resumes.resume_name("VP of AI", "Acme"))

    def test_a_pick_applies_to_that_exact_title_only(self):
        self.assertIsNone(resumes.resume_name("Sr. Manager of RPA"))
        resumes.set_title_rule("Sr. Manager of RPA", ON_LINKEDIN[2])
        self.assertEqual(resumes.resume_name("sr manager of rpa!"), ON_LINKEDIN[2])   # same title, different spelling
        self.assertIsNone(resumes.resume_name("Sr. Manager of AI"))

    def test_row_titles_are_short_and_distinct(self):
        labels = resumes.pick_labels(ON_LINKEDIN)
        self.assertTrue(all(len(t) <= whatsapp.LIST_ROW_TITLE_MAX for t in labels), labels)
        self.assertEqual(len(set(labels)), len(labels), labels)
        self.assertEqual(labels[-1], "CTO")


class ResumeQuestion(Base):
    def setUp(self):
        super().setUp()
        write_json(resumes.RULES_FILE, {})
        self.addCleanup(lambda: write_json(resumes.RULES_FILE, {}))
        row = {"number": 102, "job_id": "4494375735", "company": "Insight Global", "title": "Sr. Manager of RPA"}
        r = form(row["title"], row["company"])
        self.q, _ = questions.ask(row, r, "link")

    def test_it_is_a_resume_question_with_a_pick_list_of_the_live_resumes(self):
        self.assertEqual(self.q["type"], "resume")
        rows = questions.pick_list(self.q)
        self.assertEqual(len(rows), len(ON_LINKEDIN) + 1)
        self.assertEqual(rows[0][0], f"ANSWER {self.q['id']} {ON_LINKEDIN[0]}")
        self.assertEqual(rows[-1][1], "Skip this job")
        self.assertTrue(all(len(t) <= whatsapp.LIST_ROW_TITLE_MAX for _, t in rows))
        self.assertIsNone(questions.pick_list(self.q_yn))

    def test_the_message_lists_the_full_names(self):
        text = questions.message(self.q, "why")["wa_text"]
        for n in ON_LINKEDIN:
            self.assertIn(n, text)

    def test_a_long_list_is_cut_to_what_a_whatsapp_list_holds(self):
        rec = dict(self.q, options=[f"R{i}.pdf" for i in range(15)])
        self.assertEqual(len(questions.pick_list(rec)), 10)

    def test_a_resume_listed_twice_is_listed_twice_with_different_row_ids(self):
        rec = dict(self.q, options=["A.pdf", "B.pdf", "A.pdf"])
        rows = questions.pick_list(rec)
        self.assertEqual(len(rows), 4)                                    # both A rows stay
        self.assertEqual(len({r[0] for r in rows}), 4)                    # WhatsApp needs unique ids
        self.assertEqual(rows[2][0], f"ANSWER {self.q['id']} A.pdf #2")
        self.assertEqual(questions._canonical(rec, "A.pdf #2"), "A.pdf")  # tapping the second row means A.pdf

    def test_choosing_remembers_the_resume_for_that_job_and_queues_the_application(self):
        with mock.patch("agent.scheduler.run_soon", return_value=True) as soon:
            ok, msg = questions.answer(self.q["id"], "RajaGopalanCTO.pdf")
        self.assertTrue(ok)
        self.assertEqual(resumes.resume_name("Sr. Manager of RPA", "Insight Global"), "RajaGopalanCTO.pdf")
        self.assertEqual(questions.get(self.q["id"])["status"], "ANSWERED")
        self.assertIn(self.q["id"], [q["id"] for q in questions.answered_waiting()])
        soon.assert_called_once_with("applier")

    def test_the_extension_does_not_matter(self):
        self.assertTrue(questions.answer(self.q["id"], "RajaGopalanCTO.docx")[0])
        self.assertEqual(resumes.resume_name("Sr. Manager of RPA", "Insight Global"), "RajaGopalanCTO.pdf")

    def test_a_name_that_is_not_on_the_list_is_refused(self):
        ok, _ = questions.answer(self.q["id"], "Intern")
        self.assertFalse(ok)
        self.assertIsNone(resumes.resume_name("Sr. Manager of RPA", "Insight Global"))

    def test_the_model_maps_use_director_resume_to_the_option(self):
        want = "RajaGopalanDir-SystemArchitectEnterpriseAI.pdf"
        c = client(actions=[{"type": "answer", "id": self.q["id"], "value": want}], comment=False, ask=None)
        out = router.route("Use director resume", client=c, about=f"question {self.q['id']}")
        self.assertEqual(out["commands"], [f"ANSWER {self.q['id']} {want}"])


class PickListSending(unittest.TestCase):
    def setUp(self):
        write_json(whatsapp.REFS, {})
        write_json(whatsapp.STATE, {"last_inbound": 1000})
        p = mock.patch.object(whatsapp.vault, "require", return_value="x")
        p.start()
        self.addCleanup(p.stop)

    def test_a_list_message_has_a_button_and_rows(self):
        posted = []

        class S(Session):
            def post(self, url, **kw):
                posted.append(kw["json"])
                return super().post(url, **kw)
        rows = [("ANSWER q Director", "Director"), ("ANSWER q VP", "VP")]
        self.assertTrue(whatsapp.send_list("Which resume?", "Choose resume", rows, S(), now=1100))
        i = posted[0]["interactive"]
        self.assertEqual((i["type"], i["action"]["button"]), ("list", "Choose resume"))
        self.assertEqual(i["action"]["sections"][0]["rows"][0], {"id": "ANSWER q Director", "title": "Director"})

    def test_limits_and_a_closed_window(self):
        with self.assertRaises(ValueError):
            whatsapp.send_list("x", "Choose resume", [("a", "t" * 30)], Session(), now=1100)
        with self.assertRaises(ValueError):
            whatsapp.send_list("x", "Choose resume", [], Session(), now=1100)
        self.assertFalse(whatsapp.send_list("x", "Choose resume", [("a", "A")], Session(), now=10_000_000))

    def test_the_outbox_sends_a_pick_list_event_as_a_list(self):
        write_json(reporter.OUTBOX, [])
        reporter.enqueue("question", "s", "b", wa_text="Which resume?", pick_list=[("ANSWER q Director", "Director")])
        calls = []
        reporter.process(send_email=lambda *a: None, send_whatsapp=lambda t: calls.append(("text", t)) or True,
                         send_buttons=lambda *a: calls.append(("buttons",)) or True,
                         send_list=lambda t, label, rows: calls.append(("list", t, label, rows)) or True)
        self.assertEqual(calls, [("list", "Which resume?", "Choose resume", [("ANSWER q Director", "Director")])])


class QuestionLink(Base):
    def test_both_kinds_of_question_carry_the_linkedin_link_on_whatsapp(self):
        row = {"number": 150, "job_id": "999", "company": "Acme", "title": "Head of AI"}
        link = "https://www.linkedin.com/jobs/view/999/"
        rq, _ = questions.ask(row, {"question": "Which resume?", "options": ON_LINKEDIN, "qtype": "resume"}, link)
        tq, _ = questions.ask(row, {"question": "How many years?", "options": []}, link)
        for rec in (rq, tq):
            self.assertIn(link, questions.message(rec, "why")["wa_text"])


class CompanySiteQuestion(Base):
    def setUp(self):
        super().setUp()
        write_json(reporter.OUTBOX, [])
        row = tracker.book(103, "Globex", "VP of AI", "555", "AWAITING RAJA", url="u", resume="", note="x")
        r = {"question": "Which resume?", "options": resumes.site_resume_files(), "qtype": "resume", "site": True}
        self.q, _ = questions.ask(row, r, "https://linkedin.com/jobs/view/555/")

    def test_answering_names_the_file_and_sends_the_report_without_queueing_the_applier(self):
        with mock.patch("agent.scheduler.run_soon", return_value=True) as soon:
            ok, _ = questions.answer(self.q["id"], resumes.site_resume_files()[0])
        self.assertTrue(ok)
        soon.assert_not_called()
        self.assertTrue(questions.get(self.q["id"])["done"])
        self.assertEqual(resumes.site_resume_files()[0], tracker.rows()[-1]["resume"])
        sent = [e for e in reporter.read_json(reporter.OUTBOX, []) if "Company-site" in e["subject"]]
        self.assertEqual(len(sent), 1)
        self.assertIn(resumes.site_resume_files()[0], sent[0]["body"])
        self.assertIn("linkedin.com/jobs/view/555", sent[0]["body"])


class FinishFromChat(Base):
    def setUp(self):
        super().setUp()
        write_json(submit_drafts.REQUESTS, [])
        self.addCleanup(lambda: write_json(submit_drafts.REQUESTS, []))
        tracker.book(102, "Insight Global", "Sr. Manager of RPA", "4494375735", "AWAITING RAJA", url="u", resume="",
                     note="paused")

    def test_the_command_forms(self):
        self.assertEqual(approvals.parse("FINISH 102"), {"action": "FINISH", "id": "102", "text": None})
        self.assertEqual(approvals.parse("finish 102 submit"), {"action": "FINISH", "id": "102", "text": "SUBMIT"})

    def test_a_finish_request_is_recorded_and_the_applier_is_woken(self):
        with mock.patch("agent.scheduler.run_soon", return_value=True) as soon:
            msg = approvals.apply(approvals.parse("FINISH 102 SUBMIT"))
        self.assertEqual(submit_drafts.requested(), [{"number": 102, "submit": True}])
        self.assertIn("submitted", msg)
        soon.assert_called_once_with("applier")

    def test_only_a_waiting_application_can_be_finished(self):
        msg = approvals.apply(approvals.parse("FINISH 999"))
        self.assertIn("no such application", msg)
        self.assertEqual(submit_drafts.requested(), [])

    def test_the_model_can_finish_an_application_and_submit_only_when_told_to(self):
        c = client(actions=[{"type": "finish_application", "number": 102, "submit": False}], comment=False, ask=None)
        self.assertEqual(router.route("go ahead", client=c)["commands"], ["FINISH 102"])
        c = client(actions=[{"type": "finish_application", "number": 102, "submit": True}], comment=False, ask=None)
        self.assertEqual(router.route("submit it", client=c)["commands"], ["FINISH 102 SUBMIT"])
        c = client(actions=[{"type": "finish_application", "number": 555, "submit": True}], comment=False, ask=None)
        self.assertEqual(router.route("submit it", client=c)["commands"], [])

    def test_finish_requested_runs_each_group_with_its_own_submit_setting(self):
        submit_drafts.request_finish(102, False)
        with mock.patch.object(submit_drafts, "_finish_rows", return_value=0) as run:
            self.assertEqual(submit_drafts.finish_requested(default_submit=False, ops=object()), 0)
        self.assertEqual([(c.args[0][0]["number"], c.args[3]) for c in run.call_args_list], [(102, False)])
        self.assertEqual(submit_drafts.requested(), [])           # taken, never repeated
        submit_drafts.request_finish(102, True)
        with mock.patch.object(submit_drafts, "_finish_rows", return_value=0) as run:
            submit_drafts.finish_requested(default_submit=False, ops=object())
        self.assertEqual([c.args[3] for c in run.call_args_list], [True])


class ModelIsToldWhatItCanDo(unittest.TestCase):
    def test_the_prompt_lists_every_action_and_says_when_not_to_file_a_comment(self):
        for needle in ("WHAT THE AGENT CAN DO FROM THIS CHAT", "finish_application", "retry_invite",
                       "one-off instruction", "cannot be done from the chat"):
            self.assertIn(needle.lower(), router.PROMPT.lower(), needle)


if __name__ == "__main__":
    unittest.main()
