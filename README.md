# Internship agent

A personal system that finds internships, checks whether you qualify, prepares applications from your verified profile, fills in the forms, and submits only what your rules allow. It runs on your own computer with a local Qwen model, so the usual running cost is zero.

It finds employers by itself: public internship lists name thousands of them, and the agent then reads each employer's own job board every day. It starts paused and **fill only**: the agent fills in forms, and you press submit. A switch at the top of the dashboard lets it submit by itself.

## What to expect on real sites

Read this first, because it decides how much can be automatic.

- **CAPTCHAs.** Every real Greenhouse, Lever and Ashby form inspected during development loaded a CAPTCHA script. The agent never solves or avoids them. When one blocks the form, the application goes to "Needs you". Choose **Finish it with me**: a browser window opens, the agent fills the form, you solve the CAPTCHA and press submit, and the agent records the result.
- **Platform terms.** Some platforms and employers forbid automated submission. Every platform is set to "Ask me first" until you change it, and checking the terms is up to you.
- **AI text.** A small local model writes understandable but sometimes overstated sentences. By default every AI answer waits for your approval. Approved answers are saved and reused.

So expect automatic discovery, matching and form filling, and a short review for most real applications.

## Install the easy way

1. Install [Python](https://www.python.org/downloads/) (on Windows, tick *Add python.exe to PATH*) and [Ollama](https://ollama.com/download). Open Ollama once.
2. On the GitHub page choose **Code**, **Download ZIP**. Unzip it into your home folder (on Windows, right-click it and choose **Extract All**) before opening anything inside.
3. Open the start file:
   - **Mac:** `Start on Mac.command`. The first time, macOS blocks it because it is not from the App Store. Open *System Settings, Privacy & Security*, scroll down and choose **Open Anyway**.
   - **Windows:** `Start on Windows.bat`. If Windows shows a warning, choose **More info**, **Run anyway**.
4. Wait. The first start downloads about 3 GB, most of it the AI model. Then the dashboard opens in your browser. Sign in with the login token shown in the window.

Keep the window open and the computer awake while the agent works, and close it to stop. Open the same file to start again.

Everything you enter stays on your computer, in the folder `InternshipAgentData` in your home folder. **To update**, download the ZIP again and replace the program folder. Your data is not in it.

A computer with 16 GB of memory is comfortable for the default model. With 8 GB, pick the smaller `qwen3:1.7b` under Settings after running `ollama pull qwen3:1.7b`.

## Install by hand

You need Python 3.11 or newer, Node 20 or newer (only to change the dashboard), and [Ollama](https://ollama.com) (or another model server).

macOS and Linux:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[claude]"
playwright install chromium
cp .env.example .env
ollama pull qwen3:4b
internagent serve
```

Windows (PowerShell): create the environment with `py -m venv .venv; .venv\Scripts\Activate.ps1`, and use `copy .env.example .env`. The other lines are the same. Installed this way, your data is in the `data` folder next to the program.

The built dashboard is included in `frontend/dist`. After changing `frontend/src`, rebuild it with `cd frontend`, `npm ci`, `npm run build`.

Open http://127.0.0.1:8484 and sign in with the token printed by:

```bash
internagent token
```

## First steps in the dashboard

1. **Profile.** Fill from a résumé PDF, then check every tab. The page lists what is still empty. Under *Legal and personal questions*, answer work authorization, sponsorship, citizenship, clearance, criminal history, legal declarations and demographics once, then press *Use my answers for every employer*. Until you do, the agent stops and asks.
2. **Documents.** Upload one or more résumés. Keywords decide which one is used for which role.
3. **Sources.** *Find employers for me* is on, so you can leave this page alone. To add companies yourself, paste job board addresses (Greenhouse, Lever, Ashby, SmartRecruiters, Workday), company career pages, or a GitHub list such as `owner/repository`.
4. **Switches at the top.** *Fill in applications* is on. Turn it off to only find and score internships. Leave *Submit automatically* off until you have checked a few filled-in forms.
5. Press **Start**.

Under *Profile, What you want*, describe the internships you want in your own words, including what you do not want. The agent compares every listing with it. *Suggest title words* turns the description into words to look for in job titles; add other names for the same work if some are missing. After a change, listings without an application are judged again. Roles whose title matches none of them are never prepared by themselves. They appear under *Needs you, Possible matches*, like roles that fit only partly or could not be read.

The first full pass over all employers takes a few hours, because every site is read slowly on purpose. Scoring on a local model takes several seconds per posting, so the first backlog can take a day or longer. Newest roles with a matching title go first.

Each role is applied to once. Employers often list one role many times, for several cities or teams. The agent works on one of them and sets the others aside as *same role as another listing*. That also holds for a role you already applied to or skipped, even when it is posted again. To apply to another copy anyway, for example in a different city, open it under *Internships* and prepare it yourself. Once you have applied to one copy, the agent does not submit another.

## Practise on the mock portals

The bundled portals imitate Greenhouse, Lever, Ashby, SmartRecruiters, Workday and a generic site, including CAPTCHA, error and crash cases. Nothing leaves your computer.

```bash
python -m mock_portals
```

In another terminal:

```bash
INTERNAGENT_DATA_DIR=./data-practice INTERNAGENT_ALLOW_LOCAL_PORTALS=true internagent serve
```

Add the source `http://127.0.0.1:8765/careers?platforms=greenhouse,lever,ashby&jobs=1,2,3`. What the mock employers received is listed at http://127.0.0.1:8765/_submissions.

## Fill only (the default)

1. Leave *Fill in applications* on and press **Start**. The agent prepares each match and stops with everything filled in.
2. Open it under *Needs you*, answer anything still open, and choose **Finish it with me**.
3. A browser window opens with the form filled in. Check it, change what you like, solve any CAPTCHA, and press submit. The agent records the result.

The window closes after 20 minutes (see Settings). If you close it before sending anything, the application stays in your list.

## Let the agent submit too

Turn on **Submit automatically** at the top of the dashboard. It asks once, then sends finished applications without asking. Turning it off takes effect at once. The daily limit, the pause between submissions and the emergency stop always apply.

It still comes to you when an answer is missing, when the AI wrote an answer (see *Let me check every AI answer* in Settings), and when a site has a robot check. Some sites do not allow automatic applications: set those to *Ask me first* under Settings.

Workday and most company sites need an account. Either turn on *Create accounts on sites that require one* in Settings, or choose *Finish it with me*, sign in yourself, and the agent fills in the rest.

While *Fill in applications* is on, real forms are opened, your details entered and your résumé uploaded. Some sites save that straight away, even if nothing is submitted.

## AI models

Settings accept Ollama (local or remote), any OpenAI-compatible server, or the Claude API, as main or fallback model. Smaller computers can use `qwen3:1.7b`; larger models write better text. Paid models stop at your monthly budget.

For Claude as fallback, either store a key in Settings, or sign in on the computer that runs the agent:

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

The suggested fallback, Claude Opus 5.6, requires 30-day data retention on your Anthropic account. Your profile facts and the posting are sent to the fallback provider. Your name, email, phone and address are not.

## Email tracking (optional)

Spots confirmations, tests, interviews and decisions. Access is read-only, and only the sender, subject, date and category are stored.

1. **Gmail:** in Google Cloud, enable the Gmail API and create an OAuth client of type *Web application*. **Outlook:** in Azure, register an app with the delegated permission `Mail.Read`.
2. Add the redirect address `http://127.0.0.1:8484/api/mail/callback` (use the address you open the dashboard with).
3. In Settings, choose the mailbox, enter the client ID and secret, save, and press *Connect mailbox*.

Google may end access every 7 days while your OAuth app is in "testing". Reconnect, or publish the app for your own use.

## Docker

```bash
docker compose up -d --build
```

```bash
docker compose exec agent internagent token
```

The container uses Ollama on your computer through `host.docker.internal`. On Linux, Ollama must listen on more than loopback for that (`OLLAMA_HOST=0.0.0.0`, with a firewall), or use `docker compose --profile ollama up -d`, set `INTERNAGENT_DEFAULT_AI_URL=http://ollama:11434` in `.env`, and pull a model inside it.

A container has no screen, so *Finish it with me* does not work there. Since most real forms need it, running directly on your desktop is the better choice for applying.

PostgreSQL: set `POSTGRES_PASSWORD` and `INTERNAGENT_DATABASE_URL=postgresql+psycopg://internagent:PASSWORD@postgres/internagent` in `.env`, then start with `--profile postgres`. Outside Docker, install the `postgres` extra.

On a server, keep the port private (SSH tunnel or VPN) or put HTTPS in front and set `INTERNAGENT_ALLOWED_HOSTS` and `INTERNAGENT_COOKIE_SECURE=true`.

## Backups

SQLite is backed up every day to `data/backups` (also with `internagent backup`). Profile, documents and credentials are encrypted with `data/secret.key`. **Keep a copy of that key somewhere else: without it, neither the data nor the backups can be read.** To restore, stop the agent, replace `data/internagent.db` with a backup, delete `internagent.db-wal` and `internagent.db-shm`, and start again. With PostgreSQL, schedule `pg_dump`.

## Development

```bash
pip install -e ".[dev,claude,postgres]" && pytest -n 4
```

[ARCHITECTURE.md](ARCHITECTURE.md) explains the design, [SECURITY.md](SECURITY.md) the protections and their limits, and [PROJECT.md](PROJECT.md) what was tested and what was not.
