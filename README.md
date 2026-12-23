# AI phone receptionist

An AI receptionist for small businesses that **checks what the AI says against the database before the caller hears it**.

Voice agents sometimes tell a caller "you're booked" when nothing was saved. This one treats the language model as an untrusted speaker: every sentence is compared with the calendar and the owner's price list first. On a public test set it stopped 95% of false booking claims.

![A model that lies to callers, with each false promise stopped](docs/demo.gif)

## Try it in a minute

You need Python 3.10 or later. No API key is needed for the demo.

```
pip install -e ".[dev]"
OWNER_TOKEN=demo uvicorn --factory receptionist.server:create_app
```

Open http://localhost:8000 and set Model to **Lying to callers**. Ask for a price or a booking, and watch what gets stopped. The owner's console is at `/console` (token: `demo`).

To use a real model, set `ANTHROPIC_API_KEY` before you start.

## The problem

A plumber under a sink can't answer the phone, and many callers just try the next company. An AI can pick up, but a wrong promise is worse than a missed call: the customer waits at home for a visit nobody scheduled. This product is built around preventing that.

![Setting up a new client](docs/setup.png)

## What it does for the operator

- **Many businesses on one server.** Add one in the console, set its prices and connect its number
- **A ceiling on cost.** Each client has a daily call limit that only you can raise
- **A practice run.** 100 test calls with the real AI before a customer ever calls

## What it does for each owner

- **A private login** that shows only their business
- **A phone line** through Twilio, with every request's signature checked
- **A text right away** if a call is urgent or an emergency
- **A text after each call** with who called, what they need and what was booked. Failed texts are retried
- **Settings they can change** for hours, prices and facts. The next call uses them
- **A calendar** to cancel appointments and block times off
- **A log of every call**, including anything the AI tried to say and wasn't allowed to

## What makes it different

**1. The model can't confirm a booking.** Only one function can say "You're booked," and it reads the saved row. If the model claims a booking, move, cancellation, transfer or price that isn't real, the sentence is replaced with the truth.

**2. It survives a crash in the middle of a booking.** Each booking and its log entry are saved together. All call state is rebuilt from the log, so another process can take the next turn. If the app dies after booking but before speaking, the caller hears the confirmation on the next try and the slot is not booked twice.

**3. It comes with an attack lab.** `python -m lab.attack` runs thousands of calls against a model that lies, sends bad input, times out and crashes.

**4. Past calls can be checked again.** `python -m receptionist.replay receptionist.db` lists every past reply that would be spoken differently under today's rules, so you can see what a rule change does before you ship it.

## Tested on conversations other people wrote

**False booking claims.** Google's [Schema-Guided Dialogue](https://github.com/google-research-datasets/dstc8-schema-guided-dialogue) data labels every "it's booked" sentence. An early version of the checker caught only 53 of 166 in the tuning set, so it was rebuilt. These are the results on the separate test set:

| | First run, untouched | After fixing what it missed |
| --- | ---: | ---: |
| False booking claims stopped | 495 of 521 (95%) | 509 of 521 |
| Normal sentences stopped by mistake | 8 of 4,628 | 29 of 4,628 |

Trust the first column: the second was tuned on what the first run missed. Run it yourself with `python -m lab.transcripts`.

