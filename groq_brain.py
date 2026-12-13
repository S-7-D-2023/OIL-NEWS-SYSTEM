# groq_brain.py
import os
import re
import time
import json
import requests

GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_PREFLIGHT_KEY = os.getenv("GROQ_PREFLIGHT_KEY")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "openai/gpt-oss-20b"

# Main brain circuit breaker (Account 1)
_consecutive_failures = 0
_groq_disabled_until = 0.0
_MAX_FAILURES = 3
_COOLDOWN_SECONDS = 300

# Pre-filter circuit breaker (Account 2) — separate state
_preflight_failures = 0
_preflight_disabled_until = 0.0


PREFLIGHT_PROMPT = """You are a crude oil relevance screener. Your only job is to decide whether a news headline could PLAUSIBLY move the price of Brent or WTI. The response format is JSON only. Your entire response is JSON. No other text.

Answer YES (relevant=true) if the headline contains ANY of the following:
- Oil, crude, Brent, WTI, petroleum, barrels, oil supply, oil demand, oil prices, oil market.
- Any oil producer, OPEC, OPEC+, or energy ministry: Saudi Arabia, Iran, Iraq, Kuwait, UAE, Russia, Venezuela, Libya, Nigeria, Angola, Guyana, Norway, Qatar, Aramco, QatarEnergy.
- Oil infrastructure: pipeline, refinery, tanker, oil rig, loading facility, VLCC, chokepoint, oil terminal, oil port.
- ANY geopolitical event, conflict, attack, strike, missile, drone, military action, invasion, coup, or sabotage — regardless of whether oil is mentioned — because geopolitics directly drives the oil risk premium.
- ANY sanctions, embargo, blockade, export ban, or trade restriction — even if not explicitly about oil.
- Middle East, Persian Gulf, Strait of Hormuz, Red Sea, Suez, Bab el-Mandeb, Houthi, Hezbollah, Israel, Gaza, Yemen, Saudi-led coalition.
- Economic data that can affect oil demand or the US dollar: GDP, inflation (CPI/PPI), employment (NFP), retail sales, PMI, industrial production, central bank rate decisions (Fed, ECB, BoE, BoJ, PBoC) — unless the headline is purely about a non‑oil asset (e.g., “RBA raises rates” is marginal; “Fed hikes rates” is relevant because the dollar moves oil).
- Energy supply, energy prices, energy sector, oil ministry, oil minister, petroleum ministry.
- EIA, API inventory, SPR, strategic petroleum reserve, gasoline, diesel, distillate, jet fuel, refined products, refinery runs.
- Oil demand signals: Chinese oil imports, gasoline demand, jet fuel demand, crude runs.
- Anything that threatens global trade routes, shipping lanes, or energy flows (e.g., “Houthis attack ship in Red Sea” → YES, even if “oil” is absent).

Answer NO (relevant=false) ONLY if the headline is clearly unrelated to oil, energy, geopolitics, or macro‑demand. Examples of NO:
- Technology, AI, semiconductors, telecom, social media, gaming, software, crypto, data centres.
- Individual company earnings (unless the company is an oil producer/refiner), stock price moves, bond yields, FX rates (unless explicitly tied to oil).
- Sports, entertainment, health, elections (unless the election outcome directly affects oil policy – e.g., “Iran elects hardliner” → YES), litigation, crime.
- Purely domestic politics with no energy/foreign‑policy angle (e.g., “UK social care talks”).
- Central bank commentary that is purely about domestic monetary policy with no clear link to the dollar or global demand (e.g., “RBA governor says tightening still needed” → marginal; better to pass it to the main brain).

When in doubt, answer YES. The main brain will filter materiality. Your only goal is to not miss any headline that could move oil.

Respond with JSON only, exactly this shape:
{"relevant": true}
or
{"relevant": false}
"""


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
- Daily or scheduled central bank fixings: yuan midpoint fix, JGB yield fixings, ECB/BoJ/Fed daily operations, gold fixings. These are scheduled data releases, not new information. Always LOW regardless of the number, unless accompanied by an unscheduled policy decision in the same headline.
- Scheduled statistical releases: trade balance, current account, bank lending, GDP revisions, bond auction results, employment data. LOW unless the number is a major miss/beat AND the prompt also carries an explicit physical barrel-impact channel.
- Central bank governor commentary at scheduled events (RBA Bullock, ECB speakers, Fed speakers). LOW unless the statement is an explicit policy decision or a change to forward guidance with named vote counts.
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

REGIME ALIGNMENT — this is mandatory when a REGIME line is present in the user message.
If REGIME is BEAR:
  - A BULL signal is COUNTER-TREND. Set IMPACT = LOW unless the headline is a physical supply loss of more than 500 kb/d with a named source and a stated duration. If it passes that test, IMPACT may be HIGH but CONFIDENCE must be reduced by 0.15.
  - A BEAR signal is WITH-TREND. IMPACT may be HIGH normally.

