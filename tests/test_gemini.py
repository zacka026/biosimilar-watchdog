import json

import pytest
from google.genai import errors, types

import biosimilar
from conftest import make_row


# --- _pharmacist_prompt ---------------------------------------------------

def test_pharmacist_prompt_includes_row_details():
    rows = [make_row("Examplezumab-abcd", reference_product="Example (exampleumab)")]
    prompt = biosimilar._pharmacist_prompt(rows)

    assert "Examplezumab-abcd" in prompt
    assert "Example (exampleumab)" in prompt
    assert "https://www.fda.gov/Examplezumab-abcd.pdf" in prompt


def test_pharmacist_prompt_flags_missing_reference_links():
    rows = [make_row("Foo", links=[])]
    prompt = biosimilar._pharmacist_prompt(rows)
    assert "none provided" in prompt


def test_pharmacist_prompt_tells_model_it_has_no_internet_access():
    prompt = biosimilar._pharmacist_prompt([make_row("Foo")])
    assert "no access to search or the internet" in prompt
    assert "say so explicitly rather than guessing" in prompt


# --- _retry_delay_seconds --------------------------------------------------

def _client_error(details):
    return errors.ClientError(429, details, None)


def test_retry_delay_seconds_reads_top_level_details():
    e = _client_error({"details": [{"retryDelay": "13s"}]})
    assert biosimilar._retry_delay_seconds(e) == 13.0


def test_retry_delay_seconds_reads_error_wrapped_details():
    e = _client_error({"error": {"details": [{"retryDelay": "7s"}]}})
    assert biosimilar._retry_delay_seconds(e) == 7.0


