# realinfinitywar product sync

Finds AliExpress products that fit realinfinitywar.com, checks their photos, writes SEO copy, lists them in a Google Sheet for you to approve, then uploads the approved ones to WooCommerce with your pricing rules.

## How you use it

1. **Ask Claude in chat.** For example: "find 100 batman hoodies and deadpool mugs" or "run this every Monday". Claude starts the *1. Find products* job with your keywords and product count. (You can also press **Run workflow** on the Actions tab yourself.)
2. **Suggestions appear in the Review tab of the sheet**: photo, title, price, margin, fit score, SEO title, meta description, keyword, category and tags.
3. **You tick Approve** on the rows you want. Edit any Title, Price, SEO title, Meta description, Keyword, Category or Tags cell first if you want changes; your edits are what gets uploaded.
4. **Approved rows are uploaded** by the *2. Upload approved products* job (ask Claude to run it, or turn its timer on). The row's Status changes to `UPLOADED` with an **Edit** link.
   - Products are created as **drafts** for now. Change `status: draft` to `status: publish` in `config.yaml` to go live directly.
   - Later, set `auto_approve: true` in `config.yaml` to skip the ticking step.
5. **After changing a rule**, ask Claude to "refresh the sheet". The products still waiting (not ticked, not uploaded) are checked again with the new rules: price, photos, category, tags and SEO copy. A product that no longer passes is marked `DROPPED` with the reason. A dropped product is checked again on the next refresh and comes back if it passes then. If AliExpress doesn't answer a lookup, the row is left as it is.

Status values you may see:

| Status | Meaning |
|---|---|
| NEW | Waiting for you |
| UPLOADED | Done; click Edit to see it in WooCommerce |
| CHECK: ... | AliExpress raised its price. Check the Price, then type RETRY in Status |
| ERROR: ... | Something failed. Type RETRY in Status to try again, or send the message to Claude |
| SKIPPED / ALREADY IN STORE | Nothing to do |
| DROPPED: ... | A refresh found it no longer passes your rules |

## Changing the rules

Everything is in [`config.yaml`](config.yaml): search keywords, minimum orders and rating, cost range, delivery limit, pricing bands, photo limits. Open it on GitHub, press the pencil icon, edit, then **Commit changes**.

## Categories and tags

Each product is filed the way the store already files things.

- **Category.** Claude picks from the store's own categories, by full path, for example `Men > Topwear > Tshirts`. Something for anyone goes in both its Men and its Women category, as the store's existing products do. In the sheet the Category cell has one path per line; change it if you disagree.
- **Tags.** Universe (`MARVEL`, `DC`), team (`Avengers`, `Justice League`, `X-MEN`), every character shown, and anything else shoppers browse by: the film or series, a feature such as `Glow in the Dark`, an occasion such as `Halloween`. A tag the store already has is reused in the store's spelling, so "Spider-Man" becomes the existing `Spiderman` tag instead of a second one. A new tag is created only when the store has none for it. In the sheet the Tags cell is a comma-separated list; change it freely.
- **Universe and team follow your own products.** Each run reads how the store's existing products are tagged. If most products tagged `Spiderman` also carry `MARVEL` and `Avengers`, a new Spiderman product gets both; `Deadpool` gets `MARVEL` only, because that's how the store tags Deadpool. A tag needs 10 products behind it before anything is learned from it.
- Product type (keychain, t-shirt) is the category's job, so it isn't repeated as a tag.

`config.yaml` has a `categories` and a `tags` section: categories Claude must never pick, categories or tags to add to every product, and tags never to use.

## How photos are handled

Every product and colour photo is checked by Claude. Only plain product photos are kept; photos with a store watermark or logo, added sales text, size charts or collages are dropped. Products with fewer than 3 clean photos are skipped. WooCommerce copies the kept photos into your own media library.

## SEO on every product

For each product that passes the photo check, Claude picks one focus keyword and writes:

- the product title, and a short URL (slug) containing the keyword
- the Google title and meta description, saved into your SEO plugin (Yoast, Rank Math or SEOPress) together with the focus keyword
- a short description and a structured long description (intro, Features, Details)
- alt text for every photo, and readable photo file names
- a Details list (material and so on) shown on the product page

Copy uses only facts from the supplier's listing and what is visible in the photos. It never says "official" or "licensed" and makes no shipping or price claims.

## Settings (one-time)

Repo **Settings > Secrets and variables > Actions**:

| Name | Type | What |
|---|---|---|
| AE_APP_KEY | Variable | AliExpress App Key |
| AE_APP_SECRET | Secret | AliExpress App Secret |
| WC_URL | Variable | `https://realinfinitywar.com` |
| WC_KEY / WC_SECRET | Secret | WooCommerce REST API key (Read/Write) |
| ANTHROPIC_API_KEY | Secret | Claude API key (uses the API credit included with the Max plan) |
| GOOGLE_SERVICE_ACCOUNT_JSON | Secret | Google service account key (whole JSON) |
| SHEET_ID | Variable | The ID in the Google Sheet's address |
| GH_PAT | Secret | Fine-grained GitHub token for this repo with *Secrets* and *Variables* read/write; lets the jobs save and renew the AliExpress token |

AE_ACCESS_TOKEN, AE_REFRESH_TOKEN and the two *_EXPIRES_AT values are filled in automatically by **Connect AliExpress**.

**Connect AliExpress:** open the authorization link, approve, copy the `code=` value from the address bar you land on, then within 3 minutes run **Actions > Connect AliExpress > Run workflow** and paste it. The token renews itself before it expires.

Then run **Actions > Test connections**. Every line should say OK.

## Data rule

Only product data (titles, prices, photos, stock) goes to Google Sheets and the AI. Never put AliExpress customer, order or seller personal data into those services. That's a condition of the AliExpress data agreement.

## First runs

The *Find products* job saves raw AliExpress replies for 3 days under the run's **Artifacts > debug**. If something looks wrong (for example a shipping cost), send them to Claude to check the parsing.
