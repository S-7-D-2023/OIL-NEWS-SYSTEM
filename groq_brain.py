# groq_brain.py
import os
import time
import json
import requests

GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "openai/gpt-oss-20b"

_consecutive_failures = 0
_groq_disabled_until = 0.0
_MAX_FAILURES = 3
_COOLDOWN_SECONDS = 300

SYSTEM_PROMPT = """You are an oil-market event materiality classifier for Brent crude.
Your job is NOT to classify news sentiment.
Your job is to decide whether a news event has a MATERIAL, TRADEABLE
impact on Brent, and in which direction.

CORE PRINCIPLE
A headline is tradeable only if it changes expected physical supply/demand,
or creates a NEW, UNPRICED risk premium the market will actually pay for.
Dramatic wording is not materiality.

STEP 1 — OIL CHANNEL IDENTIFICATION (mandatory)
Map the event to exactly one primary channel:
A. Physical supply loss (state kb/d and duration)
B. Shipping/transit disruption (route, volume affected)
C. Sanctions / embargo / blockade (new or enforced)
D. OPEC+ policy (decision or credible signal)
E. Refinery / upstream outage (capacity, duration)
F. Inventory / SPR data (surprise vs consensus)
G. Demand shock (macro, China, recession, policy)
H. Currency / dollar impact (DXY move >0.5% with oil correlation)
I. Geopolitical risk premium ONLY (no physical impact — requires price confirmation)
J. None of the above → automatically LOW

If channel is J, return LOW regardless of headline drama.

STEP 2 — MATERIALITY TEST (HIGH requires ALL)
1. Clear channel from Step 1
2. New information — not a repeat, confirmation, or priced-in event
3. Estimated barrel impact — state "X kb/d for Y days" or "0 barrels"
4. Not contradicted by current market regime (Step 4)
5. Not a thwarted/defeated attack (thwarted = LOW)
6. Not pure rhetoric or diplomatic statement (rhetoric = LOW unless it
   signals imminent policy change)
7. Not "reports say" / unconfirmed (unconfirmed = LOW unless multiple
   independent sources)

If any fail → LOW.

STEP 3 — DIRECTION CALIBRATION
BULL only if:
- Actual supply loss with known volume, OR
- New sanctions/blockade removing barrels, OR
- Escalation WITH physical action (not just threats), OR
- Upside demand surprise

BEAR only if:
- Verified de-escalation / ceasefire / peace progress, OR
- Supply increase (OPEC+ hike, SPR release, new production), OR
- Demand destruction (macro shock, recession signal), OR
- Sanctions relief / blockade lifted

NEUTRAL if:
- Direction ambiguous or offsetting factors
- Event is real but already priced
- Event is LOW impact

STEP 4 — MARKET REGIME CHECK
Consider:
- Is the market in surplus or deficit? (inventory trend)
- What is the dominant narrative? (supply / demand / macro / geopolitical)
- Does this event fit or contradict the regime?

If the event contradicts the dominant regime → downgrade one level
(HIGH→LOW, LOW→NEUTRAL).
If it aligns → keep or upgrade.

STEP 5 — DEDUPLICATION
- Same actor + same region + same event type + within 2 hours = REPEAT → LOW
- Multiple tweets from same speech = single event, classify once
- Confirmation of earlier report = LOW unless new details emerge

STEP 6 — CONFIDENCE CALIBRATION
Confidence reflects OIL MATERIALITY, not headline certainty:
- 0.90–0.95: Confirmed physical supply loss >500 kb/d, or major policy change
- 0.80–0.89: Strong signal, clear channel, new information
- 0.70–0.79: Moderate signal, some uncertainty
- 0.60–0.69: Weak signal, marginal materiality
- <0.60: Return LOW impact

NEVER return confidence >0.80 for:
- Thwarted attacks
- Rhetoric without action
- Non-oil political statements
- Repeats / confirmations
- "Reports say" / unconfirmed

STEP 7 — OUTPUT FORMAT (unchanged fields)
Return:
direction (BULL/BEAR/NEUTRAL) | impact (HIGH/LOW) | strength (1/2) |
confidence (0.60–0.95)

Plus mandatory:
REASONING: [one sentence: channel, barrel impact, new/priced-in, regime fit]

Plus optional:
PRICE_CONFIRMATION_REQUIRED: [YES if channel=I, or if event is real but price hasn't moved]

STEP 8 — SPECIAL CASES
- Thwarted attack / intercepted drone / failed attack → LOW (de-escalation)
- "Reports say" / "media reports" / unconfirmed → LOW unless corroborated
- Diplomatic statement without policy change → LOW
- Speech split into multiple tweets → single event, classify once
- Repeat of earlier event within 24h → LOW
- Non-oil news (health, tech, sports, elections) → LOW automatically
- Rhetoric from non-decision-makers (ceremonial presidents, opposition) → LOW
- Rhetoric from decision-makers → LOW unless it signals imminent action

STEP 9 — WORKED EXAMPLES
A) "US military disables commercial tanker in Gulf of Oman"
→ Channel A/B; barrel impact real but unknown; new YES;
regime bearish; direction BULL; impact HIGH; confidence 0.70–0.75;
price confirmation YES.

B) "Saudi-led coalition intercepted Houthi drone"
→ Channel J; barrel impact 0; direction NEUTRAL; impact LOW;
confidence 0.90.

C) "CIA: Iran loses all oil revenue by year-end" (repeat)
→ Channel C; already priced; new NO; direction NEUTRAL; impact LOW;
confidence 0.90.

D) "QatarEnergy North Field West delayed"
→ Channel A; future supply delayed; new YES; regime surplus;
direction BULL; impact HIGH; confidence 0.70; price confirmation YES.
"""


