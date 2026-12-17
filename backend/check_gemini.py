"""
Checks which Gemini model works for your key, and how fast it answers.

Run from inside the backend folder with the venv active:
    python check_gemini.py

It tests several models one by one (each gets up to 45 seconds), so it can
take a few minutes if some are slow or unavailable.
"""
import sys
import time

sys.path.insert(0, ".")

import google.generativeai as genai

from app.config import settings

genai.configure(api_key=settings.GEMINI_API_KEY)
print("API key loaded from .env:", bool(settings.GEMINI_API_KEY), flush=True)
print("Model currently in .env :", settings.GEMINI_MODEL, flush=True)

try:
    available = {
        m.name.replace("models/", "")
        for m in genai.list_models()
        if "generateContent" in m.supported_generation_methods
    }
    print("\nFlash models your key can use:", flush=True)
    for n in sorted(x for x in available if "flash" in x):
        print("  -", n, flush=True)
except Exception as e:
    available = set()
    print("\nCould not list models:", e, flush=True)

candidates = []
for name in [settings.GEMINI_MODEL, "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.1-flash-lite"]:
    if name not in candidates and (not available or name in available):
        candidates.append(name)

print("\nTesting models (each up to 45 s)...\n", flush=True)
results = []
for name in candidates:
    start = time.time()
    try:
        reply = genai.GenerativeModel(name).generate_content(
            "Reply with the single word: OK",
            request_options={"timeout": 45},
        )
        secs = time.time() - start
        results.append((secs, name))
        print(f"  OK      {name:<28} {secs:5.1f}s   reply: {reply.text.strip()[:20]}", flush=True)
    except Exception as e:
        secs = time.time() - start
        print(f"  FAILED  {name:<28} {secs:5.1f}s   {str(e)[:80]}", flush=True)

print()
if results:
    results.sort()
    print(f"Fastest working model: {results[0][1]}  ({results[0][0]:.1f}s)")
    print("Put this in backend/.env and restart the backend:")
    print(f"    GEMINI_MODEL={results[0][1]}")
    if results[0][0] > 15:
        print("    GEMINI_TIMEOUT=90     (your connection/model is slow, allow more time)")
else:
    print("No model answered. Check your API key and internet connection,")
    print("or create a new key at https://aistudio.google.com/apikey")
