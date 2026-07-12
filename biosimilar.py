"""Scrape the FDA's approved biosimilar products table with Playwright."""

import csv
import hashlib
import io
import json
import os
import smtplib
import time
from datetime import date
from email.message import EmailMessage
from html import escape as html_escape
from pathlib import Path

from google import genai
from google.genai import errors, types
from playwright.sync_api import sync_playwright

FDA_URL = "https://www.fda.gov/drugs/biosimilars/biosimilar-product-information"
TABLE_SELECTOR = "table[summary='FDA-Approved Biosimilar Products']"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

SNAPSHOT_DIR = Path.home() / ".biosimilars"
SNAPSHOT_PATH = SNAPSHOT_DIR / "biosimilar_products.csv"

GEMINI_MODEL = "gemini-flash-lite-latest"

GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587

DOTENV_PATH = Path(__file__).resolve().parent / ".env"


def _load_dotenv(path: Path) -> None:
    """Load KEY=VALUE pairs from a .env file into the environment.

    A shell `export` only lasts for that shell's session and its children - it doesn't
    reach a new SSH login, a reboot, or (notably) cron, which never sources .bashrc/.profile
    at all. A .env file next to the script sidesteps that by giving every invocation, on
    every system, the same source of truth. Real environment variables (e.g. ones cron was
    given directly) still take precedence over anything read here.
    """
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


_load_dotenv(DOTENV_PATH)

EMAIL_FROM = os.environ.get("EMAIL_FROM")
EMAIL_TO = os.environ.get("EMAIL_TO")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD")


def _parse_email_list(value: str | None) -> list[str]:
    """Split a comma-separated EMAIL_TO value into individual addresses, trimming
    whitespace and dropping empty entries (e.g. from a trailing comma)."""
    if not value:
        return []
    return [addr.strip() for addr in value.split(",") if addr.strip()]


def fetch_biosimilar_table(
    url: str = FDA_URL, headless: bool = True, timeout: int = 30000
) -> list[dict]:
    """Fetch and parse the FDA-approved biosimilar products table.

    Returns a list of dicts with keys: biosimilar_name, approval_date,
    reference_product, more_information (a list of {text, url} link dicts,
    since some rows link to multiple product labels).
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        # JS disabled: the table is fully server-rendered, and disabling JS
        # keeps the page's DataTables widget from client-side paginating rows
        # out of the DOM, so every row stays queryable in one pass.
        context = browser.new_context(java_script_enabled=False, user_agent=USER_AGENT)
        page = context.new_page()
        page.goto(url, timeout=timeout, wait_until="domcontentloaded")

        table = page.locator(TABLE_SELECTOR)
        table.wait_for(state="attached", timeout=timeout)

        rows = []
        for row in table.locator("tbody tr").all():
            cells = row.locator("td")
            # collapse embedded <br> newlines and non-breaking spaces into single spaces
            values = [" ".join(cells.nth(i).inner_text().split()) for i in range(cells.count())]

            info_links = [
                {"text": " ".join(a.inner_text().split()), "url": a.get_attribute("href")}
                for a in cells.nth(cells.count() - 1).locator("a").all()
            ]

            rows.append(
                {
                    "biosimilar_name": values[0],
                    "approval_date": values[1],
                    "reference_product": values[2],
                    "more_information": info_links,
                }
            )

        browser.close()
        return rows


def _rows_to_csv_bytes(rows: list[dict]) -> bytes:
    """Serialize rows to CSV bytes, flattening the link list into one column."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(["Biosimilar Name", "Approval Date", "Reference Product", "More Information"])
    for row in rows:
        links = "; ".join(f"{link['text']} ({link['url']})" for link in row["more_information"])
        writer.writerow(
            [row["biosimilar_name"], row["approval_date"], row["reference_product"], links]
        )
    return buf.getvalue().encode("utf-8")


def save_to_csv(rows: list[dict], path: str | Path) -> None:
    """Write scraped rows to a CSV file, flattening the link list into one column."""
    with open(path, "wb") as f:
        f.write(_rows_to_csv_bytes(rows))


def _snapshot_names(path: Path) -> set[str]:
    with open(path, newline="", encoding="utf-8") as f:
        return {row["Biosimilar Name"] for row in csv.DictReader(f)}


