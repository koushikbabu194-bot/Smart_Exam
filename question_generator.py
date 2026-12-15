"""
Rule-based MCQ generator.  NO AI, NO machine learning, NO external services.

How it works (plain Python + regular expressions):
  1. Split the text into sentences.
  2. Keep sentences that mention the topic words.
  3. Apply three fixed templates:
       A) Definition      - "X is ..."  ->  Which of the following best describes X?
       B) Reverse         - same sentence -> Which term is described by "..."?
       C) Fill-in-blank   - hide an important word in a sentence.
  4. Wrong options (distractors) are taken from OTHER sentences of the same text.
If the text does not have enough information, we return a warning instead of
inventing questions.
"""
import random
import re
from collections import Counter

MIN_RELEVANT_SENTENCES = 3

STOPWORDS = set("""
a an the and or but if then else when while of to in on at by for with without from into over under
about as is are was were be been being this that these those it its they them their there here which
who whom whose what where why how can could should would may might must will shall do does did done
have has had not no nor so such than too very also only just more most other some any each every both
either neither all one two three used use using uses called known many much like etc
""".split())

PRONOUNS = {"it", "this", "that", "these", "those", "they", "there", "he", "she", "we",
            "you", "which", "who", "what", "here", "i"}
BAD_TERM_WORDS = {"of", "for", "in", "on", "with", "to", "by", "and", "or"}

WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9\+\#]{2,}")

DEF_RE = re.compile(
    r"^(?:(?:The|A|An)\s+)?"
    r"(?P<term>[A-Za-z0-9][A-Za-z0-9\-\+\#\./ ]{0,40}?)\s+"
    r"(?P<verb>is defined as|is also known as|is known as|is called|refers to|stands for|means|is|are)\s+"
    r"(?P<defn>.+)$"
)


# ---------------------------------------------------------------- text helpers
def split_sentences(text):
    text = text.replace("\u2022", ". ").replace("\r", " ")
    text = re.sub(r"\s+", " ", text)
    parts = re.split(r'(?<=[.!?])\s+(?=[A-Z0-9"\(])', text)
    return [p.strip() for p in parts if 25 <= len(p.strip()) <= 320]


def topic_keywords(topic):
    words = re.findall(r"[A-Za-z0-9\+\#]+", topic.lower())
    useful = [w for w in words if w not in STOPWORDS]
    return useful or words


def relevant_sentences(text, topic):
    """Sentences of `text` that mention any topic word."""
    keywords = topic_keywords(topic)
    if not keywords:
        return []
    pattern = re.compile(
        r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(k) for k in keywords) + r")(?![A-Za-z0-9])",
        re.I,
    )
    return [s for s in split_sentences(text) if pattern.search(s)]


def _clean(text):
    text = text.strip().strip(".!?;:,").strip()
    return text[:1].upper() + text[1:] if text else text


# ------------------------------------------------------------------ definitions
def extract_definitions(sentences):
    """Find sentences like 'X is ...' and return a list of dicts."""
    found = []
    for sentence in sentences:
        m = DEF_RE.match(sentence.rstrip(".!? "))
        if not m:
            continue
        term = m.group("term").strip()
        verb = m.group("verb")
        defn = m.group("defn").strip()
        words = term.split()
        if not (1 <= len(words) <= 4):
            continue
        if words[0].lower() in PRONOUNS or words[0].lower() in STOPWORDS:
            continue
        if any(w.lower() in BAD_TERM_WORDS for w in words):
            continue
        if term.endswith("'s") or defn.lower().startswith("to "):
            continue
        if not (12 <= len(defn) <= 180) or len(defn.split()) < 3:
            continue
        found.append({"term": term, "defn": _clean(defn), "verb": verb, "src": sentence})
    return found


def _make_options(correct, wrong, rng):
    options = list(wrong[:3]) + [correct]
    rng.shuffle(options)
    return options, "ABCD"[options.index(correct)]


