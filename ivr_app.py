"""
Plivo IVR for the 1800-103-3474 helpline.

Call flow
  P00 Welcome
  P01 Caller type        1 Customer, 2 Dealer
  P02 Language           1 English, 2 Hindi, 3 Telugu, 4 Malayalam, 5 Tamil
  P03-xx Service menu    1 Complaint registration, 2 Complaint status, 3 Other enquiry
  -> transfer to the agent / queue for (service, language), carrying the caller
     type, language and service as SIP headers so your contact centre can apply
     the language skill.

Deploy: push to GitHub, create a Render web service from it (render.yaml is included).
Plivo:  Answer URL = https://<your-service>.onrender.com/ivr/answer  (POST)
Local:  pip install -r requirements.txt && python ivr_app.py
"""

import logging
import os
from urllib.parse import urlencode

from flask import Flask, Response, abort, request
from plivo import plivoxml
from plivo.utils import validate_v3_signature

# --------------------------------------------------------------------------
# CONFIGURATION
# Everything here can be set from Render's Environment tab, so you do not
# need to edit code to change prompts or agent numbers.
# --------------------------------------------------------------------------

def env(name, default=""):
    value = os.environ.get(name, "").strip()
    return value if value else default


# Public HTTPS address of THIS app. On Render this is filled automatically from
# RENDER_EXTERNAL_URL (https://<service>.onrender.com). Set PUBLIC_BASE_URL only
# if you put a custom domain in front of it.
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", env("RENDER_EXTERNAL_URL", "http://localhost:5000")).rstrip("/")

# Plivo auth token: when set, every webhook's X-Plivo-Signature-V3 is checked.
PLIVO_AUTH_TOKEN = env("PLIVO_AUTH_TOKEN")

# Caller ID shown to agents on transfer. Empty = pass the caller's own number.
TRANSFER_CALLER_ID = env("TRANSFER_CALLER_ID")

# Folder (HTTPS) that holds your recordings. Each prompt below is
# <PROMPT_BASE_URL>/<file name> unless you set PROMPT_<ID> to a full URL.
PROMPT_BASE_URL = env("PROMPT_BASE_URL", "https://prompts.example.com/ivr").rstrip("/")

LANGUAGES = {          # key pressed at P02 -> language code
    "1": "EN",
    "2": "HI",
    "3": "TE",
    "4": "ML",
    "5": "TA",
}

# Default file names. Override any one with an environment variable named
# PROMPT_<ID> (dash becomes underscore), e.g.
#   PROMPT_P00=https://cdn.example.com/audio/welcome.mp3
#   PROMPT_P03_HI=https://cdn.example.com/audio/service_hindi.mp3
DEFAULT_PROMPT_FILES = {
    "P00": "P00_welcome.mp3",
    "P01": "P01_caller_type.mp3",
    "P02": "P02_language.mp3",
    **{f"P03-{lang}": f"P03_service_{lang}.mp3" for lang in LANGUAGES.values()},
}

# System prompts. Each can be set per language with PROMPT_<ID>_<LANG>
# (e.g. PROMPT_INVALID_HI) and/or once for all languages with PROMPT_<ID>.
# Lookup: caller's language -> generic -> English -> English text-to-speech.
SYSTEM_PROMPTS = [
    "INVALID",      # "Sorry, that is not a valid option."
    "NO_INPUT",     # "We did not receive any input."
    "EXCEED",       # "You have exceeded the maximum attempts" (played after the last failed try)
    "TRANSFER",     # played just before transferring, e.g. "calls are recorded for quality"
    "HOLD",         # played to the caller, looping, while the agent's phone rings
    "AGENTS_BUSY",  # "All our agents are busy, please call again later."
]

# Language used for system prompts before the caller has chosen one (P00-P02).
DEFAULT_PROMPT_LANG = env("DEFAULT_PROMPT_LANG", "EN")

# What to do after MAX_ATTEMPTS failed tries: "transfer" to an agent, or "hangup".
MAX_ATTEMPTS_ACTION = env("MAX_ATTEMPTS_ACTION", "transfer").lower()

FALLBACK_TEXT = {
    "INVALID": "Sorry, that is not a valid option.",
    "NO_INPUT": "We did not receive any input.",
    "AGENTS_BUSY": "All our agents are busy right now. Please call again later. Thank you.",
}

CALLER_TYPES = {"1": "customer", "2": "dealer"}

SERVICES = {           # key pressed at P03 -> service code
    "1": "complaint_registration",
    "2": "complaint_status",
    "3": "other_enquiry",
}

