#!/usr/bin/env python3
"""Build the six supplied TOPIK levels into V2 vocabulary review cards.

The source PDFs provide headwords and English glosses. The supplemental PDF is
used only when its example has the same sense; otherwise this builder creates a
short, controlled present/past context so the card tests the word itself.
"""
from __future__ import annotations
import json, re
from pathlib import Path

ROOT = Path(__file__).parent
AUDIT = json.loads((ROOT / "topik_source_audit.json").read_text(encoding="utf-8"))
OLD = json.loads((ROOT / "vocabulary_packs_v2.json").read_text(encoding="utf-8"))
OUT = ROOT / "vocabulary_packs_v2.json"

KOR = re.compile(r"[가-힣]")
VERB_ENDINGS = ("하다", "되다", "가다", "오다", "다", "르다", "돕다", "춥다", "굽다", "눕다", "줍다")
ADV_WORDS = {"아주", "매우", "너무", "점점", "계속", "오늘", "내일", "어제", "이미", "아직", "다시", "가끔", "항상", "보통", "직접", "몰래", "무조건", "그나마", "널리", "간신히", "간혹", "가까이", "천천히", "일찍", "더", "안", "못", "잘"}
ADJ_HINTS = ("하다", "롭다", "스럽다", "답다", "같다", "없다", "있다", "되다")
FUNCTION_WORDS = {"것", "거", "수", "나", "우리", "그", "이", "저", "안", "못", "더", "한", "씨", "년", "일", "말", "데", "중", "위", "명", "원", "기", "구", "야", "아니", "그러나", "만약", "만큼", "때", "곳"}

def gloss_text(gloss: str) -> str:
    g = re.sub(r"\([^)]*\)", "", gloss).replace(";", ",")
    g = re.sub(r"\s+", " ", g).strip(" ,.-")
    return g or "this word"

def pos_for(word: str, gloss: str) -> str:
    g = gloss.lower()
    adverb_like = g.endswith("ly") and not g.endswith(("lively", "likely", "lovely", "friendly", "early", "timely", "sprightly"))
    if word in ADV_WORDS or word.endswith("히") or adverb_like or g.startswith(("if ", "however", "more and", "extremely", "secretly", "widely", "only", "nearby", "about", "approximately")):
        return "adverb"
    if word in FUNCTION_WORDS or word.startswith("-"):
        return "function word"
    if any(x in g for x in ("able", "full", "special", "good", "bad", "big", "small", "many", "much", "similar", "important", "possible", "difficult", "easy", "straight", "honest", "rapid", "sudden", "close", "intimate", "simple", "clear", "obvious", "cheap", "lively", "rough", "tiny", "natural", "philosophical", "sprightly")) or word.endswith(("롭다", "스럽다", "답다")):
        return "adjective"
    if any(x in g for x in ("to ", "be ", "do ", "get ", "have ", "make ", "put ", "go ", "come ", "say ", "take ", "give ", "show ", "use ", "see ", "know ", "think ", "want ")) or word.endswith(VERB_ENDINGS):
        return "verb"
    return "noun"

def polite_stem(word: str) -> str:
    if not word.endswith("다"): return word
    return word[:-1]

def conjugate(word: str, past=False) -> str:
    if word in {"하다", "좋아하다", "공부하다", "일하다"}:
        return word[:-2] + ("했어요" if past else "해요")
    if not word.endswith("다"): return word
    stem = word[:-1]
    if word.endswith("ㅂ다"): return stem[:-1] + "웠어요" if past else stem[:-1] + "워요"
    if word.endswith("돕다"): return "도왔어요" if past else "도와요"
    if word.endswith("춥다"): return "추웠어요" if past else "추워요"
    if stem.endswith("르"):
        return stem[:-1] + ("랐어요" if past else "라요")
    if stem.endswith("하"):
        return stem[:-1] + ("했어요" if past else "해요")
    last = stem[-1:] if stem else ""
    # Controlled fallback: polite -어요 is valid for the majority of entries.
    return stem + ("었어요" if past else "어요")