def _distinct_pick(pool, exclude_keys, rng, n=3):
    """Pick n values from pool whose lowercase form is not in exclude_keys."""
    pool = list(pool)
    rng.shuffle(pool)
    picked, seen = [], set(exclude_keys)
    for item in pool:
        if item.lower() not in seen:
            picked.append(item)
            seen.add(item.lower())
        if len(picked) == n:
            break
    return picked if len(picked) == n else None


def definition_questions(rel_defs, all_defs, rng):
    out = []
    for d in rel_defs:
        others = [x["defn"] for x in all_defs if x["term"].lower() != d["term"].lower()]
        wrong = _distinct_pick(others, {d["defn"].lower()}, rng)
        if not wrong:
            continue
        options, letter = _make_options(d["defn"], wrong, rng)
        if d["verb"] == "stands for":
            text = f"What does {d['term']} stand for?"
        else:
            text = f"Which of the following best describes {d['term']}?"
        out.append({"text": text, "options": options, "correct": letter, "src": d["src"]})
    return out


def reverse_questions(rel_defs, all_defs, rng):
    out = []
    for d in rel_defs:
        show = lambda t: t[:1].upper() + t[1:]
        others = [show(x["term"]) for x in all_defs if x["term"].lower() != d["term"].lower()]
        wrong = _distinct_pick(others, {d["term"].lower()}, rng)
        if not wrong:
            continue
        options, letter = _make_options(show(d["term"]), wrong, rng)
        text = f'Which term is described by: "{d["defn"]}"?'
        out.append({"text": text, "options": options, "correct": letter, "src": d["src"]})
    return out


# ---------------------------------------------------------------- fill in blank
def _term_pool(sentences):
    counts, forms = Counter(), {}
    for s in sentences:
        for w in WORD_RE.findall(s):
            lw = w.lower()
            if lw in STOPWORDS:
                continue
            counts[lw] += 1
            if lw not in forms or w.isupper():
                forms[lw] = w
    return counts, forms


def _word_style(word):
    """'acronym' (HTML), 'capital' (Python) or 'plain' (language)."""
    if word.isupper() and len(word) >= 2:
        return "acronym"
    return "capital" if word[:1].isupper() else "plain"


def _looks_like_term(word):
    """Reject words that are unlikely to be a good wrong answer (verbs, adverbs, short words)."""
    lw = word.lower()
    if _word_style(word) == "acronym":
        return True
    return len(lw) >= 5 and not lw.endswith(("ed", "ly", "ing")) and lw not in STOPWORDS


def blank_questions(rel_sentences, all_sentences, keywords, rng):
    counts, forms = _term_pool(all_sentences)
    # important-looking words first (most frequent), then used as wrong answers
    ranked = [w for w, c in counts.most_common() if _looks_like_term(forms[w])]
    out = []
    for s in rel_sentences:
        if not (8 <= len(s.split()) <= 35):
            continue
        words_in_s = {w.lower() for w in WORD_RE.findall(s)}
        candidates = [w for w in words_in_s
                      if w not in STOPWORDS and w not in keywords and _looks_like_term(forms[w])]
        if not candidates:
            continue
        answer = max(candidates, key=lambda w: counts[w] + len(w) / 10)
        style = _word_style(forms[answer])
        same_style = [forms[w] for w in ranked[:60]
                      if w != answer and w not in words_in_s and _word_style(forms[w]) == style]
        other_style = [forms[w] for w in ranked[:60]
                       if w != answer and w not in words_in_s and _word_style(forms[w]) != style]
        wrong = _distinct_pick(same_style, {answer}, rng)
        if not wrong:                                   # not enough same-style words
            wrong = _distinct_pick(same_style + other_style, {answer}, rng)
        if not wrong:
            continue
        blanked = re.sub(r"(?<![A-Za-z0-9])" + re.escape(answer) + r"(?![A-Za-z0-9])",
                         "_____", s, flags=re.I)
        if blanked == s:
            continue
        options, letter = _make_options(forms[answer], wrong, rng)
        out.append({"text": "Fill in the blank: " + blanked, "options": options,
                    "correct": letter, "src": s})
    return out


