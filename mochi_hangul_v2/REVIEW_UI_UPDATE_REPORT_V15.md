# Mochi Hangul review interface update

## Changes

- Vocabulary Review opens in the same large in-app dialog as grammar Review.
- After grading, the card shows its sentence, translation, one result message, and one Continue action. The vocabulary progress bar remains visible on the result screen.
- Enter activates Continue in both review flows; the keyboard handler stops the same keypress from triggering a second action.
- Grammar cards allow one unpenalized correction when the lexical word matches but its grammar form is wrong. Vocabulary cards retain the same one-time grammar-form retry.
- Vocabulary progress uses the pink, lilac, and aqua gradient with a moving mochi marker.
- Dropdown menus and notification panels receive high-contrast light colors, including Streamlit portal-rendered menus.
- English target highlighting now checks complete gloss phrases, lexical heads, common inflections, and curated derivations. It no longer highlights an arbitrary component of a multiword gloss. If no safe match occurs in the sentence, the full card meaning is highlighted below it.

## Highlight audit

All 6,366 rows in both the reviewed vocabulary table and reviewed JSON produced one visible target cue. In the reviewed examples, 4,889 cues matched a word or phrase in the sentence; 1,477 show the full card meaning as a separate cue because the translation uses a paraphrase. In the original seed data, 6,262 match inline and 104 use the full-meaning cue.

Regression check: the `입원` example now highlights **admitted**, not **hospital**, for “After examining the patient, the doctor admitted them to the hospital.”

The highlight uses each card's existing English meaning. This UI change does not edit vocabulary definitions, examples, schedules, or progress data.

## Verification

- Python syntax compilation passed for the two application modules.
- The highlight function was run against all 6,366 reviewed cards and all 6,366 seed cards; no card was left without a target cue.
- Static checks confirmed the Vocabulary Review dialog, Enter-to-Continue handlers, free grammar-form retry, progress bar, and light-theme overrides are present.
- No production database or Supabase writes were performed.