# Transfer destinations.
#   "sip:..."  -> SIP endpoint / contact-centre queue (gets X-PH-* headers)
#   "+91..."   -> phone number
#   "https://..." -> hand the call to another Plivo webhook (e.g. a voicebot):
#                 Plivo is redirected there and runs the XML it returns
#   several, comma-separated -> ring together, first to answer gets the call
#                 (numbers / SIP only; a URL route takes a single URL)
#
# Lookup order for a call:
#   1. ROUTE_<SERVICE>_<LANG>   e.g. ROUTE_COMPLAINT_REGISTRATION_HI
#   2. ROUTE_<SERVICE>          e.g. ROUTE_COMPLAINT_REGISTRATION
#   3. ROUTE_DEFAULT
def route_for(service, lang):
    return (env(f"ROUTE_{service.upper()}_{lang}")
            or env(f"ROUTE_{service.upper()}")
            or env("ROUTE_DEFAULT"))


# When a route is a URL, add the IVR's choices to it as query parameters
# (ivr_caller_type, ivr_language, ivr_service) so the voicebot can use them.
HANDOFF_PASS_CONTEXT = env("HANDOFF_PASS_CONTEXT", "true").lower() in ("1", "true", "yes")

# Where a caller goes after failing a menu MAX_ATTEMPTS times.
FALLBACK_SERVICE = "other_enquiry"
FALLBACK_LANGUAGE = "EN"
FALLBACK_CALLER_TYPE = "customer"

MAX_ATTEMPTS = int(env("MAX_ATTEMPTS", "3"))            # tries per menu
DIGIT_TIMEOUT_SEC = int(env("DIGIT_TIMEOUT_SEC", "5"))  # wait for a key press
RING_TIMEOUT_SEC = int(env("RING_TIMEOUT_SEC", "45"))   # agent ring time

# --------------------------------------------------------------------------

app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ivr")


# ---------- helpers -------------------------------------------------------

def _absolute(value):
    if not value:
        return None
    return value if value.startswith("http") else f"{PROMPT_BASE_URL}/{value}"


def prompt_url(prompt_id, lang=None):
    """URL for a prompt, or None. Menu prompts (P00, P03-HI, ...) come from
    PROMPT_<ID> or the default file name; system prompts are looked up per language."""
    key = "PROMPT_" + prompt_id.replace("-", "_")
    if prompt_id not in SYSTEM_PROMPTS:
        return _absolute(env(key, DEFAULT_PROMPT_FILES.get(prompt_id) or ""))
    lang = lang or DEFAULT_PROMPT_LANG
    for candidate in (f"{key}_{lang}", key, f"{key}_EN"):
        url = _absolute(env(candidate))
        if url:
            return url
    return None


def add_prompt(parent, prompt_id, lang=None, loop=None):
    """Play the recording, or speak the English fallback text if none is configured."""
    url = prompt_url(prompt_id, lang)
    if url:
        parent.add(plivoxml.PlayElement(url, loop=loop))
    elif FALLBACK_TEXT.get(prompt_id):
        parent.add(plivoxml.SpeakElement(FALLBACK_TEXT[prompt_id]))


def url_for_step(path, **params):
    params = {k: v for k, v in params.items() if v is not None}
    query = f"?{urlencode(params)}" if params else ""
    return f"{PUBLIC_BASE_URL}{path}{query}"


def xml(resp):
    return Response(resp.to_string(), mimetype="application/xml")


def menu(prompt_id, handler_path, attempt, **state):
    """A one-digit DTMF menu. On timeout, Plivo falls through to the redirect,
    which re-enters the same handler with no digits (= counted as no input)."""
    resp = plivoxml.ResponseElement()
    action = url_for_step(handler_path, attempt=attempt, **state)
    get_input = plivoxml.GetInputElement(
        action=action,
        method="POST",
        input_type="dtmf",
        num_digits=1,
        digit_end_timeout=DIGIT_TIMEOUT_SEC,
        redirect=True,
    )
    add_prompt(get_input, prompt_id)
    resp.add(get_input)
    resp.add(plivoxml.RedirectElement(action + ("&" if "?" in action else "?") + "noinput=1",
                                      method="POST"))
    return xml(resp)


