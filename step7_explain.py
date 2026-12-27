"""
STEP 7 — Explainable Output
Journal Recommendation System

What this script does:
  - Takes each journal from the strategy plans
  - Generates a human-readable explanation for why it was recommended
  - Every explanation is built dynamically from live data:
      * Which abstract tokens matched this journal
      * Which risk dimensions flagged it and why
      * Exact score breakdown (relevance / safety / citation)

Nothing is hardcoded — change the abstract, the explanation changes too.
"""

import math
import os
import pickle
import pandas as pd
import re
from step3b_bert_rerank import tokenize
from step6_strategy import build_strategy, PLAN_META

try:                                  # the real scoring weights live in step5_ranking.py
    from step5_ranking import SCORE_WEIGHTS
except ImportError:                   # older step5: fall back to the weights it used
    SCORE_WEIGHTS = {"relevance": 0.40, "safety": 0.25, "citation": 0.15, "speed": 0.05, "subject": 0.15}

# ── Journal profiles (topics / keywords from OpenAlex) ────────────────────────
# bert_texts.pkl holds, per journal:  "<title + categories>. topics: a, b. keywords: x, y. recent titles: t1 | t2"
_PROFILES = {"texts": None, "tried": False}
_GENERIC = {"and", "the", "of", "in", "for", "on", "with", "to", "an", "by", "from", "using", "based",
            "study", "studies", "research", "analysis", "model", "models", "data", "system", "systems",
            "method", "methods", "approach", "novel", "new", "application", "applications", "technique",
            "techniques", "review", "case", "its", "their", "role"}


def _profile_texts():
    """Loads bert_texts.pkl once. Returns None if it is missing (explanations then fall back to title words)."""
    if not _PROFILES["tried"]:
        _PROFILES["tried"] = True
        try:
            with open("bert_texts.pkl", "rb") as f:
                _PROFILES["texts"] = pickle.load(f)
        except Exception:
            _PROFILES["texts"] = None
    return _PROFILES["texts"]


def parse_profile(text: str) -> dict:
    """Splits a journal profile into its topics, keywords and recent titles (empty lists if absent)."""
    parts = re.split(r"\.\s*(topics|keywords|recent titles):\s*", str(text))
    out = {"topics": [], "keywords": [], "titles": []}
    for i in range(1, len(parts) - 1, 2):
        key, body = parts[i], parts[i + 1]
        if key == "recent titles":
            out["titles"] = [t.strip() for t in body.split("|") if t.strip()]
        else:
            out[key] = [t.strip() for t in body.split(", ") if t.strip()]
    return out


def _norm_word(w: str) -> str:
    w = w.lower()
    return w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w


def _phrase_tokens(phrase: str) -> list:
    return [_norm_word(w) for w in re.findall(r"[a-z0-9]+", phrase.lower()) if w not in _GENERIC and len(w) > 2]


def match_phrases(abstract_words: set, phrases: list, limit: int) -> list:
    """Journal topics/keywords whose words appear in the abstract. Longer phrases rank first."""
    hits = []
    for position, phrase in enumerate(phrases):
        toks = _phrase_tokens(phrase)
        if not toks:
            continue
        found = sum(1 for t in toks if t in abstract_words)
        need = len(toks) if len(toks) <= 2 else max(2, math.ceil(0.75 * len(toks)))
        if found >= need and (len(toks) > 1 or len(toks[0]) >= 5):
            hits.append((len(toks), -position, phrase))
    hits.sort(reverse=True)
    seen, out = set(), []
    for _, _, p in hits:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out[:limit]


# ── Explanation builders ──────────────────────────────────────────────────────

def get_matched_tokens(row: pd.Series, abstract_tokens: set, df_full: pd.DataFrame) -> list:
    """Find which abstract tokens actually appear in the journal's indexed text (title + categories)."""
    journal_text = df_full.iloc[int(row["doc_id"])]["journal_text"]
    journal_tokens = set(re.findall(r"[a-z]+", str(journal_text)))
    return sorted([t for t in abstract_tokens if t in journal_tokens and len(t) > 4])


