from fastapi import FastAPI, UploadFile, File, Form
from fastapi.responses import JSONResponse
from tempfile import NamedTemporaryFile
from pyresparser import ResumeParser
import os, re
from datetime import datetime

# Month trackers
_MONTHS = {
    'jan':1,'january':1,'feb':2,'february':2,'mar':3,'march':3,'apr':4,'april':4,
    'may':5,'jun':6,'june':6,'jul':7,'july':7,'aug':8,'august':8,'sep':9,'sept':9,'september':9,
    'oct':10,'october':10,'nov':11,'november':11,'dec':12,'december':12
}

# Heuristic section headers (all lowercase)
_WORK_HEADERS = (
    "experience", "work experience", "employment", "professional experience",
    "work history", "career", "positions", "internship", "internships"
)
_STOP_HEADERS = (
    "education", "academic", "academics", "coursework", "courses",
    "skills", "projects", "certifications", "licenses", "awards",
    "publications", "activities", "volunteer", "summary", "profile", "objective", "interests"
)

app = FastAPI(title="Resume Parser API (Docker MVP)")

TIKA_URL = os.getenv("TIKA_SERVER_ENDPOINT")
TIKA_OK = False
try:
    from tika import parser as tika_parser
    TIKA_OK = True
except Exception:
    pass

def _ym(year:str, month:str=None):
    y = int(year)
    m = _MONTHS.get(month.lower(), 1) if month else 1
    return y, m

def _months_between(a, b):
    (ya, ma), (yb, mb) = a, b
    return max(0, (yb - ya) * 12 + (mb - ma))

def extract_experience_section(text: str) -> str:
    """Return the slice that most likely corresponds to Work/Experience."""
    t = text.lower()
    start = min((t.find(h) for h in _WORK_HEADERS if h in t), default=-1)
    if start == -1:
        return text  # fallback: no header found → use full text

    # find the next header after 'start' to bound the section
    ends = [t.find(h, start + 1) for h in _STOP_HEADERS if t.find(h, start + 1) != -1]
    end = min(ends) if ends else len(text)
    return text[start:end]

def years_from_ranges(text: str, mode: str = "max") -> float:
    """
    Extract date ranges and compute either:
    - 'max': the longest single continuous span (default)
    - 'sum': the sum of non-overlapping spans (merges overlaps)
    Returns years with 1 decimal.
    """
    t = text.lower()
    spans = []  # list of (start_index_months, end_index_months), half-open [start, end)

    def _to_index(y: int, m: int) -> int:
        return y * 12 + (m - 1)

    # 1) YYYY – (YYYY|present)
    for m in re.finditer(r'(\d{4})\s*[-–]\s*(\d{4}|present|current|now)', t):
        y1, y2 = m.group(1), m.group(2)
        sy, sm = int(y1), 1
        if y2 in ('present', 'current', 'now'):
            ey, em = datetime.now().year, datetime.now().month
        else:
            ey, em = int(y2), 1
        if (ey, em) > (sy, sm):
            spans.append((_to_index(sy, sm), _to_index(ey, em)))

    # 2) (Mon YYYY) – (Mon YYYY|present)
    mon = r'(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)'
    for m in re.finditer(rf'({mon})\s+(\d{{4}})\s*[-–]\s*((?:{mon})\s+(\d{{4}})|present|current|now)', t):
        m1, y1 = m.group(1), m.group(2)
        sy, sm = _ym(y1, m1)
        if m.group(3) in ('present', 'current', 'now'):
            ey, em = datetime.now().year, datetime.now().month
        else:
            m2, y2 = m.group(3).split()  # "Mar 2021"
            ey, em = _ym(y2, m2)
        if (ey, em) > (sy, sm):
            spans.append((_to_index(sy, sm), _to_index(ey, em)))

    if not spans:
        return 0.0
    
    # Compute months via either max-span or merged-sum
    if mode == "max":
        months = max(e - s for s, e in spans)
    else:
        # merge overlaps then sum
        spans.sort()  # by start
        merged = []
        cs, ce = spans[0]
        for s, e in spans[1:]:
            if s <= ce:               # overlap/adjacent
                ce = max(ce, e)
            else:
                merged.append((cs, ce))
                cs, ce = s, e
        merged.append((cs, ce))
        months = sum(e - s for s, e in merged)

    return round(months / 12.0, 1)

def tika_from_file(path: str):
    if not TIKA_OK:
        return {"content": None}
    if TIKA_URL:
        return tika_parser.from_file(path, serverEndpoint=TIKA_URL)
    return tika_parser.from_file(path)

def has_skill(text, skill):
    s = skill.lower().strip()
    if len(s) <= 2 or any(ch in s for ch in "+#$."):
        pat = rf"(?<!\w){re.escape(s)}(?!\w)"
        return re.search(pat, text) is not None
    return s in text

def score_candidate(full_text: str, required_skills=None, preferred_skills=None, min_years=0):
    text = (full_text or "").lower()
    req = [s.strip().lower() for s in (required_skills or []) if s.strip()]
    pref = [s.strip().lower() for s in (preferred_skills or []) if s.strip()]


    missing = [s for s in req if not has_skill(text, s)]
    if missing:
        return {"eligible": False, "score": 0, "missing_required": missing}
    
    score = 0
    for s in req:   # +3 each required
        if has_skill(text, s): score += 3
    for s in pref:  # +1 each preferred
        if has_skill(text, s): score += 1

    # Phrase like "3 years", "2+ yrs"
    yrs_phrase = 0
    m = re.search(r'(\d+)\s*\+?\s*(?:years?|yrs)\b', text)
    if m:
        yrs_phrase = int(m.group(1))
    
    # Work-only ranges, summed & de-overlapped
    work_text = extract_experience_section(text)
    yrs_work = years_from_ranges(work_text, mode="sum")

    # choose the stronger signal; ignore Education ranges by using work_text above
    yrs = max(yrs_phrase, yrs_work)
    if min_years and yrs >= min_years:
        score += 2

    return {"eligible": True, "score": score, "years_detected": yrs}

@app.post("/parse")
async def parse_resume(
    file: UploadFile = File(...),
    required_skills: str = Form(default=""),
    preferred_skills: str = Form(default=""),
    min_years: int = Form(default=0),
):
    with NamedTemporaryFile(delete=False, suffix=f"_{file.filename}") as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name
    try:
        parsed = ResumeParser(tmp_path).get_extracted_data() or {}
        full_text = parsed.get("text") or ""
        try:
            t = tika_from_file(tmp_path)
            full_text = (t.get("content") or "").strip() or full_text
        except Exception:
            pass
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass

    req = [s for s in required_skills.split(",") if s.strip()]
    pref = [s for s in preferred_skills.split(",") if s.strip()]
    scoring = score_candidate(full_text, req, pref, min_years)

    return JSONResponse({
        "fields": parsed,
        "score": scoring,
        "debug": {"used_tika": bool(full_text), "tika_url": TIKA_URL}
    })
