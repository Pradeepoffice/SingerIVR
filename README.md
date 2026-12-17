# 1800-103-3474 IVR — Plivo + GitHub + Render

```
Customer calls 1800-103-3474  →  Plivo DID  →  Answer URL on Render
│
├─ P00 Welcome
├─ P01 Caller type      1 Customer · 2 Dealer
├─ P02 Language         1 English · 2 Hindi · 3 Telugu · 4 Malayalam · 5 Tamil
└─ P03-xx Service       1 Complaint registration · 2 Complaint status · 3 Other enquiry
                        → transfer to the agent / queue for that service + language
```

- **Wrong key:** "invalid option", then the menu plays again.
- **No key:** "no input", then the menu plays again.
- **3 failed tries:** the caller goes to an English "other enquiry" agent instead of being cut off.
- **No agent answers in 45 s:** "agents busy", then the call ends.
- **SIP transfers:** the call carries `X-PH-CallerType`, `X-PH-Language`, `X-PH-Service` and
  `X-PH-IvrCallId` headers, so your contact centre can pick an agent by language skill.

## Files

| File | What it is |
|---|---|
| `ivr_app.py` | The IVR (Flask). Plivo calls it and it sends back Plivo XML |
| `requirements.txt` | Python packages |
| `render.yaml` | Render Blueprint: service type, build/start commands, env vars |
| `.env.example` | Sample settings for running locally (never commit a real `.env`) |
| `tests/test_flow.py` | Simulates Plivo calls through every path (`pytest -q`) |

---

## Step 1: Put your prompts online

Recordings: `.wav` (8 kHz, 16-bit PCM, mono is safest) or `.mp3`, on HTTPS, and
downloadable without logging in (GitHub Pages works).

**Menu prompts:** one URL each.

| Key | Prompt |
|---|---|
| `PROMPT_P00` | Welcome |
| `PROMPT_P01` | Customer / Dealer |
| `PROMPT_P02` | Language selection |
| `PROMPT_P03_EN` … `PROMPT_P03_TA` | Service menu in each language (`EN HI TE ML TA`) |

**System prompts:** set them per language by adding `_EN`, `_HI`, `_TE`, `_ML` or `_TA`,
or once for all languages with no suffix.

| Key | When it plays |
|---|---|
| `PROMPT_INVALID_xx` | Wrong key pressed |
| `PROMPT_NO_INPUT_xx` | No key pressed |
| `PROMPT_EXCEED_xx` | After the last failed try (`MAX_ATTEMPTS`, default 3) |
| `PROMPT_TRANSFER_xx` | Just before the transfer, e.g. "calls are recorded for quality" |
| `PROMPT_HOLD_xx` | Loops to the caller while the agent's phone rings |
| `PROMPT_AGENTS_BUSY_xx` | No agent answered |

The app picks the recording in this order: the caller's language, then the version with no
suffix, then English, then English text-to-speech. Before the caller has picked a language
(P00–P02), English is used (change this with `DEFAULT_PROMPT_LANG`). So a Telugu caller
hears the English "invalid" prompt until you add `PROMPT_INVALID_TE`.

`MAX_ATTEMPTS_ACTION`: `transfer` (default) sends the caller to an agent after the Exceed
prompt. `hangup` ends the call instead.

Alternatively, put files named `P00_welcome.mp3`, `P03_service_HI.mp3` and so on in one
folder and set only `PROMPT_BASE_URL` for the menu prompts.

## Step 2: Push to GitHub

```bash
cd ivr
git init
git add .
git commit -m "Plivo IVR"
git branch -M main
git remote add origin https://github.com/<your-org>/plivo-ivr.git
git push -u origin main
```
The repo can be private. Render asks for access when you connect it.

## Step 3: Deploy on Render

