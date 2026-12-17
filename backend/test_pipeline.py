import sys, types, json
sys.path.insert(0, ".")

# ---- stub heavy deps ----
RESUME_CHUNKS = [
    "Projects: Built an analytics dashboard using React and Tailwind CSS",
    "Projects: Created REST APIs with FastAPI and SQLite",
    "Skills: Python, React, FastAPI, SQL",
    "Education: B.Tech Information Technology",
]
emb = types.ModuleType("app.services.embedding")
emb.generate_query_embeddings_batch = lambda texts: [[0.0] for _ in texts]
vs = types.ModuleType("app.services.vector_store")
vs.query_top_k_chunks_for_requirement = lambda rid, e, k=5: [{"chunk_text": c, "score": 0.5} for c in RESUME_CHUNKS[:k]]
rr = types.ModuleType("app.services.reranker")
def fake_rerank(req, chunks):
    # pretend the cross-encoder is poorly calibrated: low scores everywhere
    return [{"chunk": c, "score": 0.12 - 0.01*i} for i, c in enumerate(chunks)]
rr.rerank = fake_rerank
for m in (emb, vs, rr): sys.modules[m.__name__] = m

# ---- fake Gemini ----
class FakeResp:  # noqa
    def __init__(self, t): self.text = t
class FakeModel:
    def __init__(self, *a, **k): pass
    def generate_content(self, prompt):
        if "Extract ONLY what the CANDIDATE" in prompt or "analysing a job description" in prompt:
            return FakeResp(json.dumps({"requirements": [
                {"text": "Frontend development", "urgency": "CRITICAL"},
                {"text": "Backend development with Python", "urgency": "MEDIUM"},
                {"text": "Kubernetes", "urgency": "LOW"},
                {"text": "frontend development", "urgency": "LOW"},  # duplicate
            ]}))
        if USE_BAD_JUDGE: raise RuntimeError("quota exceeded")
        data = json.loads(prompt.split("Data:\n",1)[1])
        res = []
        for it in data:
            r = it["requirement"]
            if r == "Frontend development": res.append({"id": it["id"], "score": 92, "reason": "React/Tailwind dashboard", "evidence_index": 0})
            elif r.startswith("Backend"):   res.append({"id": it["id"], "score": 88, "reason": "FastAPI REST APIs", "evidence_index": 1})
            else:                           res.append({"id": it["id"], "score": 5, "reason": "No evidence", "evidence_index": None})
        return FakeResp("```json\n" + json.dumps({"results": res}) + "\n```")
g = types.ModuleType("google.generativeai"); g.configure = lambda **k: None; g.GenerativeModel = FakeModel
sys.modules["google"] = types.ModuleType("google"); sys.modules["google.generativeai"] = g

USE_BAD_JUDGE = False
from app.services.semantic_matching import match_resume_to_requirements
from app.services.skill_matching import compute_match_score
from app.services.gap_analyzer import analyze_gaps
from app.schemas import MatchScore, GapAnalysis

JD = "We need a frontend developer. Requirements: must have React. Kubernetes is a plus."

r = match_resume_to_requirements("rid", JD)
for m in r["requirement_matches"]:
    print(f'{m["requirement"]:<32} {m["category"]:<8} score={m["score"]:<5} verdict={m["verdict"]:<8} evid={bool(m["evidence"])}')
print("semantic_similarity =", r["semantic_similarity"])
assert len(r["requirement_matches"]) == 3, "dedupe failed"
assert r["requirement_matches"][0]["verdict"] == "strong"
assert r["requirement_matches"][2]["evidence"] is None
# weighted: (3*.92 + 1*.88 + .5*.05)/4.5
assert abs(r["semantic_similarity"] - round((3*.92+.88+.5*.05)/4.5, 2)) < 0.011

ms = compute_match_score(r["semantic_similarity"], r["requirement_matches"],
                         resume_skills=["python","react","fastapi"], resume_experience_years=0.5, job_description=JD)
print("overall =", ms["overall_score"], "skill =", ms["skill_score"], "exp =", ms["experience_score"])
assert ms["skill_score"] is not None, "skill component should now be active"
MatchScore(**ms)                       # schema accepts the new fields
ga = analyze_gaps(r["requirement_matches"]); GapAnalysis(**ga)
print("gaps:", ga["summary"])

# ---- Gemini down: must fall back, not crash ----
USE_BAD_JUDGE = True
r2 = match_resume_to_requirements("rid", JD)
print("fallback semantic_similarity =", r2["semantic_similarity"], [m["verdict"] for m in r2["requirement_matches"]])
print("ALL TESTS PASSED")