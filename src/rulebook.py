"""The store's rulebook: every rule the owner has set, kept in the sheet's Rules tab where he can
read and edit it. The review step reads the tab on every run, so an edit there takes effect on the
next run. These are the rules it starts with (written once, when the tab doesn't exist yet)."""

HEADERS = ["Area", "Rule", "Why / source", "Added"]

START = [
    ("Theme", "A themed product must clearly show or name one of the theme's characters, its team or the film itself. "
              "Other characters who merely appear in the same film or comics do not qualify.", "Owner, Dec 3", "2026-12-03"),
    ("Theme", "The title of a themed product must name a theme character or keyword.", "Owner, Dec 4", "2026-12-04"),
    ("Theme", "Spider-Man theme: Spider-Man, his Spider-Verse versions (Miles Morales, Spider-Gwen...) and his villains "
              "(Venom, Green Goblin, Doctor Octopus...). No other superhero may be on the product.", "Owner, Dec 4", "2026-12-04"),
    ("Theme", "Minions theme: Minions and the Despicable Me films (Gru, Agnes, Edith, Margo). Nothing from another franchise.",
     "Owner, Dec 4", "2026-12-04"),
    ("Theme", "Products dropped only for being off theme go to the Set aside tab, not rejected.", "Owner, Dec 3", "2026-12-03"),
    ("Titles", "Title starts with the character and a plain product type, max 70 characters, in words shoppers search for "
               "('Spider-Man Mask', never 'Spider-Man Head Cover').", "Owner, Dec 3", "2026-12-03"),
    ("Titles", "No supplier wording, no 'official', 'licensed' or 'authentic', never mention AliExpress.", "Store rule", "2026-12-01"),
    ("Supplier info", "Nothing may point back to the supplier: no shop name, logo, watermark, URL, QR code, contact details "
                      "or seller packaging in photos, and no supplier brand names in the text. Fewer photos is better "
                      "than a photo with supplier information.", "Owner, Dec 5", "2026-12-05"),
    ("Categories", "File each product in the most specific existing category (a mask in Masks, helmets in Accessories > "
                   "Headgear, kids' wigs in Kids > Accessories > Wigs).", "Owner, Dec 3", "2026-12-03"),
    ("Categories", "Never force a product into an unrelated category. If none fits, it waits as NEEDS CATEGORY until the owner "
                   "creates one.", "Owner, Dec 3", "2026-12-03"),
    ("Categories", "Items for anyone go in both the Men and the Women category; add Kids only if made for children.",
     "Store rule", "2026-12-01"),
    ("Tags", "Tag the universe (MARVEL, DC), the team, famous characters and the film or event. A character is famous "
             "when it has comics, films or series of its own (Spider-Man, Batman, Thor, Hulk, Cyclops, Ant-Man, Winter "
             "Soldier). Characters who only exist inside one show or film (Stranger Things, Minions, KPop Demon Hunters) "
             "get only the show's tag: no character or group tags, and no other new tag. When unsure, the new tag goes to the owner.", "Owner, Dec 3", "2026-12-03"),
    ("Tags", "The Doctor Doom tag only goes on products that show Doctor Doom. Other figures from the Avengers: Doomsday "
             "line get Avengers Doomsday, not Doctor Doom.", "Owner, Dec 3", "2026-12-03"),
    ("Tags", "The Avengers tag is fine on any Marvel hero product (they're under the Marvel umbrella).", "Owner, Dec 5", "2026-12-05"),
    ("Tags", "The Cosplay tag only goes on costumes, masks, wigs, props and lenses.", "Owner, Dec 5", "2026-12-05"),
    ("Tags", "KPop Demon Hunters products get only the KPop Demon Hunters tag (no Huntrix, Saja Boys or character tags).",
     "Owner, Dec 5", "2026-12-05"),
    ("Tags", "Never tag a product type, colour or material, and never Birthday (no T-Shirt, Mask, Limited Edition...). "
             "Halloween is fine on costumes and masks. The full blocked list is in the settings.", "Owner, Dec 4", "2026-12-04"),
    ("Tags", "A new tag needs the owner's OK before upload.", "Owner, Dec 3", "2026-12-03"),
    ("Options", "Options show real names: colours as seen in the photo, designs by what is printed, packs as 'Pack of 4', "
                "phone models written properly. Never the supplier's codes, letters or numbers.", "Owner, Dec 4", "2026-12-04"),
    ("Options", "Every colour shows its own photo.", "Owner, Dec 4", "2026-12-04"),
    ("Options", "Sizes are readable and smallest first; children's heights carry the age, e.g. '120 cm (5-6 Y)'.",
     "Owner, Dec 4", "2026-12-04"),
    ("Options", "Every size of one colour sells at one price (the highest of the sizes).", "Owner, Dec 4", "2026-12-04"),
    ("Options", "Random or assorted designs must say so in the option name.", "Store rule", "2026-12-04"),
    ("Size chart", "Clothing and footwear with sizes get a size chart in cm and inches. Adult clothing without one waits as "
                   "NEEDS SIZE CHART.", "Owner, Dec 4", "2026-12-04"),
    ("Details", "No supplier safety age ('14+', '18+') in the product details, and no detail line that repeats an option.",
     "Owner, Dec 5", "2026-12-05"),
    ("Photos", "Photos must be at least 500 x 500 pixels.", "Owner, Dec 5 (Google rule from Jan 31, 2027)", "2026-12-05"),
    ("Photos", "The main photo must show the product itself, not a staged party scene, people or an AI-made picture.",
     "Claude, Dec 5 (Stranger Things party items)", "2026-12-05"),
    ("Quality", "The same product twice in one list: keep the one with more orders or a better rating.",
     "Claude, Dec 5", "2026-12-05"),
    ("Tags", "Birthday is fine in the title of party products; the no-Birthday rule is about tags only.",
     "Claude, Dec 5", "2026-12-05"),
    ("Tags", "One spelling per character tag, in the store's existing spelling.", "Claude, Dec 5", "2026-12-05"),
    ("Quality", "Rating 4.0 stars or more (no reviews yet is fine), any number of orders, delivery within 25 days, "
                "in stock.", "Owner, Dec 5 (was 4.3 stars and 100+ orders)", "2026-12-05"),
    ("Quality", "Out-of-stock products are removed from the sheet.", "Owner, Dec 4", "2026-12-04"),
    ("Quality", "Small cost changes are fine: upload at the sheet price unless the margin falls below the minimum.",
     "Owner, Dec 4", "2026-12-04"),
    ("Quality", "Don't list a product the store already sells (same photo or the same item photographed differently).",
     "Store rule", "2026-12-01"),
    ("Review", "Claude reviews every new list, fixes what it can and marks each product Approve, Reject or Your call. "
               "The owner makes the final review.", "Owner, Dec 5", "2026-12-05"),
    ("Review", "Always 'Your call': a new tag or category, high brand risk, price or margin outside the rules, a price well "
               "above similar products in the store, or anything Claude isn't sure about.", "Owner, Dec 5", "2026-12-05"),
    ("Review", "High brand risk means the product shows another company's brand: a Funko, Hasbro, LEGO, Bandai or Hot Toys "
               "box, logo or name. Every product here is character merchandise, so a character alone is not a brand risk, "
               "and neither is the studio that owns the theme (Marvel, DC, Netflix, Illumination, Universal).",
     "Claude, Dec 5 (so not every product goes to the owner)", "2026-12-05"),
    ("Runs", "No run handles more than 200 products: a search checks at most 200 listings, an upload puts up at most "
             "200 products and a sheet review judges at most 200 rows. The rest wait for the next run, unless the owner "
             "says otherwise.", "Owner, Dec 6", "2026-12-06"),
    ("Review", "Tag problems, a low number of clean photos and a missing size chart are fixed or handled by the "
               "system, so they never send a product to the owner on their own.", "Claude, Dec 6 (owner: fewer photos is fine)",
     "2026-12-06"),
    ("Review", "Claude's rejects stay in the sheet until the owner has seen them. Asking for an upload means he has.",
     "Owner, Dec 5", "2026-12-05"),
    ("Review", "Products are uploaded only when the owner asks.", "Owner, Dec 5", "2026-12-05"),
    ("Review", "Flag a lopsided list: one product type making up more than 40% of a list.", "Owner, Dec 5", "2026-12-05"),
    ("Review", "After each upload, check some live product pages and Google's error list.", "Owner, Dec 5", "2026-12-05"),
]


