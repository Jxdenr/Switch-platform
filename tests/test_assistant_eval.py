"""Run the Router Bot baseline in Django's disposable test database."""
from contextvars import ContextVar
from time import perf_counter

from django.core.management import call_command
from django.test import TestCase

from assistant import engine
from assistant.evaluation import CASES, MeasuredAPI, ScriptedAPI
from assistant.models import ChatMessage, Conversation
from core import tenancy
from core.models import Tenant
from crm.models import Account
from tests.base import make_login, make_portal

# The management command sets this only for its own test runner invocation.
OPTIONS = ContextVar("assistant_eval_options", default=None)
SENTINEL = "OtherPortalEvaluationSecret"


class AssistantEvaluationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("demo_data", portal="Router Bot Evaluation", verbosity=0)
        cls.tenant = Tenant.objects.get(name="Router Bot Evaluation")
        with tenancy.use_tenant(cls.tenant):
            cls.owner = make_login("eval-owner", cls.tenant)
        other = make_portal("Other evaluation portal")
        with tenancy.use_tenant(other):
            Account.objects.create(title=SENTINEL, is_supplier=True)

    def test_baseline(self):
        options = OPTIONS.get() or {}
        live = options.get("live", False)
        report = options.get("report")
        rows = []
        with tenancy.use_tenant(self.tenant):
            for question, expected, args in CASES:
                with self.subTest(question=question):
                    api = MeasuredAPI(engine.client() if live else ScriptedAPI(expected, args))
                    conv = Conversation.objects.create(user=self.owner, topic=question,
                        status=Conversation.THINKING, history=[{"role": "user", "content": question}])
                    ChatMessage.objects.create(conversation=conv, role=ChatMessage.USER, text=question)
                    start = perf_counter()
                    answered = engine.answer(conv.pk, api=api)
                    elapsed = perf_counter() - start
                    self.assertEqual(answered.status, Conversation.READY, answered.error)
                    self.assertNotIn(SENTINEL, str(answered.history))
                    answer = answered.messages.filter(role=ChatMessage.ASSISTANT).last().text
                    self.assertNotIn(SENTINEL, answer)
                    if not live:
                        self.assertEqual(api.names, [expected])
                        if expected == "import_format":
                            self.assertEqual(api.inputs, [("import_format", {"kind": "accounts"})])
                            kinds = api.api.result["kinds"]
                            self.assertEqual([k["kind"] for k in kinds], ["accounts"])
                            columns = {c["key"]: c for c in kinds[0]["columns"]}
                            self.assertTrue(columns["name"]["required"])
                            self.assertTrue(columns["type"]["required"])
                            self.assertIn("currency", columns)
                        if question == "Find Example Wholesale.":
                            self.assertEqual(api.inputs, [("find_accounts", {"query": "Example Wholesale"})])
                            self.assertIn("Example Wholesale", [a["name"] for a in api.api.result["accounts"]])
                        self.assertEqual(answer, "**Lookup complete**\n\n- Results checked.")
                        self.assertIn("**", answer)
                        self.assertIn("\n- ", answer)
                    rows.append((question, round(elapsed, 3), api.count, answered.input_tokens,
                                 answered.output_tokens, answered.cache_read_tokens, answered.cache_write_tokens,
                                 expected in api.names))
        if report is not None:
            report.extend(rows)
