import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("AGENT_DATA_DIR", tempfile.mkdtemp())

from agent import answers, easy_apply, translate  # noqa: E402
from agent.store import read_json, write_json  # noqa: E402


class FakeClient:
    """Counts calls and answers with a canned JSON object."""
    def __init__(self, reply):
        self.reply, self.calls = reply, 0
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls += 1
        self.model = kw["model"]
        return SimpleNamespace(content=[SimpleNamespace(text=self.reply)])


class Translation(unittest.TestCase):
    def setUp(self):
        write_json("translations.json", {})

    def test_translated_once_then_cached(self):
        c = FakeClient('{"Ja": "Yes", "Nein": "No"}')
        self.assertEqual(translate.translate(["Ja", "Nein"], client=c), {"Ja": "Yes", "Nein": "No"})
        self.assertEqual(c.calls, 1)
        self.assertEqual(c.model, "claude-haiku-5-5")
        # second time: served from the saved file, no API call at all
        boom = FakeClient("not used")
        self.assertEqual(translate.translate(["Ja"], client=boom)["Ja"], "Yes")
        self.assertEqual(boom.calls, 0)
        self.assertEqual(read_json("translations.json", {})["Nein"], "No")

    def test_failure_returns_original_and_caches_nothing(self):
        r = translate.translate(["Weiter"], client=FakeClient("garbage"))
        self.assertEqual(r, {"Weiter": "Weiter"})
        self.assertEqual(read_json("translations.json", {}), {})

    def test_button_roles(self):
        role = translate.button_role
        self.assertEqual(role("Next"), "next")
        self.assertEqual(role("Review"), "review")
        self.assertEqual(role("Review your application"), "review")
        self.assertEqual(role("Submit application"), "submit")
        self.assertEqual(role("Upload resume"), "upload")
        self.assertEqual(role("Discard"), "discard")
        self.assertEqual(role("Save"), "save")
        self.assertEqual(role("Dismiss"), "close")
        self.assertEqual(role("Archive"), "other")  # unknown buttons are never clicked
        self.assertEqual(role("Weiter"), "other")   # untranslated text is never mistaken for Next


class ResumeMatching(unittest.TestCase):
    def test_extension_is_ignored(self):
        self.assertEqual(easy_apply.stem("RajaGopalanChiefAI_DataOfficer.pdf"),
                         easy_apply.stem("RajaGopalanChiefAI_DataOfficer.docx"))
        self.assertNotEqual(easy_apply.stem("RajaGopalanDir-SystemArchitectEnterpriseAI_SAP.docx"),
                            easy_apply.stem("RajaGopalanDir-SystemArchitectEnterpriseAI.pdf"))

    def test_resume_group_detection(self):
        g = {"kind": "radio", "options": [{"aria": "A.docx"}, {"aria": "B.pdf"}]}
        self.assertTrue(easy_apply._is_resume_group(g))
        self.assertFalse(easy_apply._is_resume_group({"kind": "radio", "options": [{"aria": "Is it?"}]}))
        self.assertFalse(easy_apply._is_resume_group({"kind": "radio", "options": []}))


