# Project status

Updated 2027-01-01. Version 0.1.0.

## Phases

| Phase | State |
|---|---|
| 1 Foundation: settings, database, encryption, profile, logging | Done |
| 2 Discovery: six source types plus career pages | Done |
| 3 Matching and AI providers | Done |
| 4 Browser automation on mock portals | Done |
| 5 Answers, résumés, cover letters | Done |
| 6 Autonomous pipeline, queue, recovery | Done |
| 7 Dashboard and API | Done |
| 8 Email tracking, hardening, deployment files, documentation | Done, with the gaps below |

## Tested

- **Automated: 315 tests, all passing** on macOS with Python 3.13. They cover discovery, duplicates, rules, AI output checks, question mapping, form filling in real Chromium, résumé choice, confirmation, email, API and security.
- **Crash recovery:** the worker process is killed before, during and after submit. Each case ends with at most one submission.
- **Whole workflow on mock portals** through the dashboard, from an empty install: résumé import, source, discovery, scoring by Qwen, questions, approval, confirmation.
- **Fill only:** the full path through *Finish it with me* on the mock Greenhouse form, in a visible window and in automated tests: everything filled in, nothing submitted until a person clicks.
- **Finding employers, live and read-only (2027-01-01):** 3,838 job boards found within seconds of pressing Start on an empty install, and about 2,600 internships after roughly ten minutes. Pace: about 11 boards a minute for the largest employers and 65 a minute for the rest, so two to three hours for a full pass is an estimate. A full pass was not run.
- **Your own description, with the real `qwen3:4b`:** for "Backend or data engineering, ideally in healthcare or climate. No sales, no hardware", two fitting sample postings passed, and a sales, a hardware and a frontend one were turned down.
- **Fresh install, live and read-only (2027-01-01):** 641 internships in under a minute, with data engineering roles judged first. No application was opened.
- **Live, read-only:** job listings from Greenhouse, Lever, Ashby, SmartRecruiters, Workday and a GitHub list. Three real application forms were read, with nothing entered.
- **Live Qwen (`qwen3:4b`, Apple M5):** about 6 s to score a posting, 1 to 4 s for an answer or cover letter.

- **Real forms, filled in with a fictional applicant and nothing sent (2027-01-02):** every write request was blocked and submit was never pressed. Greenhouse, Lever, Ashby, ClearCompany, Cornerstone, Paycor, BambooHR, MITRE and Brooks Running forms were filled in. Oracle, Eightfold, SuccessFactors, UKG, Brassring, Avature and Workday were followed to their first step or sign-in page. Dayforce was not reached.

## Not tested

- **Any real submission.** This needs the applicant's authorization.
- **Workday forms behind the sign-in**, because no account was created. The way to the sign-in page was checked on two employers; most Workday sites were down for maintenance that day.
- **SmartRecruiters forms.** Its robot check appears before the form, so a person has to open them with *Finish it with me*.
- **Docker and Compose files.** Docker was not available. The package contents they rely on were checked.
- **PostgreSQL at runtime.** The migration was generated for it and looks right, but never run.
- **Windows and Linux.** The CI workflow covers both, and PostgreSQL and the Docker build, but has not run yet.
- **Claude and OpenAI-compatible providers against real servers.** Request formats and error handling are tested with stand-ins.
- **Gmail and Outlook against real accounts.** The sign-in and sync logic is tested with stand-ins.

## Known limits

- Most real forms use CAPTCHAs, so they end in *Finish it with me*, which needs a screen.
- Large Workday and SmartRecruiters boards are read only in part. Closed listings are then found when the posting itself is opened, not from the list.
- Résumé import handles common single-column layouts. Two-column résumés need more correction by hand.
- Employers that are in none of the lists are not found, and neither are jobs posted only on LinkedIn, Indeed or Handshake.
- Many career sites (Oracle, iCIMS, Taleo and others) cannot be read. Their roles appear under *Possible matches* when the title fits.
- Scoring takes several seconds per posting on a local model, so the first backlog can take a day or longer.
- Small models sometimes exaggerate. Keep *Let me check every AI answer* on.
- One applicant per installation.

## Next

1. Run CI, and fix what Linux, Windows and PostgreSQL show.
2. With the applicant's agreement, do one supervised application on each real platform with *Finish it with me*, and turn what is learned into mock cases.
