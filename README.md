# realinfinitywar product sync

Finds AliExpress products that fit realinfinitywar.com, checks their photos, writes SEO copy, lists them in a Google Sheet for you to approve, then uploads the approved ones to WooCommerce with your pricing rules.

## How you use it

1. **Ask Claude in chat.** For example: "find 100 batman hoodies and deadpool mugs" or "run this every Monday". Claude starts the *1. Find products* job with your keywords and product count. (You can also press **Run workflow** on the Actions tab yourself.)
2. **Suggestions appear in the Review tab of the sheet**: photo, title, price, margin, fit score, SEO title, meta description, keyword, category and tags.
3. **You tick Approve** on the rows you want, and **Reject** on the ones you don't. Edit any Title, Price, SEO title, Meta description, Keyword, Category or Tags cell first if you want changes; your edits are what gets uploaded. Rejected rows leave the sheet on the next run and are never suggested again. A row with neither box ticked simply waits.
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
| DROPPED: ... | A refresh found it no longer passes your rules, or that the store already has it |
| CHECK: Approve and Reject are both ticked | Untick one of them |

## Changing the rules

Everything is in [`config.yaml`](config.yaml): search keywords, minimum orders and rating, cost range, delivery limit, pricing bands, photo limits. Open it on GitHub, press the pencil icon, edit, then **Commit changes**.

## No duplicates

Nothing is listed twice, and nothing you turned down comes back. Four checks, in this order:

1. **Same AliExpress listing.** Every product ever suggested is written to the **History** tab. A listing that is in History or in Review is never suggested again, even if you delete its row.
2. **Same picture as a product in your store.** The photos of every product in the store are fingerprinted (kept in a hidden *Store index* tab, updated each run for new or changed products). A find is skipped when one of its first photos is the same picture as one of yours, at any size or quality. To be sure, the two pictures themselves are then compared point by point, so the same mug with a different character's logo counts as a new design, not a duplicate. Pictures that several of your products share, such as size charts, are ignored.
3. **Same picture as something you were shown before.** The same test against History catches the same item coming back from another seller, including items you rejected.
4. **Same item, different photos.** Photos can't catch this, so the AI compares the find with your products in the same category that have the same character, or a name sharing a telling word with it ("spider" and "Spiderman"). The result goes in the **Similar in store** column:
   - `Looks like one you have` links to the product the AI thinks it is. Judge it, then Approve or Reject.
   - `9 similar` links to your shop filtered to that character and category, for a quick look of your own.
   - `none yet` means you have nothing with that character in that category.
   - `Already in your store` appears on a row you approved before the store was known to have it. The upload refuses such a row too, so an approval can never create a second copy.

`duplicates: lookalikes:` in `config.yaml` decides what happens to a look-alike: `flag` lists it for you to judge, `skip` leaves it out. Use `skip` once you stop reviewing every product.

**Rejecting.** Tick **Reject** (or just delete the row). To give a rejected product a second chance, delete its lines from the History tab.

Limits worth knowing: check 2 needs the seller to use a picture you also use. A seller who re-shot the product, or covered the picture with a logo, gets past it and is left to check 4, which is the AI's opinion and can be wrong in both directions. Your existing products don't record which AliExpress listing they came from, so check 1 only covers products this system suggested.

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
