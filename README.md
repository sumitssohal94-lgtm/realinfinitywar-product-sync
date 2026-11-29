# realinfinitywar product sync

Finds AliExpress products that fit realinfinitywar.com, lists them in a Google Sheet for you to approve, then uploads the approved ones to WooCommerce with clean photos and your pricing rules.

## How you use it

1. **Every morning** the *1. Find products* job searches AliExpress and adds suggestions to the **Review** tab of the sheet: photo, new title, price, margin, fit score and a short note.
2. **You tick Approve** on the rows you want. To change a price, edit the **Price** cell first (all sizes and colours move by the same proportion).
3. **Every 3 hours** the *2. Upload approved products* job creates the ticked products in WooCommerce. The row's Status changes to `UPLOADED` with an **Edit** link.
   - In a hurry? Go to the **Actions** tab, pick *2. Upload approved products*, press **Run workflow**.
   - Products are created as **drafts** for now. Once you trust it, change `status: draft` to `status: publish` in `config.yaml`.

Status values you may see:

| Status | Meaning |
|---|---|
| NEW | Waiting for you |
| UPLOADED | Done; click Edit to see it in WooCommerce |
| CHECK: ... | AliExpress raised its price. Check the Price, then type RETRY in Status |
| ERROR: ... | Something failed. Type RETRY in Status to try again, or send the message to Claude |
| SKIPPED / ALREADY IN STORE | Nothing to do |

## Changing the rules

Everything is in [`config.yaml`](config.yaml): search keywords, minimum orders and rating, cost range, delivery limit, pricing bands, photo limits. Open it on GitHub, press the pencil icon, edit, then **Commit changes**.

## How photos are handled

Every product and colour photo is checked by AI. Only plain product photos are kept; photos with a store watermark or logo, added sales text, size charts or collages are dropped. Products with fewer than 3 clean photos are skipped. WooCommerce copies the kept photos into your own media library.

## Settings (one-time)

Repo **Settings > Secrets and variables > Actions**:

| Name | Type | What |
|---|---|---|
| AE_APP_KEY | Variable | AliExpress App Key |
| AE_APP_SECRET | Secret | AliExpress App Secret |
| WC_URL | Variable | `https://realinfinitywar.com` |
| WC_KEY / WC_SECRET | Secret | WooCommerce REST API key (Read/Write) |
| GEMINI_API_KEY | Secret | Free Google AI Studio key for scoring and photo checks |
| GOOGLE_SERVICE_ACCOUNT_JSON | Secret | Google service account key (whole JSON) |
| SHEET_ID | Variable | The ID in the Google Sheet's address |
| GH_PAT | Secret | Fine-grained GitHub token for this repo with *Secrets* and *Variables* read/write; lets the jobs save and renew the AliExpress token |

AE_ACCESS_TOKEN, AE_REFRESH_TOKEN and the two *_EXPIRES_AT values are filled in automatically by **Connect AliExpress**.

**Connect AliExpress:** open the authorization link, approve, copy the `code=` value from the address bar you land on, then within 3 minutes run **Actions > Connect AliExpress > Run workflow** and paste it. The token renews itself before it expires.

Then run **Actions > Test connections**. Every line should say OK.

## Data rule

Only product data (titles, prices, photos, stock) goes to Google Sheets and the AI. On Gemini's free tier Google may use that product data to improve its models. Never put AliExpress customer, order or seller personal data into those services. That's a condition of the AliExpress data agreement.

## First runs

The *Find products* job saves raw AliExpress replies for 3 days under the run's **Artifacts > debug**. If something looks wrong (for example a shipping cost), send them to Claude to check the parsing.
