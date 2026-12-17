"""
LLM HELPERS: requirement extraction, evidence judging, experience estimate

The embedding model + cross-encoder find WHICH resume lines are most
relevant to each job requirement. This module lets Gemini decide whether
that evidence actually SATISFIES the requirement, by meaning:

    requirement: "Frontend development"
    evidence:    "Built dashboards using React and Tailwind CSS"
    -> strong match (React is frontend work), no shared keyword needed.

Every function returns None / partial results on failure so the caller can
fall back to the reranker-only behaviour instead of crashing the analysis.
"""

import json
import re
import time

import google.generativeai as genai
from google.api_core import retry as _retry

from app.config import settings

genai.configure(api_key=settings.GEMINI_API_KEY)

_model = genai.GenerativeModel(
    settings.GEMINI_MODEL,
    generation_config={
        "temperature": 0,
        "response_mime_type": "application/json",
    },
)

VALID_URGENCY = {"CRITICAL", "HIGH", "MEDIUM", "LOW"}
VALID_KINDS = {"skill", "experience_years", "soft_skill"}
MAX_REQUIREMENTS = 12
JUDGE_BATCH_SIZE = 12
MAX_EVIDENCE_CHARS = 400

# ------------------------------------------------------------
# Time limits. Without these, the Gemini SDK can silently retry for
# several minutes when the quota is exhausted or the model name is wrong,
# which makes the whole analysis look frozen.
# ------------------------------------------------------------
_RETRY = _retry.Retry(
    predicate=_retry.if_transient_error,
    initial=1.0,
    maximum=3.0,
    multiplier=2.0,
    timeout=15.0,       # stop retrying after 15 s
)
REQUEST_OPTIONS = {"retry": _RETRY, "timeout": settings.GEMINI_TIMEOUT}  # set GEMINI_TIMEOUT in .env

# Circuit breaker: after one failed call, skip Gemini for a while so the
# rest of the analysis finishes instantly using the fallback logic.
COOLDOWN_SECONDS = 90
_disabled_until = 0.0


def gemini_available() -> bool:
    return time.time() >= _disabled_until


def mark_unavailable():
    global _disabled_until
    _disabled_until = time.time() + COOLDOWN_SECONDS


def _call_json(prompt: str):
    if not gemini_available():
        return None
    try:
        response = _model.generate_content(prompt, request_options=REQUEST_OPTIONS)
        text = (response.text or "").strip()
    except Exception as e:
        print(f"WARNING: Gemini call failed, using fallback for {COOLDOWN_SECONDS}s: {e}")
        mark_unavailable()
        return None

    try:
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
        return json.loads(text)
    except ValueError as e:
        print(f"WARNING: Gemini returned invalid JSON: {e}")
        return None


# ============================================================
# 1. JD -> clean list of requirements
# ============================================================

def extract_requirements(job_description: str) -> list[dict] | None:
    prompt = f"""You are a recruiter analysing a job description.

Extract ONLY what the CANDIDATE must have or be able to do: skills, tools,
technologies, experience, qualifications and responsibilities.

Do NOT include: company description, benefits, stipend/salary, location,
internship/contract duration, or application instructions.

Rules:
- One atomic requirement per item, written as a short phrase.
- MERGE overlapping items. If a responsibility and a requirement describe
  the same thing (e.g. "convert designs into responsive pages" and "strong
  understanding of responsive web design"), output ONE item and keep the
  higher urgency. Never output two items that a recruiter would see as the
  same requirement.
- Return at most {MAX_REQUIREMENTS} items, most important first.
- Keep qualifiers that change the meaning, e.g. "through internships or
  projects".
- urgency:
    CRITICAL = explicitly mandatory (must have, required, minimum, at least)
    HIGH     = strongly emphasised (strong, proven, extensive, expert)
    MEDIUM   = normal listed requirement or responsibility
    LOW      = preferred / nice to have / bonus
- kind:
    "skill"            = a technical skill, tool, technology, responsibility,
                         education or domain knowledge a resume can show
    "experience_years" = ONLY a requirement about HOW LONG the candidate has
                         worked (e.g. "minimum 6 months of experience").
                         Also give "min_months" as a number.
    "soft_skill"       = a personality / interpersonal trait a resume cannot
                         really prove (e.g. "good communication skills",
                         "self-motivated", "team player")

Return JSON exactly like:
{{"requirements": [{{"text": "short phrase",
  "urgency": "CRITICAL|HIGH|MEDIUM|LOW",
  "kind": "skill|experience_years|soft_skill",
  "min_months": null}}]}}

Job description:
{job_description[:6000]}"""

    data = _call_json(prompt)
    if not isinstance(data, dict):
        return None

    seen, cleaned = set(), []
    for item in data.get("requirements", []):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()
        urgency = str(item.get("urgency", "MEDIUM")).upper()
        kind = str(item.get("kind", "skill")).lower()
        key = text.lower()
        if not text or key in seen:
            continue
        seen.add(key)

        try:
            min_months = float(item["min_months"]) if item.get("min_months") is not None else None
        except (TypeError, ValueError):
            min_months = None

        cleaned.append({
            "text": text,
            "urgency": urgency if urgency in VALID_URGENCY else "MEDIUM",
            "kind": kind if kind in VALID_KINDS else "skill",
            "min_months": min_months if (min_months and min_months > 0) else None,
        })

    return cleaned[:MAX_REQUIREMENTS] or None