class ResumeChoice(unittest.TestCase):
    def group(self, *names):
        return {"kind": "radio", "resume": True,
                "options": [{"id": f"r{i}", "aria": n, "checked": i == 0} for i, n in enumerate(names)]}

    def test_a_resume_missing_from_linkedin_and_disk_pauses_instead_of_substituting(self):
        g = self.group("RajaGopalanVPEnterpriseAI_DataScience.docx", "RajaGopalanChiefAI_DataOfficer.docx")
        with self.assertRaisesRegex(easy_apply.ResumeUnavailable, "not on LinkedIn"):
            easy_apply.choose_resume(None, g, "RajaGopalanDir-SystemArchitectEnterpriseAI.pdf", None)

    def test_director_uses_the_resume_already_on_linkedin_and_never_uploads(self):
        from agent import resumes
        resumes.set_title_rule("Director of AI", resumes.DIRECTOR)
        self.addCleanup(resumes.clear_choice, "Director of AI")
        self.assertEqual(easy_apply.stem(resumes.resume_name("Director of AI")),
                         easy_apply.stem("RajaGopalanDir-SystemArchitectEnterpriseAI.pdf"))
        self.assertIsNone(resumes.local_path("Director of AI"))  # nothing on disk to upload

    def test_run_form_pauses_when_the_resume_is_unavailable(self):
        from agent import resumes
        resumes.set_title_rule("Director of AI", resumes.DIRECTOR)
        self.addCleanup(resumes.clear_choice, "Director of AI")
        step = {"page": [2, 4], "errors": [], "buttons_info": [],
                "fields": [self.group("RajaGopalanVPEnterpriseAI_DataScience.docx")]}
        original = easy_apply.read_step
        easy_apply.read_step = lambda page: step
        try:
            result = easy_apply.run_form(None, "Director of AI")  # Director resume is not on this account
        finally:
            easy_apply.read_step = original
        self.assertEqual((result["status"], result["qtype"]), ("paused", "resume"))   # asks, from what LinkedIn lists
        self.assertEqual(result["options"], ["RajaGopalanVPEnterpriseAI_DataScience.docx"])


class Learning(unittest.TestCase):
    def test_learn_appends_once_under_a_marked_section(self):
        p = Path(tempfile.mkdtemp()) / "bank.txt"
        p.write_text("Always Yes\r\nAlways No\r\n", encoding="utf-8", newline="")
        self.assertTrue(answers.learn("How many years of Management experience?", "15", path=p))
        self.assertFalse(answers.learn("how many years of management experience", "20", path=p))
        text = p.read_bytes().decode("utf-8")
        self.assertEqual(text.count(answers.LEARNED_HEADING), 1)
        self.assertIn("How many years of Management experience? → 15", text)
        self.assertTrue(text.startswith("Always Yes\r\nAlways No\r\n"))  # original untouched
        self.assertEqual(text.count("\n"), text.count("\r\n"))  # every line ending is still CRLF

    def test_earlier_answers_pass_the_same_safety_rules(self):
        ok = answers.acceptable_earlier_answer
        self.assertTrue(ok("Years of Management experience?", "15"))
        self.assertFalse(ok("Years of Python experience?", "0"))
        self.assertFalse(ok("Where did you study?", "St. Xavier's School"))
        self.assertFalse(ok("What is your risk appetite?", "High"))
        self.assertFalse(ok("Desired salary", "150000"))
        self.assertFalse(ok("Anything", ""))


class ThinkingBlocks(unittest.TestCase):
    """The model may return a thinking block before its text; every caller must cope."""

    def reply(self, text):
        think = SimpleNamespace(type="thinking", thinking="hmm")  # no .text attribute at all
        out = SimpleNamespace(type="text", text=text)
        create = lambda **kw: SimpleNamespace(content=[think, out])
        return SimpleNamespace(messages=SimpleNamespace(create=create))

    def test_llm_helper(self):
        from agent import llm
        r = SimpleNamespace(content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text='x {"a": 1} y')])
        self.assertEqual(llm.json_object(r), {"a": 1})
        with self.assertRaises(ValueError):
            llm.text_of(SimpleNamespace(content=[SimpleNamespace(type="thinking")]))
        # a reply cut off by the token limit, or with no JSON, says so plainly
        cut = SimpleNamespace(stop_reason="max_tokens", content=[SimpleNamespace(type="text", text='{"a": ')])
        with self.assertRaisesRegex(ValueError, "cut off"):
            llm.json_object(cut)
        plain = SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="Yes.")])
        with self.assertRaisesRegex(ValueError, "no JSON"):
            llm.json_object(plain)

    def test_all_three_callers(self):
        from agent import core_check
        write_json("translations.json", {})
        c = self.reply('{"Ja": "Yes"}')
        self.assertEqual(translate.translate(["Ja"], client=c), {"Ja": "Yes"})
        r = answers.decide_answer({"label": "Authorized to work?", "type": "text", "required": True,
                                   "options": ["Yes", "No"]}, bank="Always Yes",
                                  client=self.reply('{"action": "answer", "value": "Yes", "reason": "bank"}'))
        self.assertEqual((r["action"], r["value"]), ("answer", "Yes"))
        ok, why = core_check.judge({"title": "Chief Technology Officer", "company": "X", "description": "Lead ML platform"},
                                   client=self.reply('{"core": true, "reason": "ml"}'))
        self.assertTrue(ok)


