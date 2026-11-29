# English target highlighting audit — v16

The vocabulary highlight logic now uses the Korean answer and base form to distinguish adverbial answers from related English words elsewhere in the sentence.

## Checked

- Ran the updated highlighter against all 6,366 rows in `vocabulary_examples_quality_review.csv`.
- Every row displayed either a matching highlighted English word or an explicit highlighted meaning cue.
- Reviewed all 16 changed target selections against the Korean blank and its English sentence.
- The screenshot example (`topik5_full_0116`) now highlights **neatly**, matching `깔끔하게`; it no longer highlights **tidied**, which corresponds to `정리하고`.
- The Anki card `anki_1788195588897` now highlights **blurry**, not **video**.

## Other corrected highlights

`cheaply`, `honestly`, `carefully`, `confidently`, `strongly`, `clearly`, `truthfully`, `quickly`, `bravely`, `calmly`, and `steadily` are selected in their respective sentences.

## Scope

Only the English target-selection logic changed. Vocabulary prompts, example sentences, meanings, SRS schedules, and progress data were not edited. The check ran locally against the included review data; no production Supabase data was accessed or changed.