# ============================================================
# 2. Judge each requirement against its retrieved evidence
# ============================================================

def _judge_batch(items: list[dict]) -> dict[int, dict]:
    payload = [
        {
            "id": it["id"],
            "requirement": it["requirement"],
            "evidence": [
                f"[{i}] {chunk[:MAX_EVIDENCE_CHARS]}"
                for i, chunk in enumerate(it["evidence"])
            ],
        }
        for it in items
    ]

    prompt = f"""You are a strict but fair technical recruiter.

For each requirement, decide how well the candidate's resume EVIDENCE
satisfies it. Judge by MEANING, not keywords. Examples:
- hands-on React work satisfies "frontend development"
- building REST endpoints with FastAPI satisfies "backend development"
- Figma wireframes satisfy "UI design"

Use ONLY the evidence provided. Do not assume skills that are not supported.

Score from 0 to 100 and be conservative, as a real recruiter would:
  90-100 = explicit, specific, hands-on evidence, ideally with a result or
           a number. Rare.
  70-89  = clearly demonstrated, directly relevant
  50-69  = strongly implied, or closely related technology/experience
  30-49  = adjacent or only partly covers the requirement
  0-29   = no real evidence
A skill that is merely listed in a skills section, with no project or job
using it, can score at most 65.

Return JSON exactly like:
{{"results": [{{"id": 0, "score": 0, "reason": "one short sentence",
"evidence_index": 0}}]}}

evidence_index is the [number] of the snippet that MOST DIRECTLY shows the
requirement (prefer a snippet that names the relevant technology or action
over a generic one), or null if none.

Data:
{json.dumps(payload)}"""

    data = _call_json(prompt)
    out: dict[int, dict] = {}
    if not isinstance(data, dict):
        return out

    for r in data.get("results", []):
        try:
            idx = r.get("evidence_index")
            out[int(r["id"])] = {
                "score": max(0.0, min(100.0, float(r["score"]))),
                "reason": str(r.get("reason", "")).strip(),
                "evidence_index": int(idx) if idx is not None else None,
            }
        except (KeyError, TypeError, ValueError):
            continue
    return out


def judge_requirements(items: list[dict]) -> dict[int, dict]:
    """items: [{"id": int, "requirement": str, "evidence": [str, ...]}]
    Returns {id: {"score": 0-100, "reason": str, "evidence_index": int|None}}.
    Requirements the LLM could not judge are simply missing from the result."""
    results: dict[int, dict] = {}
    for start in range(0, len(items), JUDGE_BATCH_SIZE):
        results.update(_judge_batch(items[start:start + JUDGE_BATCH_SIZE]))
    return results


# ============================================================
# 3. Estimate months of relevant experience
# ============================================================

def estimate_experience(resume_text: str, requirement_text: str) -> dict | None:
    """Embeddings cannot add up durations, so ask the LLM to do it.
    Returns {"months": float, "summary": str} or None."""
    prompt = f"""You are a recruiter checking this job requirement against a resume:

REQUIREMENT: {requirement_text}

Estimate how many MONTHS of relevant hands-on experience the candidate has.
- Count jobs and internships using their stated dates.
- Count personal or academic projects ONLY if the requirement says projects
  count. Then count only a reasonable duration for substantial projects and
  never invent dates.
- Do not count overlapping periods twice.
- If nothing relevant is found, return 0.

Return JSON exactly like:
{{"months": 0, "summary": "one short sentence saying what you counted"}}

Resume:
{resume_text[:6000]}"""

    data = _call_json(prompt)
    if not isinstance(data, dict):
        return None
    try:
        months = float(data["months"])
    except (KeyError, TypeError, ValueError):
        return None
    return {
        "months": max(0.0, min(600.0, months)),
        "summary": str(data.get("summary", "")).strip(),
    }
