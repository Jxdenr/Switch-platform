"""Bind captures (PCAP): cutting a capture down to one bind, masking, the plain-English verdict,
the capture agent's safety checks, and who can run and download captures."""
import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from captures import agent, pcap
from captures.explain import explain
from captures.models import Capture
from core import tenancy
from core.models import Profile
from tests.base import make_login, make_portal
from tests.explain_audit import missing
from tests.pcap_builder import Conversation, bind, bind_resp, pdu, save, submit

US, THEM, OTHER = "10.0.0.1", "203.0.113.5", "198.51.100.9"


def raw_capture(*convs):
    d = tempfile.mkdtemp()
    return save(os.path.join(d, "raw.pcap"), *convs), d


def inbound(system_id="acme", **kw):
    return pcap.Rule(side="in", port=2775, system_id=system_id, local_ips=[US], **kw)


def outbound(system_id="us1", exclusive=True):
    return pcap.Rule(side="out", port=2775, system_id=system_id, peer_ips=[THEM], exclusive=exclusive)


class PcapTests(SimpleTestCase):
    def process(self, rule, *convs, **kw):
        raw, d = raw_capture(*convs)
        self.addCleanup(shutil.rmtree, d)
        out = os.path.join(d, "out.pcap")
        facts = pcap.process(raw, out, rule, salt="s" * 32, **kw)
        return facts, b"".join(bytes(r[1]) for r in pcap.read_pcap(out).records)

    def test_keeps_only_this_binds_login_and_masks_password_and_text(self):
        mine = (Conversation(THEM, 40000, US, 2775).handshake().client_sends(bind("acme", "secret12"))
                .server_sends(bind_resp(0)).client_sends(submit("Your code is 4821")))
        theirs = (Conversation(OTHER, 40001, US, 2775).handshake()
                  .client_sends(bind("someone", "otherpw1")).server_sends(bind_resp(0)))
        facts, data = self.process(inbound(), mine, theirs)
        self.assertEqual(len(facts["connections"]), 1)
        self.assertEqual(facts["other_logins"], 1)
        self.assertNotIn(b"secret12", data)
        self.assertIn(b"acme\0********\0", data)
        self.assertNotIn(b"4821", data)
        self.assertNotIn(b"someone", data)        # another login's connection is not in the file
        self.assertNotIn(OTHER.encode(), data)
        self.assertEqual(facts["connections"][0]["binds"][0]["password_len"], 8)

    def test_masking_can_be_turned_off_and_receipts_stay_readable(self):
        conv = (Conversation(THEM, 40000, US, 2775).handshake().client_sends(bind("acme", "secret12"))
                .server_sends(bind_resp(0)).server_sends(submit("id:1 stat:DELIVRD", cmd=0x05, esm=0x04)))
        _, data = self.process(inbound(), conv, hide_passwords=False, hide_text=True)
        self.assertIn(b"secret12", data)
        self.assertIn(b"stat:DELIVRD", data)

    def test_connection_without_login_needs_an_ip_only_this_bind_uses(self):
        conv = Conversation(THEM, 40000, US, 2775)
        conv.cseq, conv.sseq = 50, 60          # already open: no SYN, just keep-alives
        conv.client_sends(pdu(0x15, 0, 7)).server_sends(pdu(0x80000015, 0, 7))
        facts, _ = self.process(inbound(), conv)   # no allowed IPs: can't tell whose it is
        self.assertEqual(facts["connections"], [])
        self.assertEqual(facts["unattributed"], 1)
        facts, _ = self.process(inbound(peer_ips=[THEM], exclusive=False), conv)   # IP shared with another bind
        self.assertEqual(facts["connections"], [])
        facts, _ = self.process(inbound(peer_ips=[THEM], exclusive=True), conv)
        self.assertEqual(len(facts["connections"]), 1)

    def test_outbound_to_shared_host_keeps_only_our_login(self):
        mine = Conversation(US, 50000, THEM, 2775).handshake().client_sends(bind("us1", "pw")).server_sends(bind_resp(0))
        other_portal = (Conversation(US, 50001, THEM, 2775).handshake()
                        .client_sends(bind("someoneelse", "pw")).server_sends(bind_resp(0)))
        facts, data = self.process(outbound(exclusive=False), mine, other_portal)
        self.assertEqual(len(facts["connections"]), 1)
        self.assertNotIn(b"someoneelse", data)

    def test_reads_split_pdus_and_resent_packets(self):
        b = bind("acme", "secret12")
        conv = Conversation(THEM, 40000, US, 2775).handshake()
        start = conv.cseq
        conv.client_sends(b[:10])
        conv.cseq = start                      # the first part is sent again
        conv.client_sends(b[:10]).client_sends(b[10:]).server_sends(bind_resp(0x0E))
        facts, data = self.process(inbound(), conv)
        self.assertEqual(facts["connections"][0]["binds"][0]["status"], 0x0E)
        self.assertNotIn(b"secret12", data)
        self.assertNotIn(b"secr", data)