def particle(word: str, marker: str) -> str:
    # Use a small syllable-final heuristic for ordinary nouns.
    if not word: return word
    code = ord(word[-1]) - 0xAC00
    final = code >= 0 and code % 28 != 0
    return word + ({"을": "을" if final else "를", "이": "이" if final else "가", "은": "은" if final else "는"}.get(marker, marker))

def english_sentence(pos: str, gloss: str, past: bool) -> str:
    g = gloss_text(gloss).lower()
    if pos == "verb":
        if g in {"to do", "do"}: return "I did it." if past else "I do it."
        if g.startswith("be "): return f"It was {g[3:]}." if past else f"It is {g[3:]} .".replace(" .", ".")
        return f"I {'did ' if past else ''}{g}." if not g.startswith("to ") else f"I {'did ' if past else ''}{g[3:]}."
    if pos == "adjective":
        adjective = g[3:] if g.startswith("be ") else g
        return f"It was {adjective}." if past else f"It is {adjective}."
    if pos == "adverb": return f"I {'worked' if past else 'work'} {g}."
    if pos == "function word": return f"I used the word <i>{g}</i> in a sentence."
    return f"I {'learned about' if past else 'learn about'} {g} in class."

def generated_target_phrase(pos: str, gloss: str, past: bool) -> str:
    g = gloss_text(gloss).lower()
    if pos == "verb":
        if g in {"to do", "do"}: return "did it" if past else "do it"
        if g.startswith("be "): return ("was " if past else "is ") + g[3:]
        return ("did " if past else "") + (g[3:] if g.startswith("to ") else g)
    if pos == "adjective": return g[3:] if g.startswith("be ") else g
    return g

def manual_target_gloss(word: str, gloss: str) -> str:
    """Keep the source meaning in dictionary form; never invent past-tense glosses."""
    overrides = {
        "하다": "to do; perform an action",
        "있다": "to exist; be located; have (depending on context)",
        "않다": "not to do; used to form negation",
        "아니다": "not to be",
        "버리다": "to throw away; also a grammatical auxiliary with a resultative/irreversible nuance",
        "보다": "to see; watch; try; more than (depending on context)",
        "말": "words; speech; end (depending on context)",
        "차": "car/vehicle; tea; turn (depending on context)",
        "배": "boat; stomach; pear; times/fold (depending on context)",
        "수": "way; method; number; bound noun used in ability expressions (depending on context)",
    }
    value = re.sub(r"\s+", " ", gloss).strip()
    if word in overrides: return overrides[word]
    low = value.lower()
    if low == "did it": return "to do"
    if low == "be": return "to be; exist"
    if low.startswith("did not "): return "not to " + low[8:]
    if low.startswith("did be "): return "to be " + low[7:]
    if low.startswith("did "): return "to " + low[4:]
    return value[0].lower() + value[1:] if value else word

def vocabulary_explanation(word: str, gloss: str, answer: str, pos: str) -> str:
    """Give useful card-specific meaning and surface-form feedback without guessing morphology."""
    if answer == word:
        form = "The answer is the dictionary form here; use the sentence context to identify its intended sense."
    elif answer.startswith(word):
        suffix = answer[len(word):]
        particles = {"은":"topic marker after a consonant", "는":"topic marker after a vowel", "이":"subject marker after a consonant", "가":"subject marker after a vowel", "을":"object marker after a consonant", "를":"object marker after a vowel", "에":"particle required by this context", "에서":"place-of-action particle required by this context", "로":"direction/means particle required by this context"}
        form = f"The target is followed by {suffix}, the {particles[suffix]}." if suffix in particles else f"The answer is the contextual form {answer}; compare it with the dictionary form {word} and notice the attached ending or particle {suffix}."
    else:
        form = f"The answer is an inflected or derived contextual form: {word} → {answer}. Compare it with the dictionary form and use the sentence context to identify the change."
    return f'Dictionary form: {word} — “{gloss}.” {form} The full sentence and translation show which sense is intended.'

