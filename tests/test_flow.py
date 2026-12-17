"""Simulates Plivo webhooks through the whole IVR. Run: pytest -q"""
import importlib
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CALL = {"CallUUID": "test-call", "From": "919999999999", "To": "18001033474"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://plivo-ivr.onrender.com")
    monkeypatch.setenv("PROMPT_BASE_URL", "https://prompts.test/ivr")
    monkeypatch.setenv("PROMPT_P03_HI", "https://cdn.test/hindi_menu.mp3")
    monkeypatch.setenv("ROUTE_DEFAULT", "+911111111111")
    monkeypatch.setenv("ROUTE_COMPLAINT_REGISTRATION", "sip:complaints@cc.test")
    monkeypatch.setenv("ROUTE_COMPLAINT_REGISTRATION_TE", "sip:complaints-te@cc.test")
    monkeypatch.delenv("PLIVO_AUTH_TOKEN", raising=False)
    import ivr_app
    importlib.reload(ivr_app)
    return ivr_app.app.test_client()


def post(client, path, **data):
    r = client.post(path, data={**CALL, **data})
    assert r.status_code == 200
    return r.data.decode()


def test_welcome_then_caller_type(client):
    body = post(client, "/ivr/answer")
    assert "https://prompts.test/ivr/P00_welcome.mp3" in body
    assert "https://plivo-ivr.onrender.com/ivr/caller-type?attempt=1" in body


def test_full_path_telugu_complaint(client):
    assert "language?attempt=1&amp;ct=dealer" in post(client, "/ivr/caller-type/selected?attempt=1", Digits="2")
    assert "lang=TE" in post(client, "/ivr/language/selected?attempt=1&ct=dealer", Digits="3")
    assert "P03_service_TE.mp3" in post(client, "/ivr/service?attempt=1&ct=dealer&lang=TE")
    body = post(client, "/ivr/service/selected?attempt=1&ct=dealer&lang=TE", Digits="1")
    assert "sip:complaints-te@cc.test" in body                     # language-specific route
    assert "Language=TE" in body and "CallerType=dealer" in body


def test_prompt_override(client):
    assert "https://cdn.test/hindi_menu.mp3" in post(client, "/ivr/service?attempt=1&ct=customer&lang=HI")


def test_route_fallbacks(client):
    body = post(client, "/ivr/service/selected?attempt=1&ct=customer&lang=HI", Digits="1")
    assert "sip:complaints@cc.test" in body                        # service-level route
    body = post(client, "/ivr/service/selected?attempt=1&ct=customer&lang=HI", Digits="3")
    assert "<Number>+911111111111</Number>" in body                # ROUTE_DEFAULT


def test_invalid_key_replays_menu(client):
    body = post(client, "/ivr/language/selected?attempt=1&ct=customer", Digits="9")
    assert "not a valid option" in body and "language?attempt=2" in body


def test_max_attempts_goes_to_agent(client):
    body = post(client, "/ivr/caller-type/selected?attempt=3&noinput=1")
    assert "<Dial" in body and "<Number>+911111111111</Number>" in body  # fallback service -> ROUTE_DEFAULT


def test_agents_busy(client):
    body = post(client, "/ivr/after-dial", DialStatus="no-answer")
    assert "agents are busy" in body and "<Hangup" in body


def test_signature_required_when_token_set(monkeypatch, client):
    import ivr_app
    monkeypatch.setattr(ivr_app, "PLIVO_AUTH_TOKEN", "secret")
    assert client.post("/ivr/answer", data=CALL).status_code == 403
    assert client.get("/health").status_code == 200


def test_valid_plivo_signature_accepted(monkeypatch, client):
    import ivr_app
    from plivo.utils.signature_v3 import construct_post_url, get_signature_v3
    monkeypatch.setattr(ivr_app, "PLIVO_AUTH_TOKEN", "secret")
    url = "https://plivo-ivr.onrender.com/ivr/answer"
    nonce = "12345"
    sig = get_signature_v3("secret", construct_post_url(url, CALL), nonce).decode()
    r = client.post("/ivr/answer", data=CALL, headers={
        "X-Plivo-Signature-V3": sig, "X-Plivo-Signature-V3-Nonce": nonce})
    assert r.status_code == 200


SINGER = "https://pradeepoffice.github.io/ivr-test-prompts-singer/"


@pytest.fixture
def singer(monkeypatch, client):
    for k, f in {
        "PROMPT_P00": "Singer_Welcome.wav", "PROMPT_P03_HI": "Singer_Menu_Option_Hindi.wav",
        "PROMPT_INVALID_EN": "SInger_invalid_E.wav", "PROMPT_INVALID_HI": "Singer_invalid_H.wav",
        "PROMPT_NO_INPUT_EN": "Singer_NoInput_E.wav", "PROMPT_NO_INPUT_HI": "Singer_NoInput_H.wav",
        "PROMPT_EXCEED_EN": "Singer_Exceed_E.wav", "PROMPT_EXCEED_HI": "Singer_Exceed_H.wav",
        "PROMPT_TRANSFER_EN": "Singer_Quality_English.wav", "PROMPT_TRANSFER_HI": "Singer_Quality_Hindi.wav",
        "PROMPT_HOLD_EN": "SInger_Hold_Queue_English.wav", "PROMPT_HOLD_HI": "SInger_Hold_Queue_Hindi.wav",
    }.items():
        monkeypatch.setenv(k, SINGER + f)
    return client


def test_system_prompt_in_callers_language(singer):
    body = post(singer, "/ivr/service/selected?attempt=1&ct=customer&lang=HI", Digits="7")
    assert "Singer_invalid_H.wav" in body


def test_system_prompt_english_before_language_chosen(singer):
    body = post(singer, "/ivr/caller-type/selected?attempt=1", Digits="9")
    assert "SInger_invalid_E.wav" in body


def test_language_without_recording_falls_back_to_english(singer):
    body = post(singer, "/ivr/service/selected?attempt=1&ct=customer&lang=TE")  # no key
    assert "Singer_NoInput_E.wav" in body


def test_exceed_then_transfer_with_quality_and_hold(singer):
    body = post(singer, "/ivr/service/selected?attempt=3&ct=customer&lang=HI&noinput=1")
    assert body.index("Singer_NoInput_H.wav") < body.index("Singer_Exceed_H.wav") \
        < body.index("Singer_Quality_Hindi.wav") < body.index("<Dial")
    assert 'dialMusic="https://plivo-ivr.onrender.com/ivr/hold?lang=HI"' in body
    hold = post(singer, "/ivr/hold?lang=HI")
    assert 'loop="0"' in hold and "SInger_Hold_Queue_Hindi.wav" in hold


def test_exceed_then_hangup(singer, monkeypatch):
    import ivr_app
    monkeypatch.setattr(ivr_app, "MAX_ATTEMPTS_ACTION", "hangup")
    body = post(singer, "/ivr/language/selected?attempt=3&ct=customer", Digits="9")
    assert "Singer_Exceed_E.wav" in body and "<Hangup" in body and "<Dial" not in body


BOT = "https://doota-ext.int.meeshogcp.in/api/v1/calls/webhooks/plivo/inbound/routing/singer/cx"


def test_url_route_hands_call_to_voicebot(singer, monkeypatch):
    monkeypatch.setenv("ROUTE_DEFAULT", BOT)
    monkeypatch.delenv("ROUTE_COMPLAINT_REGISTRATION", raising=False)
    body = post(singer, "/ivr/service/selected?attempt=1&ct=dealer&lang=HI", Digits="1")
    assert body.index("Singer_Quality_Hindi.wav") < body.index("<Redirect")
    assert (f'<Redirect method="POST">{BOT}?ivr_caller_type=dealer&amp;ivr_language=HI'
            '&amp;ivr_service=complaint_registration</Redirect>') in body
    assert "<Dial" not in body and "<Hangup" not in body


def test_url_route_without_context(singer, monkeypatch):
    import ivr_app
    monkeypatch.setenv("ROUTE_OTHER_ENQUIRY_TA", BOT)
    monkeypatch.setattr(ivr_app, "HANDOFF_PASS_CONTEXT", False)
    body = post(singer, "/ivr/service/selected?attempt=1&ct=customer&lang=TA", Digits="3")
    assert f'<Redirect method="POST">{BOT}</Redirect>' in body


def test_exceed_fallback_can_go_to_voicebot(singer, monkeypatch):
    monkeypatch.setenv("ROUTE_DEFAULT", BOT)
    body = post(singer, "/ivr/caller-type/selected?attempt=3&noinput=1")
    assert "Singer_Exceed_E.wav" in body and f"{BOT}?ivr_caller_type=customer" in body
