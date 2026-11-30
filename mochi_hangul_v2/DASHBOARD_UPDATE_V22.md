# Dashboard update v22

- The dashboard now shows one combined learning total for active grammar and all vocabulary cards.
- The progress count includes SRS mastery and manually marked mastered grammar lessons, vocabulary packs, and words.
- Today's card count combines grammar due reviews, vocabulary due reviews, and selected new vocabulary.
- Grammar and vocabulary practice buttons remain available together in one action panel; no separate category progress counters are shown there.
- English cue matching now skips pronouns, copulas, and degree words when it falls back to a gloss head. Word boundaries treat apostrophes as part of contractions, so `It's` is not selected as the cue for `disappointing`.
- Existing vocabulary and grammar content, scheduling data, and database state are not changed by this code update.
- No production Supabase changes were made.
