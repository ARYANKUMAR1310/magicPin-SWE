"""Generate submission.jsonl for the 30 canonical test pairs in expanded/test_pairs.json."""

import json
from pathlib import Path

from bot import compose


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    expanded = root / "expanded"

    categories = {
        data["slug"]: data
        for f in (expanded / "categories").glob("*.json")
        for data in [json.loads(f.read_text(encoding="utf-8"))]
    }
    merchants = {
        data["merchant_id"]: data
        for f in (expanded / "merchants").glob("*.json")
        for data in [json.loads(f.read_text(encoding="utf-8"))]
    }
    customers = {
        data["customer_id"]: data
        for f in (expanded / "customers").glob("*.json")
        for data in [json.loads(f.read_text(encoding="utf-8"))]
    }
    triggers = {
        data["id"]: data
        for f in (expanded / "triggers").glob("*.json")
        for data in [json.loads(f.read_text(encoding="utf-8"))]
    }

    pairs = json.loads((expanded / "test_pairs.json").read_text(encoding="utf-8"))["pairs"]
    out_path = root / "submission.jsonl"
    lines = []
    for pair in pairs:
        trigger = triggers[pair["trigger_id"]]
        merchant = merchants[pair["merchant_id"]]
        category = categories[merchant["category_slug"]]
        customer = customers[pair["customer_id"]] if pair["customer_id"] else None

        res = compose(category, merchant, trigger, customer)
        record = {
            "test_id": pair["test_id"],
            "body": res["body"],
            "cta": res["cta"],
            "send_as": res["send_as"],
            "suppression_key": res["suppression_key"],
            "rationale": res["rationale"],
        }
        lines.append(json.dumps(record, ensure_ascii=False))

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {len(lines)} lines to {out_path}")


if __name__ == "__main__":
    main()
