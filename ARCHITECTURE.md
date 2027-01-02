# Architecture

One Python package (`backend/internagent`), one React app (`frontend`), one database. `internagent serve` runs the API and the worker in one process. `internagent api` and `internagent worker` run them apart; they share only the database.

```
sources -> discovery -> internships -> rules -> AI evaluation -> decision
                                                                   |
            dashboard <- review queue <- answers + documents <- browser runner -> portal
```

| Package | Job |
|---|---|
| `discovery/` | One adapter per source, a polite HTTP client (rate limits, retries, robots.txt, ETags), normalising, merging, closed detection |
| `matching/` | `rules.py`: certain rejections without AI. `evaluator.py`: the model labels requirements, code checks the labels and computes the score |
| `ai/` | Provider interface (Ollama, OpenAI-compatible, Claude) and the service: schema validation, retries with the error, fallback, cache, budget, usage |
| `answers/` | Question classification, option matching, grounding checks, and the resolver |
| `documents/` | Résumé choice, tailoring by reordering, cover letters, PDF output |
| `automation/` | Reads forms from the DOM, fills them, recognises pages, runs an application |
| `pipeline/` | Persistent queue, worker, scheduler, submission control, review actions |
| `mail/` | OAuth, message recognition, status updates |
| `security/` | Encryption, redaction, URL guard, untrusted text |
| `api/` | Authentication and JSON routes; serves the built frontend |

## Decisions

**Status lives in one place.** `events.TRANSITIONS` lists every allowed change. `events.transition` makes them one at a time and writes the log entry in the same transaction. The one exception is `control.judge_again`, which returns many listings without an application to *discovered* in a single statement with a single log entry.

**A submission is announced before it happens.** `control.authorize_submit` checks the stop switch, real-submission switch, limits and duplicates, then commits a marker and a daily slot. Only then is the button pressed. If the process dies after that commit, the application becomes *submission unconfirmed* and a person decides. It is never retried. SQLite runs with `synchronous=FULL` so the marker survives power loss.

**One application per role.** `discovery/engine.py` joins the same posting seen on several sites. Separate postings for one role stay separate rows, and `control.same_role` sets the later ones aside: before the model is asked, after it answered, and before a form is opened. `control.duplicate_of` is the last check before submit. A role is the employer, the title without places and seasons, and the term. Summer and fall are different internships, and a bare "Intern" never counts as the same role.

**The switch limits the agent, not the applicant.** *Submit automatically* is `submission.auto_submit`. Only `PUT /automation` changes it, so an old settings page that is saved later cannot turn it back on. While it is off, the agent never presses submit on a real site, but *Finish it with me* works: a person presses it. The marker, duplicate check and emergency stop still apply. While the window is open, the agent fills only new questions and never restores a field the applicant cleared.

**Legal facts are separate facts.** One stored "No" for all legal questions would also answer "Are you at least 18?". Each fact in `Declarations` answers only its own question. Reversed, conditional and combined wording goes to a person, and so does any "yes" that would need an explanation.

**Submitted means confirmed.** The status needs a confirmation page, a confirmation email, or your own statement. Silence or an unfamiliar page gives *submission unconfirmed*.

**Employers are found through links, not by crawling.** Community lists publish links to thousands of postings, open and filled. Each link names the employer's own board, and those boards have public feeds (`discovery/employers.py`). Found boards are read once a day, in batches of 30, behind the applicant's own sources, and dropped when they no longer exist. Tried and rejected: the Common Crawl index, which was slow and held almost nothing for these sites. Not done: scraping search engines, LinkedIn, Indeed or Handshake, whose terms forbid it.

**Uncertain matches are not work.** With thousands of listings, partly fitting roles are kept apart from applications that wait for the applicant.

**The queue is a database table.** Jobs have a unique key, a lease, and a retry time. An expired lease makes a job available again. Redis or Celery would add a service without adding a guarantee this needs.

**Code decides, the model reads.** Small models are poor at calibrated scores. The model labels each requirement with an exact quote and fact IDs. Code drops quotes that are not in the posting, downgrades claims without a fact, overrides topics the rules already settled, computes the score, and writes the explanation from the result.

**Answer order.** Approved answer, sensitive-question policy, profile lookup, model (with retrieval from the profile), fallback model, person. A recognised question about a personal fact that is missing from the profile goes straight to the person: a model would infer one. Generated text is rejected if it contains a number, name or technology that is not in your facts.

**Retrieval is BM25, not embeddings.** A profile has dozens of facts. Word matching is exact, instant, and needs no second model.

**One generic form engine.** Forms are read by label, role and structure. Platform differences are small hooks. That covers ordinary company forms and survives layout changes better than fixed selectors.

**CAPTCHAs, codes and bans stop the run.** The choice is between *Finish it with me* and applying by hand.

**Tailoring never rewrites.** It selects and orders lines you wrote.

**Settings.** What belongs to the machine is in `.env` (`settings.py`), such as addresses and keys. What you change while using it is in the database (`config.py`).
