# Answer spacing fix — 2026-12-07

Korean answer grading now ignores whitespace differences. Answers such as `반말해요` and `반말 해요` compare as equivalent for grading, while all Hangul syllables, particles, endings, and punctuation remain subject to the existing checks. The submitted spelling stays visible to the learner. The same normalization is used by exact-answer feedback so spacing alone is not highlighted as an error.

This change does not add alternative grammar forms: only whitespace is removed for comparison. Existing curated alternatives and grammar-specific checks remain in place.
