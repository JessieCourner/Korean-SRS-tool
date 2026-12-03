Mochi Hangul V2 — review, editor, streak and dashboard fixes

Install
Replace these two Python files in the existing V2 project folder:
- korean_bunpro_app_v2.py
- korean_bunpro_v2_features.py

Keep the project's existing lesson and vocabulary seed files beside them. This archive contains only the two replacement modules and this note; it is not a standalone copy of the complete app.

Dashboard and vocabulary review
Start vocabulary review opens the review queue immediately. Review Pack buttons open a queue scoped to that pack. The Dashboard includes a control to add 1–20 unseen vocabulary cards; the selected number becomes the daily new-card limit. Cards that do not fit today are scheduled on later days. The Dashboard also keeps a separate action for finding or adding one specific word.
The Grammar Review and Vocabulary Review launch buttons show the number of cards in their queues. Closing either review window with its X, Escape, or the close button returns to the Dashboard and refreshes the streak display.
Submitting a non-empty grammar-correction retry counts as study activity for that day, while leaving SRS progress and mistakes unchanged.

Streak
The dashboard counts consecutive Budapest calendar days with completed grammar or vocabulary reviews, or studied lessons. Multiple cards on one date count as one study day. Activity timestamps are converted to the learner's timezone before calculating the calendar day. The best streak is calculated from recorded activity days.

Vocabulary Review card editor
Click Edit on a card to adjust the Korean sentence and hidden answer, English sentence and highlighted phrase, the grammar substring that can be corrected for free, and a noun particle pair such as 이, 가 or 은, 는. The noun particle pair accepts only the form that matches the noun's final consonant. A wrong form in the marked grammar span allows another attempt without lowering SRS progress or the streak. Click Apply changes to this card to save and refresh the card.

The Edit button is also available on the answer-result screen, so a card can be corrected immediately after checking an answer. English highlight selections can contain multiple words; each selected word is highlighted separately even when the words are not adjacent.
Applying an edit refreshes only the active review window, so the result dialog stays open and the learner can continue the same review session.

Grammar Review card editor
Click Edit on a card, including on the answer-result screen, to adjust its Korean blank, English highlight, expected answer, and flexible grammar substring. Edit the base-form hint and whether it is shown. Similar grammar choices are listed by lesson number and pattern. English highlight selections can contain multiple words; each selected word is highlighted wherever it appears. Click Apply changes to persist edits and refresh the card.

Existing cards default to showing the base-form hint. The app adds the show_base_form column during its normal schema migration and retains existing card and review data.

Editor visibility
Both editors show a prominent Apply changes button above and below their fields. After saving, the app confirms that the current card was updated.

Review answer field
The inline answer blank reserves a server-rendered width based on the expected Korean answer, so its size stays in place before and during typing. The small extra space accommodates short ending and particle variations.
After a free correction retry, the next input starts empty and the previous attempt is shown separately for comparison. Empty submissions do not count as review activity.
The text in the active answer field stays visible while typing; the app no longer hides it under a separate live-color overlay. Submitted answers and the saved previous attempt still use colored feedback.