# -------------------------------------------------------------------- main API
def generate_questions(source_text, topic, count=10, seed=None):
    """
    Returns {"questions": [...], "warnings": [...], "matched": int}.
    Each question: {"text", "options": [4 strings], "correct": "A".."D"}.
    """
    rng = random.Random(seed)
    warnings = []
    result = {"questions": [], "warnings": warnings, "matched": 0}

    all_sentences = split_sentences(source_text or "")
    if not all_sentences:
        warnings.append("No readable text was found in the source. "
                        "(Scanned/image-only PDFs have no extractable text.)")
        return result

    keywords = set(topic_keywords(topic))
    rel_sentences = relevant_sentences(source_text, topic)
    result["matched"] = len(rel_sentences)
    if len(rel_sentences) < MIN_RELEVANT_SENTENCES:
        warnings.append(
            f'Only {len(rel_sentences)} sentence(s) about "{topic}" were found. '
            f"At least {MIN_RELEVANT_SENTENCES} are needed, so no questions were generated. "
            "Upload more notes about this topic or check the spelling.")
        return result

    all_defs = extract_definitions(all_sentences)
    rel_defs = extract_definitions(rel_sentences)

    groups = [
        definition_questions(rel_defs, all_defs, rng),
        reverse_questions(rel_defs, all_defs, rng),
        blank_questions(rel_sentences, all_sentences, keywords, rng),
    ]
    for g in groups:
        rng.shuffle(g)

    used_sources, seen_texts = set(), set()
    questions = []
    while len(questions) < count and any(groups):
        for g in groups:
            while g:
                q = g.pop(0)
                if q["src"] in used_sources or q["text"] in seen_texts:
                    continue
                used_sources.add(q["src"])
                seen_texts.add(q["text"])
                questions.append(q)
                break
            if len(questions) >= count:
                break

    result["questions"] = questions
    if not questions:
        warnings.append("The text mentions the topic but does not contain enough clear facts "
                        "(like 'X is ...' sentences) to build questions safely.")
    elif len(questions) < count:
        warnings.append(f"Only {len(questions)} question(s) could be generated from the "
                        f"available text (you asked for {count}). More notes = more questions.")
    return result


# ------------------------------------------------------------ by difficulty
def generate_by_difficulty(source_text, topic, difficulty="Medium", count=10, seed=None):
    """
    Easy   : "best describes" questions and blanks in short sentences.
    Medium : "which term" questions and blanks in medium sentences.
    Hard   : blanks in long, detailed sentences first.
    """
    rng = random.Random(seed)
    all_sentences = split_sentences(source_text or "")
    rel = relevant_sentences(source_text or "", topic)
    if len(rel) < MIN_RELEVANT_SENTENCES:
        return {"questions": [], "warnings": [f'Not enough information was found about "{topic}".']}

    all_defs = extract_definitions(all_sentences)
    rel_defs = extract_definitions(rel)
    blanks = blank_questions(rel, all_sentences, set(topic_keywords(topic)), rng)
    rng.shuffle(blanks)
    length = lambda q: len(q["src"].split())
    short = [q for q in blanks if length(q) <= 16]
    medium = [q for q in blanks if 17 <= length(q) <= 23]
    long = [q for q in blanks if length(q) >= 24]
    define = definition_questions(rel_defs, all_defs, rng)
    reverse = reverse_questions(rel_defs, all_defs, rng)
    rng.shuffle(define)
    rng.shuffle(reverse)

    if difficulty == "Easy":
        preferred, backup = [define, short], [medium]
    elif difficulty == "Hard":
        preferred, backup = [long], [reverse, medium]
    else:
        preferred, backup = [reverse, medium], [short, define]

    questions, used = [], set()
    for groups in (preferred, backup):
        while len(questions) < count and any(groups):
            for group in groups:
                while group and len(questions) < count:
                    q = group.pop(0)
                    if q["src"] not in used:
                        used.add(q["src"])
                        questions.append(q)
                        break

    warnings = []
    if len(questions) < count:
        warnings.append(f"Only {len(questions)} {difficulty} question(s) could be made "
                        f"(you asked for {count}).")
    return {"questions": questions, "warnings": warnings}
