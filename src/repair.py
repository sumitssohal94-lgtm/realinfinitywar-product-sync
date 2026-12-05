"""Fix the variants of products already in the store: real colour names, a photo per colour,
readable sizes, one price per colour and a size chart.

REPAIR_ACTION:
  dump   print what AliExpress returns for the listings behind REPAIR_PRODUCTS (no changes)
  plan   work out the fixes and print them (no changes)
  apply  make the fixes in the store
REPAIR_PRODUCTS: store product IDs separated by commas, or since:YYYY-MM-DD for every product
the system uploaded since that day."""
import json

from .util import env, load_config


def dump(ae, cfg, pids):
    store = cfg["store"]
    for pid in pids:
        raw = ae.product_get(pid, store["ship_to_country"], store["currency"], store["language"])
        text = json.dumps(raw, ensure_ascii=False)
        print(f"===== {pid}: {len(text)} characters")

        def walk(o, path=""):
            if isinstance(o, dict):
                for k, v in o.items():
                    walk(v, f"{path}.{k}")
            elif isinstance(o, list):
                for i, v in enumerate(o[:3]):
                    walk(v, f"{path}[{i}]")
            else:
                s = str(o)
                print(f"  {path} = {s[:300]}{'...(' + str(len(s)) + ')' if len(s) > 300 else ''}")
        walk(raw)


def main():
    from .aliexpress import AliExpress
    from .auth import ensure_token
    cfg = load_config()
    action = env("REPAIR_ACTION", required=False, default="plan") or "plan"
    ae = AliExpress(env("AE_APP_KEY"), env("AE_APP_SECRET"), ensure_token())
    if action == "dump":
        dump(ae, cfg, [p.strip() for p in env("REPAIR_PRODUCTS").split(",") if p.strip()])
        return


if __name__ == "__main__":
    main()