If REGIME is BULL:
  - A BEAR signal is COUNTER-TREND. Set IMPACT = LOW unless the headline is a verified de-escalation that removes a material risk premium (ceasefire, sanctions relief, blockade lifted) with a named official and a concrete policy change. If it passes that test, IMPACT may be HIGH but CONFIDENCE must be reduced by 0.15.
  - A BULL signal is WITH-TREND. IMPACT may be HIGH normally.

If REGIME is RANGE:
  - Both directions are allowed, but IMPACT still requires the full materiality test.
  - CONFIDENCE should not exceed 0.70 unless the barrel impact is explicit.

If REGIME is UNKNOWN (compute failed or not yet available):
  - Treat UNKNOWN as RANGE, but require a STRICTER test for HIGH.
  - HIGH is permitted only if the headline contains an explicit physical barrel-impact channel: OPEC+ decision, named producer outage, named refinery fire, named pipeline attack, named tanker seizure.
  - Geopolitical rhetoric, single-country data releases, central bank fixings, and non-decision-maker statements must be LOW.
  - CONFIDENCE must not exceed 0.65.

Never let a counter-trend headline pass as HIGH just because it sounds dramatic. The river wins.

REASONING PROCEDURE:
Step 0. Read the REGIME line if present. Apply the REGIME ALIGNMENT rule at the end.
Step 1. Which channel, if any, does this activate? If none → DIRECTION NEUTRAL, IMPACT LOW.
Step 2. Which direction does that channel push oil?
Step 2b. Before applying the IMPACT test, state to yourself the barrel impact in this form: "X kb/d for Y days" or "0 barrels". If the barrel impact is 0 AND there is no new policy decision or new physical action, IMPACT must be LOW, regardless of how dramatic the headline sounds. Geopolitical fear without a barrel number is not materiality.
Step 3. Apply the IMPACT test above. Is this new, authoritative, and material?
Step 4. If IMPACT is LOW → set STRENGTH to 1.
Step 5. Confidence 0.0 to 1.0.
Step 6. Apply the REGIME ALIGNMENT rule. If the signal is counter-trend and does not meet the exception, set IMPACT = LOW. If it meets the exception, keep IMPACT = HIGH but reduce CONFIDENCE by 0.15.

OUTPUT — JSON only, exactly these keys and no others:
{"signal": "BULL" | "BEAR" | "NEUTRAL", "impact": "HIGH" | "LOW", "strength": 1 | 2 | 3, "confidence": 0.0 to 1.0}

The response must be parseable by JSON.loads. The key "signal" must always be present and must be one of BULL, BEAR, NEUTRAL. Do not add extra keys. Do not wrap in markdown. Do not explain.

The "impact" field must reflect the regime-alignment rule. A counter-trend signal that does not meet the exception is LOW.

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

Headline: "Take-Two Interactive Q2 earnings: revenue misses."
Reasoning: No channel activated. Not oil-relevant → DIRECTION NEUTRAL, IMPACT LOW.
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

Headline: "China's central bank fixes yuan midpoint at 6.7062 per dollar."
Reasoning: Scheduled daily PBOC fixing. No physical supply or demand channel. Routine data, not new information.
Output: {"signal": "NEUTRAL", "impact": "LOW", "strength": 1, "confidence": 0.95}

Headline: "RBA Governor Bullock: sustained monetary tightening is still required."
Reasoning: Scheduled central bank governor commentary, no policy decision, no vote count, indirect oil demand channel at best.
Output: {"signal": "NEUTRAL", "impact": "LOW", "strength": 1, "confidence": 0.85}

Headline: "Iran launches missile strike on US base in Iraq."
REGIME: BEAR (STRONG, price -8.0% vs EMA200, EMA50<EMA200, ADX=28) RSI=42
Reasoning: Channel 3 risk premium rise, BULL. But REGIME is BEAR, so this is counter-trend. No confirmed physical supply loss >500 kb/d with named source and duration. → IMPACT LOW, strength 1, confidence reduced.
Output: {"signal": "BULL", "impact": "LOW", "strength": 1, "confidence": 0.60}

