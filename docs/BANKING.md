# Bank import (Enable Banking)

Fibbers Bridge can read your bank's balances and transactions and turn them into
the sensors the [Fibbers finance cards](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md)
read. It goes through [Enable Banking](https://enablebanking.com), a PSD2
aggregator whose restricted mode reads accounts you link yourself, free. The
consent covers balances and transactions only; nothing here can move money.
Transactions are stored and categorised in your Home Assistant.

## What you get

| Entity | What it is |
| --- | --- |
| `sensor.bank_<category>_periode` | Spent in that category this pay period, refunds subtracted. Attribute `transactions: [{date, amount, shop}]`, plus `period_start` / `period_end`. One per category in your rules (default: `wonen`, `vaste_lasten`, `boodschappen`, `eten_buiten`, `kleding`, `winkelen`, `uitjes`, `vervoer`, `eenmalig`, `overig`). |
| `sensor.spaarrekening` | Savings account balance, with `last_withdrawal`, `months: [{month, in, out}]` (last 12), `today_in`, `today_out`. |
| `sensor.bank_extra_inkomen` | Running total of income that isn't salary, a refund or a transfer between your own accounts, counted from the day you connected the bank. |
| `sensor.<bank>_<account>_balance` | Booked balance per account (the available one if the bank gives no booked balance). |
| *Last sync* / *Bank access ends* | Diagnostic timestamps; *Last sync* has a `last_error` attribute. |

Those first three are exactly the [Fibbers sensor contract](https://github.com/Elian0213/fibbers-home-assistant/blob/main/docs/finance.md#sensor-contract),
so with the Fibbers `packages/finance.yaml` installed the finance page fills in
by itself.

## Setup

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
> and enter the same address in the setup form. It has to be HTTPS: the bank puts a
> one-time code in that URL.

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
| Read the bank every | 8 h | 6–24 h. See [rate limits](#rate-limits). |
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
- Other incoming money is extra income unless it matches a salary keyword or
  comes from one of your own IBANs. A salary without *salaris*/*loon* in the
  description, or Tikkie repayments, count as extra income until you add a
  keyword for them (salary keywords, or a category line for refunds).

To see how transactions were sorted, call `fibbers_bridge.bank_transactions` in
**Developer tools → Actions** (it returns each transaction's `category` and
`kind`).

## How it behaves

- **Syncing.** The first read asks for up to 400 days of history (most banks give
  90 days to 2 years). Later reads re-check the last 7 days, which also catches
  late bookings. Only *booked* transactions are used; pending ones would be
  counted twice once they book. A booking the bank later cancels is dropped.
- **No double counting.** Transactions are matched on the bank's
  `entry_reference`, which stays the same across reads and re-authorisations
  (`transaction_id` doesn't), or on their content when the bank gives none.
- **Balances** are the booked balance, not the "available" one that includes an
  overdraft limit.
- **Restarts don't cost bank reads.** Transactions are kept in a private
  `.storage/fibbers_bridge.bank.<entry>` file. After a restart the sensors come
  back from it, and the next read is due an interval after the *last* one, not
  after the restart.
- **When the bank is down** the sensors keep their last values, and *Last sync*
  shows the error in its `last_error` attribute. Your finance page doesn't go
  blank. A failed read counts as a read: the next try waits for the interval too.
- **New pay period.** At midnight and whenever the payday helper changes, the
  sensors are recalculated from the stored data. No bank read is needed.

### Renewing access

Banks allow access for 90–180 days at a time (PSD2); the setup asks for the
bank's maximum. *Bank access ends* shows the date.

- **A week before**, **Settings → Repairs** shows *Bank access for … ends on …* and
  the bank's entry asks to re-authenticate. Click **Reconfigure**, approve at the
  bank, done. History, settings and entity ids stay; the old session is closed.
- **If the bank stops accepting it early** (you revoked it in the bank's app, or
  the bank reset it) the same re-authentication starts. The sensors keep their
  last values until you've done it.
- **If Enable Banking refuses the key itself** (the application was deleted or
  its key replaced), a new consent can't help. Repairs shows *Enable Banking
  refuses the key*: fix the application, then remove the bank and add it again.

### Rate limits

PSD2 lets banks refuse more than **4 automatic reads a day** per account. The
default 8-hour interval uses 3, which leaves one for
`fibbers_bridge.bank_refresh`. That service is admin only and refuses a read
within an hour of the last one. When a bank does say "limit reached", the bridge
stops reading for that round, keeps the last values and tries again at the next
interval.

## Security & privacy

- **The private key** is read once from the upload, which Home Assistant then
  deletes. It has to be an unencrypted RSA key of 2048–4096 bits; only the key
  itself is stored (re-encoded as PKCS8, without whatever else the file held), in
  the config entry like every integration's credentials. It's never shown in the
  UI, logged or included in diagnostics, and only signs one-hour tokens for
  `api.enablebanking.com`. Your Home Assistant backups contain it, so keep them as
  safe as the `.pem` file.
- **The redirect** has to be HTTPS. It carries Home Assistant's own signed `state`
  plus a random value tied to the setup dialog, so a callback only completes the
  flow that started it. Error text from the bank is never shown as-is.
- **Who can see what.** `bank_refresh` and `bank_transactions` are admin only. The
  category sensors' `transactions` attribute (date, amount, shop) is in Home
  Assistant's state like any attribute, so every user of your Home Assistant can
  read it. It's kept out of the recorder, so the history database holds no copy of
  your statements; balances do get long-term statistics.
- **Stored data** stays in Home Assistant. Account holder names and addresses that
  banks return aren't kept; the stored transactions do hold counterparty names and
  IBANs, because categorising needs them. Entity ids use a hash, never an IBAN.
- **Diagnostics** contain counts, dates and the last error message only: no key,
  session, application id, IBANs, amounts or shop names. The error message is the
  bank's or Enable Banking's own text; glance at it before attaching to an issue.
- **Removing the bank** deletes the stored transactions and closes the Enable
  Banking session, which revokes the consent at your bank where the bank allows it.
  You can also revoke access at any time in your bank's app.

## Troubleshooting

| Message | Fix |
| --- | --- |
| *That isn't a usable private key* | Upload the original unencrypted `.pem` from the Control Panel. A certificate (`.crt`) or a password-protected key won't work. |
| *Didn't accept this application ID with this key* | The ID and key belong to different applications, or the app was deleted. |
| *This redirect URL isn't in the application's allowed redirect URLs* | Edit the application in the Control Panel and add the URL shown, exactly. |
| *Use the My Home Assistant redirect (the default), or …* | The redirect must be My Home Assistant or your own `https://…/auth/external/callback`. |
| `bank_refresh`: *read less than an hour ago* | Wait the minutes it names; see [rate limits](#rate-limits). |
| *Last sync* `last_error`: *Stopped after 50 pages* | The bank returned more history than one read takes. Recent transactions are complete; the oldest history of that first read stays missing. |
| *The bank returned none of this entry's accounts* (re-authorising) | You approved with a different login. Re-authorise with the original one, or add the other login as a new bank. |
| *The application isn't active yet* | Use **Activate by linking accounts** in the Control Panel. |
| *The bank returned no accounts* | Restricted mode only returns accounts you linked in the Control Panel. Link them there, then add the bank again. |
| Browser lands on a My Home Assistant page | Set your instance address at my.home-assistant.io (step 2). |
| Two banks | Each bank is its own entry with its own balance sensors. The Fibbers category sensors use fixed names, so only the first bank feeds the finance page as-is; the second bank's get a `_2` suffix. Add those to the package's `sensor.uitgaven_*` templates if you want both counted. |
| An existing `sensor.bank_*_periode` | If you had your own import under these names, remove it first. Otherwise the bridge's sensors get a `_2` suffix. |
