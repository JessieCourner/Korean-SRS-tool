# Grammar review corrections and Korean content audit

## Changes in this build

- Re-derived the stored answer-form cue for all 1,017 cards from the expected Korean answer and the position of the blank. Internal connective/embedded answers are identified as not determining the sentence-final speech level. Explicit literary/official forms and embedded prediction/assumption forms have specific labels.
- Added grammar-specific hint cues across common Korean patterns. When no short meaning phrase can be highlighted safely, the first hint now displays the full translation; the next step displays the card's grammar explanation. The learner no longer reaches a blank hint state.
- Expanded the curated similar-grammar comparison set to 35 pattern rules, including permission vs concession, reason clauses, inference, ability, simultaneous/action-state forms, sequential vs “only after” clauses, and accumulated information vs neutral coordination. The card editor still supports adding card-specific distinctions.
- Reworked context-free prompts so no review item now consists of a bare `___`. The changes focus the answer on the target word or ending and keep a meaningful Korean sentence context.
- Added card-specific explanations and comparison notes to all five cards in lessons 185 and 197. Lesson 185 now explicitly teaches the additive construction `~ㄴ/은/는데다가`; lesson 197 explains its past-notice and opportunity/alternative uses as two separate patterns, consistent with the HTSK source lessons.
- Added database sync support for seeded related-pattern and contrast fields. The migration is additive, and existing progress rows and user-authored contrast notes are preserved.

## Dataset checks

The package contains 209 lesson records and 1,017 cards. Thirteen lesson numbers are vocabulary/lexical-focused rather than grammar lessons (67 cards); six advanced lessons, 203–208, remain marked `not_published`.

Read-only validation of all cards confirmed:

- exactly one answer blank and a non-empty answer on every card;
- every answer reconstructs the saved Korean sentence;
- no duplicate source sentence within a lesson;
- no blank-only prompt remains;
- every card has an explanation and answer-form cue.

The app compiles. The changed card-sync SQL was exercised against an isolated in-memory SQLite schema. No live database was opened or changed.

## Limits of this audit

The corrections address the specific systemic issues and examples identified in the prior audit. Structural checks cover every record, but this is **not a full expert line edit of all 1,017 Korean answers, translations, and explanations**. A plausible sentence can still be a poor example, an imprecise translation, or an ambiguous test of the intended grammar. The six unpublished lessons should remain provisional until their source content is verified.

The short English cue highlighter has a reliable cue for a subset of cards; where no phrase is matched, the app shows the full translation as the first hint. Similar-grammar comparisons are curated, not exhaustive. Exact alternate answer forms are accepted only when explicitly saved for a card, so the app does not silently accept unreviewed synonyms.

## Source checks for revised advanced lessons

- HTSK Lesson 177 describes `~(으)오` and `~(으)오니` as archaic/literary and used in formal signs, notices, and writing: https://www.howtostudykorean.com/unit-8/lessons-176-183/lesson-177/
- HTSK Lesson 185 explicitly teaches `~ㄴ/은/는데다가` as accumulating information and adding weight to the following clause: https://www.howtostudykorean.com/unit-8/lessons-184-191/lesson-185/
- HTSK Lesson 197 explicitly divides `바` into past-notice reference and opportunity/undesirable-alternative uses: https://www.howtostudykorean.com/unit-8/lessons-192-200/lesson-197/

## Remaining differences from Bunpro

- Grammar review uses typed fill-in answers; there is no separate reading/self-grade mode or review-type settings.
- Incorrect answers lower the app's SRS level and become due later. This build does not add Bunpro's configurable Ghost/Wrap-Up round.
- Similar-grammar comparison covers curated pairs, not every possible confusion in the Korean grammar catalogue.


## Startup validation correction (2026-12-07)

The launch error came from an adapted Lesson 3 card: its displayed prompt used `한국 음식`, while the provenance field still contained the older wording `한국의 음식`. The card now uses the distinct sentence `한국 음식은 맛있어요.` and stores that as `source_sentence`; the original HTSK wording remains in `source_original_sentence`. This preserves the source trail, avoids duplicating another card, and allows startup validation to verify the exercise shown to the learner.


## Translation display update (2026-12-07)

The full English translation is now rendered directly below every grammar review sentence at all times. The review hint button only shows or hides the grammar explanation; it no longer hides or cycles away the translation. This preserves the previously added centered-note layout and grammar-card corrections.
