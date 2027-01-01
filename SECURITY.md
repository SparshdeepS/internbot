# Security

## What is protected, and how

| Risk | Protection |
|---|---|
| Unwanted real application | Server-side switch off by default, mode, platform policy, daily limit, pause between submissions, duplicate check, emergency stop that cancels running work |
| Duplicate after a crash | Marker committed before the click; uncertain results are never retried |
| Invented facts | Grounding check, no model for personal facts, review of AI answers on by default |
| Sensitive questions | Answered only from an explicit policy; never sent to a model |
| Prompt injection | Models have no tools, return schema-checked JSON, and never see contact details or secrets. Web text is cleaned and fenced with random tags. Suspicious postings and questions go to a person |
| Access to the dashboard | Listens on loopback; token login with throttling; HttpOnly SameSite=Strict cookie; custom header and Origin check on changes; host allow-list; strict content security policy |
| Theft of the data files | Profile, answers, documents, screenshots and credentials encrypted (Fernet); files readable only by you |
| Leaks through logs | Emails, phone numbers, tokens and keys removed before anything is stored or printed |
| Links to private networks | Each address and redirect is resolved and checked; the browser blocks private addresses too |
| Hostile web pages | Fresh browser context per application, separate storage per portal host, Chromium sandbox on, downloads refused |

Secrets can be written in the dashboard but never read back. Mail access is read-only, uses PKCE and a single-use state, and message text is not stored.

## Limits

- Anyone who can read both `internagent.db` and `secret.key` can read your data. Use disk encryption. Setting `INTERNAGENT_SECRET_KEY` from a secret store keeps the key away from the data folder.
- Company names, titles, statuses, and the sender and subject of recruiting emails are stored unencrypted so they can be searched.
- Injection patterns are a tripwire and will miss some attacks. The structural protections are what count.
- The grounding check catches new numbers, names and technologies. It does not catch every exaggeration ("scalable", "expert"), which is why review is on by default.
- The URL check resolves a name before the connection does, so an attacker controlling DNS could in theory answer differently the second time.
- In Docker, Chromium's own sandbox is off because the container lacks the needed privileges. The container runs as an ordinary user with all capabilities dropped.
- Screenshots of filled forms contain your details. They are encrypted and deleted after 30 days by default.
- A fallback or remote model provider receives your facts (without contact details) and the posting.

## If something looks wrong

Press **Emergency stop**. Sign out, which ends every session. Delete `data/admin_token` (or change `INTERNAGENT_ADMIN_TOKEN`) and restart for a new login token. Revoke mail access in your Google or Microsoft account.