def sync_and_diff() -> list[dict]:
    """Fetch the live FDA table and diff it against the snapshot in ~/.biosimilars.

    Returns the newly added rows (same dict shape as fetch_biosimilar_table).
    On the very first run, when no snapshot exists yet, seeds the snapshot
    and returns the 5 most recently approved products instead of a diff.

    Before doing a full name-by-name diff, the freshly fetched table is hashed
    and compared against the hash of the on-disk snapshot; if they match,
    nothing changed and we skip the diff and the rewrite entirely.
    """
    current_rows = fetch_biosimilar_table()
    current_bytes = _rows_to_csv_bytes(current_rows)
    SNAPSHOT_DIR.mkdir(exist_ok=True)

    if not SNAPSHOT_PATH.exists():
        new_rows = current_rows[:5]
    else:
        if hashlib.sha256(SNAPSHOT_PATH.read_bytes()).digest() == hashlib.sha256(current_bytes).digest():
            return []
        previous_names = _snapshot_names(SNAPSHOT_PATH)
        new_rows = [row for row in current_rows if row["biosimilar_name"] not in previous_names]

    SNAPSHOT_PATH.write_bytes(current_bytes)
    return new_rows


def _pharmacist_prompt(rows: list[dict]) -> str:
    drug_lines = []
    for row in rows:
        links = ", ".join(link["url"] for link in row["more_information"]) or "none provided"
        drug_lines.append(
            f'- "{row["biosimilar_name"]}" (references {row["reference_product"]}, '
            f"approved {row['approval_date']}; FDA reference material: {links})"
        )

    return (
        "You are an expert clinical pharmacist. Drawing on your own clinical knowledge (you "
        "have no access to search or the internet here), write a summary of each of the "
        "following newly FDA-approved biosimilars for a fellow pharmacist:\n"
        + "\n".join(drug_lines)
        + "\n\n"
        "For EACH biosimilar listed above, write a concise summary for a fellow pharmacist. "
        "Explicitly call out the pertinent information a pharmacist would care about for this "
        "biosimilar, including:\n"
        "- Indication(s) and the reference product it is biosimilar to\n"
        "- Route of administration, dosage form, and dosing differences vs. the reference product\n"
        "- Storage and handling requirements\n"
        "- Boxed warnings, contraindications, adverse reactions, and major safety concerns\n"
        "- Immunogenicity or product-switching considerations\n"
        "- Any other clinically relevant dispensing or formulary notes\n\n"
        "If you aren't confident about a specific detail (e.g. this approval is too recent "
        "for your training data), say so explicitly rather than guessing.\n\n"
        "Return one object per biosimilar, using the exact biosimilar name given above as "
        "biosimilar_name."
    )


SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "summaries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "biosimilar_name": {"type": "string"},
                    "pharmacist_summary": {"type": "string"},
                },
                "required": ["biosimilar_name", "pharmacist_summary"],
            },
        }
    },
    "required": ["summaries"],
}

_RETRYABLE_STATUS_CODES = {408, 500, 502, 503, 504}
_MAX_ATTEMPTS = 3


def _retry_delay_seconds(error: errors.APIError) -> float | None:
    """Extract Google's suggested backoff from a RetryInfo error detail, if present.

    A 429 that carries RetryInfo is a short-lived per-minute throttle worth waiting out.
    A 429 with no RetryInfo is a hard daily/quota cap - Google doesn't attach a delay because
    waiting a few seconds won't help, so that case is treated as non-retryable below.
    """
    body = error.details if isinstance(error.details, dict) else {}
    details = body.get("details", body.get("error", {}).get("details", []))
    for detail in details:
        delay = detail.get("retryDelay", "") if isinstance(detail, dict) else ""
        if delay.endswith("s"):
            try:
                return float(delay[:-1])
            except ValueError:
                pass
    return None


def _generate_with_retry(client: genai.Client, **kwargs) -> types.GenerateContentResponse:
    """Call generate_content, retrying transient rate-limit/server errors with backoff.

    Quota-exhaustion 429s (no RetryInfo, i.e. a daily/plan cap rather than a per-minute
    throttle) are NOT retried - retrying can't fix them and only delays a clear failure.
    """
    for attempt in range(_MAX_ATTEMPTS):
        try:
            return client.models.generate_content(**kwargs)
        except errors.APIError as e:
            retry_delay = _retry_delay_seconds(e) if e.code == 429 else None
            retryable = e.code in _RETRYABLE_STATUS_CODES or retry_delay is not None
            if not retryable:
                if e.code == 429:
                    raise RuntimeError(
                        "Gemini quota exhausted with no retry-after from the API - this looks "
                        "like a hard daily/plan cap rather than a momentary throttle (retrying "
                        "won't help). Check your usage and limits at https://ai.dev/rate-limit "
                        "and https://ai.google.dev/gemini-api/docs/rate-limits."
                    ) from e
                raise
            if attempt == _MAX_ATTEMPTS - 1:
                raise
            time.sleep(retry_delay if retry_delay is not None else 2**attempt)