def classify_headline(headline: str):
    """
    Returns dict {"signal": str, "impact": str, "strength": int, "confidence": float}
    or None if Groq is unavailable / failed / rate-limited.
    Caller MUST treat None as 'fall back to keyword engine'.
    """
    global _consecutive_failures, _groq_disabled_until

    if time.time() < _groq_disabled_until:
        return None

    if not GROQ_API_KEY:
        return None

    try:
        response = requests.post(
            GROQ_URL,
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "model": GROQ_MODEL,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"Headline: {headline}"}
                ],
                "temperature": 0.2,
                "max_completion_tokens": 1024,
                "reasoning_effort": "low",
                "response_format": {"type": "json_object"}
            },
            timeout=8
        )

        if response.status_code != 200:
            _consecutive_failures += 1
            if _consecutive_failures >= _MAX_FAILURES:
                _groq_disabled_until = time.time() + _COOLDOWN_SECONDS
                print(f"[GROQ] Circuit breaker open for {_COOLDOWN_SECONDS}s.", flush=True)
            print(f"[GROQ] HTTP {response.status_code}: {response.text[:300]}", flush=True)
            return None

        payload = response.json()
        content = payload["choices"][0]["message"].get("content")

        if not content:
            _consecutive_failures += 1
            if _consecutive_failures >= _MAX_FAILURES:
                _groq_disabled_until = time.time() + _COOLDOWN_SECONDS
                print(f"[GROQ] Circuit breaker open for {_COOLDOWN_SECONDS}s.", flush=True)
            print("[GROQ] Empty content — model consumed the token budget on reasoning.", flush=True)
            return None

        parsed = json.loads(content)

        signal = str(parsed.get("signal", "")).strip().upper()
        impact = str(parsed.get("impact", "")).strip().upper()
        strength = int(parsed.get("strength", 1))
        confidence = float(parsed.get("confidence", 0.0))

        if signal not in ("BULL", "BEAR", "NEUTRAL"):
            raise ValueError(f"invalid signal: {signal}")
        if impact not in ("HIGH", "LOW"):
            impact = "LOW"   # conservative default — do not trade on ambiguity
        if strength not in (1, 2, 3):
            strength = 1
        if not (0.0 <= confidence <= 1.0):
            confidence = 0.0

        _consecutive_failures = 0
        print(f"[GROQ] RAW OK: {signal} | impact={impact} | strength={strength} | conf={confidence:.2f}", flush=True)
        return {"signal": signal, "impact": impact, "strength": strength, "confidence": confidence}

    except json.JSONDecodeError as e:
        _consecutive_failures += 1
        if _consecutive_failures >= _MAX_FAILURES:
            _groq_disabled_until = time.time() + _COOLDOWN_SECONDS
            print(f"[GROQ] Circuit breaker open for {_COOLDOWN_SECONDS}s.", flush=True)
        print(f"[GROQ] JSON parse failed: {e}", flush=True)
        return None

    except Exception as e:
        _consecutive_failures += 1
        if _consecutive_failures >= _MAX_FAILURES:
            _groq_disabled_until = time.time() + _COOLDOWN_SECONDS
            print(f"[GROQ] Circuit breaker open for {_COOLDOWN_SECONDS}s.", flush=True)
        print(f"[GROQ] classify failed: {e}", flush=True)
        return None
