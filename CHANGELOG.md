# Changelog

## Unreleased

- Two switches at the top of the dashboard: *Fill in applications* (on) and *Submit automatically* (off). They replace the modes and `INTERNAGENT_ALLOW_REAL_SUBMISSIONS`.
- Fixed: most real sites ended in "no application form was found". Buttons with their text in an inner element were not seen, pages that load slowly were not waited for, and only one Apply button was followed.
- Fixed: on the last page of a Workday form, *Submit* could be taken for *Next* and pressed without the checks that come before a submission.
- Fixed: when the browser closes by itself, the form is started again in a new one, with Edge or Chrome if the built-in browser is the cause.
- Fixed: Workday maintenance was reported as a program error and could drop the employer. It is now waited out.
- Forms with a robot check are filled in before they come to you.
- Slow computers have ten minutes for each AI answer instead of three.
- Applications that failed for these reasons are tried again after the update.
- *What you want* starts with a description in your own words. Listings are compared with it, and a local model can turn it into words to look for in titles.
- One application per role: copies of a role for other cities or teams, and roles posted again after you applied or skipped them, are set aside.
- Changing what you want judges earlier listings again.
- Title words match both forms, such as "data engineering" and "Data Engineer".
- Dashboard polish: Settings is split into tabs, filters survive opening an internship and going back, the log shows dates, statuses are colored, narrow screens have their own list layout, and menus look the same on Windows and Mac.
- Start files for Mac and Windows install everything, start the agent and open the dashboard. Data is kept outside the program folder, so updating is replacing the folder.
- The built dashboard is part of the repository, so Node is only needed to change it.
- The agent finds employers by itself from public lists and reads their job boards every day. Sources shows the progress.
- *Needs you* is split into applications and possible matches.
- Roles with a matching title are scored first. Others are never prepared without being asked.
- Fixed: when a list had more new entries than one run accepts, the rest waited until the list changed.
- Fill only is the default way of working. *Finish it with me* no longer needs the real-submission switch, because the applicant presses submit.
- Legal and personal questions are asked once during setup and reused. The free-text answers for criminal history and legal declarations are replaced by separate facts.
- The profile page and overview list what is undecided or still empty.
- Fixed: while the window was open, the agent put back required fields the applicant had cleared.
- Fixed: "18 years of age" was treated as a demographic question.

## 0.1.0, 2027-01-01

First version: discovery, matching, form filling, documents, review queue, autonomous pipeline, email tracking, dashboard.

Problems found by testing and fixed before release:

- A model derived a home city from the name of a university. Recognised personal questions now never reach a model, and every AI answer is reviewed by default, including options it picked.
- Parallel workers could pass the daily limit. Authorisation is now serialised in the database.
- The model's own match summary could contradict verified checks. Code now writes the explanation.
- Switching profile tabs discarded unsaved edits. They are kept, and leaving the page asks first.
- Emails saying "if there is a fit, we will schedule an interview" counted as interviews. Conditional sentences are ignored.
- "Minimum GPA" under a *preferred* heading was treated as required.
- A missing portfolio link was filled with the GitHub link.
- Board addresses pasted without `https://` were read as GitHub repositories.
- Bullets in tailored résumés were invisible to text parsers.
- Chromium's own sandbox was off. It is now on, except in containers.