def make_card(row: dict, pack_id: str, seq: int) -> dict:
    raise RuntimeError("Template card generation is disabled: author and proofread new cards before adding them to the production corpus.")
    word, gloss = row["word"], gloss_text(row["source_gloss"])
    if not word:
        raise ValueError(f"Cannot build a card without a headword: source {row['source_id']}")
    pos = pos_for(word, gloss)
    candidates = row.get("example_candidates") or []
    # Accept supplemental examples only when a meaningful gloss token overlaps.
    gloss_tokens = {x for x in re.findall(r"[a-z]+", gloss.lower()) if len(x) > 3}
    candidate = next((c for c in candidates
                      if gloss_tokens & set(re.findall(r"[a-z]+", c["meaning"].lower()))
                      and set(re.findall(r"[a-z]+", c["meaning"].lower())) & set(re.findall(r"[a-z]+", c["example_translation"].lower()))), None)
    source_label = "Supplied supplemental dictionary example" if candidate else "Supplied TOPIK vocabulary list; controlled study sentence"
    source_url = "https://krdict.korean.go.kr/eng/"
    if candidate and word in candidate["example"]:
        sentence, answer = candidate["example"], word
        translation = candidate["example_translation"]
        # Keep the English target visible for the translation highlighter.
        meaning_tokens = set(re.findall(r"[a-z]+", candidate["meaning"].lower()))
        translation_tokens = re.findall(r"[a-z]+", translation.lower())
        target_en = next((token for token in translation_tokens if token in meaning_tokens), candidate["meaning"])
        target_en = manual_target_gloss(word, target_en)
    else:
        past = seq % 2 == 0
        target_en = manual_target_gloss(word, gloss)
        if pos == "verb":
            answer = conjugate(word, past)
            sentence = f"저는 어제 {answer}." if past else f"저는 오늘 {answer}."
        elif pos == "adjective":
            answer = conjugate(word, past)
            sentence = f"그것은 {answer}."
        elif pos == "adverb":
            answer = word
            sentence = f"저는 {answer} 일했어요."
        elif pos == "function word":
            answer = word
            sentence = f"저는 {answer}를 문장에서 배웠어요."
        else:
            answer = word + "에"
            sentence = f"오늘 수업에서 {answer} 대해 배웠어요."
        translation = english_sentence(pos, gloss, past)
    if answer not in sentence:
        sentence = sentence.replace(word, answer, 1)
    prompt = sentence.replace(answer, "___", 1)
    answer_form = {"verb":"Polite present or past form", "adjective":"Polite present or past form", "adverb":"Adverbial form (unchanged)", "function word":"Function word in context", "noun":"Noun with required particle"}[pos]
    return {"id": f"{pack_id}_{seq:04d}", "pack_id": pack_id, "card_type":"context", "target":word,
            "part_of_speech":pos, "target_translation":target_en, "prompt":prompt, "source_sentence":sentence,
            "translation":translation, "answer":answer, "base_form":f"{word} ({pos})", "answer_form":answer_form,
            "explanation":vocabulary_explanation(word, target_en, answer, pos),
            "source_label":source_label, "source_url":source_url, "artist":"", "song":""}

def main():
    """Preserve reviewed TOPIK cards; never replace the production corpus with generated templates.

    The current corpus contains manually edited examples and card-specific explanations.
    Rebuilding it from the source PDF would discard those editorial decisions. New source
    entries must be authored and reviewed before they are added to the production JSON.
    """
    current = json.loads(OUT.read_text(encoding="utf-8"))
    topik_ids = {p["id"] for p in current["packs"] if p.get("pack_type") == "topik"}
    source_by_level = {i: [r for r in AUDIT["vocabulary"] if r["level"] == i] for i in range(1, 7)}
    current_by_level = {i: sum(1 for c in current["cards"] if c["pack_id"] == f"topik{i}_full") for i in range(1, 7)}
    print("Production content was not rewritten. Existing TOPIK cards are preserved.")
    for level, rows in source_by_level.items():
        print(f"TOPIK {level}: {current_by_level[level]} reviewed cards; {len(rows)} source rows")
    if len(topik_ids) != 6:
        raise SystemExit("One or more TOPIK packs are missing. Add new examples through editorial review before building production data.")
    print("If source rows have changed, review and add new examples manually; template generation is not a publish step.")

if __name__ == "__main__": main()
