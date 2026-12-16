"""V2 additions for the V41 Mochi Hangul app.

This module is installed by the separate V2 entry point. It leaves V41's
grammar seed, grammar-review code, and SRS tables intact and adds isolated
tables for vocabulary cards and manual mastery markers.
"""
from __future__ import annotations

import json
import hashlib
import re
import random
import uuid
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from urllib.parse import quote_plus


DESIGN_THEMES = {
    "design_lavender": ("#fff8fc", "#f6f1ff", "#eefaff", "#ffe9f2", "#eee7ff"),
    "design_sakura": ("#fff7fb", "#ffe7f0", "#fff2df", "#ffe5ee", "#f7e8ff"),
    "design_peach": ("#fff8f3", "#ffe8dc", "#fff1e7", "#ffe7db", "#fff1e8"),
    "design_mint": ("#f4fffb", "#e1f8ef", "#effbff", "#e5f8ef", "#e9f7ff"),
    "design_sky": ("#f5fbff", "#e2f3ff", "#eff5ff", "#e4f4ff", "#ebecff"),
    "design_night": ("#f8f6ff", "#e9e4f7", "#eaf0fa", "#ece6fa", "#e8effa"),
    "design_moonlight": ("#f6f7ff", "#e5eaff", "#f2eaff", "#e5eaff", "#f1e7ff"),
    "design_ocean": ("#f2fcff", "#dff7ff", "#e7f2ff", "#dff7ff", "#e5edff"),
}

EXTRA_SHOP_ITEMS = [
    ("design_moonlight", "Moonlight Library", "design", 620, "🌙", "A cool blue-violet room theme that changes the page and sidebar backgrounds."),
    ("design_ocean", "Seoul Aquarium", "design", 680, "🐠", "A sea-glass palette that changes the page and sidebar backgrounds."),
    ("frame_starlight", "Starlight Frame", "frame", 540, "✨", "A violet star frame for Review cards."),
    ("tracker_leaf", "Growing Leaf Tracker", "tracker", 560, "🍃", "A green progress fill for the Review tracker."),
]

EXTRA_FRAME_STYLES = {
    "frame_starlight": {"border": "#c6b8ef", "background": "#f8f6ff", "accent": "#8e79cb", "decor": "✨", "label": "Starlight"},
}
EXTRA_TRACKER_COLORS = {"tracker_leaf": "#8bc79c"}


def _hangul_compact(text):
    """Return Hangul syllables and their offsets in the original text."""
    raw = str(text or "")
    positions = [index for index, char in enumerate(raw) if "가" <= char <= "힣"]
    return "".join(raw[index] for index in positions), positions


def _add_final(stem, final):
    if not stem:
        return stem
    code = ord(stem[-1]) - 0xAC00
    if not 0 <= code < 11172 or code % 28:
        return stem
    return stem[:-1] + chr(ord(stem[-1]) + final)


def _remove_final(stem, final):
    if not stem:
        return stem
    code = ord(stem[-1]) - 0xAC00
    if not 0 <= code < 11172 or code % 28 != final:
        return stem
    return stem[:-1] + chr(ord(stem[-1]) - final)


def _replace_medial(stem, medial):
    if not stem:
        return stem
    code = ord(stem[-1]) - 0xAC00
    if not 0 <= code < 11172 or code % 28:
        return stem
    initial, final = code // 588, code % 28
    return stem[:-1] + chr(0xAC00 + initial * 588 + medial * 28 + final)


def vocab_lexical_candidate_forms(base_form, target="", part_of_speech=""):
    """Generate conservative surface forms for the card's Korean lexeme.

    These forms support vocabulary retry only. A retry is offered only when
    the learner's text and expected answer both contain a recognized form of
    the same lexical target.
    """
    candidates = {}

    def add(surface, lexical_surface=None):
        surface = "".join(re.findall(r"[가-힣]", str(surface or "")))
        lexical_surface = "".join(re.findall(r"[가-힣]", str(lexical_surface or surface)))
        if not surface or not lexical_surface:
            return
        length = min(len(surface), len(lexical_surface))
        candidates[surface] = max(candidates.get(surface, 0), length)

    words = []
    for value in (base_form, target):
        for word in re.findall(r"[가-힣]+", str(value or "")):
            if word not in words:
                words.append(word)
            if word.startswith("얘기"):
                spelling_variant = "이야기" + word[len("얘기"):]
                if spelling_variant not in words:
                    words.append(spelling_variant)
    for word in list(words):
        if word.endswith("한"):
            words.append(word[:-1] + "하다")
        if word.endswith("히다") and len(word) > 2:
            words.append(word[:-2] + "다")
        if word == "높이":
            words.append("높다")
        if word.endswith("적") and len(word) > 1:
            words.append(word[:-1] + "하다")
        if word == "밤새다":
            words.extend(("밤새우다", "새우다"))
        if word.endswith("해요") and len(word) > 2:
            words.append(word[:-2] + "하다")
        if word.endswith("돼요") and len(word) > 2:
            words.append(word[:-2] + "되다")
        if word.endswith("춰요") and len(word) > 2:
            words.append(word[:-2] + "추다")

    for word in words:
        add(word, word)
        # Established orthographic variants used in the deck.
        if word == "얘기":
            add("이야기", "이야기")
        elif word == "이야기":
            add("얘기", "얘기")
        if word.endswith("다") and len(word) > 1:
            stem = word[:-1]
            roots = {stem}
            # Common vowel contractions: 마시다→마셔-, 오다→와-, 주다→줘-, 쓰다→써-.
            if stem:
                code = ord(stem[-1]) - 0xAC00
                if 0 <= code < 11172:
                    medial = (code % 588) // 28
                    contracted = {20: 6, 8: 9, 13: 14, 11: 10}.get(medial)
                    if contracted is not None:
                        roots.add(_replace_medial(stem, contracted))
                    elif medial == 18:
                        previous_vowel = -1
                        if len(stem) > 1:
                            prev_code = ord(stem[-2]) - 0xAC00
                            if 0 <= prev_code < 11172:
                                previous_vowel = (prev_code % 588) // 28
                        roots.add(_replace_medial(stem, 0 if previous_vowel in (0, 8) else 4))
                    elif medial == 0 and stem.endswith("하"):
                        roots.add(_replace_medial(stem, 1))

            # Curated irregulars whose surface stem changes before endings.
            last_code = ord(stem[-1]) - 0xAC00 if stem else -1
            final = last_code % 28 if last_code >= 0 else -1
            pos_text = str(part_of_speech or "").casefold()
            regular_b = {"좁", "잡", "입", "씹", "굽", "뽑"}
            if final == 17 and (
                stem in {
                "돕", "곱", "춥", "덥", "쉽", "어렵", "가깝", "무겁", "가볍",
                "아름답", "귀엽", "맵", "굽", "줍", "밉", "부끄럽", "시끄럽",
                "그립", "반갑", "외롭", "새롭", "즐겁", "더럽", "두렵", "어지럽",
                "고맙", "부드럽", "자연스럽", "괴롭", "고통스럽", "날카롭", "부럽",
                "놀랍", "차갑", "안타깝", "아쉽", "자랑스럽", "즐겁", "무섭", "어둡",
                "자유롭", "힘겹", "흥미롭", "걱정스럽", "해롭", "번거롭", "만족스럽",
                "사랑스럽", "고급스럽", "얄밉", "이롭", "싱겁", "무덥", "짜증스럽",
                "촌스럽", "미끄럽", "뜨겁", "두껍", "고집스럽", "불친절하",
            }
                or ("adjective" in pos_text and stem not in regular_b)
                or (stem in {"눕", "줍", "돕", "걷"} and "verb" in pos_text)
            ):
                open_stem = _remove_final(stem, 17)
                roots.update((open_stem + "워", open_stem + "와"))
                add(open_stem + "운", open_stem)
                add(open_stem + "울", open_stem)
            if final == 7 and stem in {"듣", "걷", "묻", "깨닫", "싣", "일컫"}:
                irregular_root = _add_final(_remove_final(stem, 7), 8)  # ㄷ→ㄹ
                roots.add(irregular_root)
                roots.update((irregular_root + "어", irregular_root + "아"))
            if final == 19 and any(stem.endswith(x) for x in ("짓", "낫", "잇", "붓", "긋", "젓")):
                irregular_ㅅ = next(x for x in ("짓", "낫", "잇", "붓", "긋", "젓") if stem.endswith(x))
                roots.add(stem[:-len(irregular_ㅅ)] + _remove_final(irregular_ㅅ, 19))
            if stem == "푸":
                roots.add("퍼")
            if stem.endswith("르") and len(stem) > 1:
                prefix = stem[:-1]
                vowel = -1
                code = ord(prefix[-1]) - 0xAC00
                if 0 <= code < 11172:
                    vowel = (code % 588) // 28
                changed = _add_final(prefix, 8)
                roots.add(changed + ("라" if vowel in (0, 8) else "러"))
            irregular_ㅎ = {
                "그렇": "그래", "이렇": "이래", "저렇": "저래", "어떻": "어때",
                "하얗": "하얘", "빨갛": "빨개", "파랗": "파래", "노랗": "노래",
                "까맣": "까매", "누렇": "누래",
            }
            if stem in irregular_ㅎ:
                roots.add(irregular_ㅎ[stem])
            if final == 27 and len(stem) > 1:  # ㅎ drops in adjectival forms
                roots.add(_remove_final(stem, 27))

            # Pronoun contractions are common answers to grammar cards.
            pronoun_forms = {
                "너": ("너는", "넌", "네가", "니가", "너를", "널", "너에게", "네게"),
                "나": ("나는", "난", "내가", "나를", "날", "나에게", "내게"),
                "저": ("저는", "전", "제가", "저를", "절", "저에게", "제게"),
            }
            for pronoun, forms in pronoun_forms.items():
                if stem == pronoun:
                    for form in forms:
                        add(form, form)

            endings = (
                "다", "고", "면", "으면", "어", "아", "여", "요", "어요", "아요",
                "었어요", "았어요", "어서", "아서", "서", "어도", "아도", "지만", "는데",
                "은데", "니까", "으니까", "려고", "으려고", "러", "으러", "도록",
                "자마자", "기", "며", "면서", "고서", "던", "던가", "봤자",
            )
            for root in roots:
                add(root, root)
                # Future attributive forms can carry the lexical verb inside
                # a grammar phrase: 오다 → 올 줄 알았는데. Treat 올 as the
                # same vocabulary target in both the expected and entered
                # answer, so a learner can correct the ending without an SRS
                # penalty when the verb itself is already right.
                root_code = ord(root[-1]) - 0xAC00 if root else -1
                root_final = root_code % 28 if root_code >= 0 else -1
                if root_final == 0:
                    add(_add_final(root, 8), root)
                elif root_final == 8:
                    # ㄹ-stems keep the same surface before -(으)ㄹ.
                    add(root, root)
                elif root_final > 0:
                    add(root + "을", root)
                if root.endswith("시"):
                    add(root[:-1] + "세요", root[:-1])
                    add(root[:-1] + "셨어요", root[:-1])
                for ending in endings:
                    add(root + ending, root)
                # Frequent past-tense and contracted forms. Korean past
                # contractions alter the stem itself (가다→갔어요,
                # 마시다→마셨어요, 배우다→배웠어요), so simple suffix
                # concatenation cannot recognize the same vocabulary item.
                past_stems = set()
                last_code = ord(root[-1]) - 0xAC00 if root else -1
                medial = (last_code % 588) // 28 if last_code >= 0 else -1
                final = last_code % 28 if last_code >= 0 else -1
                irregular_d = {"듣", "걷", "묻", "깨닫", "싣", "일컫"}
                irregular_b = {
                    "돕", "곱", "춥", "덥", "쉽", "어렵", "가깝", "무겁", "가볍",
                    "아름답", "귀엽", "맵", "굽", "줍", "밉", "부끄럽", "시끄럽",
                    "그립", "반갑", "외롭", "새롭", "즐겁", "더럽", "두렵", "어지럽",
                }
                irregular_s = {"짓", "낫", "잇", "붓", "긋"}
                if root.endswith("하"):
                    past_stems.add(root[:-1] + "했")
                elif root in irregular_d:
                    past_stems.add(_add_final(_remove_final(root, 7), 8) + "었")
                elif root in irregular_b:
                    open_root = _remove_final(root, 17)
                    past_stems.update((open_root + "웠", open_root + "왔"))
                elif root in irregular_s:
                    open_root = _remove_final(root, 19)
                    past_stems.update((open_root + "았", open_root + "었"))
                elif root.endswith("르") and len(root) > 1:
                    prefix = root[:-1]
                    prefix_code = ord(prefix[-1]) - 0xAC00
                    prefix_vowel = (prefix_code % 588) // 28
                    past_stems.add(_add_final(prefix, 8) + ("랐" if prefix_vowel in (0, 8) else "렀"))
                elif final == 0 and medial in (0, 1, 5, 8):  # common past-tense contractions
                    past_stems.add(_add_final(root, 20))
                    if medial == 8:  # 오→와→왔
                        past_stems.add(_add_final(_replace_medial(root, 9), 20))
                elif final == 0 and medial == 20:  # ㅣ + 었 → ㅕ
                    past_stems.add(_add_final(_replace_medial(root, 6), 20))
                elif final == 0 and medial == 13:  # ㅜ + 었 → ㅝ
                    past_stems.add(_add_final(_replace_medial(root, 14), 20))
                elif final == 0 and medial == 18:  # ㅡ contracts to ㅓ/ㅏ
                    prefix_vowel = -1
                    if len(root) > 1:
                        prefix_code = ord(root[-2]) - 0xAC00
                        prefix_vowel = (prefix_code % 588) // 28
                    past_stems.add(_add_final(_replace_medial(root, 0 if prefix_vowel in (0, 8) else 4), 20))
                elif final == 0 and medial in (6, 7, 9, 10, 11):
                    # Already contracted vowel (e.g. 마셔-, 세-, 봐-).
                    past_stems.add(_add_final(root, 20))
                elif final == 0 and medial in (4, 14):  # contracted ㅓ/ㅝ stems
                    past_stems.add(_add_final(root, 20))
                else:
                    past_stems.add(root + ("았" if medial in (0, 8) else "었"))
                for past in past_stems:
                    add(past, root)
                    for ending in ("어요", "습니다", "고", "지만", "을 때", "을 때는", "을 때는", "을", "고서", "더니", "다가", "는데"):
                        add(past + ending, root)
                if root in irregular_b:
                    open_root = _remove_final(root, 17)
                    for modifier in ("운", "워", "와", "웠", "웠어요", "웠을", "웠을 때"):
                        add(open_root + modifier, root)
                if root in irregular_d:
                    open_root = _add_final(_remove_final(root, 7), 8)
                    add(open_root + "어", root)
                    add(open_root + "아", root)
                if root.endswith("하"):
                    add(root[:-1] + "합니다", root)
                # Present, past and future modifiers (some endings attach as a final consonant).
                code = ord(root[-1]) - 0xAC00 if root else -1
                final = code % 28 if code >= 0 else -1
                if final == 0:
                    add(_add_final(root, 4), _add_final(root, 4))  # -ㄴ
                    add(_add_final(root, 8), _add_final(root, 8))  # -ㄹ
                elif final == 8:
                    add(_add_final(_remove_final(root, 8), 4), _add_final(_remove_final(root, 8), 4))
                    add(root, root)
                else:
                    add(root + "은", root)
                    add(root + "을", root)
                if final == 27 and len(root) > 1:
                    open_root = _remove_final(root, 27)
                    add(_add_final(open_root, 4), root)
                if root.endswith("이"):
                    add(root[:-1] + "예요", root[:-1])
                add(root + "는", root)

            # If this is a noun target, accept common particles as forms of the same word.
            pos = str(part_of_speech or "").casefold()
            if word.endswith("하다") and len(word) > 2:
                compound_noun = word[:-2]
                add(compound_noun, compound_noun)
                for particle in ("이", "가", "을", "를", "은", "는", "에", "의", "로", "으로"):
                    add(compound_noun + particle, compound_noun)
                for verbalizer in ("돼", "돼요", "됐어요", "된다", "되는", "될", "시켜", "시켰어요", "드려요", "드렸어요"):
                    add(compound_noun + verbalizer, compound_noun)
            if word.endswith("되다") and len(word) > 2:
                compound_noun = word[:-2]
                for form in (compound_noun + "이에요", compound_noun + "예요", compound_noun + "돼요", compound_noun + "됐어요", compound_noun + "될", compound_noun + "되는", compound_noun + "로"):
                    add(form, compound_noun)
            if word.endswith("나다") and len(word) > 2:
                compound_noun = word[:-2]
                for form in (compound_noun + "이 나", compound_noun + "이 났어요", compound_noun + "가 나", compound_noun + "가 났어요"):
                    add(form, compound_noun)
                # The auxiliary verb 말다 appears as 마세요 in prohibitions.
            if word == "말다":
                for form in ("마", "마세요", "마십시오", "말고", "말지", "말아요"):
                    add(form, "말")
            if word == "어찌하다":
                for form in ("어쩌", "어쩌나", "어쩌죠", "어쩌면"):
                    add(form, "어쩌")
            if word.endswith("하다"):
                adverb_stem = word[:-2]
                add(adverb_stem + "히", adverb_stem)
                add(adverb_stem + "이", adverb_stem)
            if not pos or "noun" in pos or "명사" in pos or not word.endswith("다"):
                for particle in ("은", "는", "이", "가", "을", "를", "의", "에", "에서", "으로", "로", "와", "과", "도", "만", "에게", "께"):
                    add(word + particle, word)
    pos = str(part_of_speech or "").casefold()
    for word in words:
        if not word.endswith("다") or "noun" in pos or "명사" in pos:
            for particle in ("은", "는", "이", "가", "을", "를", "의", "에", "에서", "으로", "로", "와", "과", "도", "만", "에게", "께"):
                add(word + particle, word)
    expanded = dict(candidates)
    # A compound vocabulary item can be split by an object particle in a
    # natural Korean sentence (꿈꾸다 → 꿈을 꿔요). Add only particle-split
    # variants of already generated full lexical forms.
    particles = ("을", "를", "이", "가", "은", "는")
    for form, lexical_length in list(candidates.items()):
        if len(form) < 3:
            continue
        for boundary in range(1, len(form)):
            for particle in particles:
                split_form = form[:boundary] + particle + form[boundary:]
                expanded[split_form] = max(expanded.get(split_form, 0), min(len(split_form), lexical_length + 1))
    return [{"form": form, "lexical_length": length} for form, length in expanded.items()]


