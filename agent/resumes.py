"""Choose the resume for a job title.

Director and Executive Director titles choose their resume automatically (auto_choice). Every other title asks
Raja on WhatsApp. On Easy Apply the pick is used for that application and then cleared (set_title_rule /
clear_choice); on a company-site posting the answer names the file to upload (company_site_file).

Two places a resume is used, with two rules:
  * LinkedIn Easy Apply: select a resume ALREADY UPLOADED there, matched by name (extension ignored: docx
    and pdf hold the same content). For Director that is '...Dir-SystemArchitectEnterpriseAI',
    which is not on disk, so it is never uploaded. A resume missing from LinkedIn is uploaded only when a
    file with that name exists in resumes/ (local_path).
  * Company sites: upload a file from resumes/ (company_site_file). For Director that is the SAP resume.
BDO and FDE are reserved for later.
"""
import re
from pathlib import Path

from .store import locked, read_json, write_json

RESUME_DIR = Path(__file__).resolve().parent.parent / "resumes"
DIRECTOR = "RajaGopalanDir-SystemArchitectEnterpriseAI.pdf"  # lives on LinkedIn only
DIRECTOR_COMPANY_SITE = "RajaGopalanDir-SystemArchitectEnterpriseAI_SAP.docx"  # the Director file in resumes/
EXEC_DIR = "RajaGopalanExecDirEnterpriseAI_DataScience.pdf"  # lives on LinkedIn only
RULES_FILE = "resume_rules.json"            # {normalised job title|company: resume name} chosen by Raja

_RESUME_EXT = re.compile(r"[.](docx?|pdf)$", re.I)


def site_resume_files() -> list:
    """The resume files in resumes/ right now: what can be uploaded on a company's own site."""
    return sorted(p.name for p in RESUME_DIR.glob("*") if _RESUME_EXT.search(p.name))


def pick_labels(names: list, limit: int = 24) -> list:
    """Short, distinct row titles (at most `limit` characters) for resume file names, for a WhatsApp pick-list."""
    out = []
    for n in names:
        t = re.sub(r"^RajaGopalan[-_ ]*", "", _RESUME_EXT.sub("", n)) or n
        if len(t) > limit:
            tail = 12
            t = t[:limit - tail - 1] + "…" + t[-tail:]
        while t in out:                            # two names that shorten to the same title
            t = t[:limit - 2] + "#" + str(len(out) + 1)[-1]
        out.append(t)
    return out


# A title that also names a more senior or different level is not decided automatically: Raja is asked.
_OTHER_LEVEL = re.compile(r"(?<![\w-])(chief|ceo|cto|cio|caio|cdo|vp|svp|evp|vice[- ]president|head)(?![\w-])", re.I)
_DIRECTOR = re.compile(r"(?<![\w-])director(?![\w-])", re.I)
_EXEC_DIRECTOR = re.compile(r"(?<![\w-])executive\s+director(?![\w-])", re.I)


def auto_choice(title: str):
    """The resume for a Director or Executive Director title, or None (every other title is asked about)."""
    if _OTHER_LEVEL.search(title or ""):
        return None
    if _EXEC_DIRECTOR.search(title):
        return EXEC_DIR
    if _DIRECTOR.search(title):
        return DIRECTOR
    return None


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
    """The resume for this application: Raja's pick if he made one, else the automatic choice for a Director or
    Executive Director title, else None (the application pauses and asks him)."""
    return read_json(RULES_FILE, {}).get(_key(title, company)) or auto_choice(title)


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


def company_site_file(name: str):
    """The file in resumes/ to upload on a company's own site for this resume, or None if it is not on disk.

    Same as local_path, except Director uses the SAP Director resume that is on disk.
    """
    wanted = DIRECTOR_COMPANY_SITE if name == DIRECTOR else name
    return next((p for p in sorted(RESUME_DIR.glob("*")) if stem(p.name) == stem(wanted)), None)
