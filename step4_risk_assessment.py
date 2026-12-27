"""
STEP 4 — Risk Assessment (v2: legitimacy risk)
Journal Recommendation System

What "risk" means here
  Risk answers ONE question: "could submitting to this journal go wrong because the journal may be
  discontinued, unverifiable or not a sound venue?"  It is deliberately NOT a measure of prestige.
  Every journal in the dataset is already indexed (SCImago/Scopus), so most journals are Low risk.
  A small journal in a small field is not risky; a journal that stopped being indexed is.

  Prestige / visibility (SJR, H-index, years indexed) is still computed and shown as "credibility
  signals" on each card, but it no longer decides the Low / Medium / High label.

Risk flags (points add up; 0 = no flags)
  +60  title marked "(discontinued)"
  +40  no index coverage since 3+ years before the latest data year
  +15  coverage ends 2 years before the latest data year (may have stopped)
  +20  no SJR ranking at all (new or unranked)
  +15  publisher could not be identified
  +15  10+ years in the index with an H-index below 5
  +10  under 3 years in the index
  +10  unrecognised publisher AND weakest quartile (Q4 / unranked)

  Low <= 15   |   Medium 16-40   |   High > 40   (High journals are hidden from recommendations)

Output columns (same names as before so the rest of the app is unchanged):
  risk_score, risk_level, penalty_sjr, penalty_h_index, penalty_longevity, penalty_publisher,
  penalty_domain  (the last five are informational only)   + NEW: risk_flags, publisher_standing
"""

import pandas as pd
import pickle
import re
from step3b_bert_rerank import tokenize


# ── Publisher standing ───────────────────────────────────────────────────────
# Four levels:
#   major         large established scholarly publisher (known families, or data-driven: 30+ journals in
#                 the index and at least a quarter of them Q1/Q2)
#   institutional a university, society, association, institute, press, academy ...
#   other         anything else that is identifiable
#   unknown       "Unknown Publisher"
# Matching uses whole words, so "Macmillan" no longer counts as "ACM" and "International" is not "national".
_MAJOR_FAMILIES = re.compile("|".join([
    r"elsevier", r"academic press", r"saunders", r"churchill livingstone", r"pergamon", r"mosby", r"cell press",
    r"springer", r"palgrave", r"macmillan", r"\bnature\b", r"biomed central", r"\bbmc\b",
    r"wiley", r"blackwell", r"taylor (and|&) francis", r"routledge", r"psychology press", r"\bcrc press",
    r"\bsage\b", r"oxford university press", r"cambridge university press",
    r"institute of electrical and electronics engineers", r"\bieee\b", r"association for computing machinery", r"\bacm\b",
    r"american chemical society", r"american physical society", r"american institute of physics", r"\baip\b",
    r"american mathematical society", r"american medical association", r"american psychological association",
    r"institute of physics", r"\biop\b", r"royal society", r"\bspie\b", r"\bsiam\b", r"\bbmj\b", r"\blancet\b",
    r"\bplos\b", r"public library of science", r"de gruyter", r"wolters kluwer", r"lippincott", r"\bkarger\b",
    r"\bthieme\b", r"\bbrill\b", r"\bemerald\b",
]), re.I)
_INSTITUTIONAL = re.compile(
    r"\b(universit\w*|universidad\w*|universidade|college|institut\w*|academy|academia|akademi\w*|society|societ\w+|"
    r"association|asociaci\w+|foundation|ministry|museum|council|press|school|hospital|research cent\w+|centre|center|"
    r"federation|union|committee|observatory|polytechnic|faculty)\b", re.I)

_STATS = {"loaded": False, "major": set(), "index_year": 2025}


def _year_span(coverage) -> tuple:
    yrs = [int(y) for y in re.findall(r"(?:19|20)\d{2}", str(coverage))]
    return (min(yrs), max(yrs)) if yrs else (0, 0)