# Rules the owner has since changed: the old wording in the Rules tab is replaced by the new.
REPLACED = {
    "Tag the universe (MARVEL, DC), the team, famous characters and the film or event. A character is famous when it has comics, films or series of its own (Spider-Man, Batman, Thor, Hulk, Cyclops, Ant-Man, Winter Soldier). Characters who only exist inside one show or film (Stranger Things, Minions, KPop Demon Hunters) get only the show's tag: no character or group tags. When unsure, the new tag goes to the owner.":
        "Tag the universe (MARVEL, DC), the team, famous characters and the film or event. A character is famous when it has comics, films or series of its own (Spider-Man, Batman, Thor, Hulk, Cyclops, Ant-Man, Winter Soldier). Characters who only exist inside one show or film (Stranger Things, Minions, KPop Demon Hunters) get only the show's tag: no character or group tags, and no other new tag. When unsure, the new tag goes to the owner.",
    "High brand risk means the product shows another company's brand: a Funko, Hasbro, LEGO, Bandai or Hot Toys box, logo or name. Every product here is character merchandise, so a character alone is not a brand risk.":
        "High brand risk means the product shows another company's brand: a Funko, Hasbro, LEGO, Bandai or Hot Toys box, logo or name. Every product here is character merchandise, so a character alone is not a brand risk, and neither is the studio that owns the theme (Marvel, DC, Netflix, Illumination, Universal).",
    "Tag the universe (MARVEL, DC), the team, every character and the film or event. Character and event tags are needed for filters and Google feeds.":
        "Tag the universe (MARVEL, DC), the team, famous characters and the film or event. A character is famous when it has comics, films or series of its own (Spider-Man, Batman, Thor, Hulk, Cyclops, Ant-Man, Winter Soldier). Characters who only exist inside one show or film (Stranger Things, Minions, KPop Demon Hunters) get only the show's tag: no character or group tags, and no other new tag. When unsure, the new tag goes to the owner.",
    "The KPop Demon Hunters girl group tag is spelled Huntrix.":
        "KPop Demon Hunters products get only the KPop Demon Hunters tag (no Huntrix, Saja Boys or character tags).",
    "One spelling per character, full name where a first name could mean anyone (Dustin Henderson, Mike Wheeler, Will Byers, Jim Hopper).":
        "One spelling per character tag, in the store's existing spelling.",
    "Minimum 4.3 stars, 100+ orders, delivery within 25 days, in stock.":
        "Rating 4.0 stars or more (no reviews yet is fine), any number of orders, delivery within 25 days, in stock.",
}