1. Render dashboard → **New** → **Blueprint** → connect GitHub → pick the repo.
2. Render reads `render.yaml` and asks for the values marked `sync: false`:

   | Variable | Example |
   |---|---|
   | `PLIVO_AUTH_TOKEN` | from the Plivo console overview page |
   | `PROMPT_BASE_URL` | `https://your-prompt-host.com/ivr` |
   | `ROUTE_DEFAULT` | `+91XXXXXXXXXX` (catch-all agent number) |
   | `ROUTE_COMPLAINT_REGISTRATION` | `sip:complaints@your-cc.com` or `+91…` |
   | `ROUTE_COMPLAINT_STATUS` | … |
   | `ROUTE_OTHER_ENQUIRY` | … |
   | `TRANSFER_CALLER_ID` | leave empty to show the caller's number |

3. Click **Apply**. When the deploy finishes you get a URL like `https://plivo-ivr.onrender.com`.
4. Check it: open `https://plivo-ivr.onrender.com/health` in a browser. It should show `ok`.

You don't need to set `PUBLIC_BASE_URL`. Render gives the app its own address in
`RENDER_EXTERNAL_URL`, and the app uses that. Set `PUBLIC_BASE_URL` only if you add a
custom domain.

**Plan:** `render.yaml` uses `starter`. Free services go to sleep when idle, so the first
call after a quiet period would time out while the app wakes up.

### Per-language routing

Add more variables in Render → service → **Environment**. For each call, the app uses the
first of these that is set:

1. `ROUTE_<SERVICE>_<LANG>`, for example `ROUTE_COMPLAINT_REGISTRATION_HI=sip:complaints-hindi@cc.com`
2. `ROUTE_<SERVICE>`, for example `ROUTE_COMPLAINT_REGISTRATION=sip:complaints@cc.com`
3. `ROUTE_DEFAULT`

Services: `COMPLAINT_REGISTRATION`, `COMPLAINT_STATUS`, `OTHER_ENQUIRY`.
Languages: `EN`, `HI`, `TE`, `ML`, `TA`.
To ring several agents at once, separate them with commas: `+9198…,+9199…`.

**Hand the call to a voicebot:** set a route to its Plivo webhook URL, for example
`ROUTE_DEFAULT=https://doota-ext.int.meeshogcp.in/api/v1/calls/webhooks/plivo/inbound/routing/singer/cx`.
The IVR plays the transfer prompt, then sends Plivo a `<Redirect>` to that URL. Plivo POSTs the
usual call parameters (CallUUID, From, To, …) there and runs the XML it returns. The IVR adds
`ivr_caller_type`, `ivr_language` and `ivr_service` to the URL as query parameters. Set
`HANDOFF_PASS_CONTEXT=false` to send the URL unchanged. A URL route takes one URL, with no commas.

Changing a variable restarts the service. No code change is needed.

## Step 4: Connect the Plivo DID

1. Plivo console → **Voice → Applications → XML → Add New Application**
   - Name: `Helpline IVR`
   - **Answer URL:** `https://plivo-ivr.onrender.com/ivr/answer`, method **POST**
   - **Hangup URL** (optional, for call-end logs): `https://plivo-ivr.onrender.com/ivr/hangup`, POST
2. **Phone Numbers** → open your DID → Application Type **XML Application** →
   select `Helpline IVR` → **Update**.
3. Call the DID. To follow the call, open Render → service → **Logs**. Every step is logged
   with the CallUUID, the caller's number, and the language and service chosen.

### The 1800 number

1800-103-3474 comes from your Indian carrier. Have the carrier forward it to the Plivo DID
(or send it over a SIP trunk). Plivo then runs this IVR on the DID.

## Updating

Edit, then `git push`. Render redeploys automatically (`autoDeploy: true`).

## Run locally (optional)

```bash
pip install -r requirements.txt
cp .env.example .env          # fill in, then:
set -a; source .env; set +a
python ivr_app.py             # http://localhost:5000
pytest -q                     # runs the call-flow tests
```
To test with a real call, expose the app with ngrok and set `PUBLIC_BASE_URL` to the ngrok URL.

## Not done yet

- **Complaint status self-service:** option 2 currently goes to an agent. The hook is
  marked in `service_selected()` in `ivr_app.py`.
- **Business hours / holiday message:** add a time check in `answer()` if you need one.
