# Review UI update v20

- Prevents the live answer input from drawing a second copy over the colored answer shown in the sentence. The field remains editable and its value is retained.
- Moves the correct-grammar hint directly below the sentence in both grammar and vocabulary review.
- Accepts the natural Korean equivalent `N을/를 해요` / `N해요` when the card's dictionary form confirms an `N하다` compound. Tense and speech-level endings are preserved; unrelated forms are not accepted by this rule.
- Retains all earlier v19 review, vocabulary, target-highlight, progress-bar, and typography changes.
- No live Supabase data was changed.
