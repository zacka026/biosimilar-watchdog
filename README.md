# Biosimilar Watchdog

Watches the FDA's [Biosimilar Product Information](https://www.fda.gov/drugs/biosimilars/biosimilar-product-information)
table for newly approved biosimilars, asks Gemini for a pharmacist-oriented summary of
each one, and emails the result to a pharmacist mailing address via Gmail's SMTP relay.

## How it works

Each run (`biosimilar.py`, entry point `main()`):

1. **Scrape** - `fetch_biosimilar_table()` loads the FDA page with Playwright (headless
   Chromium, JavaScript disabled so the table's DataTables widget can't paginate rows out
   of the DOM) and parses every row of the approved-biosimilars table into a dict with
   `biosimilar_name`, `approval_date`, `reference_product`, and `more_information` (the
   link(s) in the table's "More Information" column - usually a link to the product's FDA
   label/PDF).
2. **Diff against the last snapshot** - `sync_and_diff()` keeps a CSV snapshot of the table
   at `~/.biosimilars/biosimilar_products.csv`. The freshly scraped table is hashed
   (SHA-256) and compared against the on-disk snapshot's hash first; if nothing changed,
   the run stops there without doing a row-by-row diff or rewriting the snapshot. If the
   hashes differ, it diffs biosimilar names against the previous snapshot to find newly
   added rows (on the very first run, when there's no snapshot yet, it seeds one and treats
   the 5 most recent approvals as "new" rather than emailing the entire table).
3. **Summarize** - `summarize_new_products()` sends all newly added rows to Gemini in a
   single API call, asking for a concise pharmacist-facing summary of each one (indication,
   interchangeability, dosing differences, storage, boxed warnings, immunogenicity, etc.).
   The response is constrained to valid JSON via Gemini's `response_schema`.
4. **Compose the email** - `build_email()` turns the summarized rows into a plaintext email
   subject/body. The summaries are AI-generated and unreviewed, so the body leads with an
   explicit disclaimer to that effect and repeats a shorter version of it above each
   individual summary, alongside a link to that biosimilar's FDA reference material so a
   pharmacist can verify anything before acting on it.
5. **Send** - `send_email()` sends that subject/body to `EMAIL_TO` over SMTP, logging into
   Gmail as `EMAIL_FROM` with an App Password. Recipients are addressed as Bcc (envelope-only,
   not a visible header) so multiple recipients on `EMAIL_TO` can't see each other.

If there are no new biosimilars since the last run, no summarization or email happens.

### A note on accuracy

Gemini's free tier doesn't support the Google Search grounding tool, so summaries are
generated from the model's own training data rather than a live search - they may be thin,
generic, or out of date for very recent approvals. The prompt asks the model to say so when
it isn't confident about a detail, and the email calls this out explicitly, but a pharmacist
should always check the linked FDA reference material before relying on the summary.

## Installation

Requires Python 3.12+, a Gemini API key, and a Gmail account with 2-Step Verification
enabled (needed to generate an App Password - a regular Google account password won't
work over SMTP).

```bash
./install.sh
```

This creates a virtualenv in `.venv`, installs Playwright + Chromium + the Gemini SDK
(`google-genai`), and registers a daily 6:00 AM cron job that runs `biosimilar.py`, logging
to `~/.biosimilars/run.log`. Email sending uses Python's built-in `smtplib`, so no extra
package is needed for that part.

Set the environment variables below before running `install.sh` so it can carry them into
the crontab entry. The recommended way is a `.env` file (`cp .env.example .env`, then fill
it in) - `install.sh` and `biosimilar.py` both load it automatically, and unlike a shell
`export`, it survives new sessions, reboots, and cron, none of which see variables you
merely exported in your terminal. A plain `export` in the shell you run `install.sh` from
also works for the one-time install step, but won't help the cron job later. If a variable
still isn't set at install time, the script prints a warning and you'll need to add it
yourself with `crontab -e` (one `VAR_NAME=value` line per variable, above the cron line).

Re-running `install.sh` is safe - it skips re-registering the cron job if one already
exists for `biosimilar.py`.

## Running manually

```bash
source .venv/bin/activate
python biosimilar.py
```

## Running tests

```bash
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

The suite (`tests/`) mocks every external dependency - Gemini (`genai.Client`), Gmail
(`smtplib.SMTP`), and the filesystem snapshot location - so it never calls a real API, sends
a real email, or touches `~/.biosimilars`. The one exception is `tests/test_scrape.py`, which
drives real headless Chromium against a local HTML fixture (no network access) to exercise
the actual FDA-table parsing logic (row/link extraction, `<br>` whitespace collapsing,
multi-link and no-link cells).

Covered behavior includes: the hash-based short-circuit in `sync_and_diff()` (and that it
falls through to a real diff, seeds correctly on a first run, and doesn't false-positive on
reordered-but-unchanged rows); Gemini retry/backoff logic (transient errors retried, hard
quota-exhaustion 429s failing fast instead); malformed/blocked/empty Gemini responses;
HTML-escaping of scraped and model-generated text in the email template (so a stray `<`,
`&`, or injected tag in a drug name or summary can't break the markup); and the
required-environment-variable checks in `send_email()`.

## Environment variables

| Variable             | Required | Description |
|----------------------|----------|--------------|
| `GEMINI_API_KEY`     | Yes      | API key for the Gemini API (used by `google-genai`'s `genai.Client()` to generate the pharmacist summaries). Get one from [Google AI Studio](https://aistudio.google.com/apikey). |
| `EMAIL_FROM`         | Yes      | The Gmail address the email is sent from and logged into via SMTP. |
| `GMAIL_APP_PASSWORD` | Yes      | A 16-character [Google App Password](https://myaccount.google.com/apppasswords) for the `EMAIL_FROM` account. Requires 2-Step Verification to be enabled on that account first - Gmail rejects the regular account password over SMTP. |
| `EMAIL_TO`           | Yes      | The pharmacist mailing address(es) that receive the notification email. Comma-separate multiple addresses (e.g. `alice@example.com, bob@example.com`). Sent as Bcc, so recipients can't see one another. |

All four can be set via a `.env` file in the project root (see `.env.example`) instead of
real environment variables - `biosimilar.py` loads it on startup via `_load_dotenv()`,
falling back to it only for variables not already set in the environment.

`GEMINI_MODEL` (currently `gemini-flash-lite-latest`) is set as a module-level constant in
`biosimilar.py` rather than an environment variable - change it there if you want a
different model.

## Data storage

- `~/.biosimilars/biosimilar_products.csv` - the last-seen snapshot of the full FDA table,
  used to detect newly added rows on the next run.
- `~/.biosimilars/run.log` - stdout/stderr from the cron-scheduled runs.