def retry_or_fallback(menu_path, attempt, reason, **state):
    """Wrong / missing key: replay the menu, or send to an agent after MAX_ATTEMPTS."""
    resp = plivoxml.ResponseElement()
    lang = state.get("lang")
    add_prompt(resp, "NO_INPUT" if reason == "noinput" else "INVALID", lang)
    if attempt >= MAX_ATTEMPTS:
        log.info("call=%s max attempts reached at %s, action=%s",
                 call_uuid(), menu_path, MAX_ATTEMPTS_ACTION)
        add_prompt(resp, "EXCEED", lang)
        if MAX_ATTEMPTS_ACTION == "hangup":
            resp.add(plivoxml.HangupElement())
            return xml(resp)
        return transfer(resp,
                        state.get("ct") or FALLBACK_CALLER_TYPE,
                        state.get("lang") or FALLBACK_LANGUAGE,
                        FALLBACK_SERVICE)
    resp.add(plivoxml.RedirectElement(url_for_step(menu_path, attempt=attempt + 1, **state),
                                      method="POST"))
    return xml(resp)


def transfer(resp, caller_type, lang, service):
    destinations = route_for(service, lang)
    log.info("call=%s from=%s caller_type=%s lang=%s service=%s -> %s",
             call_uuid(), request.values.get("From"), caller_type, lang, service, destinations)

    if not destinations:
        log.error("call=%s no ROUTE_* configured for %s/%s", call_uuid(), service, lang)
        add_prompt(resp, "AGENTS_BUSY", lang)
        resp.add(plivoxml.HangupElement())
        return xml(resp)

    add_prompt(resp, "TRANSFER", lang)

    first = destinations.split(",")[0].strip()
    if first.startswith(("https://", "http://")):
        return handoff(resp, first, caller_type, lang, service)

    dial = plivoxml.DialElement(
        action=url_for_step("/ivr/after-dial", lang=lang),
        method="POST",
        dial_music=url_for_step("/ivr/hold", lang=lang) if prompt_url("HOLD", lang) else None,
        timeout=RING_TIMEOUT_SEC,
        caller_id=TRANSFER_CALLER_ID or request.values.get("From"),
        redirect=True,
    )
    # Plivo prefixes these with X-PH- on the SIP INVITE, e.g. X-PH-Language: HI
    sip_headers = (f"CallerType={caller_type},Language={lang},Service={service},"
                   f"IvrCallId={call_uuid() or 'na'}")
    for dest in (d.strip() for d in destinations.split(",") if d.strip()):
        if dest.startswith("sip:"):
            dial.add(plivoxml.UserElement(dest, sip_headers=sip_headers))
        else:
            dial.add(plivoxml.NumberElement(dest))
    resp.add(dial)
    return xml(resp)


def handoff(resp, url, caller_type, lang, service):
    """Pass the live call to another Plivo webhook (e.g. a voicebot). Plivo POSTs
    the usual call parameters (CallUUID, From, To, ...) to that URL and runs the
    XML it returns; the IVR is out of the call from here on."""
    if HANDOFF_PASS_CONTEXT:
        context = urlencode({"ivr_caller_type": caller_type, "ivr_language": lang,
                             "ivr_service": service})
        url = f"{url}{'&' if '?' in url else '?'}{context}"
    log.info("call=%s handoff -> %s", call_uuid(), url)
    resp.add(plivoxml.RedirectElement(url, method="POST"))
    return xml(resp)


def call_uuid():
    return request.values.get("CallUUID")


@app.before_request
def verify_plivo_signature():
    if not PLIVO_AUTH_TOKEN or request.path == "/health":
        return
    sig = request.headers.get("X-Plivo-Signature-V3")
    nonce = request.headers.get("X-Plivo-Signature-V3-Nonce")
    if not sig or not nonce:
        abort(403)
    params = request.form.to_dict() if request.method == "POST" else {}
    # Plivo signs the URL it called (your public URL), so rebuild it from PUBLIC_BASE_URL.
    full_path = request.full_path.rstrip("?")
    if not validate_v3_signature(request.method, PUBLIC_BASE_URL + full_path,
                                 nonce, PLIVO_AUTH_TOKEN, sig, params):
        log.warning("bad Plivo signature on %s", request.path)
        abort(403)


# ---------- call flow -----------------------------------------------------

@app.route("/ivr/answer", methods=["GET", "POST"])
def answer():
    """P00 Welcome -> P01."""
    log.info("call=%s incoming from=%s to=%s", call_uuid(),
             request.values.get("From"), request.values.get("To"))
    resp = plivoxml.ResponseElement()
    add_prompt(resp, "P00")
    resp.add(plivoxml.RedirectElement(url_for_step("/ivr/caller-type", attempt=1), method="POST"))
    return xml(resp)