def get_profile_matches(row: pd.Series, abstract: str) -> tuple:
    """
    Topics and keywords from the journal's recent publications that also appear in the abstract.
    Returns (matched_keywords, matched_topics). Both empty when profiles are unavailable.
    """
    texts = _profile_texts()
    doc_id = int(row["doc_id"])
    if not texts or doc_id >= len(texts) or not abstract:
        return [], []
    profile = parse_profile(texts[doc_id])
    if not (profile["keywords"] or profile["topics"]):
        return [], []
    words = {_norm_word(w) for w in re.findall(r"[a-z0-9]+", abstract.lower())}
    return match_phrases(words, profile["keywords"], 6), match_phrases(words, profile["topics"], 3)


def explain_relevance(matched_tokens: list, hybrid_score: float, hybrid_norm: float,
                      bert_score: float, bm25_score: float,
                      search_mode: str = "abstract",
                      matched_topics: list = None, top_percent: int = None,
                      n_matches: int = None, from_profile: bool = False) -> str:
    """
    Explain why the journal is relevant.
      * Strength comes from where the journal ranks among ALL returned matches (top_percent), so it does
        not depend on the pool size or on which encoder is used.
      * Evidence comes from the journal's own recent topics/keywords when available.
    """
    input_label = "your research topic" if search_mode == "keyword" else "your abstract"
    matched_topics = matched_topics or []

    if top_percent is not None:
        strength = ("very strong" if top_percent <= 5 else "strong" if top_percent <= 20
                    else "moderate" if top_percent <= 50 else "weak")
        rank_note = f" (top {top_percent}% of {n_matches:,} matches)" if n_matches else f" (top {top_percent}%)"
    else:                              # older callers: fall back to the pool-scaled score
        strength = "strong" if hybrid_norm > 0.6 else ("moderate" if hybrid_norm > 0.3 else "weak")
        rank_note = ""

    if matched_tokens:
        words = ", ".join(f'"{t}"' for t in matched_tokens[:6])
        if from_profile:
            text = f"{input_label.capitalize()} overlaps with topics this journal has recently published: {words}."
            if matched_topics:
                text += f" Subject areas: {', '.join(matched_topics[:3])}."
        else:
            text = f"{input_label.capitalize()} shares key terms with this journal's title and subject: {words}."
        return f"{strength.capitalize()} topic match{rank_note}. {text}"

    if top_percent is not None and top_percent <= 30:
        return (f"Ranked on semantic similarity{rank_note}. No specific shared topics were found, but the "
                f"model sees thematic closeness between {input_label} and this journal's scope. "
                "Verify the journal's aims and scope manually.")

    return (f"{strength.capitalize()} match{rank_note}. No shared topics were found with this journal's "
            "title, subjects or recent publications. Verify its scope manually before relying on it.")


def _coverage_years(coverage) -> tuple:
    """(years, first_year, last_year) from a coverage string like '2007-2011. 2013-2024'; (0, None, None) if none."""
    yrs = [int(y) for y in re.findall(r"(?:19|20)\d{2}", str(coverage))]
    return (max(yrs) - min(yrs) + 1, min(yrs), max(yrs)) if yrs else (0, None, None)


def explain_risk(row: pd.Series, search_mode: str = "abstract") -> list:
    """
    Credibility signals shown on the card.
      ⚠  a real legitimacy flag (these are what set the Low / Medium / High risk level)
      ✓  a positive signal        ~  neutral or informational (visibility, not risk)
    """
    signals = []
    domain_label = "research topic" if search_mode == "keyword" else "abstract"

    # Legitimacy flags first: they are the reason for any Medium / High label.
    for flag in (row.get("risk_flags") or []):
        signals.append(f"⚠ {flag}.")

    # Visibility signals (informational; they do not change the risk level)
    p = row["penalty_sjr"]
    if p == 0:
        signals.append(f"✓ Strong citation influence (SJR: {row['SJR']}).")
    elif p <= 10:
        signals.append(f"~ Moderate citation influence (SJR: {row['SJR']}).")
    else:
        signals.append(f"~ Lower citation influence (SJR: {row['SJR']}), which may limit visibility.")

    p = row["penalty_h_index"]
    h = int(row["H_index"])
    if p == 0:
        signals.append(f"✓ High academic standing (H-index: {h}).")
    elif p <= 10:
        signals.append(f"~ Acceptable academic standing (H-index: {h}).")
    else:
        signals.append(f"~ Low H-index ({h}), which may limit visibility.")

    p = row["penalty_longevity"]
    cov = row["Coverage"]
    years, first, last = _coverage_years(cov)
    span = f"about {years} years in the index, {first}–{last}" if years else f"coverage: {cov}"
    if p == 0:
        signals.append(f"✓ Well-established journal ({span}).")
    elif p <= 10:
        signals.append(f"~ Moderately established ({span}).")
    else:
        signals.append(f"~ Shorter track record in the index ({span}).")

    # Publisher
    pub = row["Publisher"]
    standing = row.get("publisher_standing")
    if standing is None:                                  # older step4: derive it from the penalty
        standing = {0: "major", 10: "other"}.get(row["penalty_publisher"], "unknown")
    if standing == "major":
        signals.append(f"✓ Established publisher: {pub}.")
    elif standing == "institutional":
        signals.append(f"✓ Academic or society publisher: {pub}.")
    elif standing == "other":
        signals.append(f"~ Independent publisher: {pub}. Check its website before submitting.")
    else:
        signals.append("⚠ Publisher unknown or unverified.")

    # Subject area (informational: relevance already covers topic fit)
    p = row["penalty_domain"]
    if p == 0:
        signals.append(f"✓ Journal subject areas overlap with your {domain_label} ({row['Areas']}).")
    else:
        signals.append(f"~ The journal's subject labels ({row['Areas']}) differ from the topics detected in "
                       f"your {domain_label}. Check its scope.")

    return signals