def _load_stats():
    """One-time statistics from the full journal table: which publishers are large and established,
    and what the latest data year is. Falls back to sensible defaults if the CSV is not found."""
    if _STATS["loaded"]:
        return
    _STATS["loaded"] = True
    try:
        t = pd.read_csv("journals_clean.csv", usecols=["Publisher", "SJR Best Quartile", "Coverage"])
        t["Publisher"] = t["Publisher"].fillna("Unknown Publisher")
        g = t.groupby("Publisher").agg(n=("Coverage", "size"),
                                       q12=("SJR Best Quartile", lambda q: q.isin(["Q1", "Q2"]).mean()))
        _STATS["major"] = set(g[(g.n >= 30) & (g.q12 >= 0.25)].index)
        last = t["Coverage"].apply(lambda c: _year_span(c)[1])
        last = last[last > 0]
        if len(last):
            _STATS["index_year"] = int(last.mode().iloc[0])
    except Exception:
        pass


def publisher_standing(publisher: str) -> str:
    """'major' | 'institutional' | 'other' | 'unknown'"""
    _load_stats()
    pub = str(publisher or "").strip()
    if not pub or pub == "Unknown Publisher" or pub.lower() == "nan":
        return "unknown"
    if _MAJOR_FAMILIES.search(pub) or pub in _STATS["major"]:
        return "major"
    if _INSTITUTIONAL.search(pub):
        return "institutional"
    return "other"


def publisher_is_trusted(publisher: str) -> bool:
    """Backward-compatible helper: True for major or institutional publishers."""
    return publisher_standing(publisher) in ("major", "institutional")


def coverage_years(coverage: str) -> int:
    """Extract number of years a journal has been indexed from Coverage field."""
    years = re.findall(r"\d{4}", str(coverage))
    if len(years) >= 2:
        return int(years[-1]) - int(years[0])
    return 0


# ── Domain keyword mapping ───────────────────────────────────────────────────
# Maps abstract keywords → dataset Areas they signal
# Covers all 27 Areas in the dataset
DOMAIN_SIGNALS = {
    "Medicine": {
        "clinical", "patient", "disease", "diagnosis", "treatment", "hospital",
        "surgery", "therapy", "medical", "cancer", "tumor", "drug", "radiology",
        "imaging", "pathology", "pharmaceutical", "vaccine", "infection", "viral",
        "bacterial", "symptom", "prognosis", "epidemiology", "pandemic", "covid",
        "retinal", "diabetic", "cardiac", "neural", "oncology", "genomic"
    },
    "Computer Science": {
        "algorithm", "neural", "network", "learning", "classification", "detection",
        "convolutional", "transformer", "language", "vision", "recognition", "nlp",
        "robot", "autonomous", "compiler", "database", "distributed", "cloud",
        "encryption", "cybersecurity", "software", "hardware", "computing",
        "artificial", "intelligence", "deep", "reinforcement", "generative"
    },
    "Arts and Humanities": {
        "ethics", "philosophy", "moral", "justice", "rights", "fairness",
        "accountability", "bias", "discrimination", "society", "culture",
        "history", "literature", "language", "rhetoric", "narrative", "aesthetic",
        "epistemology", "ontology", "logic", "consciousness", "identity"
    },
    "Social Sciences": {
        "social", "policy", "governance", "regulation", "law", "legal",
        "political", "economic", "behavioral", "psychological", "sociological",
        "inequality", "privacy", "consent", "autonomy", "transparency",
        "accountability", "democracy", "institution", "community", "welfare"
    },
    "Mathematics": {
        "theorem", "proof", "convergence", "optimization", "probabilistic",
        "statistical", "bayesian", "stochastic", "differential", "algebraic",
        "topology", "geometry", "graph", "combinatorial", "numerical"
    },
    "Engineering": {
        "system", "design", "control", "signal", "sensor", "embedded",
        "mechanical", "electrical", "structural", "manufacturing", "automation",
        "robotic", "aerospace", "civil", "industrial", "thermal", "fluid"
    },
    "Environmental Science": {
        "climate", "carbon", "emission", "biodiversity", "ecosystem",
        "pollution", "sustainability", "renewable", "coral", "ocean",
        "atmosphere", "species", "conservation", "deforestation", "habitat"
    },
    "Physics and Astronomy": {
        "quantum", "particle", "photon", "laser", "magnetic", "gravitational",
        "spectroscopy", "telescope", "cosmological", "nuclear", "plasma",
        "electromagnetic", "thermodynamic", "optical", "astrophysical"
    },
    "Economics. Econometrics and Finance": {
        "market", "price", "auction", "equilibrium", "mechanism", "fiscal",
        "monetary", "trade", "investment", "portfolio", "volatility",
        "econometric", "regression", "elasticity", "welfare", "procurement"
    },
    "Psychology": {
        "cognitive", "behavior", "emotion", "mental", "anxiety", "depression",
        "perception", "memory", "attention", "motivation", "personality",
        "therapy", "neuroscience", "developmental", "stress", "trauma"
    },
    "Biochemistry. Genetics and Molecular Biology": {
        "protein", "gene", "dna", "rna", "sequence", "mutation", "chromosome",
        "enzyme", "cell", "molecular", "expression", "pathway", "metabolic",
        "genomic", "proteomics", "transcription", "synthesis", "biological"
    },
    "Neuroscience": {
        "brain", "neuron", "cortex", "synapse", "cognitive", "neural",
        "plasticity", "memory", "perception", "consciousness", "dopamine",
        "serotonin", "hippocampus", "prefrontal", "neurological", "spine"
    },
    "Multidisciplinary": {
        "interdisciplinary", "cross", "multi", "convergence", "intersection",
        "transdisciplinary", "integrated", "hybrid", "combined", "complex"
    },
}