class ReadFormMarkup(unittest.TestCase):
    """Run the form reader against the exact markup seen on LinkedIn, in a local page (no network)."""
    LINKEDIN_RADIOS = (
        '<dialog open><h2>Apply to X</h2>1/5 pages'
        '<div>Have you completed the following level of education: Bachelor Degree?*</div>'
        '<fieldset role="radiogroup"><div><div><div><input id="r1" aria-label="Have you completed the following '
        'level of education: Bachelor Degree?" type="radio" checked name="g"><label for="r1"></label></div>'
        '<div><p>Ja</p></div></div></div><div><div><div><input id="r2" aria-label="Have you completed the '
        'following level of education: Bachelor Degree?" type="radio" name="g"><label for="r2"></label></div>'
        '<div><p>Nein</p></div></div></div></fieldset>'
        '<input id="t1" type="text" aria-label="How many years of Management experience do you currently have?" '
        'value="15"><button>Back</button><button>Review</button></dialog>')

    def test_reads_option_text_questions_and_required(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            page.set_content(self.LINKEDIN_RADIOS)
            raw = page.locator("dialog[open]").first.evaluate(easy_apply.READ_JS)
            b.close()
        group = next(f for f in raw["fields"] if f["kind"] == "radio")
        self.assertEqual([o["text"] for o in group["options"]], ["Ja", "Nein"])
        self.assertEqual([o["checked"] for o in group["options"]], [True, False])
        self.assertTrue(group["prev"].endswith("*"))
        text = next(f for f in raw["fields"] if f["kind"] == "text")
        self.assertEqual((text["label"], text["value"]), ("How many years of Management experience do you currently have?", "15"))
        self.assertEqual(raw["page"], [1, 5])
        self.assertEqual(raw["buttons"], ["Back", "Review"])


class SelectReading(unittest.TestCase):
    PAGE = (
        '<dialog open><h2>Apply</h2>'
        '<label for="s1">Proficiency in Chinese?*</label><select id="s1">'
        '<option>Select an option</option><option selected>None</option><option>Conversational</option></select>'
        '<label for="s2">Country</label><select id="s2"><option>Select an option</option>'
        '<option value="us" selected>United States (+1)</option><option value="ca">Canada (+1)</option></select>'
        '<label for="s3">Education level?*</label><select id="s3"><option>Select an option</option>'
        '<option>Bachelor</option></select></dialog>')

    def test_reads_visible_text_not_the_code_and_treats_the_placeholder_as_empty(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            page.set_content(self.PAGE)
            raw = page.locator("dialog[open]").first.evaluate(easy_apply.READ_JS)
            b.close()
        fields = {f["label"]: easy_apply._current({**f, "resume": False}) for f in raw["fields"]}
        self.assertEqual(fields["Proficiency in Chinese?"], "None")
        self.assertEqual(fields["Country"], "United States (+1)")   # not the code 'us'
        self.assertEqual(fields["Education level?"], "")            # placeholder is not an answer


class FilterPanel(unittest.TestCase):
    """discovery.FILTER_STATE_JS against a local copy of LinkedIn's 'Jobs filters' panel (right-hand side)."""
    PANEL = (
        '<div style="position:absolute;left:1100px;top:50px">'
        '<label><input type="radio" name="d" __DAY__>Past 24 hours</label>'
        '<label><input type="radio" name="d" __WEEK__>Past week</label>'
        '<div><span>Easy Apply</span><input type="checkbox" role="switch" __EASY__></div>'
        '<div><span>Under 10 applicants</span><input type="checkbox" role="switch" __UNDER__></div></div>')

    def read(self, easy=True, week=False, under=True):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")
        from agent import discovery
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page(viewport={"width": 1500, "height": 800})
            page.set_content(self.PANEL.replace("__EASY__", "checked" if easy else "")
                             .replace("__WEEK__", "checked" if week else "").replace("__DAY__", "" if week else "checked")
                             .replace("__UNDER__", "checked" if under else ""))
            state = page.evaluate(discovery.FILTER_STATE_JS)
            b.close()
        return state

    def test_reads_the_controls(self):
        self.assertEqual(self.read(), {"past_24h": True, "past_week": False, "under_10_applicants": True, "easy_apply": True})
        self.assertEqual(self.read(easy=False)["easy_apply"], False)
        self.assertEqual(self.read(week=True, under=False),
                         {"past_24h": False, "past_week": True, "under_10_applicants": False, "easy_apply": True})

    def test_each_profile_accepts_only_its_own_panel(self):
        """verify_filters turns the panel state into {control: matches the profile's expectation}."""
        from agent import discovery

        def verdict(profile, **panel):
            state = self.read(**panel)
            return {n: bool(state.get(n)) == want for n, want in discovery.EXPECTED_FILTERS[profile].items()}
        self.assertTrue(all(verdict("spec").values()))                                          # 24h + under 10
        self.assertTrue(all(verdict("test", week=True, under=False).values()))                 # week, no limit, easy apply
        self.assertFalse(all(verdict("test", week=True, under=True).values()))                 # an applicant limit is left on
        self.assertFalse(all(verdict("test", week=False, under=False).values()))               # still on 24 hours
        self.assertFalse(all(verdict("test", week=True, under=False, easy=False).values()))    # Easy Apply is off


class CloseForm(unittest.TestCase):
    """close_form() against a local page that behaves like LinkedIn's Save/Discard confirmation."""
    PAGE = (
        "<body><dialog open id=form><button>Back</button><button>Next</button></dialog>"
        "<script>window.choice = null;"
        "function show(){ if(!document.getElementById('c')){ const d=document.createElement('dialog'); d.id='c'; d.open=true;"
        " d.innerHTML='<button onclick=\"pick(this)\">Discard</button><button onclick=\"pick(this)\">Save</button>';"
        " document.body.appendChild(d);} else { document.getElementById('c').remove(); } }"
        "function pick(b){ window.choice=b.innerText; document.querySelectorAll('dialog').forEach(x=>x.remove()); }"
        "document.addEventListener('keydown', e => { if(e.key==='Escape') show(); });</script></body>")

    def run_close(self, save, confirmation_already_open=False):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")
        write_json("translations.json", {"Discard": "Discard", "Save": "Save", "Back": "Back", "Next": "Next"})
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            page.set_content(self.PAGE)
            if confirmation_already_open:
                page.keyboard.press("Escape")
            done = easy_apply.close_form(page, save=save)
            out = (done, page.evaluate("window.choice"), page.locator("dialog[open]").count())
            b.close()
        return out

    def test_discard_and_save(self):
        self.assertEqual(self.run_close(save=False), ("discard", "Discard", 0))
        self.assertEqual(self.run_close(save=True), ("save", "Save", 0))

    def test_copes_when_the_confirmation_is_already_showing(self):
        self.assertEqual(self.run_close(save=False, confirmation_already_open=True), ("discard", "Discard", 0))


if __name__ == "__main__":
    unittest.main()