def explain_score(row: pd.Series) -> str:
    """
    The real score breakdown: each component is its weight x its normalised value, exactly as in
    step5_ranking.rank(). Anything left over (e.g. a predatory-risk penalty) is shown as an adjustment,
    so the parts always add up to the final score.
    """
    parts = [
        ("Relevance",    "relevance", "hybrid_norm"),
        ("Safety",       "safety",    "risk_norm"),
        ("Citation",     "citation",  "sjr_norm"),
        ("Speed",        "speed",     "speed_norm"),
        ("Subject fit",  "subject",   "domain_score"),
    ]
    pieces, base = [], 0.0
    for label, wkey, col in parts:
        value = float(row.get(col, 0.0) or 0.0)
        weight = SCORE_WEIGHTS[wkey]
        contribution = weight * value
        base += contribution
        pieces.append(f"{label}: {contribution:.3f} ({round(weight * 100)}%)")
    total = float(row["final_score"])
    adjustment = round(total - base, 4)
    text = "Score breakdown → " + " + ".join(pieces)
    if abs(adjustment) >= 0.0005:
        text += f" {'+' if adjustment > 0 else '−'} Adjustments: {abs(adjustment):.3f}"
    return text + f" = {total:.3f}"


def explain_journal(row: pd.Series, abstract_tokens: set, df_full: pd.DataFrame,
                    search_mode: str = "abstract", abstract: str = "",
                    top_percent: int = None, n_matches: int = None) -> dict:
    """
    Master function — generates the full explanation for one journal.
    Returns a dict used by both terminal display and Streamlit UI.
    """
    keywords, topics = get_profile_matches(row, abstract)
    from_profile = bool(keywords or topics)
    matched = keywords or topics or get_matched_tokens(row, abstract_tokens, df_full)
    relevance_text = explain_relevance(
        matched, row["hybrid_score"], row["hybrid_norm"],
        row["bert_score"], row["bm25_score"],
        search_mode=search_mode, matched_topics=topics,
        top_percent=top_percent, n_matches=n_matches, from_profile=from_profile,
    )
    risk_signals   = explain_risk(row, search_mode=search_mode)
    score_text     = explain_score(row)

    return {
        "title":          row["Title"],
        "quartile":       row["Quartile"],
        "risk_level":     row["risk_level"],
        "final_score":    row["final_score"],
        "matched_tokens": matched,
        "matched_topics": topics,
        "top_percent":    top_percent,
        "relevance":      relevance_text,
        "risk_signals":   risk_signals,
        "score_breakdown":score_text,
        "open_access":    row["Open_Access"],
        "publisher":      row["Publisher"],
        "areas":          row["Areas"],
        "coverage":       row["Coverage"],
        "h_index":        int(row["H_index"]),
        "sjr":            row["SJR"],
        "issn":           row["Issn"],
        "apc_usd":        row.get("apc_usd",      None),
        "apc_currency":   row.get("apc_currency",  None),
        "apc_amount":     row.get("apc_amount",    None),
        "apc_url":        row.get("apc_url",       None),
        "citescore":      row.get("citescore",     None),
        "impact_factor":  row.get("impact_factor", None),
        "trend":            row.get("trend",            None),
        "weeks_to_publish":   row.get("weeks_to_publish",   None),
        "months_to_publish":  row.get("months_to_publish",  None),
        "in_doaj":            row.get("in_doaj",            False),
        "predatory_score":    row.get("predatory_score",    0),
        "predatory_level":    row.get("predatory_level",    "Clear"),
        "predatory_flags":    row.get("predatory_flags",    []),
        "mahe_approved":      int(row.get("mahe_approved",   0)),
    }


