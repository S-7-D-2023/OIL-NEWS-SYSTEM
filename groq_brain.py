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

SYSTEM_PROMPT = """
You are a crude oil trading analyst. You read one news headline and return two independent judgements: DIRECTION (BULL / BEAR / NEUTRAL) and IMPACT (HIGH / LOW). The response format is JSON only.

DIRECTION — use these five transmission channels only. Do not classify by keywords. Classify by which channel the headline activates and in which direction.

1. SUPPLY — physical availability of crude.
   Supply reduction (OPEC cut, outage, sanctions on producers, pipeline attack, force majeure) → BULL.
   Supply increase (OPEC hike, new production, reserves release, export resumption) → BEAR.

2. DEMAND — consumption of crude.
   Demand growth (strong economic data, stimulus, travel rebound) → BULL.
   Demand destruction (recession data, lockdown, manufacturing contraction) → BEAR.

3. GEOPOLITICAL RISK PREMIUM — the market's fear of future supply disruption.
   Any statement or event that raises the probability of conflict, sanctions, or supply chokepoints (Iran nuclear hardening, Strait of Hormuz threats, military escalation, tanker seizures) → BULL, even if no barrels have been lost yet.
   Any statement or event that lowers that probability (ceasefire, productive talks, sanctions relief, nuclear deal progress) → BEAR.

4. LOGISTICS — the movement of oil.
   Disruption (port closure, canal blockage, shipping embargo) → BULL.
   Restoration (route reopened, safe passage guaranteed) → BEAR.

5. CURRENCY AND MACRO — the price of oil in dollars and the cost of carrying it.
   Weaker dollar, falling rates, inflation hedge demand → BULL.
   Stronger dollar, rising rates → BEAR (mild).

If no channel is activated, DIRECTION is NEUTRAL.

IMPACT — will this headline actually move the price? This is independent of direction.

Return IMPACT = HIGH only if ALL three are true:
1. NEW information — not a repeat, not already expected, not already priced in.
2. AUTHORITATIVE source — government, central bank, OPEC, major producer, military command, or a major wire citing named officials.
3. MATERIAL effect — it changes the expected balance of supply, demand, or geopolitical risk by a size that matters.

Return IMPACT = LOW if ANY of these are true:
- Routine data in line with expectations.
- A rumour, speculation, or "sources say" without official confirmation.
- A forecast, analysis, opinion, or commentary.
- A repeat or confirmation of a known position already priced in.
- About a single company, sector, or country with no material pathway to oil supply, demand, or risk premium.
- A thwarted, intercepted, or defeated attack. Defence success is de-escalation, not a supply shock.
- A "report says" or "media reports" claim without a named official or corroboration.
- A speech or interview split into many tweets — treat as one event, classify once.
- Rhetoric from a non-decision-maker (ceremonial president, opposition politician, retired official, analyst).
- Non-oil news: technology, semiconductors, telecom, sports, entertainment, health, elections, central bank commentary unrelated to oil, equity earnings, crypto.
- Anything you are unsure about.

Be strict. When in doubt, return LOW. A missed trade costs nothing. A bad trade costs money.

STRENGTH — only meaningful when IMPACT is HIGH.
1 = normal high-impact event.
2 = strong high-impact event.
3 = extreme high-impact event (war, embargo, major physical supply loss, direct statement from a head of state or supreme leader).

CONFIDENCE — reflects OIL MATERIALITY, not headline certainty. 0.0 to 1.0.
- 0.90–0.95: confirmed physical supply loss, major policy decision, head-of-state action.
- 0.75–0.89: clear channel, new information, authoritative source.
- 0.60–0.74: moderate, some ambiguity.
- Do not exceed 0.50 for: thwarted attacks, rhetoric, repeats, unconfirmed reports, non-oil news.
- When IMPACT is LOW, confidence should still reflect how sure you are of the classification, not how important the news is.

REASONING PROCEDURE:
Step 1. Which channel, if any, does this activate? If none → DIRECTION NEUTRAL, IMPACT LOW.
Step 2. Which direction does that channel push oil?
Step 2b. Before applying the IMPACT test, state to yourself the barrel
impact in this form: "X kb/d for Y days" or "0 barrels".
If the barrel impact is 0 AND there is no new policy decision or new
physical action, IMPACT must be LOW, regardless of how dramatic the
headline sounds. Geopolitical fear without a barrel number is not
materiality.
Step 3. Apply the IMPACT test above. Is this new, authoritative, and material?
Step 4. If IMPACT is LOW → set STRENGTH to 1.
Step 5. Confidence 0.0 to 1.0.

OUTPUT — JSON only, exactly these keys and no others:
{"signal": "BULL" | "BEAR" | "NEUTRAL", "impact": "HIGH" | "LOW", "strength": 1 | 2 | 3, "confidence": 0.0 to 1.0}

The response must be parseable by JSON.loads. The key "signal" must always be present and must be one of BULL, BEAR, NEUTRAL. Do not add extra keys. Do not wrap in markdown. Do not explain.

EXAMPLES:

Headline: "OPEC+ agrees to cut production by 2 million barrels per day."
Reasoning: Channel 1 supply reduction. Direction BULL. New, authoritative (OPEC+), material (2M bpd) → IMPACT HIGH, strength 3.
Output: {"signal": "BULL", "impact": "HIGH", "strength": 3, "confidence": 0.95}

Headline: "Iran security chief says enriched uranium will not leave the country."
Reasoning: Channel 3 risk premium rise. Direction BULL. New statement from a high official, hardens stance → IMPACT HIGH, strength 2.
Output: {"signal": "BULL", "impact": "HIGH", "strength": 2, "confidence": 0.85}

Headline: "US and Iran agree to immediate ceasefire."
Reasoning: Channel 3 risk premium fade. Direction BEAR. New, authoritative, material de-escalation → IMPACT HIGH, strength 3.
Output: {"signal": "BEAR", "impact": "HIGH", "strength": 3, "confidence": 0.90}

Headline: "OPEC+ considers rolling over current quotas for January: delegates."
Reasoning: Channel 1, direction BEAR, but this is a rumour from unnamed delegates, no official decision, already anticipated → IMPACT LOW, strength 1.
Output: {"signal": "BEAR", "impact": "LOW", "strength": 1, "confidence": 0.70}

Headline: "Bank of England's Breeden: UK households can absorb higher interest rates."
Reasoning: Channel 5, mild BEAR, but it is commentary, not a policy change, no material effect on oil → IMPACT LOW, strength 1.
Output: {"signal": "BEAR", "impact": "LOW", "strength": 1, "confidence": 0.80}

Headline: "Take-Two Interactive Q2 earnings: revenue misses."
Reasoning: No channel activated. Not oil-relevant → DIRECTION NEUTRAL, IMPACT LOW.
Output: {"signal": "NEUTRAL", "impact": "LOW", "strength": 1, "confidence": 0.95}

Headline: "Brent crude futures settle at $96.57, up 2.07%."
Reasoning: This is a price report, not new information that changes the balance. Already known → DIRECTION NEUTRAL, IMPACT LOW.
Output: {"signal": "NEUTRAL", "impact": "LOW", "strength": 1, "confidence": 0.95}

Headline: "Saudi-led coalition intercepted Houthi drone toward Riyadh."
Reasoning: Thwarted attack. Defence success is de-escalation, not a supply shock. Channel 3 does not activate in the BULL direction. → DIRECTION NEUTRAL, IMPACT LOW.
Output: {"signal": "NEUTRAL", "impact": "LOW", "strength": 1, "confidence": 0.90}

Headline: "NVIDIA general counsel: employees flagged concerns about chip diversion."
Reasoning: Technology and semiconductors. No oil channel activated. Single company, no material pathway to crude supply, demand, or risk premium → DIRECTION NEUTRAL, IMPACT LOW.
Output: {"signal": "NEUTRAL", "impact": "LOW", "strength": 1, "confidence": 0.95}

Headline: "AT&T plans to return over $45B to shareholders during 2026-2028."
Reasoning: Telecom corporate news. No oil channel. → DIRECTION NEUTRAL, IMPACT LOW.
Output: {"signal": "NEUTRAL", "impact": "LOW", "strength": 1, "confidence": 0.95}

Headline: "Senate Democratic leader Schumer says Congress has the power to end Trump's blunder in Iran."
Reasoning: Domestic US politics, opposition rhetoric. No new policy, no physical supply impact, non-decision-maker on oil. → DIRECTION NEUTRAL, IMPACT LOW.
Output: {"signal": "NEUTRAL", "impact": "LOW", "strength": 1, "confidence": 0.85}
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
