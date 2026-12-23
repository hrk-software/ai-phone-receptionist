# Installation

For the owner of this product and businesses with a written license. To try the demo, see the [README](../README.md).

You need about an hour, a server and a domain name. One server can run many clients.

## 1. Get the accounts

| What | Why |
| --- | --- |
| A small Linux server with [Docker](https://docs.docker.com/engine/install/) | Runs the app |
| A domain, such as `desk.yourname.com`, pointed at the server | Twilio needs a secure web address |
| An [Anthropic API key](https://console.anthropic.com) | The AI that talks. Set a monthly spending limit there |
| A [Twilio](https://console.twilio.com) account and a phone number | Calls and texts |

Buy one Twilio number for each client. Texts to owners all come from the number in `TWILIO_NUMBER`.

## 2. Start it

```
git clone https://github.com/hrk-software/ai-phone-receptionist
cd ai-phone-receptionist
cp .env.example .env
nano .env                      # fill in every line
docker compose up --build --detach
docker compose exec app python -m receptionist.admin doctor
```

`doctor` lists anything missing. HTTPS certificates are set up for you.

## 3. Test the AI before a customer does

```
docker compose run --rm --volume "$PWD:/work" --workdir /work app python -m lab.live --calls 100 --out live_calls.txt
```

This makes 100 practice calls with the real AI. **Do not go live unless "wrong confirmations" is 0.** Read at least ten calls in `live_calls.txt` and look for anything rude, confusing or untrue.

## 4. Add a client

1. Open `https://your-domain/console` and log in with your `OWNER_TOKEN`.
2. Add the client. It starts paused, with example prices.
3. In **Settings**, go through every price, fact and opening hour with the owner. Add their phone number.
4. In **Setup**, copy the two addresses into the client's Twilio number.
5. Turn it on. Call it yourself: book, change your mind, mumble, stay silent and hang up halfway.
6. Make the owner's login and send it to them. They see only their own business.
7. Have the owner forward their phone to the Twilio number when they don't answer. Their phone company can set this up.

## 5. Look after it

- **Back up every day.** Add this to the server's crontab, then copy the file somewhere else:

  ```
  0 3 * * * cd /path/to/ai-phone-receptionist && docker compose exec -T app python -m receptionist.admin backup /data/backup.db
  ```

- **Watch it.** Point a free uptime checker at `https://your-domain/health`.
- **Update it.** Back up, then run `git pull && docker compose up --build --detach`. Calls in progress continue after the restart, because each call is saved as it happens.
- **Delete old calls.** `DELETE /owner/calls?older_than_days=30` removes call logs, which hold names and phone numbers.