class FakeCapture:
    def __init__(self, side, token="a" * 32):
        self.side = side
        self.token = mock.Mock(hex=token)


class FakeBind:
    def __init__(self, **kw):
        self.enabled, self.bound, self.username, self.password, self.ip = True, False, "acme", "secret12", ""
        self.host, self.port = THEM, 2775
        self.__dict__.update(kw)


class ExplainTests(SimpleTestCase):
    def verdict(self, side, rule, *convs, bind_kw=None, salt="a" * 32):
        raw, d = raw_capture(*convs) if convs else (None, tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        if convs:
            facts = pcap.process(raw, os.path.join(d, "o"), rule, salt=salt)
        else:
            facts = {"connections": [], "our_ips": [US]}
        facts.setdefault("our_ips", [US])
        return explain(FakeCapture(side, salt), FakeBind(**(bind_kw or {})), facts)

    def test_their_wrong_password(self):
        conv = (Conversation(THEM, 40000, US, 2775).handshake()
                .client_sends(bind("acme", "wrongpass1")).server_sends(bind_resp(0x0E)))
        r = self.verdict("in", inbound(), conv)
        self.assertEqual(r["verdict"], "theirs")
        text = " ".join(t for _, t in r["findings"])
        self.assertIn("10-character password", text)
        self.assertIn("SMPP allows 8", text)
        self.assertIn("They don't match", text)

    def test_carrier_firewall_no_answer(self):
        conv = Conversation(US, 50000, THEM, 2775).syn().syn().syn()
        r = self.verdict("out", outbound(), conv)
        self.assertEqual(r["verdict"], "theirs")
        self.assertIn("didn't answer", r["headline"])
        self.assertIn(US, " ".join(t for _, t in r["findings"]))   # tells you which IP to whitelist

    def test_carrier_port_closed(self):
        conv = Conversation(US, 50000, THEM, 2775).syn().rst_from_server()
        self.assertEqual(self.verdict("out", outbound(), conv)["verdict"], "theirs")

    def test_we_never_try(self):
        r = self.verdict("out", outbound())
        self.assertEqual(r["verdict"], "ours")

    def test_nothing_arrives_from_them(self):
        r = self.verdict("in", inbound())
        self.assertEqual(r["verdict"], "theirs")

    def test_they_reach_us_but_we_dont_answer(self):
        conv = Conversation(THEM, 40000, US, 2775).syn().syn()
        r = self.verdict("in", inbound(peer_ips=[THEM]), conv, bind_kw={"ip": THEM})
        self.assertEqual(r["verdict"], "ours")

    def test_healthy_bind(self):
        conv = (Conversation(US, 50000, THEM, 2775).handshake().client_sends(bind("us1", "secret12"))
                .server_sends(bind_resp(0)).client_sends(pdu(0x15, 0, 2)).server_sends(pdu(0x80000015, 0, 2)))
        r = self.verdict("out", outbound(), conv)
        self.assertEqual(r["verdict"], "working")

    def test_carrier_stops_answering_keepalives(self):
        conv = (Conversation(US, 50000, THEM, 2775).handshake().client_sends(bind("us1", "secret12"))
                .server_sends(bind_resp(0)).client_sends(pdu(0x15, 0, 2)).client_sends(pdu(0x15, 0, 3)))
        self.assertEqual(self.verdict("out", outbound(), conv)["verdict"], "theirs")

    def test_throttled(self):
        conv = (Conversation(US, 50000, THEM, 2775).handshake().client_sends(bind("us1", "secret12"))
                .server_sends(bind_resp(0)).client_sends(submit("hi", seq=5))
                .server_sends(pdu(0x80000004, 0x58, 5)))
        r = self.verdict("out", outbound(), conv)
        self.assertEqual(r["verdict"], "settings")
        self.assertIn("throttling", r["headline"])

    def test_their_ip_not_allowed(self):
        conv = (Conversation(THEM, 40000, US, 2775).handshake()
                .client_sends(bind("acme", "secret12")).server_sends(bind_resp(0x0D)))
        r = self.verdict("in", inbound(), conv, bind_kw={"ip": "192.0.2.7"})
        self.assertEqual(r["verdict"], "settings")
        self.assertIn(THEM, " ".join(t for _, t in r["findings"]))


class AgentTests(SimpleTestCase):
    def job(self, **kw):
        base = {"id": "b" * 32, "seconds": 60, "port": 2775, "side": "in", "peer_ips": [], "peer_host": "",
                "system_id": "acme", "exclusive": False}
        base.update(kw)
        return base

    def test_refuses_anything_that_could_change_the_filter(self):
        for bad in ({"peer_ips": ["1.2.3.4 or port 22"]}, {"port": "2775 or 22"}, {"seconds": 99999},
                    {"id": "../../etc/passwd"}, {"side": "both"},
                    {"side": "out", "peer_host": "evil.com or port 22"}):
            with self.assertRaises((ValueError, TypeError), msg=bad):
                agent.validate(self.job(**bad))

    def test_filter(self):
        job = agent.validate(self.job(peer_ips=["203.0.113.5", "198.51.100.9"]))
        self.assertEqual(agent.bpf(job), "tcp port 2775 and (host 198.51.100.9 or host 203.0.113.5)")
        job = agent.validate(self.job(side="out", peer_host="203.0.113.5", port=2776))
        self.assertEqual(agent.bpf(job), "tcp port 2776 and (host 203.0.113.5)")

    def test_run_trims_masks_and_deletes_raw(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        with mock.patch.object(agent, "ROOT", root):
            agent.dirs()
            job = root / "jobs" / f"{'c' * 32}.json"
            job.write_text(json.dumps(self.job(id="c" * 32, seconds=5)))
            conv = (Conversation(THEM, 40000, US, 2775).handshake().client_sends(bind("acme", "secret12"))
                    .server_sends(bind_resp(0x0E)))
            other = (Conversation(OTHER, 40001, US, 2775).handshake().client_sends(bind("zzz", "pw"))
                     .server_sends(bind_resp(0)))

            class FakeTcpdump:
                def __init__(self, cmd, **kw):
                    self.cmd = cmd
                    save(cmd[cmd.index("-w") + 1], conv, other)

                def communicate(self, timeout=None):
                    return b"", b""

            with mock.patch.object(agent.subprocess, "Popen", FakeTcpdump), \
                    mock.patch.object(agent, "interface_ips", return_value=[US]):
                agent.run(job)
            state = json.loads((root / "state" / f"{'c' * 32}.json").read_text())
            self.assertEqual(state["state"], "done", state)
            self.assertEqual(len(state["facts"]["connections"]), 1)
            self.assertFalse(list((root / "work").iterdir()))          # raw capture gone
            self.assertFalse(job.exists())
            data = (root / "files" / f"{'c' * 32}.pcap").read_bytes()
            self.assertNotIn(b"secret12", data)
            self.assertNotIn(b"zzz", data)
            # Sweep deletes it once it expires.
            (root / "files" / f"{'c' * 32}.expires").write_text(str(time.time() - 1))
            agent.sweep()
            self.assertFalse((root / "files" / f"{'c' * 32}.pcap").exists())


class CaptureViewTests(TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        ov = override_settings(CAPTURE_DIR=self.dir, CAPTURE_KEEP_HOURS=24)
        ov.enable()
        self.addCleanup(ov.disable)
        self.a, self.b = make_portal("Alpha"), make_portal("Bravo")
        from crm.models import Account, SmppUser, Smsc
        with tenancy.use_tenant(self.a):
            acc = Account.objects.create(title="Acme", is_supplier=True)
            self.user = SmppUser.objects.create(account=acc, title="Acme main", username="acme", password="secret12",
                                                ip=THEM)
            self.smsc = Smsc.objects.create(account=acc, title="Carrier", ip=THEM, port=2775, username="us1",
                                            password="pw")
        with tenancy.use_tenant(self.b):
            accb = Account.objects.create(title="Other", is_supplier=True)
            SmppUser.objects.create(account=accb, title="Theirs", username="bravo1", password="x", ip=THEM)
        self.owner = make_login("owner@a.test", self.a)

    def start(self, kind="smpp-user", pk=None):
        return self.client.post(f"/captures/new/{kind}/{pk or self.user.pk}/",
                                {"seconds": "120", "hide_passwords": "on", "hide_text": "on"})

    def finish(self, c, *convs):
        """Act as the agent: write the trimmed file and the 'done' state."""
        root = Path(self.dir)
        (root / "state").mkdir(exist_ok=True)
        (root / "files").mkdir(exist_ok=True)
        raw, d = raw_capture(*convs)
        self.addCleanup(shutil.rmtree, d)
        out = root / "files" / f"{c.token.hex}.pcap"
        facts = pcap.process(raw, out, inbound(), salt=c.token.hex)
        facts.update(finished=time.time(), our_ips=[US])
        (root / "state" / f"{c.token.hex}.json").write_text(json.dumps({"state": "done", "facts": facts,
                                                                       "size": out.stat().st_size}))

    def test_owner_runs_capture_and_job_has_no_password(self):
        self.client.force_login(self.owner)
        r = self.start()
        with tenancy.use_tenant(self.a):
            c = Capture.objects.get()
        self.assertRedirects(r, f"/captures/{c.pk}/")
        job = json.loads((Path(self.dir) / "jobs" / f"{c.token.hex}.json").read_text())
        self.assertEqual(job["side"], "in")
        self.assertEqual(job["peer_ips"], [THEM])
        self.assertFalse(job["exclusive"])        # another portal's bind uses the same IP
        self.assertNotIn("secret12", json.dumps(job))
        r = self.client.get(f"/captures/{c.pk}/")
        self.assertContains(r, "Waiting to start")
        self.assertContains(r, 'http-equiv="refresh"')
        # A second capture of the same bind while one runs is refused.
        self.start()
        with tenancy.use_tenant(self.a):
            self.assertEqual(Capture.objects.count(), 1)

    def test_result_download_and_delete(self):
        self.client.force_login(self.owner)
        self.start()
        with tenancy.use_tenant(self.a):
            c = Capture.objects.get()
        self.finish(c, Conversation(THEM, 40000, US, 2775).handshake()
                    .client_sends(bind("acme", "wrongpw9")).server_sends(bind_resp(0x0E)))
        r = self.client.get(f"/captures/{c.pk}/")
        self.assertContains(r, "Their side")
        self.assertContains(r, "wrong password")
        self.assertContains(r, "Download PCAP")
        self.assertEqual(missing(r.content.decode(), "capture_detail"), [])
        r = self.client.get(f"/captures/{c.pk}/download/")
        self.assertEqual(r.status_code, 200)
        body = b"".join(r.streaming_content)
        self.assertTrue(body.startswith(b"\xd4\xc3\xb2\xa1"))
        self.assertNotIn(b"wrongpw9", body)
        with tenancy.use_tenant(self.a):
            c.refresh_from_db()
        self.assertEqual(c.downloads, 1)
        self.client.post(f"/captures/{c.pk}/delete/")
        self.assertFalse((Path(self.dir) / "files" / f"{c.token.hex}.pcap").exists())
        r = self.client.get(f"/captures/{c.pk}/download/")
        self.assertRedirects(r, f"/captures/{c.pk}/")

    def test_file_expires(self):
        self.client.force_login(self.owner)
        self.start()
        with tenancy.use_tenant(self.a):
            c = Capture.objects.get()
        self.finish(c, Conversation(THEM, 40000, US, 2775).syn())
        self.client.get(f"/captures/{c.pk}/")
        with tenancy.use_tenant(self.a):
            Capture.objects.filter(pk=c.pk).update(expires_at=timezone.now() - timezone.timedelta(minutes=1))
        r = self.client.get(f"/captures/{c.pk}/download/")
        self.assertEqual(r.status_code, 302)
        self.assertFalse((Path(self.dir) / "files" / f"{c.token.hex}.pcap").exists())

    def test_who_can_capture(self):
        from crm.models import Account
        readonly = make_login("ro@a.test", self.a, role=Profile.ROLE_MEMBER, can_edit=False)
        no_section = make_login("ns@a.test", self.a, role=Profile.ROLE_MEMBER, sections=["money"])
        with tenancy.use_tenant(self.a):
            acc = Account.objects.get(title="Acme")
        client_login = make_login("cl@a.test", self.a, role=Profile.ROLE_CLIENT, account=acc)
        other_owner = make_login("owner@b.test", self.b)
        for u in (readonly, no_section, client_login, other_owner):
            self.client.force_login(u)
            r = self.start()
            self.assertIn(r.status_code, (403, 404), u.username)
        with tenancy.use_tenant(tenancy.ALL):
            self.assertEqual(Capture.unscoped.count(), 0)
        # Another portal can't open or download this portal's capture.
        self.client.force_login(self.owner)
        self.start()
        with tenancy.use_tenant(self.a):
            c = Capture.objects.get()
        self.client.force_login(other_owner)
        self.assertEqual(self.client.get(f"/captures/{c.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"/captures/{c.pk}/download/").status_code, 404)
        self.client.force_login(readonly)
        self.assertEqual(self.client.get(f"/captures/{c.pk}/download/").status_code, 403)

    def test_pages_are_explained(self):
        self.client.force_login(self.owner)
        for url, page in ((f"/captures/new/smpp-user/{self.user.pk}/", "capture_new"),
                          (f"/captures/new/smsc/{self.smsc.pk}/", "capture_new"), ("/captures/", "capture_list"),
                          ("/binds/", "bind_status")):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertEqual(missing(r.content.decode(), page), [], url)
        self.start()
        r = self.client.get("/captures/")
        self.assertEqual(missing(r.content.decode(), "capture_list"), [])
        r = self.client.get(f"/captures/new/smpp-user/{self.user.pk}/")
        self.assertEqual(missing(r.content.decode(), "capture_new"), [])

    def test_outbound_job_and_agent_not_running_notice(self):
        self.client.force_login(self.owner)
        self.start("smsc", self.smsc.pk)
        with tenancy.use_tenant(self.a):
            c = Capture.objects.get()
            job = json.loads((Path(self.dir) / "jobs" / f"{c.token.hex}.json").read_text())
            self.assertEqual((job["side"], job["peer_host"], job["system_id"], job["exclusive"]),
                             ("out", THEM, "us1", True))
            Capture.objects.filter(pk=c.pk).update(created_at=timezone.now() - timezone.timedelta(minutes=2))
        self.assertContains(self.client.get(f"/captures/{c.pk}/"), "hasn't picked this up")
