Mochi Hangul V2 — grammar review update (2026-12-06)

Install
This ZIP is a full copy of the supplied Mochi Hangul project files, including its lesson and vocabulary seed files. It does not contain a user database. To update an existing installation, replace korean_bunpro_app_v2.py with the file in this archive, keep your current lesson and vocabulary seeds and database, then restart the app. Database migrations add columns without resetting review progress.

Dashboard and vocabulary review
Start vocabulary review opens the review queue immediately. Review Pack buttons open a queue scoped to that pack. The Dashboard includes a control to add 1–20 unseen vocabulary cards; the selected number becomes the daily new-card limit. Cards that do not fit today are scheduled on later days. The Dashboard also keeps a separate action for finding or adding one specific word.
The Grammar Review and Vocabulary Review launch buttons show the number of cards in their queues. Closing either review window with its X, Escape, or the close button returns to the Dashboard and refreshes the streak display.
In Vocabulary Review, a non-empty grammar-correction retry counts as study activity for that day, while leaving SRS progress and mistakes unchanged.

Streak
The dashboard counts consecutive Budapest calendar days with completed grammar or vocabulary reviews, or studied lessons. Multiple cards on one date count as one study day. Activity timestamps are converted to the learner's timezone before calculating the calendar day. The best streak is calculated from recorded activity days.

Vocabulary Review card editor
Click Edit on a card to adjust the Korean sentence and hidden answer, English sentence and highlighted phrase, the grammar substring that can be corrected for free, and a noun particle pair such as 이, 가 or 은, 는. The noun particle pair accepts only the form that matches the noun's final consonant. A wrong or omitted form in the marked grammar span allows another attempt without lowering SRS progress or the streak, as long as the vocabulary target is correct. Click Apply changes to this card to save and refresh the card.

The Edit button is also available on the answer-result screen, so a card can be corrected immediately after checking an answer. English highlight selections can contain multiple words; each selected word is highlighted separately even when the words are not adjacent.
Applying an edit refreshes only the active review window, so the result dialog stays open and the learner can continue the same review session.

Grammar Review card editor
Click Edit on a card, including on the answer-result screen, to adjust its Korean blank, English highlight, expected answer, base-form hint, and whether the hint is shown. Similar grammar choices are listed by lesson number and pattern. English highlight selections can contain multiple words; each selected word is highlighted wherever it appears. Click Apply changes to persist edits and refresh the card.

Grammar Review grading is strict: a wrong grammar form, ending, or speech level is graded incorrect immediately and changes SRS progress. Similar-grammar and speech-level messages may explain the result, but never offer a free grammar retry. A free retry is offered only for the exact word marked in the card editor; every character before and after that word, including particles, grammar endings, and speech level, must match exactly. The editor pre-fills this field only when the base-form hint is an exact, unambiguous substring of a longer answer. A whole one-word answer is never marked automatically because Korean grammar endings can attach directly to it; if the word cannot be separated safely from attached grammar, leave the field empty and the app grades every nonmatching answer as incorrect. The word answer remains in the inline blank for editing.

Existing cards default to showing the base-form hint. The app adds the show_base_form column during its normal schema migration and retains existing card and review data.

Editor visibility
Both editors show a prominent Apply changes button above and below their fields. After saving, the app confirms that the current card was updated.

Review answer field
The answer is entered directly in the Korean sentence. At first, the blank is only wide enough for an ellipsis; it no longer reserves space for the full expected answer. As the learner types, the inline space expands to fit and reflows the rest of the sentence.
After a free Vocabulary Review grammar-correction retry or Grammar Review word-only retry, the learner's answer stays in that same inline field and can be edited in place. Incorrect submitted answers remain inside the sentence on the result screen. Empty submissions do not count as review activity.

Grammar review update — 2026-12-06

This build adds a four-step hint ladder to Grammar Review: a highlighted English meaning cue, the full translation, the grammar explanation, and the translation with explanation. The learner still types the Korean form into the sentence blank.

Every grammar card now displays a speech-level cue. Automatic mode checks whether the blank is sentence-final and classifies common Korean endings from the expected answer. It distinguishes polite conversational 해요체, formal polite endings, plain -다 declaratives, and other non-polite endings; connective endings such as -(으)니까 are not mistaken for formal questions. The card editor also has a manual override for ambiguous forms.

Similar grammar is shown in a comparison panel. Curated contrasts are included for common near-miss pairs in the app; the editor lets you add related patterns and a card-specific contrast note. Other acceptable complete Korean answers can be saved one per line. Each alternative is matched exactly, so a wrong grammar form or speech level is not accepted automatically.

The database changes are additive: the app adds the new card columns during its usual migration and preserves review progress. Replace korean_bunpro_app_v2.py in the existing project folder, keep the lesson and vocabulary seed files beside it, and restart the app.
