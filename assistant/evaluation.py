"""Synthetic Router Bot evaluation cases and a deterministic API stand-in.

The script checks the tool execution path. Model quality and latency require the
explicit live API run; scripted timings are only harness timings.
"""
import json
from types import SimpleNamespace

# Each question has a known useful read-only lookup. Keep these independent of
# database IDs so the same questions can be used with a fresh demo portal.
CASES = (
    ("Are any binds down?", "list_binds", {"only_down": True}),
    ("List my connections.", "list_binds", {}),
    ("Find SMS sent to 447700900001 today.", "find_inbound_sms", {"number": "447700900001"}),
    ("What happened to outbound SMS to 447700900002?", "find_outbound_sms", {"number": "447700900002"}),
    ("Show calls to 447700900003.", "find_calls", {"number": "447700900003"}),
    ("Explain SMPP 0x58.", "explain_code", {"query": "smpp:0x58"}),
    ("What does SIP 503 mean?", "explain_code", {"query": "sip:503"}),
    ("Who has number 447700900004?", "number_info", {"number": "447700900004"}),
    ("Which blocking rules are active?", "list_block_rules", {}),
    ("Show the route plans.", "route_plans", {}),
    ("Where did we lose money on outbound SMS?", "profit_summary", {"days": 7}),
    ("What were our voice margins this week?", "voice_profit_summary", {"days": 7}),
    ("Plan this Client setup without applying it: name Example Client Delta, type Client, currency GBP.",
     "import_format", {"kind": "accounts"}),
    ("Find Example Wholesale.", "find_accounts", {"query": "Example Wholesale"}),
    ("Which route dropped most today?", "traffic_changes", {"period": "today"}),
    ("What needs my attention?", "needs_attention", {}),
    ("Summarise this week's dashboard.", "dashboard_summary", {"days": 7}),
    ("Show SMS stats by supplier.", "sms_stats", {"days": 7, "by": "supplier"}),
    ("How many calls and minutes this week?", "voice_stats", {"days": 7}),
    ("Which Client has the worst delivery?", "delivery_quality", {"days": 7}),
    ("Show Supplier traffic by stream.", "supplier_traffic", {"days": 7}),
    # Hard questions start with the pattern across every record, not 25 examples.
    ("Why are outbound SMS failing this week?", "traffic_breakdown",
     {"what": "outbound_sms", "by": ["client", "error"], "status": "undelivered"}),
    ("Which countries have the worst delivery this month?", "traffic_breakdown",
     {"what": "outbound_sms", "by": ["country"], "days": 30}),
    ("Why are calls failing today, by Client?", "traffic_breakdown",
     {"what": "calls", "by": ["client", "hangup"], "days": 1}),
    ("When did inbound SMS forwarding start failing?", "traffic_breakdown",
     {"what": "inbound_sms", "by": ["day"], "status": "failed", "days": 14}),
)

READ_NAMES = frozenset(name for _, name, _ in CASES)


class Block(SimpleNamespace):
    def to_dict(self):
        return dict(vars(self))


class ScriptedAPI:
    """Implements the messages API shape used by engine.ask without network access."""

    def __init__(self, name, args):
        self.name, self.args, self.count = name, args, 0
        self.result = None
        self.messages = self
        self.beta = self

    def create(self, **kwargs):
        self.count += 1
        if self.count == 1:
            if self.name not in {t["name"] for t in kwargs["tools"]}:
                raise ValueError(f"Expected lookup unavailable: {self.name}")
            block = Block(type="tool_use", id="eval_tool_1", name=self.name, input=self.args)
            return SimpleNamespace(content=[block], stop_reason="tool_use", usage=None)
        result = kwargs["messages"][-1]["content"][0]
        self.result = json.loads(result["content"])
        if result.get("is_error") or (isinstance(self.result, dict) and "error" in self.result):
            raise ValueError(f"Lookup failed: {self.name}")
        block = Block(type="text", text="**Lookup complete**\n\n- Results checked.")
        return SimpleNamespace(content=[block], stop_reason="end_turn", usage=None)


class MeasuredAPI:
    """Count calls and reject non-read tools before the engine can execute them."""

    def __init__(self, api):
        self.api, self.count = api, 0
        self.names = []
        self.inputs = []
        self.messages = self
        self.beta = self

    def create(self, **kwargs):
        self.count += 1
        kwargs["tools"] = [t for t in kwargs["tools"] if t["name"] in READ_NAMES]
        if "betas" in kwargs:
            response = self.api.beta.messages.create(**kwargs)
        else:
            response = self.api.messages.create(**kwargs)
        for block in response.content:
            if getattr(block, "type", "") == "tool_use":
                if block.name not in READ_NAMES:
                    raise ValueError("Evaluation permits read-only lookups only")
                self.names.append(block.name)
                self.inputs.append((block.name, dict(block.input)))
        return response
