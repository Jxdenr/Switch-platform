"""Exercise the HTTP send endpoint alongside the existing synthetic SMPP soak."""
import asyncio
import json
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from django.db import connections
from django.test import Client

from core.tenancy import use_tenant
from crm.models import Account
from wholesale.models import ApiKey, Customer, OutboundMessage, SellRate

PRICE = Decimal("0.010")


class ReplayProbe:
    def __init__(self, country):
        self.run = uuid4().hex
        account = Account.objects.create(title=f"Soak HTTP {self.run}", is_supplier=True)
        self.customer = Customer.objects.create(account=account, balance=Decimal("10"))
        SellRate.objects.create(account=account, country=country, rate=PRICE)
        self.key = ApiKey.objects.create(account=account, title="Synthetic replay", tps=1000)
        self.answers = {}
        self.errors = []

    def post(self, index, barrier=None, changed=False):
        data = {"to": f"4477004{index:05d}", "from": "Soak",
                "text": "changed" if changed else "x" * (200 if index % 2 else 10)}
        try:
            client = Client(raise_request_exception=False, HTTP_HOST="127.0.0.1")
            if barrier:
                barrier.wait(timeout=5)
            response = client.post("/api/wholesale/send/", data, HTTP_X_API_KEY=self.key.key,
                                   HTTP_IDEMPOTENCY_KEY=f"{self.run}-{index}")
            return response.status_code, response.content
        finally:
            connections.close_all()

    async def start(self):
        gate = Barrier(2)
        first, second = await asyncio.gather(*(asyncio.to_thread(self.post, 0, gate) for _ in range(2)))
        self.answers[0] = first
        if first != second:
            self.errors.append("concurrent answers differ")
        for index in range(1, 15):
            self.answers[index] = await asyncio.to_thread(self.post, index)
        if (await asyncio.to_thread(self.post, 2, changed=True))[0] != 409:
            self.errors.append("changed payload did not return 409")

    async def delayed(self):
        await asyncio.sleep(2)
        if await asyncio.to_thread(self.post, 1) != self.answers[1]:
            self.errors.append("delayed answer differs")

    def finish(self):
        if self.post(3) != self.answers[3]:
            self.errors.append("end-of-run answer differs")
        try:
            with use_tenant(self.key.tenant_id):
                messages = OutboundMessage.objects.filter(api_key=self.key)
                expected = 0
                for index, (status, body) in self.answers.items():
                    count = 1 + index % 2
                    expected += count
                    if status != 200:
                        self.errors.append(f"request {index} returned HTTP {status}")
                        continue
                    ids = json.loads(body).get("ids", [])
                    rows = messages.filter(destination=f"4477004{index:05d}")
                    if (len(ids) != count or len(set(ids)) != count or
                            rows.filter(message_id__in=ids, charged=PRICE).count() != count):
                        self.errors.append(f"request {index} has unexpected IDs, parts or charges")
                self.customer.refresh_from_db()
                if messages.count() != expected or self.customer.balance != Decimal("10") - PRICE * expected:
                    self.errors.append("unexpected total parts or balance")
        finally:
            connections.close_all()
        return "api-replay:send", not self.errors, ", ".join(self.errors)