def explain_strategy(strategy: dict, abstract: str, df_full: pd.DataFrame,
                     search_mode: str = "abstract") -> dict:
    """
    Generates explanations for all journals across all three plans.
    Returns a nested dict: {plan_key: [explanation_dict, ...]}
    Used directly by the Streamlit app in Step 8.
    """
    abstract_tokens = set(tokenize(abstract))
    explained = {}

    # Where each journal ranks by relevance among ALL returned matches (scale-free, pool-independent).
    ranked = strategy.get("ranked")
    top_pct, n_matches = {}, None
    if ranked is not None and len(ranked) and "hybrid_norm" in ranked.columns:
        n_matches = len(ranked)
        pct = ranked["hybrid_norm"].rank(ascending=False, method="min") / n_matches
        top_pct = {int(d): max(1, math.ceil(p * 100)) for d, p in zip(ranked["doc_id"], pct)}

    for plan_key, plan_df in strategy["plans"].items():
        explained[plan_key] = []
        for _, row in plan_df.iterrows():
            exp = explain_journal(row, abstract_tokens, df_full, search_mode=search_mode,
                                  abstract=abstract, top_percent=top_pct.get(int(row["doc_id"])),
                                  n_matches=n_matches)
            explained[plan_key].append(exp)

    return explained


# ── Display ───────────────────────────────────────────────────────────────────

def display_explanations(explained: dict):
    for plan_key in ["A", "B", "C"]:
        meta    = PLAN_META[plan_key]
        options = explained.get(plan_key, [])

        print(f"\n{'═'*80}")
        print(f"  {meta['label']}")
        print(f"{'═'*80}")

        if not options:
            print("  No journals assigned to this plan.")
            continue

        for i, exp in enumerate(options, 1):
            oa = " [Open Access]" if str(exp["open_access"]).strip() == "Yes" else ""
            print(f"\n  Option {i}: {exp['title']}{oa}")
            print(f"  {'─'*60}")
            print(f"  Quartile : {exp['quartile']}  |  H-index: {exp['h_index']}"
                  f"  |  SJR: {exp['sjr']}  |  Risk: {exp['risk_level']}")
            print(f"  ISSN     : {exp['issn']}")
            print()
            print(f"  WHY RECOMMENDED")
            print(f"  {exp['relevance']}")
            print()
            print(f"  CREDIBILITY SIGNALS")
            for signal in exp["risk_signals"]:
                print(f"    {signal}")
            print()
            print(f"  {exp['score_breakdown']}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("\n=== STEP 7: Explainable Output ===\n")

    from step5_ranking import load_resources
    df_full, bm25_index, embeddings, model = load_resources()

    abstracts = [
        {
            "label": "Medical AI / Diabetic Retinopathy",
            "text": """
                This paper proposes a deep learning framework for early detection of diabetic
                retinopathy using convolutional neural networks. We analyze retinal fundus images
                and classify severity levels using transfer learning on ResNet50. The model
                achieves 94% accuracy on the APTOS dataset and outperforms existing methods
                in sensitivity and specificity.
            """
        },
        {
            "label": "Economics / Game Theory",
            "text": """
                We examine Nash equilibrium strategies in multi-player auction mechanisms.
                Using mechanism design theory, we derive conditions under which truthful
                bidding constitutes a dominant strategy equilibrium. Applications to
                spectrum auctions and public goods procurement are discussed.
            """
        },
    ]

    for abstract in abstracts:
        print(f"\n{'#'*80}")
        print(f"  ABSTRACT: {abstract['label']}")
        print(f"{'#'*80}")

        strategy  = build_strategy(abstract["text"], df_full, bm25_index, embeddings, model)
        explained = explain_strategy(strategy, abstract["text"], df_full)
        display_explanations(explained)

    print("\n\n✓ Step 7 complete. Ready for Step 8 — Streamlit app.\n")


if __name__ == "__main__":
    main()