def _response_text(response: types.GenerateContentResponse) -> str:
    """Pull the text out of a response, raising a clear error if the model returned nothing
    usable (e.g. blocked by a safety filter or cut off before finishing)."""
    if not response.candidates:
        raise ValueError(f"Gemini returned no candidates (prompt_feedback={response.prompt_feedback!r})")

    finish_reason = response.candidates[0].finish_reason
    if finish_reason not in (None, types.FinishReason.STOP):
        raise ValueError(f"Gemini generation did not finish cleanly: {finish_reason!r}")

    if not response.text:
        raise ValueError("Gemini returned an empty response")
    return response.text


def summarize_new_products(new_rows: list[dict], model: str = GEMINI_MODEL) -> list[dict]:
    """Ask Gemini for an expert-pharmacist summary of every newly added biosimilar in a
    single API call (all rows batched into one prompt, with response_schema enforcing valid
    JSON output). The free tier doesn't support the Google Search grounding tool, so this
    relies solely on the model's own training-data knowledge - summaries may be thin or
    out of date for very recent approvals. Requires the GEMINI_API_KEY environment variable.
    Returns each row with 'pharmacist_summary' added.

    Transient rate-limit/server errors are retried with backoff; quota-exhaustion errors
    (a hard daily/plan cap) fail fast instead, since retrying can't fix those.
    """
    if not new_rows:
        return []

    client = genai.Client()
    response = _generate_with_retry(
        client,
        model=model,
        contents=_pharmacist_prompt(new_rows),
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=SUMMARY_SCHEMA,
        ),
    )
    parsed = json.loads(_response_text(response))

    summaries = {
        item["biosimilar_name"]: item["pharmacist_summary"]
        for item in parsed.get("summaries", [])
    }

    return [
        {**row, "pharmacist_summary": summaries.get(row["biosimilar_name"], "")}
        for row in new_rows
    ]


def _format_more_information(links: list[dict]) -> str:
    """Render a row's 'more_information' FDA reference links as plaintext bullets."""
    usable = [link for link in links if link.get("url")]
    if not usable:
        return "    (no reference material provided)"
    return "\n".join(f"    - {link['text']}: {link['url']}" for link in usable)


def _format_more_information_html(links: list[dict]) -> str:
    """Render a row's 'more_information' FDA reference links as an HTML list."""
    usable = [link for link in links if link.get("url")]
    if not usable:
        return '<p style="margin:4px 0 0;color:#6b7280;font-size:13px;">No reference material provided.</p>'
    items = "".join(
        f'<li style="margin-bottom:4px;">'
        f'<a href="{html_escape(link["url"])}" style="color:#2563eb;text-decoration:none;">'
        f'{html_escape(link["text"])}</a></li>'
        for link in usable
    )
    return f'<ul style="margin:4px 0 0;padding-left:18px;font-size:13px;">{items}</ul>'


_DISCLAIMER_TEXT = (
    "The summaries below were generated by an AI model and have NOT been reviewed by a "
    "pharmacist. They may contain errors or omissions. Verify all clinical details against "
    "the linked FDA reference material before relying on them."
)


