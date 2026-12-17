"""
STAGES 7-10 (core engine): SEMANTIC REQUIREMENT MATCHING

Pipeline per job requirement:
  1. Bi-encoder (BGE) retrieves the top-K most similar resume chunks.
  2. Cross-encoder re-ranks them. The shortlist given to the LLM is the
     UNION of both rankings, so evidence is not lost if one model is wrong.
  3. Gemini judges whether the evidence satisfies the requirement by
     MEANING (React => frontend development).
  4. Requirement scores are combined with urgency weights.

Special requirement kinds (set by the LLM extractor):
  - experience_years : embeddings cannot add up durations, so Gemini
                       estimates months; it is scored against min_months
                       and handled by the experience component of the final
                       score (excluded from the semantic average).
  - soft_skill       : "good communication" cannot be proven by a resume.
                       Counted only when evidence exists; never penalised.

If Gemini is unavailable, each requirement falls back to the
reranker-score-vs-threshold behaviour, so the analysis still completes.
"""
from app.services.chunking import chunk_job_description, classify_urgency
from app.services.embedding import generate_query_embeddings_batch
from app.services.vector_store import query_top_k_chunks_for_requirement
from app.services.reranker import rerank
from app.services.llm_judge import (
    extract_requirements,
    judge_requirements,
    estimate_experience,
)
from app.services.skill_matching import extract_required_experience

CANDIDATES_PER_REQUIREMENT = 8   # retrieved from ChromaDB
RERANK_KEEP = 4                  # best chunks by cross-encoder
BI_ENCODER_KEEP = 4              # best chunks by embedding similarity
MAX_EVIDENCE = 6                 # snippets shown to Gemini per requirement
FALLBACK_THRESHOLD = 0.40        # used only when Gemini is unavailable

URGENCY_WEIGHT = {"CRITICAL": 3.0, "HIGH": 2.0, "MEDIUM": 1.0, "LOW": 0.25}
SOFT_SKILL_WEIGHT = 0.5


def _verdict(score: float) -> str:
    if score >= 0.70:
        return "strong"
    if score >= 0.35:
        return "partial"
    return "none"


def _get_requirements(job_description: str) -> list[dict]:
    """LLM extraction first; fall back to the rule-based chunker."""
    extracted = extract_requirements(job_description)
    if extracted:
        return extracted
    print("WARNING: using rule-based requirement extraction.")
    return [
        {"text": t, "urgency": classify_urgency(t), "kind": "skill", "min_months": None}
        for t in chunk_job_description(job_description)
    ]


def _shortlist(candidates: list[dict], reranked: list[dict]) -> list[str]:
    """Union of the cross-encoder's best and the embedding model's best."""
    ordered = [r["chunk"] for r in reranked[:RERANK_KEEP]] + [
        c["chunk_text"] for c in candidates[:BI_ENCODER_KEEP]
    ]
    seen, out = set(), []
    for chunk in ordered:
        if chunk not in seen:
            seen.add(chunk)
            out.append(chunk)
    return out[:MAX_EVIDENCE]


def _score_experience(req, resume_text, fallback_years):
    """Returns (score 0-1, reason, evidence_or_None, months) or None."""
    min_months = req.get("min_months")
    if not min_months:
        years = extract_required_experience(req["text"])
        min_months = years * 12 if years else None
    if not min_months:
        return None

    estimate = estimate_experience(resume_text, req["text"]) if resume_text else None
    if estimate is not None:
        months, summary = estimate["months"], estimate["summary"]
    elif fallback_years is not None:
        months, summary = fallback_years * 12, "Based on dated work entries only."
    else:
        return None

    score = min(1.0, months / min_months)
    reason = f"About {months:g} of {min_months:g} required months. {summary}".strip()
    evidence = summary if (score >= 0.70 and summary) else None
    return score, reason, evidence, months