def detect_abstract_domains(abstract_tokens: list) -> set:
    """
    Detects which dataset Areas are signalled by the abstract tokens.
    Returns a set of area names (e.g. {'Medicine', 'Computer Science'}).
    An abstract can belong to multiple domains simultaneously.
    """
    detected = set()
    token_set = set(abstract_tokens)
    for area, keywords in DOMAIN_SIGNALS.items():
        if token_set & keywords:          # any overlap → domain detected
            detected.add(area)
    return detected


def domain_match_score(abstract_tokens: list, journal_areas: str) -> float:
    """
    Cross-domain aware domain match.

    Logic:
    1. Detect all domains present in the abstract
    2. Check if the journal's Areas overlap with ANY detected domain
    3. For interdisciplinary abstracts (2+ domains), be more lenient:
       matching even one domain counts as a good match

    Returns a score 0.0–1.0.
    """
    detected_domains = detect_abstract_domains(abstract_tokens)
    journal_area_set = set(a.strip() for a in str(journal_areas).split(","))

    if not detected_domains:
        # Fallback: simple token overlap (for very short abstracts)
        areas_tokens = set(re.findall(r"[a-z]+", str(journal_areas).lower()))
        matches = sum(1 for t in abstract_tokens if t in areas_tokens)
        return min(matches / max(len(abstract_tokens), 1), 1.0)

    # How many detected domains does this journal cover?
    matching_domains = detected_domains & journal_area_set

    if not matching_domains:
        # Check partial string match for cases like
        # "Economics. Econometrics and Finance" vs "Economics"
        for jarea in journal_area_set:
            for darea in detected_domains:
                if any(word in jarea for word in darea.split()[:2]):
                    matching_domains.add(darea)
                    break

    if not matching_domains:
        return 0.0

    # Score: fraction of detected domains covered by this journal
    # Interdisciplinary papers get credit for partial coverage
    return len(matching_domains) / len(detected_domains)