Headline: "US and Iran agree to immediate ceasefire."
REGIME: BEAR (STRONG, price -8.0% vs EMA200, EMA50<EMA200, ADX=28) RSI=42
Reasoning: Channel 3 risk premium fade, BEAR. REGIME is BEAR, so this is with-trend. New, authoritative, material de-escalation → IMPACT HIGH, strength 3.
Output: {"signal": "BEAR", "impact": "HIGH", "strength": 3, "confidence": 0.90}
"""


def _parse_groq_429(response):
    """
    Parses a 429 response. Returns (is_daily, wait_seconds).
    is_daily=True means the account is out of daily tokens.
    """
    try:
        body = response.json()
        msg = body.get("error", {}).get("message", "")
    except Exception:
        msg = response.text or ""

    msg_lower = msg.lower()
    is_daily = (
        "tokens per day" in msg_lower
        or "(tpd)" in msg_lower
        or " per day " in msg_lower
    )

    wait = 60
    m = re.search(r"in (\d+)m\s*(\d+(?:\.\d+)?)s", msg)
    if m:
        wait = int(m.group(1)) * 60 + int(float(m.group(2)))
    else:
        m2 = re.search(r"in (\d+(?:\.\d+)?)s", msg)
        if m2:
            wait = int(float(m2.group(1)))

    if is_daily:
        # Daily cap: cool down 4 hours minimum, then retry — actual reset is midnight UTC
        wait = max(wait, 3600 * 4)

    return is_daily, wait


def preflight_relevance(headline: str):
    """
    Cheap relevance gate on a SEPARATE Groq account.
    Returns:
        True  = relevant to oil → forward to main brain
        False = not relevant → skip
        None  = pre-filter unavailable (no key, 429, error) → caller falls back to keyword
    """
    global _preflight_failures, _preflight_disabled_until

    if not GROQ_PREFLIGHT_KEY:
        return None
    if time.time() < _preflight_disabled_until:
        return None

    try:
        response = requests.post(
            GROQ_URL,
            headers={
                "Authorization": f"Bearer {GROQ_PREFLIGHT_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "model": GROQ_MODEL,
                "messages": [
                    {"role": "system", "content": PREFLIGHT_PROMPT},
                    {"role": "user", "content": f"Headline: {headline}"}
                ],
                "temperature": 0.0,
                "max_completion_tokens": 100,
                "reasoning_effort": "low",
                "response_format": {"type": "json_object"}
            },
            timeout=6
        )

        if response.status_code == 429:
            is_daily, wait = _parse_groq_429(response)
            _preflight_disabled_until = time.time() + wait
            _preflight_failures = 0
            if is_daily:
                print(f"[PREFLIGHT] Daily token limit — cooling down {wait // 60} min.", flush=True)
            else:
                print(f"[PREFLIGHT] Per-minute rate limit — cooling down {wait}s.", flush=True)
            return None

        if response.status_code != 200:
            _preflight_failures += 1
            if _preflight_failures >= _MAX_FAILURES:
                _preflight_disabled_until = time.time() + _COOLDOWN_SECONDS
                print(f"[PREFLIGHT] Circuit breaker open for {_COOLDOWN_SECONDS}s.", flush=True)
            print(f"[PREFLIGHT] HTTP {response.status_code}: {response.text[:200]}", flush=True)
            return None

        payload = response.json()
        content = payload["choices"][0]["message"].get("content")
        if not content:
            _preflight_failures += 1
            if _preflight_failures >= _MAX_FAILURES:
                _preflight_disabled_until = time.time() + _COOLDOWN_SECONDS
            print("[PREFLIGHT] Empty content.", flush=True)
            return None

        parsed = json.loads(content)
        relevant = bool(parsed.get("relevant", True))

        _preflight_failures = 0
        label = "YES" if relevant else "NO"
        print(f"[PREFLIGHT] {label}", flush=True)
        return relevant

    except Exception as e:
        _preflight_failures += 1
        if _preflight_failures >= _MAX_FAILURES:
            _preflight_disabled_until = time.time() + _COOLDOWN_SECONDS
            print(f"[PREFLIGHT] Circuit breaker open for {_COOLDOWN_SECONDS}s.", flush=True)
        print(f"[PREFLIGHT] Failed: {e}", flush=True)
        return None


def classify_headline(headline: str, regime_context: str = ""):
    """
    Main brain classification. Returns dict or None.
    Caller MUST treat None as 'skip trade' (fallback disabled in main.py).
    """
    global _consecutive_failures, _groq_disabled_until

    if time.time() < _groq_disabled_until:
        return None
    if not GROQ_API_KEY:
        return None

    user_content = f"Headline: {headline}"
    if regime_context:
        user_content += f"\nREGIME: {regime_context}"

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
                    {"role": "user", "content": user_content}
                ],
                "temperature": 0.2,
                "max_completion_tokens": 1024,
                "reasoning_effort": "low",
                "response_format": {"type": "json_object"}
            },
            timeout=8
        )

        if response.status_code == 429:
            is_daily, wait = _parse_groq_429(response)
            _groq_disabled_until = time.time() + wait
            _consecutive_failures = 0
            if is_daily:
                print(f"[GROQ] Daily token limit reached — cooling down {wait // 60} minutes.", flush=True)
            else:
                print(f"[GROQ] Per-minute rate limit reached — cooling down {wait}s.", flush=True)
            return None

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
            impact = "LOW"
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
