# Bank userscripts

Tampermonkey scripts that send statement files and balances from bank sites
straight to your fintrack server (#145). You log in yourself, two-factor
included; the script then works inside that session, so no password is stored
and nothing runs unattended.

Imports still land in **Pending Imports** for review. Exact duplicates are
skipped (same file, or the bank's transaction id) and near-duplicates are
flagged, so sending an overlapping 30–60 day range every time is safe.

## Set up

1. Pick a token and start fintrack with it:

   ```bash
   export FINTRACK_API_TOKEN=$(openssl rand -hex 24)
   mise run serve
   ```

   Without `FINTRACK_API_TOKEN` the script endpoints answer 403.
2. Install [Tampermonkey](https://www.tampermonkey.net/) and add a bank's
   script (Dashboard → `+`, paste the file).
3. On the bank's site, open the Tampermonkey menu → **fintrack: settings** and
   enter the server URL, the snapshot name and the token. They're kept in
   Tampermonkey's storage, not in the script.
4. Log in to the bank, then Tampermonkey menu → **fintrack: send statement now**.

If fintrack runs somewhere other than localhost, add its host to the script's
`@connect` lines.

## Writing a script for a bank

Copy `fintrack-template.user.js` to `<bank>.user.js`, set `@name` and
`@match`, and fill in `run()`. It has two helpers:

- `sendStatement(filename, blobOrText, account?)` stages a QFX/OFX/CSV file.
  fintrack picks the account from the file (account number from an earlier
  import, CSV format, file name), so leave `account` out unless a file can't
  be placed. Keep the bank's own file name: it's one of the clues.
- `sendBalance(account, balance, {available, asOf, institution})` records a
  balance read off the page, for sites with no usable export. For credit cards
  and loans send the amount owed as a positive number.

Prefer the request the site's own Download button makes (watch the Network tab)
over clicking through the page: it breaks less often when the layout changes.
Expect upkeep anyway — bank sites change. Scripts only ever talk to your
fintrack server.

## The endpoints

Both are under `/s/<snapshot>/api/` and need `Authorization: Bearer <token>`.
Answers are JSON with `ok` and, on failure, `error`.

### `POST /s/<snapshot>/api/import`

Multipart, field `file` (repeat it, or use `files`, for several). Optional
`account` (name or id) and `institution` put every file in that account.

```bash
curl -H "Authorization: Bearer $FINTRACK_API_TOKEN" \
  -F file=@Chase0886_Activity_20261110.QFX \
  http://localhost:5003/s/Home/api/import
```

```json
{"ok": true, "classified": 2, "files": [{"filename": "Chase0886_Activity_20261110.QFX",
  "status": "staged", "account": "Sapphire [0886]", "account_id": 7,
  "reason": "bank name, last 4 digits 0886", "import_id": 31,
  "new": 12, "skipped": 40, "flagged": 0}]}
```

Each file's `status` is `staged`, `already_imported` (same file sent before;
not an error), `unmatched` (no single account fits — nothing is staged; send
`account`) or `error`. The answer is 200 when every file is staged or already
imported, else 422.

### `POST /s/<snapshot>/api/balance`

JSON or form fields: `account` (name or id; add `institution` if two share a
name), `balance`, optional `available`, `as_of` (`YYYY-MM-DD`, default today)
and `note`. Cash, card and loan holdings only.

```bash
curl -H "Authorization: Bearer $FINTRACK_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"account": "Venmo", "balance": "212.40"}' \
  http://localhost:5003/s/Home/api/balance
```

The point is recorded in balance history with source `sync`; a card's or
loan's balance is stored negative (owed).
