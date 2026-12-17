"""
STAGES 7-12 orchestration.
"""
import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.schemas import AnalysisRequest, AnalysisResponse
from app.services.sentiment_analysis import analyze_sentiment
from app.services.skill_matching import compute_match_score, dedupe_skills
from app.services.semantic_matching import match_resume_to_requirements
from app.services.gap_analyzer import analyze_gaps
from app.services.llm_feedback import generate_feedback
from app.services.report_generator import build_report
from app.database.db import get_db
from app.database.models import Resume

router = APIRouter(prefix="/api/analysis", tags=["analysis"])


@router.post("/", response_model=AnalysisResponse)
async def analyze_resume(request: AnalysisRequest, db: Session = Depends(get_db)):
    resume = db.query(Resume).filter(Resume.id == request.resume_id).first()
    if not resume:
        raise HTTPException(404, "Resume not found.")

    t0 = time.time()
    semantic_result = match_resume_to_requirements(
        request.resume_id,
        request.job_description,
        resume_text=resume.raw_text,
        fallback_experience_years=resume.experience_years,
    )
    print(f"[analysis] semantic matching took {time.time() - t0:.1f}s")

    # Prefer the LLM's duration estimate (counts internships/projects); fall
    # back to the dates found by the regex parser.
    estimated = semantic_result.get("estimated_experience_years")
    experience_years = estimated if estimated is not None else resume.experience_years

    extracted_info = {
        "skills": dedupe_skills(resume.skills),
        "education": resume.education,
        "experience_years": round(experience_years, 1) if experience_years is not None else None,
    }

    sentiment = analyze_sentiment(resume.raw_text)
    match_score = compute_match_score(
        semantic_similarity=semantic_result["semantic_similarity"],
        requirement_matches=semantic_result["requirement_matches"],
        resume_skills=resume.skills,
        resume_experience_years=experience_years,
        job_description=request.job_description,
    )
    gap_analysis = analyze_gaps(semantic_result["requirement_matches"])
    t1 = time.time()
    feedback = generate_feedback(match_score, sentiment, request.job_description)
    print(f"[analysis] feedback took {time.time() - t1:.1f}s, total {time.time() - t0:.1f}s")

    return build_report(
        resume_id=request.resume_id,
        extracted_info=extracted_info,
        sentiment=sentiment,
        match_score=match_score,
        gap_analysis=gap_analysis,
        llm_feedback=feedback,
    )