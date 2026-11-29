# Mochi Hangul review interaction update — v18

## Changes

- Grammar-form retry feedback now appears immediately above the sentence.
- During a no-penalty grammar correction, the learner's existing text stays in the inline answer field. Its recognized word portion is green and the part to change is red, with no underline and no duplicate “Your answer” line.
- The same inline feedback applies to vocabulary grammar retries. The answer remains editable; the correct grammar stays behind the learner-controlled “Show the correct grammar” expander.
- Fully graded responses continue to show the submitted answer in the sentence, with the correct part green and the incorrect part red. The correct answer remains below an incorrect graded response.
- Grammar-form retries remain unpenalized and repeatable while the lexical word is correct. Existing English notifications, Enter-to-continue behavior, vocabulary review dialog, target-word highlight, and gradient progress bar are retained.

## Data and deployment

- Vocabulary cards, grammar cards, examples, Anki schedules, and progress data are carried forward unchanged.
- No production Supabase connection or data was modified.
- The archive contains the updated app code and this report. The running app must use this archive and restart before the changes appear.
