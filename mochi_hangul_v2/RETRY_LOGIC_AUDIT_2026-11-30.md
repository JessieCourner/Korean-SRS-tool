# Retry logic audit — 30 November 2026

## Rules checked

- **Grammar review:** a free, unlimited correction is available only for a recognized speech-level mismatch on the same stem or a construction listed in the curated similar-grammar table. A shared word beginning by itself no longer creates a retry. A retry returns before SRS grading.
- **Vocabulary review:** a free, unlimited correction is available only when the same target lexeme is found in both the learner's answer and the card answer. The matcher accounts for common conjugations, irregular stems, vowel contractions, modifiers, particles, and split phrase forms. It rejects short initial-syllable coincidences and requires the predicate on multiword verb-phrase cards. A retry returns before SRS grading; the entered text stays in the field, and the correct grammar can be revealed on demand.
- Vocabulary and grammar retry rules are separate. Grammar targets in the vocabulary data are not treated as lexical vocabulary retries.

## Full data scan

- Vocabulary cards scanned: **6,366**.
- Grammar cards scanned: **1,017**.
- Total cards scanned: **7,383**.
- Distinct grammar patterns found: **208**.
- Vocabulary answers with a confidently recognized Hangul target form: **6,355 / 6,366**.
- The other **11** were not force-matched:
  - 2 non-inflecting text abbreviations: `ㅋㅋㅋ`, `ㄱㅅ`.
  - 3 cards whose target is grammar (`N이나`, `-아/어도`, `때보다도`); these are routed away from lexical retry.
  - 6 examples where the answer uses a distinct word or a context-dependent semantic substitute: `topik2_full_0322` (`벌어지다` / `커졌어요`), `topik4_full_0730` (`기사` / `기술자가`), `topik5_full_0012` (`체하다` / `아픈 척하려고`), `topik5_full_0072` (`유산` / `재산을`), `topik5_full_0907` (`국기` / `태극기`), and `anki_1770318544435` (`끝까지` / `마지막까지`).

The similar-grammar table is curated: its entries occur in 14 of the 208 distinct pattern strings. The rest do not trigger free correction based on superficial word overlap; they are graded normally unless the answer differs only in speech level.

## Checks run

- Full scan of every vocabulary answer using the actual lexical matcher.
- Positive morphology cases: `흐린`/`흐려서`, `배우면`/`배우고`, common past and irregular forms, and noun particles.
- Negative cases: unrelated words sharing an initial syllable and wrong words on phrase cards.
- Grammar helper checks: polite/formal alternations are recognized on the same stem; wrong stems and ordinary word errors do not get free correction; a listed similar construction does.
- Python syntax compilation passed for both modified application modules.
- The live Supabase database was not accessed or changed.
