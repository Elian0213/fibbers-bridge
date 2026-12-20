# Bank import (Enable Banking)

Fibbers Bridge can read your bank's balances and transactions and turn them into
the sensors the [Fibbers finance cards](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md)
read. It goes through [Enable Banking](https://enablebanking.com), a licensed
PSD2 aggregator that talks to 2,500+ European banks through their official APIs.

- **Free for your own accounts.** Enable Banking's *restricted mode* lets you read
  accounts you link yourself, without a contract.
- **Read-only.** The consent you give at your bank covers balances and
  transactions. Nothing here can move money.
- **Local.** Transactions are stored only in your Home Assistant, and the
  categorising happens there too.

## What you get

| Entity | What it is |
| --- | --- |
| `sensor.bank_<category>_periode` | Spent in that category this pay period, refunds subtracted. Attribute `transactions: [{date, amount, shop}]`, plus `period_start` / `period_end`. One per category in your rules (default: `wonen`, `vaste_lasten`, `boodschappen`, `eten_buiten`, `kleding`, `winkelen`, `uitjes`, `vervoer`, `eenmalig`, `overig`). |
| `sensor.spaarrekening` | Savings account balance, with `last_withdrawal`, `months: [{month, in, out}]` (last 12), `today_in`, `today_out`. |
| `sensor.bank_extra_inkomen` | Running total of income that isn't salary, a refund or a transfer between your own accounts, counted from the day you connected the bank. |
| `sensor.<bank>_<account>_balance` | Balance per account. |
| *Last sync* / *Bank access ends* | Diagnostic timestamps; *Last sync* has a `last_error` attribute. |

Those first three are exactly the [Fibbers sensor contract](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md#sensor-contract),
so with the Fibbers `packages/finance.yaml` installed the finance page fills in
by itself.

## Setup (about 10 minutes)

### 1. Create an Enable Banking application

1. Sign up at [enablebanking.com](https://enablebanking.com/sign-in/) and open the
   [Control Panel → API applications](https://enablebanking.com/cp/applications).
2. Add a new application:
   - **Environment:** *Production* (use *Sandbox* first if you want to try the
     flow with a mock bank).
   - **Private key:** keep the default, *generate in the browser*. Your browser
     downloads a `.pem` file named after the application ID. **Keep it safe:**
     it's the only credential, and Enable Banking can't recover it.
   - **Allowed redirect URLs:** `https://my.home-assistant.io/redirect/oauth`
   - **Privacy / Terms URLs and data protection e-mail:** required for
     production apps, but not checked in restricted mode. Any page of yours works.
3. Click **Activate by linking accounts**, choose your country and bank, and
   approve at your bank. This whitelists your own accounts and makes the
   application active (restricted mode). Only accounts linked here can be read.

### 2. Make sure My Home Assistant knows your instance

The bank sends you back to `my.home-assistant.io`, which forwards you to your own
Home Assistant. If you haven't used it before, open
[my.home-assistant.io](https://my.home-assistant.io/) once and enter the address
you use to reach Home Assistant (for example `http://homeassistant.local:8123`).
It's stored in your browser only.

> Prefer not to use My Home Assistant? Register
> `https://<your-ha-address>/auth/external/callback` as the redirect URL instead
> and enter the same address in the setup form.

### 3. Add the bank in Home Assistant

1. Install Fibbers Bridge (see the [README](../README.md#install)) and restart.
2. **Settings → Devices & services → Add integration → Fibbers Bridge → Bank**.
3. Enter the **application ID** and upload the **`.pem` file**. The form checks the
   key, that it belongs to the application, and that the redirect URL is allowed.
4. Pick your **country** and **bank**. A new tab opens at your bank: approve
   access there. When the bank sends you back, the tab closes and the bank is
   added.

### 4. Tune it (optional)

**Settings → Devices & services → Fibbers Bridge → your bank → Configure:**

| Option | Default | |
| --- | --- | --- |
| Savings account | the first savings (SVGS) account | Feeds `sensor.spaarrekening`; its transactions don't count as spending. |
| Payday helper | `input_datetime.salarisdag` | The pay period runs from payday to the day before the next one, the same as the cards. An `input_number` (1–31) or date sensor works too. |
| Payday (if no helper) | 25 | |
| Read the bank every | 6 h | 6–24 h. See [rate limits](#rate-limits). |
| Category rules | Dutch merchants | See below. |
| Salary keywords | `salaris, loon, salary, wage, payroll` | Incoming payments with these words are salary, not extra income. |
| Other own IBANs | — | Your accounts at *other* banks, so transfers to them aren't spending. |

Changing options re-sorts the stored transactions right away, without reading the
bank again.

## Category rules

One line per category, `category: keyword, keyword, …`:

```text
boodschappen: albert heijn, jumbo, lidl, aldi, plus, picnic
eten_buiten: thuisbezorgd, uber eats, mcdonald, restaurant
vervoer: ns, shell, q-park, uber
huisdieren: dierenarts, pets place      # a category of your own
overig:
```

- A keyword matches the counterparty's name or the payment description, in any
  case, as a whole word: `ns` matches "NS Groep" but not "Hornbach".
- Lines are tried top to bottom; the **first match wins**. Put specific keywords
  (`uber eats`) above general ones (`uber`).
- No keyword matched? The card's merchant category code (MCC) decides when the
  bank provides one (groceries, restaurants, fuel…), otherwise it's `overig`.
- Each line becomes a `sensor.bank_<category>_periode`. A new category also needs
  its helpers in the Fibbers package: copy an existing one.
- Money coming back from a shop that matches a category is a **refund** and is
  subtracted from that category.

To see how transactions were sorted, call `fibbers_bridge.bank_transactions` in
**Developer tools → Actions** (it returns each transaction's `category` and
`kind`).

## How it behaves

- **Syncing.** The first read asks for up to 400 days of history (most banks give
  90 days to 2 years). Later reads re-check the last 7 days, which also catches
  late bookings. Only *booked* transactions are used; pending ones would be
  counted twice once they book.
- **Restarts don't cost bank reads.** Transactions are kept in a private
  `.storage/fibbers_bridge.bank.<entry>` file. After a restart the sensors come
  back from it, and the bank is read again when the interval is up.
- **When the bank is down** the sensors keep their last values, and *Last sync*
  shows the error. Your finance page doesn't go blank.
- **New pay period.** At midnight and whenever the payday helper changes, the
  sensors are recalculated from the stored data. No bank read is needed.

### Renewing access

Banks allow access for 90–180 days at a time (PSD2). A week before it ends, and
straight away if the bank stops accepting it, Home Assistant shows **"Re-authentication
required"** for the bank. Click it, approve at the bank again, and that's it. Your
history and settings stay. *Bank access ends* shows the date.

### Rate limits

PSD2 lets banks refuse more than **4 automatic reads a day** per account. With the
default 6-hour interval you stay within that. `fibbers_bridge.bank_refresh` reads
right away. Use it sparingly: past the limit the bank refuses reads until the next
day, and the sensors keep their last values in the meantime.

## Security & privacy

- **The private key** is read once from the upload, which Home Assistant then
  deletes. It's checked to be an RSA key of 2048 bits or more, and kept in the
  config entry, like every integration's credentials. It's never shown in the UI,
  logged or included in diagnostics. It only signs one-hour tokens for
  `api.enablebanking.com`. Your Home Assistant backups contain it, so keep them as
  safe as the `.pem` file.
- **The redirect** carries Home Assistant's own signed `state`. A link that didn't
  come from your setup flow is refused.
- **Stored data** stays in Home Assistant. Account holder names and addresses that
  banks return aren't kept. Transaction lists are kept out of the recorder, so
  your history database doesn't hold a copy of your bank statements.
- **Diagnostics** contain counts, dates and error messages only: no key, session,
  IBANs, amounts or shop names. They're safe to attach to an issue.
- **Removing the bank** deletes the stored transactions and closes the Enable
  Banking session, which revokes the consent at your bank where the bank allows it.
  You can also revoke access at any time in your bank's app.

## Troubleshooting

| Message | Fix |
| --- | --- |
| *That isn't a usable private key* | Upload the original unencrypted `.pem` from the Control Panel. A certificate (`.crt`) or a password-protected key won't work. |
| *Didn't accept this application ID with this key* | The ID and key belong to different applications, or the app was deleted. |
| *This redirect URL isn't in the application's allowed redirect URLs* | Edit the application in the Control Panel and add the URL shown, exactly. |
| *The application isn't active yet* | Use **Activate by linking accounts** in the Control Panel. |
| *The bank returned no accounts* | Restricted mode only returns accounts you linked in the Control Panel. Link them there, then add the bank again. |
| Browser lands on a My Home Assistant page | Set your instance address at my.home-assistant.io (step 2). |
| Two banks | Each bank is its own entry with its own balance sensors. The Fibbers category sensors use fixed names, so only the first bank feeds the finance page as-is; the second bank's get a `_2` suffix. Add those to the package's `sensor.uitgaven_*` templates if you want both counted. |
| An existing `sensor.bank_*_periode` | If you had your own import under these names, remove it first. Otherwise the bridge's sensors get a `_2` suffix. |