def match_resume_to_requirements(
    resume_id: str,
    job_description: str,
    resume_text: str = "",
    fallback_experience_years: float | None = None,
) -> dict:
    requirements = _get_requirements(job_description)
    if not requirements:
        return {"requirement_matches": [], "semantic_similarity": 0.0,
                "estimated_experience_years": None}

    texts = [r["text"] for r in requirements]
    embeddings = generate_query_embeddings_batch(texts)

    # ---- Stage 1+2: retrieve, rerank, build evidence shortlist ---------
    shortlists, top_scores = [], []
    for req, emb in zip(requirements, embeddings):
        if req.get("kind") == "experience_years":
            shortlists.append([])
            top_scores.append(0.0)
            continue
        candidates = query_top_k_chunks_for_requirement(
            resume_id, emb, k=CANDIDATES_PER_REQUIREMENT
        )
        reranked = rerank(req["text"], [c["chunk_text"] for c in candidates])
        shortlists.append(_shortlist(candidates, reranked))
        top_scores.append(reranked[0]["score"] if reranked else 0.0)

    # ---- Stage 3: LLM judges meaning-level match ---------------------
    judged = judge_requirements([
        {"id": i, "requirement": req["text"], "evidence": shortlist}
        for i, (req, shortlist) in enumerate(zip(requirements, shortlists))
        if shortlist
    ])

    # ---- Stage 4: build per-requirement results ----------------------
    matches, weighted_sum, weight_total = [], 0.0, 0.0
    estimated_years = None

    for i, req in enumerate(requirements):
        kind = req.get("kind", "skill")
        urgency = req["urgency"]
        chunks = shortlists[i]
        top_rerank = top_scores[i]

        # ---------- experience duration requirement ----------
        if kind == "experience_years":
            exp = _score_experience(req, resume_text, fallback_experience_years)
            if exp is None:
                score, reason, evidence, months = 0.0, "Could not estimate experience.", None, None
                verdict, category, weight = "unverified", urgency, 0.0
            else:
                score, reason, evidence, months = exp
                verdict, category, weight = _verdict(score), urgency, 0.0
                if estimated_years is None:
                    estimated_years = round(months / 12, 2)
            matches.append({
                "requirement": req["text"], "evidence": evidence,
                "supporting_evidence": [evidence] if evidence else [],
                "score": round(score, 2), "raw_similarity": None,
                "category": category, "weight": weight,
                "verdict": verdict, "reason": reason,
            })
            continue   # weight 0 -> handled by the experience component

        # ---------- normal / soft-skill requirement ----------
        if not chunks:
            score, reason, cited = 0.0, "No relevant content found in the resume.", None
        elif i in judged:
            j = judged[i]
            score, reason, cited = j["score"] / 100.0, j["reason"], j["evidence_index"]
        else:  # Gemini could not judge this requirement -> fallback
            score = top_rerank if top_rerank >= FALLBACK_THRESHOLD else 0.0
            reason = "Matched by semantic similarity only (LLM unavailable)."
            cited = 0

        verdict = _verdict(score)
        if cited is None or not (0 <= cited < len(chunks)):
            cited = 0
        evidence = chunks[cited] if (chunks and verdict != "none") else None
        supporting = ([evidence] + [c for k, c in enumerate(chunks) if k != cited][:2]) if evidence else []

        category = urgency
        if kind == "soft_skill":
            weight = SOFT_SKILL_WEIGHT
            if verdict == "none":
                # Cannot be proven from a resume: show it, but never penalise.
                verdict, category, weight = "unverified", "LOW", 0.0
                reason = "Cannot be verified from a resume - assess in the interview."
        else:
            weight = URGENCY_WEIGHT.get(urgency, 1.0)

        matches.append({
            "requirement": req["text"], "evidence": evidence,
            "supporting_evidence": supporting,
            "score": round(score, 2), "raw_similarity": round(top_rerank, 2),
            "category": category, "weight": weight,
            "verdict": verdict, "reason": reason,
        })
        weighted_sum += weight * score
        weight_total += weight

    semantic_similarity = weighted_sum / weight_total if weight_total else 0.0
    return {
        "requirement_matches": matches,
        "semantic_similarity": round(semantic_similarity, 2),
        "estimated_experience_years": estimated_years,
    }
