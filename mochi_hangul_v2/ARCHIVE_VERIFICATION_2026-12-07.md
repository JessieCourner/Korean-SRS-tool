# Verified archive contents

Archive: `Mochi_Hangul_Grammar_Verified_Fixed_2026-12-07.zip`

- App code is the expert-proofread Bunpro-style review build.
- All 12 lesson JSON packs are included: 209 lessons and 1,017 cards.
- Expert proofreading report and grammar-review audit are included.
- The Lesson 3 adapted example now records its displayed sentence for startup consistency and preserves the earlier HTSK wording in `source_original_sentence`.
- Every card has one answer blank and a non-empty answer; each saved source sentence reconstructs from the displayed prompt and answer.
- Python compilation passed. The archive includes the expected speech-level, similar-grammar and near-miss review helpers.

This verification checks packaging, internal consistency and Python syntax. It does not claim that a live Streamlit deployment or remote database was exercised.

- Review-card layout update: meaning cues, translations and required-form/speech-level notes are centered directly below the Korean sentence.

- The full English translation remains visible under the prompt throughout grammar review; the grammar-hint button only toggles the explanation.