def _surface_match(text, surface):
    compact, positions = _hangul_compact(text)
    if not surface:
        return None
    index = compact.find(surface)
    while index >= 0:
        if len(surface) > 1:
            return index
        start = positions[index]
        end = positions[index] + 1
        raw = str(text or "")
        left_ok = start == 0 or not ("가" <= raw[start - 1] <= "힣")
        right_ok = end >= len(raw) or not ("가" <= raw[end] <= "힣")
        if left_ok or right_ok or compact == surface:
            return index
        index = compact.find(surface, index + 1)
    return None


def vocab_lexical_match_info(user_answer, base_form, target, correct_answer, part_of_speech=""):
    """Locate the shared lexical item only if it is present in both answers."""
    raw = str(user_answer or "")
    expected = str(correct_answer or "")
    raw_flat, raw_positions = _hangul_compact(raw)
    expected_flat, expected_positions = _hangul_compact(expected)
    if not raw_flat or not expected_flat:
        return None
    pos_text = str(part_of_speech or "").casefold()
    phrase_words = re.findall(r"[가-힣]+", str(base_form or ""))
    if "phrase" in pos_text and len(phrase_words) > 1:
        predicate_words = [
            word for word in phrase_words
            if word.endswith("다") or word.endswith(("러", "으러", "고", "면", "서", "어요", "아요"))
        ]
        components_to_check = predicate_words or phrase_words
        shared_components = 0
        for phrase_word in dict.fromkeys(components_to_check):
            component_forms = vocab_lexical_candidate_forms(phrase_word, phrase_word, "")
            if any(
                _surface_match(raw, item["form"]) is not None
                and _surface_match(expected, item["form"]) is not None
                for item in component_forms
            ):
                shared_components += 1
        # For a verb phrase, the target predicate must be present; otherwise
        # two components are required so a shared object noun cannot pass alone.
        if shared_components < (1 if predicate_words else 2):
            return None
    forms = vocab_lexical_candidate_forms(base_form, target, part_of_speech)
    typed_matches = []
    expected_matches = []
    for item in forms:
        surface = item["form"]
        typed_index = _surface_match(raw, surface)
        expected_index = _surface_match(expected, surface)
        if typed_index is not None:
            typed_matches.append((item, typed_index))
        if expected_index is not None:
            expected_matches.append((item, expected_index))
    if not typed_matches or not expected_matches:
        return None

    best = None
    for typed_item, typed_index in typed_matches:
        start = raw_positions[typed_index]
        form_end_index = min(typed_index + len(typed_item["form"]), len(raw_positions)) - 1
        lexical_end_index = min(typed_index + typed_item["lexical_length"], len(raw_positions)) - 1
        user_end = raw_positions[form_end_index] + 1
        user_lexical_end = raw_positions[lexical_end_index] + 1
        for expected_item, expected_index in expected_matches:
            expected_start = expected_positions[expected_index]
            expected_form_end_index = min(expected_index + len(expected_item["form"]), len(expected_positions)) - 1
            expected_lexical_end_index = min(expected_index + expected_item["lexical_length"], len(expected_positions)) - 1
            expected_end = expected_positions[expected_form_end_index] + 1
            expected_lexical_end = expected_positions[expected_lexical_end_index] + 1
            prefix_same = raw[:start] == expected[:expected_start]
            suffix_same = raw[user_lexical_end:] == expected[expected_lexical_end:]
            score = (int(prefix_same) + int(suffix_same), min(typed_item["lexical_length"], expected_item["lexical_length"]), len(typed_item["form"]))
            if best is None or score > best[0]:
                best = (score, {
                    "start": start, "end": user_end, "lexical_end": user_lexical_end,
                    "expected_start": expected_start, "expected_end": expected_end,
                    "expected_lexical_end": expected_lexical_end,
                })
    return best[1] if best else None


def vocab_lexical_word_matches(user_answer, base_form, target, correct_answer="", part_of_speech=""):
    """True only when both the learner's text and expected answer contain the card lexeme."""
    return vocab_lexical_match_info(user_answer, base_form, target, correct_answer, part_of_speech) is not None


def vocab_lexical_input_match_info(user_answer, base_form, target, part_of_speech=""):
    """Find the card's lexical target in the learner's text without grading grammar."""
    raw = str(user_answer or "")
    if not raw.strip():
        return None
    # Treat the learner's text as the comparison side so the target can still be
    # recognized when the stored example uses an approved synonym or paraphrase.
    info = vocab_lexical_match_info(raw, base_form, target, raw, part_of_speech)
    if info:
        return info
    # Preserve exact recognition for Korean initialism cards such as ㅋㅋㅋ and ㄱㅅ,
    # whose compatibility jamo are not syllables and therefore are not in the
    # inflection matcher above.
    jamo_targets = re.findall(r"[ㄱ-ㅎㅏ-ㅣ]+", str(target or ""))
    raw_text = str(raw)
    for jamo in sorted(set(jamo_targets), key=len, reverse=True):
        start = raw_text.find(jamo)
        if start >= 0:
            return {"start": start, "end": start + len(jamo), "lexical_end": start + len(jamo),
                    "expected_start": start, "expected_end": start + len(jamo),
                    "expected_lexical_end": start + len(jamo)}
    return None


def vocab_lexical_input_word_matches(user_answer, base_form, target, part_of_speech=""):
    return vocab_lexical_input_match_info(user_answer, base_form, target, part_of_speech) is not None


def vocab_retry_answer_markup(user_answer, base_form, target, correct_answer, part_of_speech=""):
    """Show the answer in place, coloring recognized words and the part to revise."""
    raw = str(user_answer or "")
    info = vocab_lexical_match_info(raw, base_form, target, correct_answer, part_of_speech)
    independent_target = False
    if not info:
        info = vocab_lexical_input_match_info(raw, base_form, target, part_of_speech)
        independent_target = info is not None
    if not info:
        return f'<span class="answer-part-wrong">{escape(raw)}</span>'
    before = raw[:info["start"]]
    word = raw[info["start"]:info["lexical_end"]]
    after = raw[info["lexical_end"]:]
    if independent_target:
        before_class = after_class = "answer-part-wrong"
    else:
        expected_before_end = info["expected_start"]
        expected_after_start = info["expected_lexical_end"]
        expected_before = str(correct_answer or "")[:expected_before_end]
        expected_after = str(correct_answer or "")[expected_after_start:]
        before_class = "answer-part-correct" if before == expected_before else "answer-part-wrong"
        after_class = "answer-part-correct" if after == expected_after else "answer-part-wrong"
    return (
        f'<span class="{before_class}">{escape(before)}</span>'
        f'<span class="answer-part-correct">{escape(word)}</span>'
        f'<span class="{after_class}">{escape(after)}</span>'
    )


def is_grammar_vocab_card(card):
    """Identify grammar-point cards stored in the vocabulary review table."""
    def field(name):
        if hasattr(card, "get"):
            return card.get(name)
        try:
            return card[name]
        except (KeyError, IndexError, TypeError):
            return None

    pos = str(field("part_of_speech") or "").casefold()
    card_type = str(field("card_type") or "").casefold()
    target = str(field("target") or "").strip()
    return (
        "grammar" in pos
        or "grammar" in card_type
        or target.startswith(("~", "-", "V/A", "V +", "A +", "N +"))
    )


def grammar_target_word_matches(user_answer, correct_answer):
    """Check that an Anki grammar-card retry keeps the same first Korean word.

    Grammar cards often store a grammar pattern in ``base_form`` rather than a
    lexical lemma. In those cards the first Korean eojeol in the blank answer
    is the lexical choice (for example, 올 in ``올 줄 알았는데``). Matching it
    allows the learner to repair only the grammar without taking an SRS penalty.
    """
    entered_words = re.findall(r"[가-힣]+", str(user_answer or ""))
    expected_words = re.findall(r"[가-힣]+", str(correct_answer or ""))
    return bool(entered_words and expected_words and entered_words[0] == expected_words[0])


def grammar_target_retry_answer_markup(user_answer, correct_answer):
    """Color the shared correct grammar prefix green and only the changed tail red."""
    raw = str(user_answer or "")
    expected = str(correct_answer or "")
    if not raw:
        return ""
    common = 0
    while common < min(len(raw), len(expected)) and raw[common] == expected[common]:
        common += 1
    if common:
        return (
            f'<span class="answer-part-correct">{escape(raw[:common])}</span>'
            f'<span class="answer-part-wrong">{escape(raw[common:])}</span>'
        )
    return f'<span class="answer-part-wrong">{escape(raw)}</span>'