@app.route("/ivr/caller-type", methods=["POST"])
def caller_type_menu():
    """P01: 1 Customer, 2 Dealer."""
    attempt = int(request.args.get("attempt", 1))
    return menu("P01", "/ivr/caller-type/selected", attempt)


@app.route("/ivr/caller-type/selected", methods=["POST"])
def caller_type_selected():
    attempt = int(request.args.get("attempt", 1))
    digit = request.values.get("Digits", "")
    if request.args.get("noinput") or not digit:
        return retry_or_fallback("/ivr/caller-type", attempt, "noinput")
    if digit not in CALLER_TYPES:
        return retry_or_fallback("/ivr/caller-type", attempt, "invalid")
    resp = plivoxml.ResponseElement()
    resp.add(plivoxml.RedirectElement(
        url_for_step("/ivr/language", attempt=1, ct=CALLER_TYPES[digit]), method="POST"))
    return xml(resp)


@app.route("/ivr/language", methods=["POST"])
def language_menu():
    """P02: 1 EN, 2 HI, 3 TE, 4 ML, 5 TA."""
    attempt = int(request.args.get("attempt", 1))
    return menu("P02", "/ivr/language/selected", attempt, ct=request.args.get("ct"))


@app.route("/ivr/language/selected", methods=["POST"])
def language_selected():
    attempt = int(request.args.get("attempt", 1))
    ct = request.args.get("ct")
    digit = request.values.get("Digits", "")
    if request.args.get("noinput") or not digit:
        return retry_or_fallback("/ivr/language", attempt, "noinput", ct=ct)
    if digit not in LANGUAGES:
        return retry_or_fallback("/ivr/language", attempt, "invalid", ct=ct)
    resp = plivoxml.ResponseElement()
    resp.add(plivoxml.RedirectElement(
        url_for_step("/ivr/service", attempt=1, ct=ct, lang=LANGUAGES[digit]), method="POST"))
    return xml(resp)


@app.route("/ivr/service", methods=["POST"])
def service_menu():
    """P03-xx: 1 Complaint registration, 2 Complaint status, 3 Other enquiry."""
    attempt = int(request.args.get("attempt", 1))
    lang = request.args.get("lang", FALLBACK_LANGUAGE)
    return menu(f"P03-{lang}", "/ivr/service/selected", attempt,
                ct=request.args.get("ct"), lang=lang)


@app.route("/ivr/service/selected", methods=["POST"])
def service_selected():
    attempt = int(request.args.get("attempt", 1))
    ct = request.args.get("ct")
    lang = request.args.get("lang", FALLBACK_LANGUAGE)
    digit = request.values.get("Digits", "")
    if request.args.get("noinput") or not digit:
        return retry_or_fallback("/ivr/service", attempt, "noinput", ct=ct, lang=lang)
    if digit not in SERVICES:
        return retry_or_fallback("/ivr/service", attempt, "invalid", ct=ct, lang=lang)
    service = SERVICES[digit]
    # Hook for self-service complaint status: look up the caller here
    # (e.g. by request.values["From"]) and play the result instead of
    # transferring. Until then, status calls go to an agent.
    return transfer(plivoxml.ResponseElement(), ct or FALLBACK_CALLER_TYPE, lang, service)


@app.route("/ivr/after-dial", methods=["POST"])
def after_dial():
    """Runs when the transfer ends. If no agent answered, play 'agents busy'."""
    status = request.values.get("DialStatus", "")
    log.info("call=%s dial ended status=%s", call_uuid(), status)
    resp = plivoxml.ResponseElement()
    if status != "completed":
        add_prompt(resp, "AGENTS_BUSY", request.args.get("lang"))
    resp.add(plivoxml.HangupElement())
    return xml(resp)


@app.route("/ivr/hold", methods=["GET", "POST"])
def hold():
    """Plivo fetches this (dialMusic) and plays it to the caller while agents ring."""
    resp = plivoxml.ResponseElement()
    add_prompt(resp, "HOLD", request.args.get("lang"), loop=0)  # loop until answered
    return xml(resp)


@app.route("/ivr/hangup", methods=["GET", "POST"])
def hangup():
    """Optional: set as the Plivo application's Hangup URL to log every call's end."""
    log.info("call=%s ended from=%s duration=%s cause=%s", call_uuid(),
             request.values.get("From"), request.values.get("Duration"),
             request.values.get("HangupCause"))
    return "ok"


@app.route("/health")
def health():
    return "ok"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
