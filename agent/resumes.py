"""Choose the resume for a job title.

Easy Apply: every application asks Raja on WhatsApp which resume to use; the pick is used for that application
and then cleared (set_title_rule / clear_choice).
Company sites cannot ask, so they use the title's wording (suggested_name): VP titles -> VP resume; Director
family -> Director resume; Executive Director -> Executive Director resume; Chief -> Chief; Head -> VP;
CEO -> Chief.

Two places a resume is used, with two rules:
  * LinkedIn Easy Apply: select a resume ALREADY UPLOADED there, matched by name (extension ignored: docx
    and pdf hold the same content). For Director that is '...Dir-SystemArchitectEnterpriseAI_DataScience',
    which is not on disk, so it is never uploaded. A resume missing from LinkedIn is uploaded only when a
    file with that name exists in resumes/ (local_path).
  * Company sites: upload a file from resumes/ (company_site_path). For Director that is the SAP resume.
BDO and FDE are reserved for later.
"""
import re
from pathlib import Path

from .store import locked, read_json, write_json

RESUME_DIR = Path(__file__).resolve().parent.parent / "resumes"
VP = "RajaGopalanVPEnterpriseAI_DataScience.pdf"
DIRECTOR = "RajaGopalanDir-SystemArchitectEnterpriseAI_DataScience.docx"  # lives on LinkedIn only
DIRECTOR_COMPANY_SITE = "RajaGopalanDir-SystemArchitectEnterpriseAI_SAP.docx"  # the Director file in resumes/
CHIEF = "RajaGopalanChiefAI_DataOfficer.pdf"
EXEC_DIR = "RajaGopalanExecDirEnterpriseAI_DataScience.docx"  # lives on LinkedIn only
RULES_FILE = "resume_rules.json"            # {normalised job title|company: resume name} chosen by Raja

# The four resumes he can pick from (the names he uses, and the resume each one means).
CHOICES = {"Director": DIRECTOR, "Executive Director": EXEC_DIR, "VP": VP, "Chief": CHIEF}

_CHIEF = re.compile(r"(?<![\w-])(chief|ceo|cto|cio|caio|cdo)(?![\w-])", re.I)
_VP = re.compile(r"(?<![\w-])(vp|svp|evp|vice[- ]president)(?![\w-])", re.I)
_HEAD = re.compile(r"(?<![\w-])head(?![\w-])", re.I)
_DIRECTOR = re.compile(r"(?<![\w-])director(?![\w-])", re.I)
_EXEC_DIRECTOR = re.compile(r"(?<![\w-])executive\s+director(?![\w-])", re.I)


def _title_key(title: str) -> str:
    return re.sub(r"\W+", " ", (title or "").lower()).strip()


def _key(title: str, company: str = "") -> str:
    return f"{_title_key(title)}|{_title_key(company)}"


def set_title_rule(title: str, resume: str, company: str = "") -> None:
    """Record Raja's pick for this job at this company. It is used by that application, then cleared."""
    with locked("resume_rules"):
        rules = read_json(RULES_FILE, {})
        rules[_key(title, company)] = resume
        write_json(RULES_FILE, rules)


def clear_choice(title: str, company: str = "") -> None:
    """Forget the pick for this job: the next application asks again."""
    with locked("resume_rules"):
        rules = read_json(RULES_FILE, {})
        if rules.pop(_key(title, company), None) is not None:
            write_json(RULES_FILE, rules)


def resume_name(title: str, company: str = ""):
    """The resume Raja picked for this application, or None (the Easy Apply form pauses and asks him every time)."""
    return read_json(RULES_FILE, {}).get(_key(title, company)) or None


def suggested_name(title: str):
    """The resume the title's wording points to, or None. Easy Apply does not use this: it always asks. Only
    company-site postings do, because there is nowhere to ask."""
    # Most senior wins when a title carries several words, e.g. 'VP / Director' -> VP.
    if _CHIEF.search(title):
        return CHIEF
    if _VP.search(title) or _HEAD.search(title):
        return VP
    if _EXEC_DIRECTOR.search(title):
        return EXEC_DIR
    if _DIRECTOR.search(title):
        return DIRECTOR
    return None


def stem(name: str) -> str:
    """Name without its docx/doc/pdf extension, lower-cased: how resumes are matched."""
    return re.sub(r"\.(docx?|pdf)$", "", name or "", flags=re.I).strip().lower()


def local_path(title: str, company: str = ""):
    """The resume file on disk for a title (any extension), or None if there is none."""
    name = resume_name(title, company)
    if name is None:
        return None
    for p in sorted(RESUME_DIR.glob("*")):
        if stem(p.name) == stem(name):
            return p
    return None


def company_site_path(title: str):
    """The file in resumes/ to upload on a company's own site, or None if no rule applies.

    Same choice as local_path, except Director uses the SAP Director resume that is on disk.
    """
    name = suggested_name(title)
    if name is None:
        return None
    wanted = DIRECTOR_COMPANY_SITE if name == DIRECTOR else name
    return next((p for p in sorted(RESUME_DIR.glob("*")) if stem(p.name) == stem(wanted)), None)
