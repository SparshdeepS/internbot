# Working on this repository

Read [ARCHITECTURE.md](ARCHITECTURE.md) first. [PROJECT.md](PROJECT.md) has status and open points.

## Commands

```
pytest -n 4                                  # everything; no network, no model needed
pytest tests/test_pipeline.py -n 4           # workflow and crash recovery, real Chromium
ruff check . && ruff format . && mypy backend
cd frontend && npm run build                 # type-checks, then builds
python -m mock_portals                       # local practice portals on port 8765
```

Schema changes need an Alembic migration in `backend/internagent/migrations/versions`.

## Rules that must not be broken

1. Never press a submit button without `control.authorize_submit` (the agent never presses it at all in assist mode), and never weaken its order: commit first, click second.
2. Never retry anything after `submit_started_at` is set.
3. Change a status only through `events.transition`.
4. Never set *submitted* without evidence.
5. Sensitive questions go to `Resolver._sensitive` only. They must never reach a model.
6. A model never supplies a personal fact. If the profile lacks it, ask the applicant.
7. Text from the web goes through `untrusted.wrap` before a prompt, and `urls.assert_safe_url` guards every address.
8. Never hold a database session across an `await`.
9. No CAPTCHA solving, fingerprint changes, or other ways around access controls.
10. Development and tests use the mock portals. Never submit to a real site without the applicant's explicit request.

## Conventions

- No applicant data, model names or job categories in code. Defaults belong in `config.py` or `settings.py`.
- New question wording: extend `answers/classify.py` and add a case to `tests/test_answers_documents.py`.
- New source: one `Adapter` subclass, plus `source_from_url`.
- Interface text is plain and says what happens. No placeholder data anywhere.