def build_email(rows: list[dict]) -> tuple[str, str, str]:
    """Compose a subject, plaintext body, and HTML body for emailing pharmacists about
    newly FDA-approved biosimilars.

    Every summary comes from summarize_new_products with no human review, so the AI
    disclaimer is stated up front and repeated next to each individual summary in both
    formats. Each biosimilar's FDA reference material (the table's "More Information"
    column) is linked so a pharmacist can verify anything before acting on it.
    """
    today_str = date.today().strftime("%B %d, %Y")
    subject = f"NOTICE: New FDA-Approved Biosimilar(s) - {today_str}"

    text_sections = [
        f"{today_str}\n\n"
        f"{len(rows)} new biosimilar(s) were added to the FDA's approved biosimilar "
        "product list.\n\n"
        f"IMPORTANT: {_DISCLAIMER_TEXT}"
    ]
    card_html = []
    for row in rows:
        text_sections.append(
            f"=== {row['biosimilar_name']} ===\n"
            f"Reference product: {row['reference_product']}\n"
            f"Approval date: {row['approval_date']}\n\n"
            f"AI-generated summary:\n"
            f"{row['pharmacist_summary']}\n\n"
            f"FDA reference material:\n{_format_more_information(row['more_information'])}"
        )

        summary_html = html_escape(row["pharmacist_summary"]).replace("\n", "<br>")
        card_html.append(f"""
          <tr>
            <td style="padding:0 32px 20px;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #e3e5e8;border-radius:6px;">
                <tr>
                  <td style="padding:18px 20px;">
                    <div style="font-size:16px;font-weight:bold;color:#1a3c5e;">{html_escape(row['biosimilar_name'])}</div>
                    <div style="font-size:12px;color:#6b7280;margin-top:2px;">
                      Reference product: {html_escape(row['reference_product'])} &middot; Approved {html_escape(row['approval_date'])}
                    </div>
                    <div style="margin-top:12px;">
                      <span style="display:inline-block;background-color:#eef2ff;color:#4338ca;font-size:11px;font-weight:bold;padding:2px 8px;border-radius:10px;">AI-GENERATED SUMMARY</span>
                      <div style="margin-top:8px;font-size:13px;color:#374151;line-height:1.6;">{summary_html}</div>
                    </div>
                    <div style="margin-top:14px;">
                      <strong style="font-size:13px;color:#374151;">FDA reference material:</strong>
                      {_format_more_information_html(row['more_information'])}
                    </div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>""")

    html_body = f"""\
<!doctype html>
<html>
  <body style="margin:0;padding:0;background-color:#f4f5f7;font-family:Arial, Helvetica, sans-serif;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f5f7;padding:24px 0;">
      <tr>
        <td align="center">
          <table role="presentation" width="600" cellpadding="0" cellspacing="0" style="background-color:#ffffff;border-radius:8px;overflow:hidden;">
            <tr>
              <td style="background-color:#1a3c5e;padding:20px 32px;">
                <span style="color:#ffffff;font-size:18px;font-weight:bold;">New FDA-Approved Biosimilar{'s' if len(rows) != 1 else ''}</span>
                <div style="color:#c3d0e0;font-size:12px;margin-top:2px;">{len(rows)} new biosimilar(s) &middot; {html_escape(today_str)}</div>
              </td>
            </tr>
            <tr>
              <td style="padding:20px 32px 0;">
                <div style="background-color:#fff8e1;border-left:4px solid #f5a623;padding:12px 16px;border-radius:4px;color:#7a5900;font-size:13px;line-height:1.5;">
                  <strong>AI-generated content:</strong> {_DISCLAIMER_TEXT}
                </div>
              </td>
            </tr>
            {"".join(card_html)}
            <tr>
              <td style="padding:4px 32px 24px;color:#9ca3af;font-size:11px;">
                <3 the Biosimilar Watchdog Project &middot; Aggregated from <a href="https://www.fda.gov/drugs/biosimilars/biosimilar-product-information">FDA's approved biosimilar product list</a>.
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""

    return subject, "\n\n".join(text_sections), html_body


def send_email(subject: str, text_body: str, html_body: str) -> None:
    """Send the composed pharmacist-notification email via Gmail's SMTP relay.

    Sent as multipart/alternative: clients that render HTML get the templated version,
    everything else falls back to the plaintext body.

    Requires EMAIL_FROM (a Gmail address), GMAIL_APP_PASSWORD (a 16-character Google App
    Password for that address, generated at https://myaccount.google.com/apppasswords -
    this requires 2-Step Verification to be enabled on the account, since Gmail rejects
    plain account-password logins over SMTP), and EMAIL_TO (one address, or multiple
    comma-separated addresses).

    Recipients are passed to send_message() as an explicit to_addrs list rather than via a
    To/Bcc header, so none of them can see who else is on the list. The To header is set to
    the standard "undisclosed-recipients" placeholder purely for display - it's never parsed
    for envelope recipients (which would otherwise route one copy to an empty address, since
    that placeholder has no real mailbox in it).
    """
    recipients = _parse_email_list(EMAIL_TO)

    if not EMAIL_FROM:
        raise RuntimeError("EMAIL_FROM environment variable is not set")
    if not GMAIL_APP_PASSWORD:
        raise RuntimeError("GMAIL_APP_PASSWORD environment variable is not set")
    if not recipients:
        raise RuntimeError("EMAIL_TO environment variable is not set")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = EMAIL_FROM
    message["To"] = "undisclosed-recipients:;"
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")

    with smtplib.SMTP(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT) as smtp:
        smtp.starttls()
        smtp.login(EMAIL_FROM, GMAIL_APP_PASSWORD)
        smtp.send_message(message, from_addr=EMAIL_FROM, to_addrs=recipients)


def main() -> None:
    new_rows = sync_and_diff()
    if not new_rows:
        return
    subject, text_body, html_body = build_email(summarize_new_products(new_rows))
    send_email(subject, text_body, html_body)
    print(f"Sent email to {', '.join(_parse_email_list(EMAIL_TO))}: {subject}")


if __name__ == "__main__":
    main()