def compute_risk(row: pd.Series, abstract_tokens: list) -> dict:
    """
    Legitimacy risk for one journal (see the module docstring).
    The penalty_* values are informational "credibility signals"; only the flags below decide risk_level.
    """
    _load_stats()
    index_year = _STATS["index_year"]

    sjr = float(row["SJR"])
    h = int(row["H_index"])
    first, last = _year_span(row.get("Coverage"))
    span = (last - first + 1) if last else 0
    standing = publisher_standing(row["Publisher"])
    quartile = str(row.get("Quartile", row.get("SJR Best Quartile", "")))
    title = str(row.get("Title", "")).lower()

    # ── Informational visibility signals (same scales as before; do NOT drive risk_level) ──
    penalties = {}
    penalties["sjr"] = 20 if sjr == 0 else 15 if sjr < 0.177 else 10 if sjr < 0.356 else 5 if sjr < 0.745 else 0
    penalties["h_index"] = 20 if h < 5 else 15 if h < 10 else 10 if h < 25 else 5 if h < 58 else 0
    years = coverage_years(row["Coverage"])
    penalties["longevity"] = 20 if years < 3 else 15 if years < 8 else 10 if years < 17 else 5 if years < 34 else 0
    penalties["publisher"] = {"major": 0, "institutional": 0, "other": 10, "unknown": 20}[standing]
    dm = domain_match_score(abstract_tokens, row["Areas"])
    penalties["domain"] = 20 if dm == 0 else 10 if dm < 0.05 else 0

    # ── Legitimacy flags (these decide the risk level) ──
    points, flags = 0, []
    if "(discontinued)" in title:
        points += 60
        flags.append("Marked as discontinued in the index")
    if last and last <= index_year - 3:
        points += 40
        flags.append(f"No index coverage recorded since {last}")
    elif last and last == index_year - 2:
        points += 15
        flags.append(f"Index coverage ends in {last} — it may have stopped")
    if sjr == 0:
        points += 20
        flags.append("No SJR ranking yet (new or unranked journal)")
    if standing == "unknown":
        points += 15
        flags.append("Publisher could not be identified")
    if span >= 10 and h < 5:
        points += 15
        flags.append("10+ years in the index with very few citations")
    if 0 < span < 3:
        points += 10
        flags.append("Less than 3 years in the index")
    if standing == "other" and quartile in ("Q4", "Unranked"):
        points += 10
        flags.append("Unrecognised publisher and lowest quartile")

    risk_score = min(points, 100)
    risk_level = "Low" if risk_score <= 15 else ("Medium" if risk_score <= 40 else "High")

    return {
        "risk_score":         risk_score,
        "risk_level":         risk_level,
        "risk_flags":         flags,
        "publisher_standing": standing,
        "penalty_sjr":        penalties["sjr"],
        "penalty_h_index":    penalties["h_index"],
        "penalty_longevity":  penalties["longevity"],
        "penalty_publisher":  penalties["publisher"],
        "penalty_domain":     penalties["domain"],
    }