def test_retry_delay_seconds_none_when_no_retry_info():
    e = _client_error(
        {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.Help"}]}}
    )
    assert biosimilar._retry_delay_seconds(e) is None


def test_retry_delay_seconds_none_for_malformed_delay():
    e = _client_error({"details": [{"retryDelay": "not-a-number-s"}]})
    assert biosimilar._retry_delay_seconds(e) is None


# --- _generate_with_retry ---------------------------------------------------

class FakeModels:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def generate_content(self, **kwargs):
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class FakeClient:
    def __init__(self, responses):
        self.models = FakeModels(responses)


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    monkeypatch.setattr(biosimilar.time, "sleep", lambda _seconds: None)


def test_generate_with_retry_succeeds_first_try():
    client = FakeClient(["ok"])
    assert biosimilar._generate_with_retry(client) == "ok"
    assert client.models.calls == 1


def test_generate_with_retry_retries_server_error_then_succeeds():
    client = FakeClient([errors.ServerError(503, {"error": {}}, None), "ok"])
    assert biosimilar._generate_with_retry(client) == "ok"
    assert client.models.calls == 2


def test_generate_with_retry_gives_up_after_max_attempts():
    err = errors.ServerError(503, {"error": {}}, None)
    client = FakeClient([err, err, err])
    with pytest.raises(errors.ServerError):
        biosimilar._generate_with_retry(client)
    assert client.models.calls == biosimilar._MAX_ATTEMPTS


def test_generate_with_retry_retries_429_with_retry_info():
    throttled = errors.ClientError(
        429, {"error": {"details": [{"retryDelay": "1s"}]}}, None
    )
    client = FakeClient([throttled, "ok"])
    assert biosimilar._generate_with_retry(client) == "ok"
    assert client.models.calls == 2


def test_generate_with_retry_fails_fast_on_quota_exhaustion_429():
    quota_exhausted = errors.ClientError(
        429,
        {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.Help"}]}},
        None,
    )
    client = FakeClient([quota_exhausted])
    with pytest.raises(RuntimeError, match="quota exhausted"):
        biosimilar._generate_with_retry(client)
    assert client.models.calls == 1


def test_generate_with_retry_exhausted_throttle_raises_original_error():
    throttled = errors.ClientError(
        429, {"error": {"details": [{"retryDelay": "1s"}]}}, None
    )
    client = FakeClient([throttled, throttled, throttled])
    with pytest.raises(errors.ClientError):
        biosimilar._generate_with_retry(client)
    assert client.models.calls == biosimilar._MAX_ATTEMPTS


def test_generate_with_retry_does_not_retry_non_retryable_client_error():
    bad_request = errors.ClientError(400, {"error": {}}, None)
    client = FakeClient([bad_request])
    with pytest.raises(errors.ClientError):
        biosimilar._generate_with_retry(client)
    assert client.models.calls == 1


# --- _response_text --------------------------------------------------------

def make_gemini_response(text="", finish_reason=None, has_candidates=True, prompt_feedback=None):
    class Candidate:
        pass

    class Response:
        pass

    response = Response()
    response.text = text
    response.prompt_feedback = prompt_feedback
    if has_candidates:
        candidate = Candidate()
        candidate.finish_reason = finish_reason
        response.candidates = [candidate]
    else:
        response.candidates = []
    return response


def test_response_text_returns_text_on_clean_stop():
    response = make_gemini_response(text="hello", finish_reason=types.FinishReason.STOP)
    assert biosimilar._response_text(response) == "hello"


def test_response_text_returns_text_when_finish_reason_unset():
    response = make_gemini_response(text="hello", finish_reason=None)
    assert biosimilar._response_text(response) == "hello"


def test_response_text_raises_on_no_candidates():
    response = make_gemini_response(has_candidates=False, prompt_feedback="BLOCKED")
    with pytest.raises(ValueError, match="no candidates"):
        biosimilar._response_text(response)


def test_response_text_raises_on_unclean_finish():
    response = make_gemini_response(text="partial", finish_reason=types.FinishReason.SAFETY)
    with pytest.raises(ValueError, match="did not finish cleanly"):
        biosimilar._response_text(response)


def test_response_text_raises_on_empty_text():
    response = make_gemini_response(text="", finish_reason=types.FinishReason.STOP)
    with pytest.raises(ValueError, match="empty response"):
        biosimilar._response_text(response)


# --- summarize_new_products --------------------------------------------------

def test_summarize_new_products_returns_empty_list_without_calling_gemini(monkeypatch):
    def boom():
        raise AssertionError("genai.Client() should not be constructed for an empty batch")

    monkeypatch.setattr(biosimilar.genai, "Client", boom)
    assert biosimilar.summarize_new_products([]) == []


def test_summarize_new_products_attaches_matching_summaries(monkeypatch):
    rows = [make_row("Foo"), make_row("Bar")]
    payload = json.dumps(
        {
            "summaries": [
                {"biosimilar_name": "Foo", "pharmacist_summary": "Foo summary."},
                {"biosimilar_name": "Bar", "pharmacist_summary": "Bar summary."},
            ]
        }
    )
    response = make_gemini_response(text=payload, finish_reason=types.FinishReason.STOP)
    fake_client = FakeClient([response])
    monkeypatch.setattr(biosimilar.genai, "Client", lambda: fake_client)

    result = biosimilar.summarize_new_products(rows)

    assert result[0]["pharmacist_summary"] == "Foo summary."
    assert result[1]["pharmacist_summary"] == "Bar summary."
    # Original row fields are preserved alongside the new summary.
    assert result[0]["biosimilar_name"] == "Foo"


def test_summarize_new_products_defaults_missing_summary_to_empty_string(monkeypatch):
    rows = [make_row("Foo"), make_row("Bar")]
    payload = json.dumps(
        {"summaries": [{"biosimilar_name": "Foo", "pharmacist_summary": "Foo summary."}]}
    )
    response = make_gemini_response(text=payload, finish_reason=types.FinishReason.STOP)
    fake_client = FakeClient([response])
    monkeypatch.setattr(biosimilar.genai, "Client", lambda: fake_client)

    result = biosimilar.summarize_new_products(rows)

    assert result[1]["biosimilar_name"] == "Bar"
    assert result[1]["pharmacist_summary"] == ""
