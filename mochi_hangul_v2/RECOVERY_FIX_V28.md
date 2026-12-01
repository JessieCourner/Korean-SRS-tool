# Recovery fix v28

- Review dialogs now open over the selected app page, so Dashboard and navigation remain available.
- Legacy sessions that were left on the Review route are restored to the dashboard with their review dialog open.
- Sidebar and mobile navigation close a review overlay when the learner changes pages.
- The streak counts Mochi study activity only. Imported Anki `last_review` dates no longer add artificial streak days.
- No production database or Supabase data was changed.

Validation: Python syntax compilation passed for the modified application and feature module.