def compute_predatory_score(row: pd.Series) -> dict:
    """
    Computes a predatory journal risk score from 0-100.
    Uses only signals available in our dataset.

    Signals and weights:
      - Review time paradox    : weeks < 2 AND sjr < 0.2  → +40
      - Old but no citations   : coverage > 5 yrs AND h < 5 → +30
      - Not indexed anywhere   : not in DOAJ AND sjr == 0  → +25
      - Pay-to-publish suspect : apc > 0 AND h < 10        → +20
      - Unknown publisher      : publisher unverifiable     → +15
      - Brand new unproven     : coverage < 3 yrs AND sjr == 0 → +10

    Score >= 60 → Potentially Predatory (shown as warning)
    Score 30-59 → Caution
    Score < 30  → No flag
    """
    score  = 0
    flags  = []

    sjr        = float(row.get("SJR", 0) or 0)
    h_index    = int(row.get("H_index", 0) or 0)
    in_doaj    = bool(row.get("in_doaj", False))
    publisher  = str(row.get("Publisher", ""))
    apc_usd    = row.get("apc_usd")
    weeks      = row.get("weeks_to_publish")
    cov_years  = coverage_years(str(row.get("Coverage", "")))

    # ── Signal 1: Review time paradox ────────────────────────────────────
    try:
        w = float(weeks) if weeks is not None else None
    except:
        w = None

    if w is not None and w < 2 and sjr < 0.2:
        score += 40
        flags.append("⚠ Suspiciously fast review time (<2 weeks) for a low-ranked journal")

    # ── Signal 2: Old journal but no academic standing ───────────────────
    if cov_years > 5 and h_index < 5:
        score += 30
        flags.append("⚠ Journal has been running 5+ years but H-index remains below 5")

    # ── Signal 3: Not indexed in DOAJ or Scopus ───────────────────────────
    if not in_doaj and sjr == 0:
        score += 25
        flags.append("⚠ Not indexed in DOAJ and has no Scopus/SJR record")

    # ── Signal 4: Charges APC but lacks academic standing ────────────────
    try:
        apc_val = float(apc_usd) if apc_usd is not None else 0
    except:
        apc_val = 0

    if apc_val > 0 and h_index < 10:
        score += 20
        flags.append("⚠ Charges APC fees but H-index is below 10")

    # ── Signal 5: Unknown or unverifiable publisher ───────────────────────
    if publisher == "Unknown Publisher" or not publisher_is_trusted(publisher):
        if sjr < 0.1 and h_index < 5:
            score += 15
            flags.append("⚠ Publisher is not in recognised publisher list")

    # ── Signal 6: Very new with no standing ──────────────────────────────
    if cov_years < 3 and sjr == 0 and h_index < 3:
        score += 10
        flags.append("⚠ Newly indexed journal with no citation record yet")

    # A Q1 / Q2 journal ranks in the top half of its field by citations, so weak-standing signals
    # (a small H-index in a small field, for example) are not evidence of predatory behaviour.
    quartile = str(row.get("Quartile", row.get("SJR Best Quartile", "")))
    if quartile in ("Q1", "Q2"):
        score = min(score, 25)
        flags = [] if score < 30 else flags

    # Cap at 100
    score = min(score, 100)

    if score >= 60:
        level = "Potentially Predatory"
    elif score >= 30:
        level = "Caution"
    else:
        level = "Clear"

    return {
        "predatory_score": score,
        "predatory_level": level,
        "predatory_flags": flags,
    }


def assess_risk(results: pd.DataFrame, abstract: str) -> pd.DataFrame:
    """
    Applies risk scoring to all candidate journals.
    Returns the dataframe with risk columns added.
    """
    abstract_tokens = tokenize(abstract)
    risk_rows      = results.apply(lambda row: compute_risk(row, abstract_tokens), axis=1)
    predatory_rows = results.apply(lambda row: compute_predatory_score(row), axis=1)
    risk_df        = pd.DataFrame(risk_rows.tolist())
    predatory_df   = pd.DataFrame(predatory_rows.tolist())
    combined       = pd.concat([results.reset_index(drop=True), risk_df, predatory_df], axis=1)
    return combined


def display_risk_results(results: pd.DataFrame):
    print(f"\n{'#':<3} {'Risk':<8} {'Score':<7} {'BM25':<8} {'Q':<5} {'Title'}")
    print("-" * 90)
    for i, row in results.iterrows():
        flag = "⚠" if row["risk_level"] == "High" else ("~" if row["risk_level"] == "Medium" else "✓")
        print(f"{i+1:<3} {flag} {row['risk_level']:<6} {row['risk_score']:<7} "
              f"{row['bm25_score']:<8} {row['Quartile']:<5} {row['Title']}")
        print(f"    Publisher: {row['Publisher']}  |  H-index: {row['H_index']}  "
              f"|  SJR: {row['SJR']}  |  Areas: {row['Areas']}")
        print()


def main():
    print("\n=== STEP 4: Risk Assessment ===\n")

    index, df = load_resources()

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
        print(f"\n{'='*90}")
        print(f"ABSTRACT: {abstract['label']}")
        print(f"{'='*90}")

        candidates = search(abstract["text"], index, df, top_n=10)
        results    = assess_risk(candidates, abstract["text"])
        display_risk_results(results)

        low    = (results["risk_level"] == "Low").sum()
        medium = (results["risk_level"] == "Medium").sum()
        high   = (results["risk_level"] == "High").sum()
        print(f"  Risk summary → Low: {low}  Medium: {medium}  High: {high}")

    print("\n✓ Step 4 complete. Run step5_ranking.py next.\n")


if __name__ == "__main__":
    main()
