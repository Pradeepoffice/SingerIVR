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

Upload the recordings (mp3 or wav) to an HTTPS location that Plivo can download from
without logging in. Default file names:

| Prompt | Default file | Env var to override with a full URL |
|---|---|---|
| P00 Welcome | `P00_welcome.mp3` | `PROMPT_P00` |
| P01 Caller type | `P01_caller_type.mp3` | `PROMPT_P01` |
| P02 Language | `P02_language.mp3` | `PROMPT_P02` |
| P03 English | `P03_service_EN.mp3` | `PROMPT_P03_EN` |
| P03 Hindi | `P03_service_HI.mp3` | `PROMPT_P03_HI` |
| P03 Telugu | `P03_service_TE.mp3` | `PROMPT_P03_TE` |
| P03 Malayalam | `P03_service_ML.mp3` | `PROMPT_P03_ML` |
| P03 Tamil | `P03_service_TA.mp3` | `PROMPT_P03_TA` |
| Invalid option (optional) | — (English TTS used) | `PROMPT_INVALID` |
| No input (optional) | — (English TTS used) | `PROMPT_NO_INPUT` |
| Agents busy (optional) | — (English TTS used) | `PROMPT_AGENTS_BUSY` |
| Please hold (optional) | — (silent) | `PROMPT_TRANSFER` |

- **Files in one folder with these names:** set only `PROMPT_BASE_URL` (the folder URL).
- **Files with their own URLs:** set the `PROMPT_*` variable for each one.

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
