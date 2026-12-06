Mochi Hangul V2 — strict grammar review and word-only correction fix

Install
Replace these two Python files in the existing V2 project folder:
- korean_bunpro_app_v2.py
- korean_bunpro_v2_features.py

Keep the project's existing lesson and vocabulary seed files beside them. This archive contains only the two replacement modules and this note; it is not a standalone copy of the complete app.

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

Grammar Review grading is strict: a wrong grammar form, ending, or speech level is graded incorrect immediately and changes SRS progress. Similar-grammar and speech-level messages may explain the result, but never offer a free grammar retry. A free retry is offered only when the base-form hint identifies a target word and the answer differs only in that word; the surrounding text, including the grammar form and endings, must match exactly. The word answer remains in the inline blank for editing. Keep the card's base-form hint accurate so the app can identify the word.

Each Grammar Review card now shows a short speech-level note (formal polite, polite conversational, or casual/plain) when it can be identified. The note is derived from the expected answer first, so stale register metadata cannot contradict the form the card actually expects. It gives only the register and does not reveal the expected answer.

Existing cards default to showing the base-form hint. The app adds the show_base_form column during its normal schema migration and retains existing card and review data.

Editor visibility
Both editors show a prominent Apply changes button above and below their fields. After saving, the app confirms that the current card was updated.

Review answer field
The answer is entered directly in the Korean sentence. At first, the blank is only wide enough for an ellipsis; it no longer reserves space for the full expected answer. As the learner types, the inline space expands to fit and reflows the rest of the sentence.
After a free Vocabulary Review grammar-correction retry or Grammar Review word-only retry, the learner's answer stays in that same inline field and can be edited in place. Incorrect submitted answers remain inside the sentence on the result screen. Empty submissions do not count as review activity.
