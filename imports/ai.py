"""Ask Claude to match a messy export's sheets and columns to ours, when name matching wasn't enough.

Only the column names and a few example values go to the AI, never whole files, and password
columns are masked. If the AI isn't set up, or the call fails, the import still works: the person
picks the columns themselves on the check page.
"""
import json
import logging

from django.conf import settings

from . import kinds as K

logger = logging.getLogger(__name__)
SAMPLES = 3
SECRET_WORDS = ("pass", "pwd", "secret", "key", "token")


def available(tenant):
    """AI column matching has its own switch per portal, separate from the Ask anything chat."""
    from assistant.engine import configured
    return bool(configured() and tenant and getattr(tenant, "ai_imports", False))


def needs_help(sheet):
    kind = K.BY_KEY.get(sheet.get("kind"))
    if not kind:
        return True
    mapped = set(sheet.get("mapping") or [])
    return not {c.key for c in kind.cols if c.required} <= mapped


def _describe_kinds():
    out = []
    for k in K.KINDS:
        cols = "; ".join(f"{c.key}{' (required)' if c.required else ''}: {c.label}. {c.help}" for c in k.cols)
        out.append(f"- {k.key}: {k.label} Columns: {cols}")
    return "\n".join(out)


def _sheet_payload(i, s):
    cols = []
    for j, h in enumerate(s["headers"]):
        secret = any(w in K.norm(h) for w in SECRET_WORDS)
        samples = ["•••" if secret else str(r[j])[:40] for r in s["rows"][:SAMPLES] if j < len(r) and r[j]]
        cols.append({"index": j, "header": h, "examples": samples})
    return {"sheet": i, "name": s["name"], "columns": cols}


SCHEMA = {
    "type": "object",
    "properties": {
        "sheets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sheet": {"type": "integer"},
                    "kind": {"type": "string", "enum": [k.key for k in K.KINDS] + ["none"]},
                    "columns": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"index": {"type": "integer"}, "field": {"type": "string"}},
                            "required": ["index", "field"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["sheet", "kind", "columns"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["sheets"],
    "additionalProperties": False,
}


def suggest(sheets, api=None):
    """Fill in kind and mapping for sheets that name matching couldn't place. Returns how many
    sheets the AI changed, or None if it couldn't be asked."""
    todo = [(i, s) for i, s in enumerate(sheets) if needs_help(s)]
    if not todo:
        return 0
    prompt = (
        "A telecom company is moving to a new SMS and voice switch. They exported data from their old "
        "platform. Match each sheet below to one kind of data the new switch imports, and each column to "
        "one field of that kind. Use \"none\" for a sheet that holds none of these kinds, and leave out "
        "columns that match no field. Never map two columns to the same field.\n\n"
        f"Kinds of data and their fields:\n{_describe_kinds()}\n\n"
        f"Sheets:\n{json.dumps([_sheet_payload(i, s) for i, s in todo], ensure_ascii=False)}")
    try:
        if api is None:
            from assistant.engine import client
            api = client()
        model = settings.AI_PLANS[settings.AI_IMPORT_PLAN]["model"]
        resp = api.messages.create(
            model=model, max_tokens=8000,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": prompt}])
        try:
            from assistant.models import AiUsage
            AiUsage.record(AiUsage.IMPORT, model, getattr(resp, "usage", None))
        except Exception:  # noqa: BLE001 - the record must never stop an import
            logger.exception("Couldn't record AI usage for an import")
        if getattr(resp, "stop_reason", "") == "refusal":
            return None
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        answer = json.loads(text)
    except Exception:
        logger.exception("AI column matching failed")
        return None
    changed = 0
    wanted = {i for i, _ in todo}
    for item in answer.get("sheets", []):
        i = item.get("sheet")
        if i not in wanted or not 0 <= i < len(sheets):
            continue
        s = sheets[i]
        kind = K.BY_KEY.get(item.get("kind"))
        if not kind:
            continue
        valid = {c.key for c in kind.cols}
        mapping = [""] * len(s["headers"])
        used = set()
        for c in item.get("columns", []):
            j, f = c.get("index"), c.get("field")
            if isinstance(j, int) and 0 <= j < len(mapping) and f in valid and f not in used:
                mapping[j] = f
                used.add(f)
        s["kind"], s["mapping"], s["ai"] = kind.key, mapping, True
        changed += 1
    return changed