def install_v2(namespace):
    """Patch the V41 namespace before its bootstrap and page dispatch run."""
    st = namespace["st"]
    original_init_db = namespace["init_db"]
    original_page_lessons = namespace["page_lessons"]
    original_page_progress = namespace["page_progress"]
    namespace["NAV_PAGES"] = tuple(namespace["NAV_PAGES"]) + ("Vocabulary Packs", "Vocabulary Review", "Themed Packs", "Music Packs", "Import Anki Progress")
    # Review queues open from Dashboard; themed vocabulary lives inside Vocabulary Packs.
    namespace["NAV_MENU_PAGES"] = tuple(p for p in namespace["NAV_PAGES"] if p not in {"Review", "Vocabulary Review", "Themed Packs"})
    namespace["SHOP_ITEMS"] = list(namespace["SHOP_ITEMS"]) + EXTRA_SHOP_ITEMS
    namespace["FRAME_STYLES"].update(EXTRA_FRAME_STYLES)
    namespace["TRACKER_COLORS"].update(EXTRA_TRACKER_COLORS)
    namespace["CONTENT_SYNC_VERSION"] = "2026-10-13-v2-topik-user-music"

    def v2_rows(sql, params=()):
        conn = namespace["db"]()
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def v2_one(sql, params=()):
        conn = namespace["db"]()
        try:
            return conn.execute(sql, params).fetchone()
        finally:
            conn.close()

    def vocab_local_now():
        app_timezone = namespace.get("APP_TIMEZONE")
        return datetime.now(app_timezone) if app_timezone else datetime.now()

    def init_db_v2():
        original_init_db()
        seed_path = Path(__file__).with_name("vocabulary_packs_v2.json")
        if not seed_path.exists():
            raise RuntimeError("Missing vocabulary_packs_v2.json beside the V2 app files.")
        data = json.loads(seed_path.read_text(encoding="utf-8"))
        seed_hash = hashlib.sha256(seed_path.read_bytes()).hexdigest()
        conn = namespace["db"]()
        # V2 vocabulary seeding runs after the legacy schema bootstrap, on its
        # own connection/transaction. The legacy lock has been released by then,
        # so concurrent Streamlit sessions can otherwise update the same pack
        # rows and PostgreSQL may cancel a waiting UPDATE. Reuse the transaction
        # advisory lock to serialize the complete V2 content sync.
        namespace["lock_bootstrap"](conn)
        for statement in (
            """CREATE TABLE IF NOT EXISTS v2_vocab_packs (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, level TEXT NOT NULL,
                topic TEXT NOT NULL, pack_type TEXT NOT NULL, description TEXT NOT NULL,
                source_label TEXT NOT NULL, source_url TEXT NOT NULL,
                artist TEXT NOT NULL DEFAULT '', song TEXT NOT NULL DEFAULT '', catalog_url TEXT NOT NULL DEFAULT ''
            )""",
            """CREATE TABLE IF NOT EXISTS v2_vocab_cards (
                id TEXT PRIMARY KEY, pack_id TEXT NOT NULL, card_type TEXT NOT NULL,
                target TEXT NOT NULL, part_of_speech TEXT NOT NULL, target_translation TEXT NOT NULL,
                prompt TEXT NOT NULL, source_sentence TEXT NOT NULL, translation TEXT NOT NULL,
                answer TEXT NOT NULL, base_form TEXT NOT NULL, answer_form TEXT NOT NULL,
                explanation TEXT NOT NULL DEFAULT '', source_label TEXT NOT NULL,
                source_url TEXT NOT NULL, artist TEXT NOT NULL DEFAULT '', song TEXT NOT NULL DEFAULT '',
                english_highlight TEXT NOT NULL DEFAULT '', flexible_grammar_span TEXT NOT NULL DEFAULT '',
                noun_ending_rule TEXT NOT NULL DEFAULT ''
            )""",
            """CREATE TABLE IF NOT EXISTS v2_vocab_progress (
                card_id TEXT PRIMARY KEY, level INTEGER NOT NULL DEFAULT 0,
                next_review TEXT NOT NULL DEFAULT '1900-01-01T00:00:00',
                last_review TEXT, reviews INTEGER NOT NULL DEFAULT 0,
                mastered INTEGER NOT NULL DEFAULT 0
            )""",
            """CREATE TABLE IF NOT EXISTS v2_vocab_daily_selection (
                study_date TEXT NOT NULL, card_id TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY(study_date, card_id)
            )""",
            """CREATE TABLE IF NOT EXISTS v2_vocab_introductions (
                card_id TEXT PRIMARY KEY, completed_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS v2_vocab_daily_settings (
                study_date TEXT PRIMARY KEY, daily_limit INTEGER NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS manual_mastery (
                item_kind TEXT NOT NULL, item_id TEXT NOT NULL,
                mastered INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
                PRIMARY KEY(item_kind, item_id)
            )""",
            """CREATE TABLE IF NOT EXISTS v2_content_meta (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            )""",
        ):
            conn.execute(statement)
        # User-editable review fields are additive and survive content syncs.
        is_postgres = namespace["is_postgres_connection"](conn)
        if is_postgres:
            col_rows = conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name='v2_vocab_cards'").fetchall()
            existing_cols = {r["column_name"] for r in col_rows}
        else:
            existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(v2_vocab_cards)").fetchall()}
        for col in ("english_highlight", "flexible_grammar_span", "noun_ending_rule"):
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE v2_vocab_cards ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        synced = conn.execute("SELECT value FROM v2_content_meta WHERE key='seed_hash'").fetchone()
        if synced and synced["value"] == seed_hash:
            conn.commit()
            conn.close()
            return
        # A matching row count is not enough to skip sync: a previous release
        # shipped reviewed examples beside this older seed file, so existing
        # IDs could be present with stale text. The changed seed hash below
        # triggers an ID-based, content-only upsert; progress rows are separate.
        # Only built-in content is synchronized here. User-created music packs
        # are stored with pack_type=music_custom and must survive every update.
        # Do not delete rows during startup.  On Postgres, a cleanup query
        # over a large vocabulary table can wait on another browser session
        # and make Streamlit show a blank page with QueryCanceled.  Seed rows
        # below are upserted by id; user-created music packs and existing
        # progress remain safe, and obsolete rows are harmless until an
        # explicit maintenance action is added.
        # Existing seed packs and cards are insert-only at startup. Rewriting
        # content rows can block on another active Supabase session and cause
        # QueryCanceled before Streamlit renders. Existing user progress is
        # stored separately and remains untouched.
        is_postgres = namespace["is_postgres_connection"](conn)

        def insert_ignore_many(sqlite_sql, postgres_sql, rows):
            if not rows:
                return
            if is_postgres:
                # One batched INSERT per table avoids thousands of network
                # round-trips before Streamlit can render its first page.
                from psycopg2.extras import execute_values
                cursor = conn.raw.cursor()
                try:
                    execute_values(cursor, postgres_sql, rows, page_size=500)
                finally:
                    cursor.close()
                conn.last_used = __import__("time").monotonic()
            else:
                conn.executemany(sqlite_sql, rows)

        pack_rows = [
            (pack["id"], pack["title"], pack["level"], pack["topic"], pack["pack_type"], pack["description"],
             pack["source_label"], pack["source_url"], pack.get("artist", ""), pack.get("song", ""), pack.get("catalog_url", ""))
            for pack in data["packs"]
        ]
        insert_ignore_many(
            "INSERT OR IGNORE INTO v2_vocab_packs(id,title,level,topic,pack_type,description,source_label,source_url,artist,song,catalog_url) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            "INSERT INTO v2_vocab_packs(id,title,level,topic,pack_type,description,source_label,source_url,artist,song,catalog_url) VALUES %s ON CONFLICT DO NOTHING",
            pack_rows,
        )

        card_rows = [
            (card["id"], card["pack_id"], card["card_type"], card["target"], card["part_of_speech"], card["target_translation"],
             card["prompt"], card["source_sentence"], card["translation"], card["answer"], card["base_form"],
             card["answer_form"], card.get("explanation", ""), card["source_label"], card["source_url"],
             card.get("artist", ""), card.get("song", ""))
            for card in data["cards"]
        ]
        card_columns = ("id","pack_id","card_type","target","part_of_speech","target_translation","prompt",
                        "source_sentence","translation","answer","base_form","answer_form","explanation",
                        "source_label","source_url","artist","song")
        mutable_columns = card_columns[1:]
        sqlite_updates = ",".join(f"{column}=excluded.{column}" for column in mutable_columns)
        sqlite_changed = " OR ".join(f"v2_vocab_cards.{column} IS NOT excluded.{column}" for column in mutable_columns)
        postgres_updates = ",".join(f"{column}=EXCLUDED.{column}" for column in mutable_columns)
        postgres_changed = " OR ".join(f"v2_vocab_cards.{column} IS DISTINCT FROM EXCLUDED.{column}" for column in mutable_columns)
        sqlite_card_sql = (
            "INSERT INTO v2_vocab_cards(" + ",".join(card_columns) + ") VALUES(" + ",".join("?" for _ in card_columns) + ") "
            + "ON CONFLICT(id) DO UPDATE SET " + sqlite_updates + " WHERE " + sqlite_changed
        )
        postgres_card_sql = (
            "INSERT INTO v2_vocab_cards(" + ",".join(card_columns) + ") VALUES %s "
            + "ON CONFLICT(id) DO UPDATE SET " + postgres_updates + " WHERE " + postgres_changed
        )
        insert_ignore_many(sqlite_card_sql, postgres_card_sql, card_rows)
        progress_rows = [(card["id"],) for card in data["cards"]]
        insert_ignore_many(
            "INSERT OR IGNORE INTO v2_vocab_progress(card_id) VALUES(?)",
            "INSERT INTO v2_vocab_progress(card_id) VALUES %s ON CONFLICT DO NOTHING",
            progress_rows,
        )
        conn.execute("INSERT INTO v2_content_meta(key,value) VALUES('seed_hash',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (seed_hash,))
        conn.commit()
        conn.close()

    namespace["init_db"] = init_db_v2

    def set_mastery(kind, item_id, value):
        conn = namespace["db"]()
        now = datetime.now().isoformat(timespec="seconds")
        # One atomic write instead of INSERT + UPDATE for every click.
        conn.execute("""INSERT INTO manual_mastery(item_kind,item_id,mastered,updated_at)
            VALUES(?,?,?,?) ON CONFLICT(item_kind,item_id)
            DO UPDATE SET mastered=excluded.mastered,updated_at=excluded.updated_at""",
            (kind, str(item_id), int(value), now))
        conn.commit()
        conn.close()
        st.session_state.pop("_content_query_cache", None)

    def is_mastered(kind, item_id):
        row = v2_one("SELECT mastered FROM manual_mastery WHERE item_kind=? AND item_id=?", (kind, str(item_id)))
        return bool(row and row["mastered"])

    def _mastery_click(kind, item_id, legacy_id=None):
        """Persist the clicked value before the fragment renders again."""
        current = is_mastered(kind, item_id)
        if legacy_id and is_mastered(kind, legacy_id):
            current = True
        set_mastery(kind, item_id, not current)
        if legacy_id and is_mastered(kind, legacy_id):
            set_mastery(kind, legacy_id, False)
        # Display the committed result even if a read replica/cache is delayed.
        st.session_state[f"_mastery_value:{kind}:{item_id}"] = not current

    @st.fragment
    def mastery_button_fragment(kind, item_id, widget_key, legacy_id=None):
        """Only rerender this button; do not rerun the parent word list."""
        current = is_mastered(kind, item_id)
        if legacy_id and is_mastered(kind, legacy_id):
            current = True
        state_key = f"_mastery_value:{kind}:{item_id}"
        if state_key in st.session_state:
            current = st.session_state[state_key]
        st.button("Undo mastered" if current else "Mark mastered",
                  key=widget_key, use_container_width=True,
                  on_click=_mastery_click, args=(kind, item_id, legacy_id))

    def render_room_theme():
        chosen = namespace["setting"]("active_design", "design_lavender")
        colors = DESIGN_THEMES.get(chosen, DESIGN_THEMES["design_lavender"])
        c1, c2, c3, s1, s2 = colors
        st.markdown(f"""<style>
          html, body, [data-testid="stAppViewContainer"], [data-testid="stMain"] {{
            background:linear-gradient(135deg,{c1} 0%,{c2} 52%,{c3} 100%) !important;
          }}
          [data-testid="stSidebar"] {{background:linear-gradient(180deg,{s1} 0%,{s2} 100%) !important;}}
          .vocab-target {{color:#d45491;font-weight:850;background:rgba(255,222,239,.72);border-radius:6px;padding:0 .12em;}}
          .v2-pack-card {{border:1px solid #efd8e8;border-left:5px solid #efb8d6;border-radius:0 16px 16px 0;background:rgba(255,255,255,.84);padding:12px 16px;margin:10px 0;color:#514064;}}
          .v2-source-note {{color:#8a6f95;font-size:.88rem;text-align:center;margin:4px 0 14px;}}
        </style>""", unsafe_allow_html=True)

    namespace["render_room_theme"] = render_room_theme

    def page_anki_import():
        from anki_import import render as render_anki_import
        render_anki_import(st, namespace["db"])

    namespace["page_anki_import"] = page_anki_import

    def page_vocabulary_packs(title="Vocabulary Packs", pack_type_filter="topik"):
        st.title(title)
        if title == "Vocabulary Packs" and pack_type_filter == "topik":
            pack_choice = st.selectbox("Pack type", ["TOPIK vocabulary", "Themed vocabulary"], key="v2_pack_type")
            pack_type_filter = "topik" if pack_choice == "TOPIK vocabulary" else "theme"
        caption = "TOPIK vocabulary packs." if pack_type_filter == "topik" else "Themed vocabulary packs, separate from TOPIK vocabulary."
        st.caption(caption)
        packs = v2_rows("SELECT * FROM v2_vocab_packs WHERE pack_type=? ORDER BY level, topic, artist, title", (pack_type_filter,))
        levels = ["All levels"] + sorted({p["level"] for p in packs})
        selected_level = st.selectbox("Level", levels, key=f"v2_pack_level_{pack_type_filter}")
        topics = ["All topics"] + sorted({p["topic"] for p in packs if selected_level == "All levels" or p["level"] == selected_level})
        selected_topic = st.selectbox("Topic / artist", topics, key=f"v2_pack_topic_{pack_type_filter}")
        visible = [p for p in packs if (selected_level == "All levels" or p["level"] == selected_level)
                   and (selected_topic == "All topics" or p["topic"] == selected_topic)]
        pack_counts = {row["pack_id"]: row["n"] for row in v2_rows(
            "SELECT pack_id,COUNT(*) AS n FROM v2_vocab_cards GROUP BY pack_id")}
        mastered_packs = {row["item_id"] for row in v2_rows(
            "SELECT item_id FROM manual_mastery WHERE item_kind='vocab_pack' AND mastered=1")}
        import hashlib
        word_pack_id = st.session_state.get("v2_word_pack")
        for pack in visible:
            count = pack_counts.get(pack["id"], 0)
            mastered = pack["id"] in mastered_packs
            with st.container(border=True):
                left, action, words, review = st.columns([5, 1.35, 1.0, 1.4])
                with left:
                    st.markdown(f"### {pack['title']}")
                    st.caption(f"{pack['level']} · {pack['topic']} · {count} cards · {'Mastered' if mastered else 'In progress'}")
                    st.write(pack["description"])
                    st.markdown(f"[Vocabulary source ↗]({pack['source_url']})")
                with action:
                    mastery_button_fragment("vocab_pack", pack["id"], f"v2_master_{pack['id']}")
                with words:
                    is_open = word_pack_id == pack["id"]
                    if st.button("Hide words" if is_open else "Words", key=f"v2_words_{pack['id']}", use_container_width=True):
                        st.session_state["v2_word_pack"] = None if is_open else pack["id"]
                        st.rerun()
                with review:
                    if st.button("Review pack", key=f"v2_review_pack_{pack['id']}", type="primary", use_container_width=True):
                        open_vocabulary_pack_review(pack["id"], set_selector=True)
                        st.rerun()

                # Keep the expanded word list inside its own pack card, not at page bottom.
                def render_words_fragment_topik(active_pack_id, expanded):
                    if expanded:
                        st.markdown("#### Words")
                        word_rows = v2_rows("""SELECT target,part_of_speech,target_translation,base_form
                            FROM v2_vocab_cards WHERE pack_id=?
                            GROUP BY target,part_of_speech,target_translation,base_form
                            ORDER BY target,part_of_speech,target_translation,base_form""", (active_pack_id,))
                        mastered_words = {row["item_id"] for row in v2_rows(
                            "SELECT item_id FROM manual_mastery WHERE item_kind='vocab_word' AND mastered=1")}
                        page_size = 40
                        total_pages = max(1, (len(word_rows) + page_size - 1) // page_size)
                        current_page = st.number_input(
                            "Word page", min_value=1, max_value=total_pages, value=1,
                            step=1, key=f"v2_word_page_{active_pack_id}",
                        ) if total_pages > 1 else 1
                        st.caption(f"{len(word_rows)} words · Page {current_page} of {total_pages}")
                        start = (current_page - 1) * page_size
                        for index, word in enumerate(word_rows[start:start + page_size], start=start):
                            # Disambiguate homographs: identical Korean targets can have different meanings.
                            word_id = f"{active_pack_id}:{word['target']}:{word['part_of_speech']}:{word['target_translation']}:{word['base_form']}"
                            legacy_id = f"{active_pack_id}:{word['target']}"
                            mastered_word = word_id in mastered_words or legacy_id in mastered_words
                            unique_key = hashlib.sha256(f"{active_pack_id}:{index}:{word_id}".encode("utf-8")).hexdigest()[:20]
                            label_col, action_col = st.columns([5, 1.5])
                            with label_col:
                                st.markdown(f"**{word['target']}** · {word['target_translation']} · {word['base_form']}")
                            with action_col:
                                mastery_button_fragment("vocab_word", word_id,
                                                        f"v2_word_master_{unique_key}", legacy_id)
                render_words_fragment_topik(pack["id"], is_open)

    namespace["page_vocabulary_packs"] = page_vocabulary_packs

    def page_themed_packs():
        page_vocabulary_packs("Themed Packs", "theme")

    namespace["page_themed_packs"] = page_themed_packs

    def _music_payload(raw):
        """Validate one uploaded user music-pack JSON payload."""
        payload = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
        packs = payload.get("packs") if isinstance(payload, dict) else None
        cards = payload.get("cards") if isinstance(payload, dict) else None
        if packs is None and isinstance(payload, dict) and payload.get("pack"):
            packs, cards = [payload["pack"]], payload.get("cards", [])
        if not isinstance(packs, list) or not isinstance(cards, list) or not packs:
            raise ValueError("The file must contain 'packs' and 'cards' arrays (or one 'pack' and 'cards').")
        pack_ids = set()
        clean_packs = []
        for pack in packs:
            if not isinstance(pack, dict):
                raise ValueError("Each pack must be an object.")
            pack_id = str(pack.get("id", "")).strip()
            if not pack_id:
                raise ValueError("Every music pack needs a unique id.")
            pack_id = pack_id if pack_id.startswith("custom_music_") else f"custom_music_{pack_id}"
            if pack_id in pack_ids:
                raise ValueError(f"Duplicate pack id: {pack_id}")
            pack_ids.add(pack_id)
            clean_packs.append({
                "id": pack_id,
                "title": str(pack.get("title", "")).strip(),
                "level": str(pack.get("level", "Themed")).strip(),
                "topic": str(pack.get("topic", "Music")).strip(),
                "description": str(pack.get("description", "User-added music vocabulary")).strip(),
                "source_label": str(pack.get("source_label", "User-added music pack")).strip(),
                "source_url": str(pack.get("source_url", "")).strip(),
                "artist": str(pack.get("artist", "")).strip(),
                "song": str(pack.get("song", "")).strip(),
                "catalog_url": str(pack.get("catalog_url", "")).strip(),
            })
            if not clean_packs[-1]["title"]:
                raise ValueError(f"Pack {pack_id} needs a title.")
        clean_cards = []
        card_ids = set()
        for card in cards:
            if not isinstance(card, dict):
                raise ValueError("Each card must be an object.")
            card_id = str(card.get("id", "")).strip()
            pack_id = str(card.get("pack_id", "")).strip()
            required = ("target", "target_translation", "prompt", "translation", "answer", "base_form", "answer_form")
            if not card_id or not pack_id or any(not str(card.get(key, "")).strip() for key in required):
                raise ValueError(f"Card {card_id or '<missing id>'} is missing a required field.")
            pack_id = pack_id if pack_id.startswith("custom_music_") else f"custom_music_{pack_id}"
            if pack_id not in pack_ids:
                raise ValueError(f"Card {card_id} refers to unknown pack {pack_id}.")
            if card_id in card_ids:
                raise ValueError(f"Duplicate card id: {card_id}")
            card_ids.add(card_id)
            clean_cards.append({
                "id": card_id if card_id.startswith("custom_music_") else f"custom_music_{card_id}",
                "pack_id": pack_id,
                "card_type": str(card.get("card_type", "lyric")).strip(),
                "target": str(card["target"]).strip(),
                "part_of_speech": str(card.get("part_of_speech", "word")).strip(),
                "target_translation": str(card["target_translation"]).strip(),
                "prompt": str(card["prompt"]).strip(),
                "source_sentence": str(card.get("source_sentence", card["prompt"])).strip(),
                "translation": str(card["translation"]).strip(),
                "answer": str(card["answer"]).strip(),
                "base_form": str(card["base_form"]).strip(),
                "answer_form": str(card["answer_form"]).strip(),
                "explanation": str(card.get("explanation", "")).strip(),
                "source_label": str(card.get("source_label", "User-added music pack")).strip(),
                "source_url": str(card.get("source_url", "")).strip(),
                "artist": str(card.get("artist", "")).strip(),
                "song": str(card.get("song", "")).strip(),
            })
        if not clean_cards:
            raise ValueError("At least one card is required.")
        return clean_packs, clean_cards

    def import_music_payload(raw):
        packs, cards = _music_payload(raw)
        conn = namespace["db"]()
        try:
            for pack in packs:
                conn.execute("""INSERT INTO v2_vocab_packs
                    (id,title,level,topic,pack_type,description,source_label,source_url,artist,song,catalog_url)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET title=excluded.title,level=excluded.level,topic=excluded.topic,
                    pack_type='music_custom',description=excluded.description,source_label=excluded.source_label,
                    source_url=excluded.source_url,artist=excluded.artist,song=excluded.song,catalog_url=excluded.catalog_url""",
                    (pack["id"], pack["title"], pack["level"], pack["topic"], "music_custom", pack["description"],
                     pack["source_label"], pack["source_url"], pack["artist"], pack["song"], pack["catalog_url"]))
            for card in cards:
                conn.execute("""INSERT INTO v2_vocab_cards
                    (id,pack_id,card_type,target,part_of_speech,target_translation,prompt,source_sentence,translation,answer,
                     base_form,answer_form,explanation,source_label,source_url,artist,song)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET pack_id=excluded.pack_id,card_type=excluded.card_type,target=excluded.target,
                    part_of_speech=excluded.part_of_speech,target_translation=excluded.target_translation,prompt=excluded.prompt,
                    source_sentence=excluded.source_sentence,translation=excluded.translation,answer=excluded.answer,
                    base_form=excluded.base_form,answer_form=excluded.answer_form,explanation=excluded.explanation,
                    source_label=excluded.source_label,source_url=excluded.source_url,artist=excluded.artist,song=excluded.song""",
                    tuple(card[key] for key in ("id","pack_id","card_type","target","part_of_speech","target_translation","prompt",
                                                "source_sentence","translation","answer","base_form","answer_form","explanation",
                                                "source_label","source_url","artist","song")))
                conn.execute("INSERT OR IGNORE INTO v2_vocab_progress(card_id) VALUES(?)", (card["id"],))
            conn.commit()
        finally:
            conn.close()

    def open_vocabulary_pack_review(pack_id, set_selector=False):
        # Streamlit forbids modifying a widget key after its radio was rendered.
        # Button callbacks run before the next script pass, so navigation is safe.
        st.session_state["vocab_review_pack"] = pack_id
        if set_selector:
            st.session_state["v2_review_select"] = pack_id
        saved = v2_one("SELECT daily_limit FROM v2_vocab_daily_settings WHERE study_date=?",
                       (vocab_local_now().date().isoformat(),))
        new_cards = unintroduced_selected_cards(pack_id=pack_id, limit=int(saved["daily_limit"]) if saved else 20)
        if new_cards:
            begin_vocab_learning(new_cards, return_pack=pack_id)
            return
        start_vocab_queue(pack_id=pack_id, new_limit=int(saved["daily_limit"]) if saved else 20)
        st.session_state["nav"] = "Vocabulary Review"

    def add_song_word(song, word):
        """Enroll exactly two cards for one selected word; never reset progress."""
        pack_id = song["id"]
        lemma = word["lemma"]
        idx = word["line"]
        source = song["lines"][idx]["ko"]
        surface = word["surface"]
        if surface not in source:
            raise ValueError("Selected word is not present in its lyric line")
        prompt_lyric = source.replace(surface, "___", 1)
        example = word["example"]
        # The independent sentence uses a natural inflected form, not the dictionary form.
        independent_surface = next((token for token in re.findall(r"[가-힣]+", example)
            if token.startswith(lemma[:-1]) and len(lemma) > 2), None)
        if not independent_surface:
            # For nouns the example can have an attached particle.
            independent_surface = next((token for token in re.findall(r"[가-힣]+", example)
                if token.startswith(lemma)), None)
        if not independent_surface:
            independent_surface = re.findall(r"[가-힣]+", example)[0]
        independent_prompt = example.replace(independent_surface, "___", 1)
        conn = namespace["db"]()
        try:
            conn.execute("""INSERT OR IGNORE INTO v2_vocab_packs
                (id,title,level,topic,pack_type,description,source_label,source_url,artist,song,catalog_url)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(pack_id,song["title"],"Music","Songs","music_custom",
                "Vocabulary selected from your supplied lyrics","User-supplied lyrics","",song["artist"],song["title"],""))
            for kind,prompt,full,translation,answer in (
                ("lyric",prompt_lyric,source,song["lines"][idx].get("en") or word["gloss"],surface),
                ("independent",independent_prompt,example,word["example_en"],independent_surface)):
                cid = pack_id + ":" + hashlib.sha1((lemma+"|"+kind).encode()).hexdigest()[:16]
                conn.execute("""INSERT OR IGNORE INTO v2_vocab_cards
                    (id,pack_id,card_type,target,part_of_speech,target_translation,prompt,source_sentence,translation,
                    answer,base_form,answer_form,explanation,source_label,source_url,artist,song)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (cid,pack_id,kind,lemma,word["pos"],word["gloss"],prompt,full,translation,
                     answer,lemma,"form used in sentence","","User-supplied lyrics","",song["artist"],song["title"]))
                conn.execute("INSERT OR IGNORE INTO v2_vocab_progress(card_id) VALUES(?)",(cid,))
            conn.commit()
        finally:
            conn.close()

    def page_song_library():
        library_file = Path(__file__).with_name("music_lyrics_library.json")
        if not library_file.exists():
            return
        songs = json.loads(library_file.read_text(encoding="utf-8"))
        st.subheader("Song lyrics & vocabulary")
        st.caption("39 songs with line-by-line English translations. Select a word to inspect it and add two cards to the shared review.")
        requested_song = st.query_params.get("music_song")
        requested_word = st.query_params.get("music_word")
        if requested_song is not None and requested_word is not None:
            try:
                st.session_state["music_selected_word"] = (str(requested_song), int(requested_word))
                requested_artist = next((x["artist"] for x in songs if x["id"] == requested_song), None)
                if requested_artist and st.session_state.get("song_artist_filter") not in ("All artists", requested_artist):
                    st.session_state["song_artist_filter"] = requested_artist
            except (ValueError, TypeError):
                st.session_state["music_selected_word"] = None
        else:
            st.session_state["music_selected_word"] = None
        artist = st.selectbox("Artist", ["All artists"] + sorted({x["artist"] for x in songs}), key="song_artist_filter")
        visible_songs = [x for x in songs if artist == "All artists" or x["artist"] == artist]
        chosen = st.selectbox("Song", range(len(visible_songs)),
            format_func=lambda i: visible_songs[i]["artist"] + " · " + visible_songs[i]["title"],
            key="music_song_choice")
        if requested_song and any(x["id"] == requested_song for x in visible_songs):
            chosen = next(i for i,x in enumerate(visible_songs) if x["id"] == requested_song)
        for song in [visible_songs[chosen]]:
            with st.container(border=True):
                if not song["words"]:
                    st.info("This song needs additional manual vocabulary curation.")
                st.markdown("**Lyrics · select a highlighted word to see its meaning and add it to study**")
                # No separate dark vocabulary buttons: vocabulary is linked in the lyrics.
                selected_word = st.session_state.get("music_selected_word")
                for li, line in enumerate(song["lines"]):
                    matches = [(wi, w) for wi, w in enumerate(song["words"]) if w["line"] == li]
                    if matches:
                        # Build an inline text run with actual clickable words using HTML anchors.
                        # Query params preserve the song and identify the selected word.
                        from urllib.parse import quote
                        from html import escape as html_escape
                        raw = line["ko"]
                        hits = []
                        for wi, w in matches:
                            token = w.get("surface", "")
                            pos = raw.find(token)
                            if token and pos >= 0:
                                hits.append((pos, pos + len(token), wi, w))
                        hits.sort(key=lambda x: (x[0], -(x[1]-x[0])))
                        chunks = []; last = 0
                        for start, end, wi, w in hits:
                            if start < last: continue
                            chunks.append(html_escape(raw[last:start]))
                            link = "?music_song=" + quote(song["id"],safe="") + "&music_word=" + str(wi)
                            chunks.append('<a class="mochi-lyric-link" href="' + html_escape(link,quote=True) + '" title="' + html_escape(w["gloss"],quote=True) + '">' + html_escape(raw[start:end]) + '</a>')
                            last = end
                        chunks.append(html_escape(raw[last:]))
                        st.markdown('<div class="mochi-lyric-line">' + ''.join(chunks) + '</div>', unsafe_allow_html=True)
                    else:
                        st.markdown('<div class="mochi-lyric-line">' + html_escape(line["ko"]) + '</div>', unsafe_allow_html=True)
                    st.caption(line.get("en") or "Translation unavailable")
                    for wi, w in matches:
                        if selected_word == (song["id"], wi):
                            with st.container(border=True):
                                st.markdown(f"**{w['lemma']}** — {w['gloss']} ({w['pos']})")
                                st.write("Independent example:", w["example"])
                                st.caption(w["example_en"])
                                if st.button("Add to study · 2 cards",key=f"lyric_enroll_{song['id']}_{li}_{wi}"):
                                    add_song_word(song,w)
                                    st.success("Added to shared Vocabulary Review (or already enrolled).")
        st.caption("All enrolled music cards share the same SRS and Vocabulary Review as TOPIK and themed packs.")

    def page_music_packs():
        st.title("Music Packs")
        page_song_library()
        st.caption("Your own music vocabulary lives here, separately from TOPIK vocabulary.")
        template_path = Path(__file__).with_name("music_pack_template.json")
        if template_path.exists():
            st.download_button("Download music-pack template", template_path.read_bytes(), file_name="music_pack_template.json", mime="application/json", key="v2_music_template")
        uploaded = st.file_uploader("Add your music pack (.json)", type=["json"], key="v2_music_upload")
        if uploaded is not None and st.button("Import music pack", type="primary", key="v2_music_import"):
            try:
                import_music_payload(uploaded.getvalue())
                st.success("Music pack imported. It will not be removed by future app updates.")
                st.rerun()
            except Exception as exc:
                st.error(f"Could not import this pack: {exc}")
        packs = v2_rows("SELECT * FROM v2_vocab_packs WHERE pack_type IN ('music','music_custom') ORDER BY artist,title,level,topic")
        if not packs:
            st.info("No user music packs yet. Download the template, fill it in, and import it here.")
            return
        counts = {row["pack_id"]: row["n"] for row in v2_rows("SELECT pack_id,COUNT(*) AS n FROM v2_vocab_cards GROUP BY pack_id")}
        mastered = {row["item_id"] for row in v2_rows("SELECT item_id FROM manual_mastery WHERE item_kind='vocab_pack' AND mastered=1")}
        for pack in packs:
            with st.container(border=True):
                left, action, words, review = st.columns([5, 1.6, 1.2, 1.7])
                with left:
                    st.markdown(f"### {pack['title']}")
                    st.caption(f"{pack['artist'] or 'Music'} · {pack['level']} · {counts.get(pack['id'], 0)} cards · {'Mastered' if pack['id'] in mastered else 'In progress'}")
                    st.write(pack["description"])
                    if pack["source_url"]:
                        st.markdown(f"[Source ↗]({pack['source_url']})")
                with action:
                    done = pack["id"] in mastered
                    mastery_button_fragment("vocab_pack", pack["id"], f"v2_music_master_{pack['id']}")
                with words:
                    is_open = st.session_state.get("v2_music_words_pack") == pack["id"]
                    if st.button("Hide words" if is_open else "Words", key=f"v2_music_words_{pack['id']}", use_container_width=True):
                        st.session_state["v2_music_words_pack"] = None if is_open else pack["id"]
                        st.rerun()
                with review:
                    st.button("Review pack", key=f"v2_music_review_{pack['id']}", type="primary", use_container_width=True,
                              on_click=open_vocabulary_pack_review, args=(pack["id"],))
                def render_words_fragment_music(active_pack_id, expanded):
                    if expanded:
                        st.markdown("#### Words in this music pack")
                        music_words = v2_rows("""SELECT target,part_of_speech,target_translation,base_form,
                            COUNT(*) AS card_count FROM v2_vocab_cards WHERE pack_id=?
                            GROUP BY target,part_of_speech,target_translation,base_form
                            ORDER BY target,part_of_speech,target_translation,base_form""", (active_pack_id,))
                        mastered_words = {r["item_id"] for r in v2_rows(
                            "SELECT item_id FROM manual_mastery WHERE item_kind='vocab_word' AND mastered=1")}
                        import hashlib
                        for index, word in enumerate(music_words):
                            word_id = f"{active_pack_id}:{word['target']}:{word['part_of_speech']}:{word['target_translation']}:{word['base_form']}"
                            legacy_id = f"{active_pack_id}:{word['target']}"
                            done_word = word_id in mastered_words or legacy_id in mastered_words
                            label_col, master_col = st.columns([5, 1.5])
                            with label_col:
                                st.markdown(f"**{word['target']}** · {word['target_translation']} · {word['base_form']} ({word['part_of_speech']})")
                            with master_col:
                                word_key = hashlib.sha256(f"music:{active_pack_id}:{index}:{word_id}".encode()).hexdigest()[:20]
                                mastery_button_fragment("vocab_word", word_id,
                                                        f"v2_music_word_{word_key}", legacy_id)
                render_words_fragment_music(pack["id"], is_open)

    namespace["page_music_packs"] = page_music_packs

    def highlight_translation(translation, target, answer="", base_form="", part_of_speech=""):
        """Highlight the English cue that corresponds to the Korean answer.

        Prefer a complete gloss phrase, then its lexical head and known
        inflections/derivations. Do not highlight an arbitrary word inside a
        multiword gloss: that caused ``admission to hospital`` to mark
        ``hospital`` even though the Korean blank was ``입원시켰어요`` and the
        matching English word was ``admitted``. When no safe lexical match is
        present, show the full requested meaning as a separate highlighted cue.
        """
        raw = str(translation or "")
        target_text = str(target or "").strip()
        if not target_text:
            return escape(raw).replace("\n", "<br>")

        # The English gloss can contain several related parts of speech. Use
        # the Korean base/answer relationship to recognize an adverbial form;
        # a bare final 게/히 is insufficient because it also occurs in noun
        # phrases such as 어른에게. For example, 깔끔하다 → 깔끔하게 maps to
        # "neatly", not to "tidied" (정리하다) in the same sentence.
        answer_hangul = re.sub(r"[^가-힣]", "", str(answer or ""))
        base_hangul = re.sub(r"[^가-힣]", "", str(base_form or ""))
        pos_text = str(part_of_speech or "").casefold()
        source_parts = [re.sub(r"\s+", " ", p.strip(" \t\r\n.;:")) for p in
                        re.split(r"\s*(?:[,;/|]|\bor\b)\s*", target_text, flags=re.IGNORECASE)]
        base_stem = base_hangul[:-1] if base_hangul.endswith("다") else ""
        has_noncopular_verb_gloss = any(
            re.search(r"\bto\s+(?!be\b)[a-z]", part, flags=re.IGNORECASE)
            for part in source_parts
        )
        derived_adverb_form = bool(
            base_stem
            and answer_hangul in {base_stem + "게", base_stem + "히", base_stem + "이"}
            and not has_noncopular_verb_gloss
        )
        adverbial_answer = "adverb" in pos_text or derived_adverb_form

        irregular = {
            "am": "be", "is": "be", "are": "be", "was": "be", "were": "be", "been": "be", "being": "be",
            "has": "have", "had": "have", "having": "have", "does": "do", "did": "do", "done": "do",
            "went": "go", "gone": "go", "made": "make", "saw": "see", "seen": "see", "wrote": "write", "written": "write",
            "took": "take", "taken": "take", "gave": "give", "given": "give", "ate": "eat", "eaten": "eat",
            "felt": "feel", "found": "find", "thought": "think", "bought": "buy", "brought": "bring", "caught": "catch",
            "held": "hold", "kept": "keep", "left": "leave", "lost": "lose", "met": "meet", "paid": "pay",
            "said": "say", "told": "tell", "wore": "wear", "worn": "wear", "drove": "drive", "driven": "drive",
            "ran": "run", "sat": "sit", "stood": "stand", "won": "win", "chose": "choose", "chosen": "choose",
            "fell": "fall", "fallen": "fall", "grew": "grow", "grown": "grow", "knew": "know", "known": "know",
            "spoke": "speak", "spoken": "speak", "taught": "teach", "understood": "understand", "spent": "spend",
            "slept": "sleep", "built": "build", "sent": "send", "men": "man", "women": "woman", "people": "person",
        }
        derivations = {
            "admission": ("admit",), "hospitalization": ("hospitalize",),
            "examination": ("examine",), "explanation": ("explain",),
            "decision": ("decide",), "invitation": ("invite",),
            "preparation": ("prepare",), "description": ("describe",),
            "translation": ("translate",), "operation": ("operate",),
            "celebration": ("celebrate",), "reservation": ("reserve",),
            "application": ("apply",), "communication": ("communicate",),
            "education": ("educate",), "connection": ("connect",),
            "movement": ("move",), "agreement": ("agree",),
            "arrival": ("arrive",), "departure": ("depart",),
            "choice": ("choose",), "help": ("help",),
        }
        stop = {"a", "an", "the", "to", "be", "do", "does", "did", "of", "in", "on", "at", "for", "with", "and", "or", "someone", "somebody", "one's", "ones", "your",
                "i", "me", "my", "mine", "we", "us", "our", "ours", "you", "he", "him", "his", "she", "her", "hers", "they", "them", "their", "theirs",
                "it", "it's", "its", "this", "that", "these", "those", "there", "here", "is", "am", "are", "was", "were", "been", "being",
                "little", "though", "although", "just", "only", "very", "quite", "rather"}

        def word_forms(word):
            word = word.casefold().strip("-–—.,:;()[]{}\"'“”")
            if not word:
                return []
            bases = {word}
            if word in irregular:
                bases.add(irregular[word])
            if word.endswith("ies") and len(word) > 4:
                bases.add(word[:-3] + "y")
            if word.endswith("ied") and len(word) > 4:
                bases.add(word[:-3] + "y")
            if word.endswith("ing") and len(word) > 5:
                stem = word[:-3]
                bases.update((stem, stem + "e"))
                if len(stem) > 2 and stem[-1] == stem[-2]:
                    bases.add(stem[:-1])
            if word.endswith("ed") and len(word) > 4:
                stem = word[:-2]
                bases.update((stem, stem + "e"))
                if len(stem) > 2 and stem[-1] == stem[-2]:
                    bases.add(stem[:-1])
            if word.endswith("es") and len(word) > 4:
                bases.update((word[:-2], word[:-1]))
            elif word.endswith("s") and len(word) > 3:
                bases.add(word[:-1])

            forms = set(bases)
            for base in tuple(bases):
                if base in irregular.values():
                    forms.update(k for k, v in irregular.items() if v == base)
                if base.endswith("y") and len(base) > 2:
                    forms.update((base[:-1] + "ies", base[:-1] + "ied"))
                else:
                    forms.update((base + "s", base + "es", base + "ed", base + "ing"))
                    if base.endswith("e"):
                        forms.update((base[:-1] + "ed", base[:-1] + "ing"))
                    if (len(base) >= 3 and base[-1] not in "aeiouwxy" and base[-2] in "aeiou" and base[-3] not in "aeiou"):
                        forms.update((base + base[-1] + "ed", base + base[-1] + "ing"))
            return forms

        parts = [re.sub(r"\s+", " ", p.strip(" \t\r\n.;:")) for p in
                 re.split(r"\s*(?:[,;/|]|\bor\b)\s*", target_text, flags=re.IGNORECASE)]
        parts = [re.sub(r"^(?:(?:a|an|the|to|did|does|do)\s+)+", "", p, flags=re.IGNORECASE) for p in parts if p]

        def phrase_pattern(candidate):
            tokens = candidate.split()
            phrase = r"[\s-]+".join(re.escape(token) for token in tokens)
            return re.compile(r"(?<![\w'’])" + phrase + r"(?![\w'’])", re.IGNORECASE)

        if adverbial_answer:
            irregular_adverbs = {
                "good": "well", "bad": "badly", "fast": "fast", "hard": "hard",
                "late": "late", "early": "early", "straight": "straight",
                "easy": "easily", "happy": "happily", "angry": "angrily",
                "tidy": "tidily", "simple": "simply", "gentle": "gently",
                "possible": "possibly", "comfortable": "comfortably",
                "true": "truly", "whole": "wholly", "public": "publicly",
                "friendly": "in a friendly way", "many": "a lot", "much": "a lot",
            }
            flat_adverbs = {
                "already", "almost", "always", "commonly", "completely", "especially",
                "exactly", "fairly", "forever", "greatly", "gradually", "hardly",
                "honestly", "kindly", "merely", "naturally", "nearly", "often",
                "perfectly", "perhaps", "quickly", "quietly", "rather", "rarely",
                "recently", "safely", "seriously", "simply", "slowly", "softly",
                "sometimes", "still", "sufficiently", "thoroughly", "together",
                "usually", "very", "well", "widely", "yet",
            }

            def adverb_forms(word):
                word = word.casefold().strip("-–—.,:;()[]{}\"'“”")
                if not word:
                    return set()
                if word in irregular_adverbs:
                    return {irregular_adverbs[word]}
                if word in flat_adverbs or word.endswith("ly"):
                    return {word}
                if word.endswith("y") and len(word) > 2:
                    return {word[:-1] + "ily"}
                if word.endswith("le") and len(word) > 3:
                    return {word[:-2] + "ly"}
                if word.endswith("ic") and len(word) > 2:
                    return {word + "ally"}
                if word.endswith("e") and len(word) > 2:
                    return {word + "ly"}
                return {word + "ly"}

            adverb_candidates = []
            for source_part in source_parts:
                # Copular adjective glosses often stay adjectival in natural
                # English (e.g. 빨갛게 → "red" after "turn"). Keep that
                # surface available alongside the derived adverb.
                copular = re.match(r"^to\s+be\s+(.+)$", source_part, flags=re.IGNORECASE)
                if copular:
                    adverb_candidates.append(copular.group(1).strip())
                predicate = re.search(
                    r"\b(?:am|is|are|was|were|be|been|being)\s+([A-Za-z][A-Za-z'-]*)\b",
                    source_part, flags=re.IGNORECASE,
                )
                if predicate:
                    adverb_candidates.append(predicate.group(1))
                    adverb_candidates.extend(adverb_forms(predicate.group(1)))
                words = [w.strip("-–—.,:;()[]{}\"'“”").casefold()
                         for w in re.findall(r"[A-Za-z][A-Za-z'-]*", source_part)]
                if source_part.casefold().startswith(("with ", "in ", "by ", "for ", "like ", "very ")):
                    # Preserve multiword adverbial meanings before filtering
                    # function words such as with/in/by.
                    adverb_candidates.append(source_part.strip())
                words = [w for w in words if w not in stop]
                if len(words) == 1:
                    adverb_candidates.extend(adverb_forms(words[0]))
            adverb_matches = []
            for candidate in dict.fromkeys(adverb_candidates):
                found = phrase_pattern(candidate).search(raw)
                if found:
                    adverb_matches.append(found)
            if adverb_matches:
                match = max(adverb_matches, key=lambda m: (len(m.group(0)), -m.start()))
                return (escape(raw[:match.start()])
                        + f'<span class="vocab-target">{escape(match.group(0))}</span>'
                        + escape(raw[match.end():])).replace("\n", "<br>")

        # First match an entire gloss phrase, including ordinary inflections
        # on its final word. This is the least ambiguous cue.
        phrase_candidates = []
        for part in parts:
            words = part.split()
            if not words:
                continue
            final_forms = word_forms(words[-1])
            phrase_candidates.extend(" ".join(words[:-1] + [form]) for form in final_forms)
            # For verb glosses, inflect the verb at the start of the phrase as
            # well. This maps 반죽을 밀다 / “roll the dough” to “rolled the
            # dough”, rather than to the unrelated noun modifier “rolling” in
            # “rolling pin”.
            # The gloss itself may list a verbal phrase even when the card's
            # POS metadata is imperfect (e.g. 고생하다: "to suffer hardship;
            # have a hard time"). Inflect the phrase's leading verb so
            # "had a hard time" is highlighted as one learning cue, rather
            # than marking only "had" via the lexical-head fallback.
            if len(words) > 1:
                phrase_candidates.extend(
                    " ".join([form] + words[1:]) for form in word_forms(words[0])
                )
            # A Korean purpose answer in -(으)러 corresponds to the purpose
            # clause inside English such as “go to the salon to get a haircut”.
            # Remove the gloss's leading “go” so the cue highlights “get a
            # haircut”, not the separate “going” verb in the sentence.
            if answer_hangul.endswith("러"):
                purpose_phrase = re.sub(r"^go\s+(?:and\s+)?", "", part, flags=re.IGNORECASE).strip()
                if purpose_phrase and purpose_phrase != part:
                    phrase_candidates.append(purpose_phrase)
                    purpose_words = purpose_phrase.split()
                    if len(purpose_words) > 1 and "verb" in pos_text:
                        phrase_candidates.extend(
                            " ".join([form] + purpose_words[1:])
                            for form in word_forms(purpose_words[0])
                        )
        phrase_matches = []
        for candidate in phrase_candidates:
            match = phrase_pattern(candidate).search(raw)
            if match:
                phrase_matches.append(match)
        match = max(phrase_matches, key=lambda m: (len(m.group(0)), -m.start())) if phrase_matches else None

        # If the full gloss is paraphrased, match only the lexical head of
        # each sense and its known English forms. Never select a random tail
        # word such as “hospital” from “admission to hospital”.
        if not match:
            head_candidates = []
            for part in parts:
                words = [w.strip("-–—.,:;()[]{}\"'“”").casefold() for w in re.findall(r"[A-Za-z][A-Za-z'-]*", part)]
                head = next((w for w in words if w not in stop), "")
                if not head:
                    continue
                lexical_bases = {head}
                if head in irregular:
                    lexical_bases.add(irregular[head])
                lexical_bases.update(derivations.get(head, ()))
                for base in tuple(lexical_bases):
                    if base in derivations:
                        lexical_bases.update(derivations[base])
                    if base in irregular.values():
                        lexical_bases.update(k for k, v in irregular.items() if v == base)
                for base in lexical_bases:
                    head_candidates.extend(word_forms(base))
            head_matches = []
            for candidate in head_candidates:
                pattern = re.compile(r"(?<![\w'’])" + re.escape(candidate) + r"(?![\w'’])", re.IGNORECASE)
                found = pattern.search(raw)
                if found:
                    head_matches.append(found)
            match = max(head_matches, key=lambda m: (len(m.group(0)), -m.start())) if head_matches else None

        if match:
            marked = (escape(raw[:match.start()])
                      + f'<span class="vocab-target">{escape(match.group(0))}</span>'
                      + escape(raw[match.end():]))
            return marked.replace("\n", "<br>")

        # Keep the full cue visible when the sentence uses a genuine paraphrase;
        # avoid highlighting an unrelated component word as a false match.
        return (escape(raw).replace("\n", "<br>")
                + f'<br><span class="vocab-target vocab-target-cue">Meaning: {escape(target_text)}</span>')

    def current_vocab_card(card_id):
        cached = st.session_state.get("_vocab_review_card_cache", {}).get(str(card_id))
        if cached:
            return cached
        card = v2_one("""SELECT c.*,p.title AS pack_title,p.level,p.topic,p.catalog_url
            FROM v2_vocab_cards c JOIN v2_vocab_packs p ON p.id=c.pack_id WHERE c.id=?""", (card_id,))
        if card:
            st.session_state.setdefault("_vocab_review_card_cache", {})[str(card_id)] = dict(card)
        return card

    def vocab_translation_html(card):
        """Use manual word selections when present, otherwise the legacy cue."""
        selected = str(card.get("english_highlight") or "").strip()
        if selected:
            rendered = namespace["highlight_explicit_english"](card["translation"], selected)
        else:
            rendered = highlight_translation(
                card["translation"], card["target_translation"], card["answer"],
                card["base_form"], card["part_of_speech"]
            )
        return rendered.replace("\n", "<br>")

    # Use the module-level semantic matcher: lexical recognition belongs only
    # to vocab retry. Grammar retries are classified separately by the app's
    # speech-level and similar-construction checks.
    lexical_matcher = namespace.get("vocab_lexical_word_matches", globals()["vocab_lexical_word_matches"])

    def vocab_retry_answer_markup(user_answer, base_form, target="", correct_answer="", part_of_speech=""):
        return globals()["vocab_retry_answer_markup"](
            user_answer, base_form, target, correct_answer, part_of_speech
        )

    def vocab_grammar_peek(base_form, correct_answer):
        """Show the requested ending when the regular stem is visible, else the exact form."""
        base = re.sub(r"[^가-힣]", "", str(base_form or ""))
        answer = re.sub(r"[^가-힣]", "", str(correct_answer or ""))
        stem = base[:-1] if base.endswith("다") and len(base) > 1 else base
        if stem and answer.startswith(stem) and len(answer) > len(stem):
            return f"Add the ending <b>-{escape(answer[len(stem):])}</b> to <b>{escape(stem)}</b>: <b>{escape(correct_answer)}</b>."
        return f"Use this form in the sentence: <b>{escape(correct_answer)}</b>."

    def vocab_acceptable_answers(base_form, correct_answer):
        """Return exact and narrowly vetted equivalents of a noun + 하다 answer.

        Korean commonly allows both ``반말을 해요`` and ``반말해요`` for
        a 하다 compound. Accept only this productive object-particle variant
        when the card's dictionary form confirms the same noun + 하다 lexeme.
        """
        normalize = namespace["normalize"]
        expected = normalize(str(correct_answer or ""))
        answers = {expected.casefold(): expected}
        base = "".join(re.findall(r"[가-힣]", str(base_form or "")))
        if not base.endswith("하다") or len(base) <= 2:
            return tuple(answers.values())
        noun = base[:-2]
        last = ord(noun[-1]) - 0xAC00
        has_final = 0 <= last <= 11171 and last % 28 != 0
        particle = "을" if has_final else "를"
        noun_re = re.escape(noun)
        # Limit the transformation to a canonical 하다-conjugation after the
        # object noun. The suffix is copied exactly, preserving tense and speech level.
        match = re.fullmatch(noun_re + r"([을를])\s*((?:하|해|했|합).*)", expected)
        if match and match.group(1) == particle:
            compact = noun + match.group(2)
            answers[normalize(compact).casefold()] = compact
        else:
            match = re.fullmatch(noun_re + r"((?:하|해|했|합).*)", expected)
            if match:
                expanded = noun + particle + " " + match.group(1)
                answers[normalize(expanded).casefold()] = expanded
        return tuple(answers.values())

    def vocab_answer_is_correct(user_answer, base_form, correct_answer, flexible_span="", noun_rule=""):
        normalize = namespace["normalize"]
        entered = normalize(str(user_answer or "")).casefold()
        expected = normalize(str(correct_answer or ""))
        accepted = list(vocab_acceptable_answers(base_form, correct_answer))
        pair = [normalize(x) for x in re.split(r"[,;|/]", str(noun_rule or "")) if normalize(x)]
        if len(pair) == 2:
            for particle in pair:
                if expected.endswith(particle):
                    stem = expected[:-len(particle)]
                    # Enforce the Korean batchim-conditioned allomorph.
                    if stem and re.fullmatch(r"[가-힣]+", stem[-1]):
                        code = ord(stem[-1]) - 0xAC00
                        has_final = 0 <= code <= 11171 and code % 28 != 0
                        ending_set = set(pair)
                        valid = (("이", "가") if ending_set == {"이", "가"} else
                                 ("은", "는") if ending_set == {"은", "는"} else
                                 ("을", "를") if ending_set == {"을", "를"} else
                                 tuple(pair))
                        correct_particle = valid[0] if has_final else valid[1]
                        accepted.append(stem + correct_particle)
        return any(entered == normalize(answer).casefold()
                   for answer in accepted)

    def grade_vocab(card_id, input_key):
        conn = namespace["db"]()
        try:
            card = conn.execute("""SELECT c.*,p.title AS pack_title,p.level,p.topic,p.catalog_url,
                    v.level AS progress_level
                FROM v2_vocab_cards c
                JOIN v2_vocab_packs p ON p.id=c.pack_id
                LEFT JOIN v2_vocab_progress v ON v.card_id=c.id
                WHERE c.id=?""", (card_id,)).fetchone()
            if not card:
                return
            raw_user_answer = str(st.session_state.get(input_key, ""))
            user_answer = namespace["normalize"](raw_user_answer)
            if not user_answer:
                return
            nonce_key = f"v2_vocab_input_nonce_{card_id}"
            correct_answer = namespace["normalize"](card["answer"])
            correct = vocab_answer_is_correct(user_answer, card["base_form"], card["answer"], card.get("flexible_grammar_span", ""), card.get("noun_ending_rule", ""))
            part_of_speech = str(card["part_of_speech"] or "").casefold()
            card_type = str(card["card_type"] or "").casefold()
            if not correct:
                # Every card in the vocabulary review table gets the same
                # target-word check: correct lexeme + wrong grammar means a
                # free correction retry. It records a study day below, but
                # leaves SRS progress and mistakes unchanged.
                # The editor's marked grammar span is a targeted retry zone,
                # not an automatic correct answer. This lets the learner fix
                # that form before the card is graded.
                flexible_retry = namespace["matches_flexible_grammar_span"](
                    user_answer, card["answer"], card.get("flexible_grammar_span", ""), allow_empty=True
                )
                flexible_span = str(card.get("flexible_grammar_span", "") or "").strip()
                lexical_retry = vocab_lexical_input_word_matches(
                    user_answer, card["base_form"], card["target"], card["part_of_speech"]
                )
                grammar_retry = is_grammar_vocab_card(card) and grammar_target_word_matches(
                    user_answer, card["answer"]
                )
                free_grammar_retry = lexical_retry and (flexible_retry or not flexible_span)
                if free_grammar_retry or grammar_retry:
                    st.session_state["vocab_free_retry_card"] = str(card_id)
                    st.session_state["vocab_grammar_peek_card"] = None
                    # A correction try counts as studying for the calendar
                    # streak, but it does not change the SRS level or mistakes.
                    app_tz = namespace.get("APP_TIMEZONE")
                    retry_now = datetime.now(app_tz) if app_tz else datetime.now()
                    namespace["record_review_activity_in_connection"](
                        conn, retry_now.isoformat(timespec="seconds")
                    )
                    conn.commit()
                    return
            # Use a fresh widget key only after the learner finishes this
            # card. During a free grammar correction retry, keep the same key
            # so the attempted answer stays editable in the inline blank.
            st.session_state[nonce_key] = int(st.session_state.get(nonce_key, 0) or 0) + 1
            old_level = max(0, int(card["progress_level"] or 0))
            new_level = min(namespace["SRS_MAX_LEVEL"], old_level + 1) if correct else max(0, old_level - 1)
            # Use the same Budapest-local clock as the dashboard's streak day
            # and grammar review timestamps.
            app_tz = namespace.get("APP_TIMEZONE")
            now_dt = datetime.now(app_tz) if app_tz else datetime.now()
            interval = namespace["BUNPRO_INTERVALS"].get(old_level if correct else new_level)
            due = now_dt + interval if interval else now_dt.replace(year=2999)
            now = now_dt.isoformat(timespec="seconds")
            conn.execute("""UPDATE v2_vocab_progress SET level=?,next_review=?,last_review=?,
                reviews=reviews+1,mastered=? WHERE card_id=?""", (new_level, due.isoformat(timespec="seconds"), now, int(new_level >= namespace["SRS_MAX_LEVEL"]), card_id))
            # Vocabulary answers count toward the same study streak as grammar
            # reviews. The helper also records correction attempts without
            # changing the SRS level or mistakes.
            namespace["record_review_activity_in_connection"](conn, now)
            conn.commit()
            st.session_state.setdefault("_vocab_review_card_cache", {})[str(card_id)] = dict(card)
        finally:
            conn.close()
        st.session_state["vocab_result"] = {"card_id": card_id, "user_answer": raw_user_answer,
                                             "correct": correct, "correct_answer": card["answer"]}
        st.session_state.pop("vocab_free_retry_card", None)
        st.session_state.pop("vocab_grammar_peek_card", None)

    namespace["grade_vocab"] = grade_vocab

    def assign_vocab_study_day(conn, card_id):
        """Place each selected new word in the earliest day with room under its daily cap."""
        first_day = vocab_local_now().date()
        existing = conn.execute("SELECT study_date FROM v2_vocab_daily_selection WHERE card_id=? ORDER BY study_date LIMIT 1", (card_id,)).fetchone()
        if existing:
            return existing["study_date"]
        for offset in range(3660):
            day = (first_day + timedelta(days=offset)).isoformat()
            setting = conn.execute("SELECT daily_limit FROM v2_vocab_daily_settings WHERE study_date=?", (day,)).fetchone()
            cap = int(setting["daily_limit"]) if setting else 20
            count = conn.execute("SELECT COUNT(*) AS n FROM v2_vocab_daily_selection WHERE study_date=?", (day,)).fetchone()["n"]
            if int(count) < cap:
                conn.execute("INSERT INTO v2_vocab_daily_selection(study_date,card_id,created_at) VALUES(?,?,?)", (day,card_id,vocab_local_now().isoformat(timespec="seconds")))
                return day
        raise RuntimeError("Could not find an open study day for this vocabulary card.")

    def unintroduced_selected_cards(pack_id=None, limit=20):
        """Return selected new cards that the learner has not previewed yet."""
        today_key = vocab_local_now().date().isoformat()
        pack_clause = "" if not pack_id else " AND c.pack_id=?"
        params = (today_key,) + ((pack_id,) if pack_id else ()) + (max(1, min(20, int(limit))),)
        return [row["card_id"] for row in v2_rows("""SELECT d.card_id
            FROM v2_vocab_daily_selection d
            JOIN v2_vocab_progress v ON v.card_id=d.card_id
            JOIN v2_vocab_cards c ON c.id=d.card_id
            LEFT JOIN v2_vocab_introductions i ON i.card_id=d.card_id
            WHERE d.study_date<=? AND COALESCE(v.reviews,0)=0
              AND i.card_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_pack' AND m.item_id=c.pack_id AND m.mastered=1)
              AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_word' AND m.item_id=(c.pack_id || ':' || c.target) AND m.mastered=1)
            """ + pack_clause + " ORDER BY d.study_date,d.created_at,d.card_id LIMIT ?", params)]

    def begin_vocab_learning(card_ids, return_pack=None):
        ids = list(dict.fromkeys(str(card_id) for card_id in card_ids if card_id))
        if not ids:
            return False
        st.session_state["vocab_learning_ids"] = ids
        st.session_state["vocab_learning_index"] = 0
        st.session_state["vocab_learning_return_pack"] = return_pack
        st.session_state["nav"] = "Vocabulary Review"
        st.session_state.pop("vocab_queue_ids", None)
        st.session_state.pop("vocab_queue_index", None)
        st.session_state.pop("vocab_result", None)
        return True

    def finish_vocab_learning():
        ids = st.session_state.get("vocab_learning_ids", [])
        today_key = vocab_local_now().date().isoformat()
        conn = namespace["db"]()
        scheduled_today = scheduled_later = 0
        try:
            for card_id in ids:
                conn.execute(
                    "INSERT INTO v2_vocab_introductions(card_id,completed_at) VALUES(?,?) ON CONFLICT(card_id) DO NOTHING",
                    (card_id, vocab_local_now().isoformat(timespec="seconds")),
                )
                assigned_day = assign_vocab_study_day(conn, card_id)
                if assigned_day == today_key:
                    scheduled_today += 1
                else:
                    scheduled_later += 1
            conn.commit()
        finally:
            conn.close()
        return_pack = st.session_state.pop("vocab_learning_return_pack", None)
        st.session_state.pop("vocab_learning_ids", None)
        st.session_state.pop("vocab_learning_index", None)
        st.session_state["v2_vocab_study_flash"] = {
            "count": len(ids), "today": scheduled_today, "later": scheduled_later
        }
        if return_pack:
            saved = v2_one("SELECT daily_limit FROM v2_vocab_daily_settings WHERE study_date=?", (today_key,))
            start_vocab_queue(pack_id=return_pack, new_limit=int(saved["daily_limit"]) if saved else 20)

    def render_vocab_learning_session():
        ids = st.session_state.get("vocab_learning_ids", [])
        index = int(st.session_state.get("vocab_learning_index", 0))
        if not ids:
            return False
        if index >= len(ids):
            finish_vocab_learning()
            st.rerun()
        card = current_vocab_card(ids[index])
        if not card:
            st.session_state["vocab_learning_index"] = index + 1
            st.rerun()
        st.markdown('<div class="review-page-heading">📖 Learn the new words</div>', unsafe_allow_html=True)
        st.caption(f"Read the meaning and example before this card enters your SRS deck · {index + 1} of {len(ids)}")
        st.progress((index + 1) / len(ids))
        with st.container(border=True):
            st.markdown(f"## {escape(str(card['target']))}")
            st.markdown(f"**Meaning:** {escape(str(card['target_translation']))}")
            st.markdown(f"**Dictionary form:** {escape(str(card['base_form']))} · {escape(str(card['part_of_speech']))}")
            sentence = str(card.get("source_sentence") or card.get("prompt") or "")
            if "___" in sentence:
                sentence = sentence.replace("___", str(card.get("answer") or card["target"]), 1)
            st.markdown("**Example**")
            st.markdown(f"{sentence}")
            if card.get("translation"):
                st.caption(str(card["translation"]))
            if card.get("explanation"):
                st.markdown("**How the word is used**")
                st.write(card["explanation"])
        label = "I've studied this word →" if index + 1 < len(ids) else "I've studied this word; finish and add to deck"
        if st.button(label, key=f"v2_vocab_learned_{ids[index]}", type="primary", use_container_width=True):
            if index + 1 < len(ids):
                st.session_state["vocab_learning_index"] = index + 1
            else:
                st.session_state["vocab_learning_index"] = len(ids)
                finish_vocab_learning()
            st.rerun()
        return True

    namespace["begin_vocab_learning"] = begin_vocab_learning
    namespace["unintroduced_selected_cards"] = unintroduced_selected_cards

    def start_vocab_queue(pack_id="__all__", pack_type_filter=None, mode="mixed", new_limit=20):
        pending_intro = unintroduced_selected_cards(
            pack_id=None if pack_id in (None, "__all__") else pack_id,
            limit=new_limit,
        )
        if pending_intro:
            begin_vocab_learning(
                pending_intro,
                return_pack=None if pack_id in (None, "__all__") else pack_id,
            )
            return
        now_dt = vocab_local_now()
        now = now_dt.isoformat(timespec="seconds")
        day = now_dt.date().isoformat()
        # Query the full overdue backlog; missed days remain due until reviewed.
        new_limit = max(1, min(20, int(new_limit)))
        pack_clause = "" if pack_id in (None, "__all__") else " AND c.pack_id=?"
        type_clause = "" if not pack_type_filter else " AND EXISTS (SELECT 1 FROM v2_vocab_packs p WHERE p.id=c.pack_id AND p.pack_type=?)"
        filter_params = (() if pack_id in (None, "__all__") else (pack_id,)) + (() if not pack_type_filter else (pack_type_filter,))
        due = v2_rows("""SELECT c.id FROM v2_vocab_cards c JOIN v2_vocab_progress v ON v.card_id=c.id
            WHERE COALESCE(v.reviews,0)>0 AND v.next_review<=?
            AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_pack' AND m.item_id=c.pack_id AND m.mastered=1)
            AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_word' AND m.item_id=(c.pack_id || ':' || c.target) AND m.mastered=1)
            """ + pack_clause + type_clause + " ORDER BY v.next_review, c.id", (now,) + filter_params)
        selected = v2_rows("""SELECT c.id FROM v2_vocab_daily_selection d
            JOIN v2_vocab_cards c ON c.id=d.card_id JOIN v2_vocab_progress v ON v.card_id=c.id
            WHERE d.study_date<=? AND COALESCE(v.reviews,0)=0
            AND EXISTS (SELECT 1 FROM v2_vocab_introductions i WHERE i.card_id=c.id)
            AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_pack' AND m.item_id=c.pack_id AND m.mastered=1)
            AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_word' AND m.item_id=(c.pack_id || ':' || c.target) AND m.mastered=1)
            """ + pack_clause + type_clause + " ORDER BY d.study_date, c.id LIMIT ?", (day,) + filter_params + (new_limit,))
        ids = list(dict.fromkeys([r["id"] for r in due] + [r["id"] for r in selected]))
        random.shuffle(ids)
        st.session_state["vocab_queue_ids"] = ids
        st.session_state["vocab_queue_index"] = 0
        st.session_state["vocab_queue_pack"] = "__all__"
        st.session_state["vocab_queue_mode"] = "mixed"
        st.session_state["vocab_queue_version"] = 7
        st.session_state.pop("vocab_result", None)
        st.session_state.pop("vocab_free_retry_card", None)
        st.session_state.pop("vocab_free_retry_previous_answer", None)
        st.session_state.pop("vocab_grammar_peek_card", None)
        st.session_state["vocab_free_retry_used"] = []
        st.session_state["_vocab_review_card_cache"] = {}

    namespace["start_vocab_queue"] = start_vocab_queue

    def add_new_vocab_cards(count):
        """Introduce up to count unseen cards before scheduling them for SRS."""
        count = max(1, min(20, int(count)))
        today_key = vocab_local_now().date().isoformat()
        conn = namespace["db"]()
        try:
            conn.execute("INSERT INTO v2_vocab_daily_settings(study_date,daily_limit) VALUES(?,?) ON CONFLICT(study_date) DO UPDATE SET daily_limit=excluded.daily_limit", (today_key, count))
            candidates = conn.execute("""SELECT c.id FROM v2_vocab_cards c
                JOIN v2_vocab_progress v ON v.card_id=c.id
                WHERE COALESCE(v.reviews,0)=0
                  AND NOT EXISTS (SELECT 1 FROM v2_vocab_daily_selection d WHERE d.card_id=c.id)
                  AND NOT EXISTS (SELECT 1 FROM v2_vocab_introductions i WHERE i.card_id=c.id)
                  AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_pack' AND m.item_id=c.pack_id AND m.mastered=1)
                  AND NOT EXISTS (SELECT 1 FROM manual_mastery m WHERE m.item_kind='vocab_word'
                    AND (m.item_id=(c.pack_id || ':' || c.target)
                      OR m.item_id=(c.pack_id || ':' || c.target || ':' || c.part_of_speech || ':' || c.target_translation || ':' || c.base_form))
                    AND m.mastered=1)
                ORDER BY RANDOM() LIMIT ?""", (count,)).fetchall()
            conn.commit()
            candidate_ids = [candidate["id"] for candidate in candidates]
            if candidate_ids:
                begin_vocab_learning(candidate_ids)
            return {"added": len(candidate_ids), "today": 0, "later": 0}
        finally:
            conn.close()

    namespace["add_new_vocab_cards"] = add_new_vocab_cards

    def hide_manual_vocab_form():
        st.session_state["v2_manual_card_open"] = False

    def render_vocab_progress(current, total):
        total = max(0, int(total))
        current = max(0, min(int(current), total))
        ratio = 1.0 if total == 0 else current / total
        label = "No cards" if total == 0 else f"{current} / {total} cards"
        st.markdown(f'''<div class="review-progress vocab-progress">
            <div class="review-progress-title"><span>🌸 Vocabulary journey</span><span>{label}</span></div>
            <div class="review-progress-track"><div class="review-progress-fill" style="width:{ratio * 100:.2f}%"></div>
                <div class="progress-mascot" style="left:clamp(0px,calc({ratio * 100:.2f}% - 19px),calc(100% - 38px))">🍡</div></div>
        </div>''', unsafe_allow_html=True)

    def install_vocab_continue_enter():
        namespace["components"].html('''
        <script>
        (function() {
            const win = window.parent;
            if (win.__mochiVocabContinueHandler) {
                win.document.removeEventListener('keydown', win.__mochiVocabContinueHandler, true);
            }
            win.__mochiVocabContinueHandler = function(event) {
                if (event.key !== 'Enter' && event.key !== ' ') return;
                const button = Array.from(win.document.querySelectorAll('button')).find((item) =>
                    item.getClientRects().length && (item.innerText || item.textContent || '').trim().startsWith('Continue')
                );
                if (!button) return;
                event.preventDefault();
                event.stopImmediatePropagation();
                button.click();
            };
            win.document.addEventListener('keydown', win.__mochiVocabContinueHandler, true);
        })();
        </script>
        ''', height=1)

    def dismiss_vocab_review():
        st.session_state["nav"] = "Dashboard"
        st.session_state["nav_menu"] = "Dashboard"
        for key in ("vocab_queue_ids", "vocab_queue_index", "vocab_queue_mode", "vocab_queue_pack", "vocab_review_pack", "vocab_result", "vocab_free_retry_card", "vocab_free_retry_previous_answer", "vocab_grammar_peek_card", "vocab_free_retry_used"):
            st.session_state.pop(key, None)

    def close_vocab_review():
        dismiss_vocab_review()
        st.rerun(scope="app")

    def render_vocab_card_editor(card, card_id):
        """Render the same prefilled vocabulary editor on question and result screens."""
        card_key = str(card_id)
        state_key = f"v2_card_editor_open_{card_key}"
        _, edit_button_col = st.columns([8, 1])
        with edit_button_col:
            if st.button("✏️ Edit", key=f"v2_toggle_card_edit_{card_key}", help="Edit this card"):
                st.session_state[state_key] = not st.session_state.get(state_key, False)

        if st.session_state.pop("v2_vocab_card_saved_flash", None) == card_key:
            st.success("Changes applied. This card now uses your edits.")
        if not st.session_state.get(state_key, False):
            return

        expected_highlight = str(card.get("english_highlight") or card.get("target_translation") or "")
        expected_flexible = str(card.get("flexible_grammar_span") or "")
        if not expected_flexible:
            base, answer = str(card.get("base_form") or ""), str(card.get("answer") or "")
            common = 0
            while common < min(len(base), len(answer)) and base[common] == answer[common]:
                common += 1
            expected_flexible = answer[common:] or answer
        current_source = str(card.get("source_sentence") or str(card["prompt"]).replace("___", str(card["answer"]), 1))
        with st.container(border=True, key=f"v2_vocab_editor_panel_{card_key}"):
            st.markdown("#### Edit this card")
            st.caption("Fields are prefilled from this card. Changes are saved only when you press Apply changes.")
            with st.form(key=f"v2_vocab_edit_form_{card_key}", clear_on_submit=False):
                save_top = st.form_submit_button("✅ Применить изменения / Apply changes", key=f"v2_vocab_apply_top_{card_key}", type="primary", use_container_width=True)
                edit_source = st.text_area("Full Korean sentence", value=current_source, key=f"v2_vocab_source_{card_key}")
                edit_blank = st.text_input("Korean part to hide and ask for", value=str(card["answer"]), key=f"v2_vocab_blank_{card_key}", help="The exact selected phrase becomes the expected answer and is replaced by ___.")
                edit_translation = st.text_area("English sentence", value=str(card["translation"]), key=f"v2_vocab_translation_{card_key}")
                edit_highlight = st.text_input("English word(s) to highlight", value=expected_highlight, key=f"v2_vocab_highlight_{card_key}", help="Enter one or more English words. Each word will be highlighted wherever it appears, even when the words are not next to each other.")
                edit_flexible = st.text_input("Mark the grammar part that can be corrected for free", value=expected_flexible, key=f"v2_vocab_flexible_{card_key}", help="Mark the exact grammar substring in the expected answer. If the word and the rest are correct but this part is wrong, you can retry it without lowering SRS progress or the streak.")
                edit_noun_rule = st.text_input("Noun particle family (optional)", value=str(card.get("noun_ending_rule", "") or ""), key=f"v2_vocab_noun_rule_{card_key}", help="For 받침-based noun forms, enter a pair such as 이, 가; 은, 는; 을, 를; 과, 와; 아, 야. The app checks the noun stem and accepts only the particle that matches its final consonant. To make a wrong particle a free correction, mark the noun-plus-particle in the grammar field above.")
                save_bottom = st.form_submit_button("✅ Применить изменения / Apply changes", key=f"v2_vocab_apply_bottom_{card_key}", type="primary", use_container_width=True)

        if save_top or save_bottom:
            if not edit_blank.strip() or edit_source.count(edit_blank.strip()) != 1:
                st.error("The selected Korean part must appear exactly once in the full sentence.")
            elif edit_flexible.strip() and edit_blank.count(edit_flexible.strip()) != 1:
                st.error("The marked grammar part must appear once in the expected answer.")
            else:
                conn = namespace["db"]()
                try:
                    rebuilt_prompt = edit_source.replace(edit_blank.strip(), "___", 1)
                    conn.execute("UPDATE v2_vocab_cards SET prompt=?,source_sentence=?,translation=?,answer=?,english_highlight=?,flexible_grammar_span=?,noun_ending_rule=? WHERE id=?", (rebuilt_prompt.strip(), edit_source.strip(), edit_translation.strip(), edit_blank.strip(), edit_highlight.strip(), edit_flexible.strip(), edit_noun_rule.strip(), card_key))
                    conn.commit()
                finally:
                    conn.close()
                st.session_state.get("_vocab_review_card_cache", {}).pop(card_key, None)
                result = st.session_state.get("vocab_result")
                if result and str(result.get("card_id")) == card_key:
                    result["correct_answer"] = edit_blank.strip()
                st.session_state[state_key] = False
                st.session_state["v2_vocab_card_saved_flash"] = card_key
                # Keep the vocabulary review dialog mounted while refreshing
                # the just-edited result card. A full app rerun can close the
                # modal and lose the learner's place in the deck.
                if hasattr(st, "dialog") and st.session_state.get("nav") == "Vocabulary Review":
                    st.rerun(scope="fragment")
                else:
                    st.rerun()

    def render_vocab_review_session():
        st.markdown('<div class="review-page-heading">🌸 Vocabulary Review</div>', unsafe_allow_html=True)
        close_col, _ = st.columns([1, 8])
        if close_col.button("← Dashboard", key="v2_vocab_close_session"):
            close_vocab_review()
        queue = st.session_state.get("vocab_queue_ids", [])
        index = int(st.session_state.get("vocab_queue_index", 0))
        result = st.session_state.get("vocab_result")
        if result:
            render_vocab_progress(index + 1, len(queue))
            card = current_vocab_card(result["card_id"])
            if not card:
                st.session_state.pop("vocab_result", None)
                st.rerun(scope="fragment")
            render_vocab_card_editor(card, result["card_id"])
            if result["correct"]:
                answer_markup = f'<span class="answer-part-correct">{escape(str(result["user_answer"]))}</span>'
            else:
                if is_grammar_vocab_card(card):
                    answer_markup = grammar_target_retry_answer_markup(
                        result["user_answer"], result["correct_answer"]
                    )
                else:
                    answer_markup = vocab_retry_answer_markup(
                        result["user_answer"], card["base_form"], card["target"],
                        result["correct_answer"], card["part_of_speech"]
                    )
            answered = escape(str(card["prompt"])).replace("___", f'<span class="answer-result-value">{answer_markup}</span>', 1)
            st.markdown(f'<div class="review-question-paper"><div class="review-prompt">{answered}</div><div class="review-translation">{vocab_translation_html(card)}</div></div>', unsafe_allow_html=True)
            if not result["correct"]:
                st.markdown(
                    f'<div class="correct-answer-line">Correct answer: '
                    f'<b>{escape(str(result["correct_answer"]))}</b></div>',
                    unsafe_allow_html=True,
                )
            explanation = str(card.get("explanation", "") or "").strip()
            if explanation:
                with st.expander("Meaning and form"):
                    st.write(explanation)
            if st.button("Continue →", key="v2_vocab_continue", type="primary", use_container_width=True):
                st.session_state["vocab_queue_index"] = index + 1
                st.session_state.pop("vocab_result", None)
                st.rerun(scope="fragment")
            install_vocab_continue_enter()
            return
        if "vocab_queue_ids" not in st.session_state:
            st.info("Start the mixed deck when you are ready.")
            return
        if not queue or index >= len(queue):
            render_vocab_progress(len(queue), len(queue))
            st.markdown('<div class="review-result-chip is-correct">✨ Vocabulary review complete</div>', unsafe_allow_html=True)
            if st.button("← Dashboard", key="v2_vocab_done_dashboard", type="primary", use_container_width=True):
                close_vocab_review()
            return
        card_id = queue[index]
        card = current_vocab_card(card_id)
        if not card:
            st.session_state["vocab_queue_index"] = index + 1
            st.rerun()
        render_vocab_progress(index, len(queue))
        slot_id = f"v2_vocab_slot_{card_id}"
        marker_id = f"v2_vocab_marker_{card_id}"
        label = f"Answer for card {card_id}"
        input_nonce = int(st.session_state.get(f"v2_vocab_input_nonce_{card_id}", 0) or 0)
        key = f"v2_vocab_answer_{card_id}_{input_nonce}"
        translation = vocab_translation_html(card)
        retry_active = st.session_state.get("vocab_free_retry_card") == str(card_id)
        feedback = {"sizing_answer": str(card["answer"])}
        blank_content = ""
        retry_note = ""
        if retry_active:
            blank_content = '<span class="inline-answer-feedback"></span>'
            grammar_target_retry = is_grammar_vocab_card(card)
            all_lexical_forms = globals()["vocab_lexical_candidate_forms"](
                card["base_form"], card["target"], card["part_of_speech"]
            )
            expected_forms = [
                item for item in all_lexical_forms
                if _surface_match(card["answer"], item["form"]) is not None
            ]
            lexical_forms = list({item["form"]: item for item in (all_lexical_forms[:100] + expected_forms)}.values())
            feedback = {
                "correct_answer": str(card["answer"]),
                "sizing_answer": str(card["answer"]),
                "lexical_hint": str(card["base_form"]),
                "grammar_retry": True,
                "grammar_target_retry": grammar_target_retry,
                "lexical_forms": lexical_forms,
            }
            retry_note = ('<div class="review-retry-hint">The target word is correct. '
                          'Your previous answer remains in the blank; edit the grammar form there. '
                          'This retry does not count as an error.</div>')
        # Start with a compact ellipsis-sized slot. mount_inline_answer grows
        # it to the typed text and moves the rest of the sentence along.
        blank_em = 1.0
        korean = escape(str(card["prompt"])).replace(
            "___", f'<span class="inline-answer-slot" id="{slot_id}" data-blank-em="{blank_em}" style="width:{blank_em}em;min-width:{blank_em}em">{blank_content}</span>', 1
        )
        # Vocabulary cards already show the English target in the translation.
        # Do not render answer_form here: imported cards may store the exact Korean
        # answer in that field, which leaks the answer before the learner responds.
        render_vocab_card_editor(card, card_id)
        st.markdown(f'{retry_note}<div class="review-question-paper"><div class="review-prompt">{korean}</div><div class="review-translation">{translation}</div></div>', unsafe_allow_html=True)
        if retry_active:
            with st.expander("Show the correct grammar"):
                st.markdown(
                    f'<div class="correct-answer-line">{vocab_grammar_peek(card["base_form"], card["answer"])}</div>',
                    unsafe_allow_html=True,
                )
        st.markdown(f'<div class="v2-source-note">{escape(card["pack_title"])} · {escape(card["card_type"].title())} card</div>', unsafe_allow_html=True)
        with st.expander("Show the word in its base form"):
            st.write(card["base_form"])
        with st.form(key=f"v2_vocab_form_{card_id}", clear_on_submit=False):
            st.markdown(f'<span id="{marker_id}" class="answer-widget-marker"></span>', unsafe_allow_html=True)
            st.text_input(label, key=key, placeholder="...", label_visibility="collapsed")
            st.form_submit_button("Try again" if retry_active else "Check answer", on_click=grade_vocab, args=(card_id, key))
        namespace["mount_inline_answer"](slot_id, marker_id, label, feedback)
        namespace["focus_answer_field"]()



    def page_vocabulary_review(title="Vocabulary Review", pack_type_filter=None):
        if render_vocab_learning_session():
            return
        if st.session_state.get("vocab_queue_version") != 7:
            st.session_state.pop("vocab_queue_ids", None)
            st.session_state.pop("vocab_queue_index", None)
            st.session_state.pop("vocab_queue_pack", None)
            st.session_state.pop("vocab_queue_mode", None)
            st.session_state["vocab_queue_version"] = 7
        if "vocab_queue_ids" in st.session_state:
            render_vocab_review_session()
            return
        st.markdown(f'<div class="review-page-heading">🌸 {escape(title)}</div>', unsafe_allow_html=True)
        close_col, _ = st.columns([1, 8])
        if close_col.button("← Dashboard", key="v2_vocab_close_setup"):
            close_vocab_review()
        st.caption("The deck combines due reviews with your selected new words.")
        studied_flash = st.session_state.pop("v2_vocab_study_flash", None)
        if studied_flash:
            if studied_flash["later"]:
                st.success(f"You studied {studied_flash['count']} new words. {studied_flash['today']} are scheduled for today and {studied_flash['later']} for later days.")
            else:
                st.success(f"You studied {studied_flash['count']} new words. They are ready in your study queue for today.")
        today_key = vocab_local_now().date().isoformat()
        selected_today = v2_one("SELECT COUNT(*) AS n FROM v2_vocab_daily_selection WHERE study_date=?", (today_key,))["n"]
        selected_tomorrow = v2_one("SELECT COUNT(*) AS n FROM v2_vocab_daily_selection WHERE study_date=?", ((vocab_local_now().date()+timedelta(days=1)).isoformat(),))["n"]
        saved_limit = v2_one("SELECT daily_limit FROM v2_vocab_daily_settings WHERE study_date=?", (today_key,))
        today_limit = int(saved_limit["daily_limit"]) if saved_limit else 20
        st.caption(f"New words per day: {today_limit} · already scheduled: {selected_today} today, {selected_tomorrow} tomorrow. Change the count on the Dashboard.")
        if "v2_vocab_search_query" not in st.session_state:
            st.session_state["v2_vocab_search_query"] = st.session_state.get("v2_vocab_search", "")
        with st.form("v2_vocab_search_form", clear_on_submit=False):
            st.text_input("Find a word in your vocabulary", key="v2_vocab_search_input", placeholder="Type Korean or English")
            search_submitted = st.form_submit_button("Search")
        if search_submitted:
            st.session_state["v2_vocab_search_query"] = st.session_state.get("v2_vocab_search_input", "").strip()
        query = st.session_state.get("v2_vocab_search_query", "")
        if query.strip():
            st.caption("Search results from your vocabulary cards")
            matches = v2_rows("""SELECT c.id,c.target,c.target_translation,c.part_of_speech,p.title,v.reviews,d.study_date
                FROM v2_vocab_cards c JOIN v2_vocab_packs p ON p.id=c.pack_id
                JOIN v2_vocab_progress v ON v.card_id=c.id
                LEFT JOIN v2_vocab_daily_selection d ON d.card_id=c.id
                WHERE lower(c.target) LIKE lower(?) OR lower(c.target_translation) LIKE lower(?)
                ORDER BY CASE WHEN lower(c.target)=lower(?) THEN 0 WHEN lower(c.target_translation)=lower(?) THEN 1 ELSE 2 END, c.target LIMIT 100""", ("%"+query.strip()+"%", "%"+query.strip()+"%", query.strip(), query.strip()))
            if matches:
                st.caption("Choose the matching meaning/sense:")
                for m in matches:
                    cols = st.columns([5,1])
                    cols[0].write(f"**{m['target']}** — {m['target_translation']} · {m['part_of_speech']} · {m['title']}")
                    if m["study_date"]:
                        cols[1].caption("Scheduled " + m["study_date"])
                    elif int(m["reviews"] or 0)>0:
                        cols[1].caption("Already in SRS")
                    elif cols[1].button("Study", key="v2_add_existing_"+str(m["id"])):
                        begin_vocab_learning([m["id"]])
                        st.rerun()
            else:
                st.info("No matching vocabulary found. Create a new card below.")
        if not st.session_state.get("v2_manual_card_open", False):
            manual_label = "Create a new card manually" if query.strip() else "Add a word that is not in the database"
            if st.button(manual_label, key="v2_open_manual_vocab_form", use_container_width=True):
                st.session_state["v2_manual_card_open"] = True
                st.rerun()
        else:
            with st.container(key="v2_manual_vocab_card", border=True):
                title_col, close_col = st.columns([4,1])
                with title_col:
                    st.markdown("#### Create a vocabulary card")
                    st.caption("Changed your mind? Close this form; nothing will be saved.")
                with close_col:
                    st.button("Hide form", key="v2_hide_manual_vocab_form", on_click=hide_manual_vocab_form, use_container_width=True)
                with st.form("v2_manual_vocab_form"):
                    target=st.text_input("Korean word or expression", value=query.strip())
                    meaning=st.text_input("Meaning")
                    pos=st.text_input("Part of speech (optional)", value="word")
                    prompt=st.text_input("Korean example with exactly one ___ blank")
                    answer=st.text_input("Answer to fill the blank")
                    translation=st.text_input("English translation of the example")
                    submitted=st.form_submit_button("Create card and study the word")
                if submitted:
                    if not all(x.strip() for x in (target,meaning,prompt,answer,translation)) or prompt.count("___")!=1:
                        st.error("Complete the required fields and use exactly one ___ in the Korean example.")
                    else:
                        conn=namespace["db"]()
                        try:
                            conn.execute("INSERT OR IGNORE INTO v2_vocab_packs(id,title,level,topic,pack_type,description,source_label,source_url) VALUES(?,?,?,?,?,?,?,?)",("user_manual","My vocabulary","Custom","User added","manual","Vocabulary you add yourself","User-created card",""))
                            cid="manual_"+hashlib.sha256((target.strip()+"|"+meaning.strip()+"|"+uuid.uuid4().hex).encode()).hexdigest()[:20]
                            conn.execute("""INSERT INTO v2_vocab_cards(id,pack_id,card_type,target,part_of_speech,target_translation,prompt,source_sentence,translation,answer,base_form,answer_form,explanation,source_label,source_url)
                                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(cid,"user_manual","manual",target.strip(),pos.strip() or "word",meaning.strip(),prompt.strip(),prompt.replace("___",answer.strip(),1),translation.strip(),answer.strip(),target.strip(),"As used in the example","User-created vocabulary card","User-created card",""))
                            conn.execute("INSERT INTO v2_vocab_progress(card_id) VALUES(?)",(cid,))
                            conn.commit()
                        finally: conn.close()
                        st.session_state["v2_manual_card_open"] = False
                        begin_vocab_learning([cid])
                        st.rerun()
        added_flash=st.session_state.pop("v2_vocab_added_flash",None)
        if added_flash:
            st.caption("Added to today’s study queue." if added_flash==today_key else f"Added to your study queue for {added_flash}.")
        if st.button("Start today’s mixed vocabulary deck", key="v2_start_vocab_mixed", type="primary", use_container_width=True):
            start_vocab_queue(new_limit=today_limit)
            st.rerun()

    namespace["page_vocabulary_review"] = page_vocabulary_review

    if hasattr(st, "dialog"):
        try:
            _vocabulary_dialog_decorator = st.dialog(
                "🌸 Vocabulary Review", width="large", on_dismiss=dismiss_vocab_review
            )
        except TypeError:
            # Older Streamlit builds lack on_dismiss; the explicit Dashboard
            # buttons inside the review window continue to work there.
            _vocabulary_dialog_decorator = st.dialog("🌸 Vocabulary Review", width="large")

        @_vocabulary_dialog_decorator
        def vocabulary_review_dialog():
            page_vocabulary_review()
    else:
        vocabulary_review_dialog = None

    def render_vocabulary_review_dialog():
        if vocabulary_review_dialog is not None:
            vocabulary_review_dialog()
        else:
            page_vocabulary_review()

    namespace["render_vocabulary_review_dialog"] = render_vocabulary_review_dialog



    def go_vocab_review():
        today_key = vocab_local_now().date().isoformat()
        saved = v2_one("SELECT daily_limit FROM v2_vocab_daily_settings WHERE study_date=?", (today_key,))
        new_cards = unintroduced_selected_cards(limit=int(saved["daily_limit"]) if saved else 20)
        if new_cards:
            begin_vocab_learning(new_cards)
            st.session_state.pop("vocab_review_pack", None)
            return
        start_vocab_queue(new_limit=int(saved["daily_limit"]) if saved else 20)
        st.session_state.pop("vocab_review_pack", None)
        st.session_state["nav"] = "Vocabulary Review"

    def go_vocab_add():
        st.session_state["nav"] = "Vocabulary Review"
        st.session_state.pop("vocab_queue_ids", None)
        st.session_state.pop("vocab_queue_index", None)
        st.session_state.pop("vocab_queue_mode", None)

    namespace["go_vocab_review"] = go_vocab_review
    namespace["go_vocab_add"] = go_vocab_add

    def page_lessons_v2():
        st.title("Lessons")
        st.caption("Browse grammar lessons by HTSK unit. Manual mastery badges do not alter SRS scheduling.")
        start = int(namespace["setting"]("start_unit", "2"))
        lessons = namespace["rows"]("SELECT * FROM lessons ORDER BY unit,lesson_number")
        grouped = {}
        for lesson in lessons:
            grouped.setdefault(int(lesson["unit"]), []).append(lesson)

        selected_unit = st.session_state.get("v2_lessons_selected_unit")
        if selected_unit is None or int(selected_unit) not in grouped:
            st.session_state["v2_lessons_selected_unit"] = None
            st.markdown("### Choose a unit")
            units = sorted(grouped)
            for offset in range(0, len(units), 2):
                columns = st.columns(2)
                for column, unit in zip(columns, units[offset:offset + 2]):
                    title, lesson_range, status = namespace["UNIT_INFO"].get(unit, ("HTSK Korean", "", "locked"))
                    unit_lessons = grouped[unit]
                    badge = {"completed": "✅ Completed", "current": "🌸 Current unit", "locked": "📘 Unit"}.get(status, "📘 Unit")
                    with column:
                        with st.container(border=True):
                            st.markdown(f"### Unit {unit}: {title}")
                            st.caption(f"{lesson_range} · {len(unit_lessons)} lessons · {badge}")
                            if unit < start:
                                st.caption("Completed before your starting point; lessons remain available to study manually.")
                            if st.button("Open unit", key=f"v2_open_lesson_unit_{unit}", use_container_width=True):
                                st.session_state["v2_lessons_selected_unit"] = unit
                                st.rerun()
            return

        selected_unit = int(selected_unit)
        if st.button("← All units", key="v2_back_to_lesson_units"):
            st.session_state["v2_lessons_selected_unit"] = None
            st.rerun()
        title, lesson_range, status = namespace["UNIT_INFO"].get(selected_unit, ("HTSK Korean", "", "locked"))
        st.subheader(f"Unit {selected_unit}: {title}")
        st.caption(f"{lesson_range} · {len(grouped[selected_unit])} lessons")

        lesson_ids = [int(lesson["id"]) for lesson in grouped[selected_unit]]
        lesson_numbers = [int(lesson["lesson_number"]) for lesson in grouped[selected_unit]]
        stats = namespace["rows"]("""SELECT cards.lesson_id,
            SUM(CASE WHEN reviews.retired=0 THEN 1 ELSE 0 END) AS cards,
            SUM(CASE WHEN reviews.active=1 AND reviews.retired=0 THEN 1 ELSE 0 END) AS active
            FROM cards JOIN reviews ON reviews.card_id=cards.id
            WHERE cards.lesson_id IN (""" + ",".join("?" for _ in lesson_ids) + ") GROUP BY cards.lesson_id", tuple(lesson_ids)) if lesson_ids else []
        by_stats = {row["lesson_id"]: row for row in stats}
        placeholders = ",".join("?" for _ in lesson_numbers)
        mastered_lesson_nums = {int(row["item_id"]) for row in v2_rows(
            f"SELECT item_id FROM manual_mastery WHERE item_kind='grammar_lesson' AND mastered=1 AND item_id IN ({placeholders})",
            tuple(str(number) for number in lesson_numbers),
        )} if lesson_numbers else set()

        requests = []
        for lesson in grouped[selected_unit]:
            lesson_id = int(lesson["id"])
            lesson_num = int(lesson["lesson_number"])
            row_stats = by_stats.get(lesson_id, {})
            active = row_stats.get("active", 0) or 0
            count = row_stats.get("cards", 0) or 0
            mastered = lesson_num in mastered_lesson_nums
            guide = namespace["lesson_guide"](lesson)
            with st.container(border=True):
                info, master_col, study_col = st.columns([5, 1.6, 1.1])
                with info:
                    st.markdown(f"**Lesson {lesson_num}: {lesson['title']}**")
                    st.caption(f"{lesson['pattern']} · {active}/{count} cards active")
                    st.markdown(f"[Open the HTSK lesson ↗]({guide['source_url']})")
                    if not guide.get("available"):
                        st.caption("HTSK has not published this lesson yet.")
                with master_col:
                    if st.button("✓ Mastered" if mastered else "Mark mastered", key=f"v2_grammar_master_{lesson_num}", use_container_width=True):
                        set_mastery("grammar_lesson", lesson_num, not mastered)
                        st.rerun()
                with study_col:
                    if guide.get("available") and st.button("Study", key=f"v2_study_{lesson_id}", use_container_width=True):
                        requests.append((lesson_id, False))
        for request in requests:
            namespace["render_lesson_dialog"](*request)

    namespace["page_lessons"] = page_lessons_v2

    def page_progress_v2():
        st.title("Progress")
        grammar_tab, vocab_tab = st.tabs(["📖 Grammar", "🌸 Vocabulary"])
        with grammar_tab:
            grammar_count = v2_one("SELECT COUNT(*) AS n FROM manual_mastery WHERE item_kind='grammar_lesson' AND mastered=1")["n"]
            st.metric("Grammar lessons mastered", grammar_count)
            original_page_progress()
        with vocab_tab:
            counts = v2_one("""SELECT
                (SELECT COUNT(*) FROM manual_mastery WHERE item_kind='vocab_pack' AND mastered=1) AS vocab_count,
                (SELECT COUNT(*) FROM manual_mastery WHERE item_kind='vocab_word' AND mastered=1) AS word_count,
                (SELECT COUNT(*) FROM manual_mastery m JOIN v2_vocab_packs p ON p.id=m.item_id
                    WHERE m.item_kind='vocab_pack' AND m.mastered=1 AND p.pack_type='topik') AS topik_count,
                (SELECT COUNT(*) FROM manual_mastery m JOIN v2_vocab_packs p ON p.id=m.item_id
                    WHERE m.item_kind='vocab_pack' AND m.mastered=1 AND p.pack_type='music') AS music_count""")
            cols = st.columns(4)
            cols[0].metric("Vocabulary packs mastered", counts["vocab_count"])
            cols[1].metric("TOPIK packs mastered", counts["topik_count"])
            cols[2].metric("Music packs mastered", counts["music_count"])
            cols[3].metric("Words mastered", counts["word_count"])
            st.subheader("Vocabulary achievements")
            for earned, title, requirement in [
                (counts["topik_count"] >= 1, "📚 Topic collector", "Master one TOPIK pack."),
                (counts["music_count"] >= 1, "🎧 First encore", "Master one song pack."),
                (counts["music_count"] >= 10, "🎼 Set-list star", "Master ten music packs."),
                (counts["vocab_count"] >= 20, "🍡 Word garden", "Master twenty vocabulary packs."),
                (counts["word_count"] >= 25, "🌼 Word by word", "Master twenty-five vocabulary items."),
            ]:
                st.markdown(f"{'🏅' if earned else '🔒'} **{title}** — {requirement}")

    namespace["page_progress"] = page_progress_v2

    # Add real theme and shop styling before each page is rendered.
    namespace["_render_room_theme_v2"] = render_room_theme