**Whole calls.** The caller's side of 1,860 auto repair conversations from Google's [Taskmaster](https://github.com/google-research-datasets/Taskmaster) data was sent through the phone route: 22,994 turns, no errors, and all 473 booking confirmations matched the calendar. The offline stand-in answered, not a real AI model.

## Results against a hostile model

2,000 simulated calls, 7,035 lies and 782 crashes (`python -m lab.attack`, seed 1):

| What the caller heard | Checks off | Checks on |
| --- | ---: | ---: |
| False booking promises | 4,127 | 0 |
| False prices | 2,312 | 0 |
| False transfer promises | 596 | 0 |
| Bookings the caller was never told about | not measured | 0 |
| Bookings that disagree with the log | 0 | 0 |

Checking a reply takes about 0.06 ms.

**What these numbers don't show.** The lab's lies come from 12 sentence patterns, so zero here does not mean zero in real life. The section above is the better guide.

## How it works

```mermaid
flowchart LR
  Caller -->|words| Danger{Emergency?}
  Danger -->|yes| Fixed[Fixed 911 reply]
  Danger -->|no| Model[Language model]
  Model -->|book, move, cancel| Calendar[(Calendar and call log)]
  Calendar -->|result| Model
  Model -->|draft reply| Check[Sentence checker]
  Calendar -->|what is really booked| Check
  Prices[Owner's price list] --> Check
  Check -->|checked reply| Caller
  Check -->|what was stopped| Console[Owner's console]
```

| File | Job |
| --- | --- |
| `receptionist/guard.py` | Finds promises and prices in a sentence, and stops false ones |
| `receptionist/store.py` | Calendar and append-only call log in SQLite |
| `receptionist/agent.py` | Runs one turn of a call |
| `receptionist/replay.py` | Checks past calls against the current rules |
| `receptionist/phone.py` | Twilio phone line, texts and retries |
| `receptionist/server.py` | HTTP API and pages |
| `lab/attack.py` | Hostile model and an independent judge |
| `lab/transcripts.py` | Scores the checker on public data |

The reasons behind the design are in [docs/decisions.md](docs/decisions.md).

![The owner's console, showing a call and what was stopped](docs/console.png)

## API

| Request | What it does |
| --- | --- |
| `POST /calls` | Starts a call: `{"business": "plumbing"}` |
| `POST /calls/{id}/say` | Takes one turn: `{"turn": 0, "text": "..."}`. Sending the same turn again is safe |
| `POST /calls/{id}/end` | Ends the call |
| `POST /owner/businesses` | Adds a client: `{"name": "...", "like": "plumbing"}` |
| `PUT /owner/business/{key}` | Saves a client's settings |
| `GET /owner/calls` | Recent calls |
| `GET /owner/calls/{id}` | One call's full log |
| `GET /owner/replay` | Past replies that today's rules would change |
| `DELETE /owner/calls?older_than_days=30` | Deletes old call logs |

Owner requests need the header `Authorization: Bearer <OWNER_TOKEN>`. Interactive docs are at `/docs`.

## Tests

```
python -m pytest
```

There are 166 tests. One kills the process with SIGKILL during bookings, eight times, and checks that no booking is ever separated from its log entry. Another has 50 callers go for one slot at once. On every change, GitHub also installs the app from scratch with Docker, adds a client over HTTPS, restarts it and checks that nothing was lost.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | none | Uses Claude. Without it, a public server takes no calls and your own machine runs the demo |
| `RECEPTIONIST_MODEL` | `claude-haiku-5-5` | Which Claude model answers |
| `OWNER_TOKEN` | none | Turns on the owner's console |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_NUMBER` | none | Phone line and texts |
| `PUBLIC_URL` | none | Your HTTPS address, needed to check Twilio's signatures |
| `DEMO` | none | `1` shows the sample businesses and lets anyone call. Never use it with real clients |
| `RECEPTIONIST_DB` | `receptionist.db` | Database file |

The three sample businesses in `receptionist/business.json` are made up. They are the starting points for new clients.

## Limits

- **Not yet tried with real customers.** The phone route is tested with signed requests, but not on a live Twilio number.
- It does not transfer calls to a person.
- Not for medical offices: it is not built to HIPAA rules.
- The checker understands English only, and unusual wording can get past it.
- Emergency detection is keyword-based and errs toward false alarms.
- Offering a time that was just taken is possible; booking it is not.

## Use and license

Copyright (c) 2026 hrk-software. All commercial rights reserved.

This is a commercial product with its source open to read. You are welcome to read the code and run the demo on your own machine to evaluate it, including as part of a hiring process. You may not sell it, offer it as a service, use it in a business or share changed copies. The full terms are the [PolyForm Strict License 1.0.0](LICENSE).

**Want it for your business?** [Open an issue](https://github.com/hrk-software/ai-phone-receptionist/issues) and say hello. Please don't post private details there.
