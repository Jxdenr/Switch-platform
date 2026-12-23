"""Customer-typed web addresses only reach public addresses on live (#350, SSRF).

Portal users set Client HTTP endpoints, API key receipt / replies URLs and notification webhooks; our server
then calls them. On live they must never reach this server, Docker services, private networks or the cloud
metadata address, and redirects are not followed. Test and local copies keep the test-copy guard."""
import socket
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from core.environment import INTERNAL_REASON, customer_url_problem
from crm.models import Account, HttpEndpoint
from routetests import service
from routetests.models import RouteTest
from tests.base import PortalMixin, make_login


def resolves_to(*ips):
    def fake(host, port, *a, **k):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
                for ip in ips]
    return mock.patch("core.environment.socket.getaddrinfo", side_effect=fake)


@override_settings(APP_ENV="production", OUTBOUND_ALLOW_HOSTS=[])
class LiveGuard(SimpleTestCase):
    def test_internal_addresses_refused(self):
        for url in ("http://127.0.0.1:8000/health/", "http://169.254.169.254/latest/meta-data/",
                    "http://10.0.0.5/", "http://192.168.1.10/", "http://[::1]:8000/", "http://0.0.0.0/",
                    "http://[::ffff:127.0.0.1]/"):
            with self.subTest(url=url):
                self.assertEqual(customer_url_problem(url), INTERNAL_REASON)

    def test_docker_service_name_refused(self):
        with resolves_to("172.18.0.4"):
            self.assertEqual(customer_url_problem("http://jasmin:1401/send"), INTERNAL_REASON)

    def test_public_name_resolving_inside_refused(self):
        with resolves_to("93.184.216.34", "127.0.0.1"):   # any internal address is enough
            self.assertEqual(customer_url_problem("https://sneaky.example.com/dlr"), INTERNAL_REASON)

    def test_public_address_allowed(self):
        with resolves_to("93.184.216.34"):
            self.assertEqual(customer_url_problem("https://client.example.com/sms"), "")

    def test_allow_list_still_works(self):
        with override_settings(OUTBOUND_ALLOW_HOSTS=["sbc.carrier.lan"]):
            self.assertEqual(customer_url_problem("http://sbc.carrier.lan/sms"), "")

    def test_not_a_web_address(self):
        self.assertIn("http", customer_url_problem("ftp://client.example.com/"))
        self.assertIn("http", customer_url_problem("not a url"))


@override_settings(APP_ENV="production", OUTBOUND_ALLOW_HOSTS=[])
class LiveCallSites(PortalMixin, TestCase):
    def setUp(self):
        self.owner = make_login("owner", self.tenant)
        self.cli = Account.objects.create(title="Client", is_client=True)

    def test_route_test_to_our_own_server_is_never_sent(self):
        ep = HttpEndpoint.objects.create(account=self.cli, title="hook", url="http://127.0.0.1:8000/admin/")
        with mock.patch("routetests.service.requests.post") as post, mock.patch("routetests.service.requests.get") as get:
            t = service.start(self.owner, "http-endpoint", ep, "447378195842", "Bank", "Hi")
        post.assert_not_called()
        get.assert_not_called()
        self.assertEqual((t.state, t.answer_code), (RouteTest.FAILED, "net:blocked"))
        self.assertEqual(t.answer_note, INTERNAL_REASON)

    def test_route_test_to_a_public_address_goes_without_following_redirects(self):
        ep = HttpEndpoint.objects.create(account=self.cli, title="hook", url="https://client.example.com/sms")
        with resolves_to("93.184.216.34"), \
                mock.patch("routetests.service.requests.post",
                           return_value=mock.Mock(status_code=302, text="")) as post:
            t = service.start(self.owner, "http-endpoint", ep, "447378195842", "Bank", "Hi")
        self.assertEqual(post.call_args.kwargs.get("allow_redirects"), False)
        self.assertEqual(t.answer_code, "http:302")

    def test_sms_forward_to_metadata_address_is_never_sent(self):
        from django.utils import timezone
        from sms.models import Message
        from sms.routing import forward
        sup = Account.objects.create(title="Supplier", is_supplier=True)
        ep = HttpEndpoint.objects.create(account=self.cli, title="hook", url="http://169.254.169.254/latest/")
        m = Message.objects.create(received_at=timezone.now(), supplier=sup, client=self.cli, http_endpoint=ep,
                                   source="447700900001", destination="447700900002", body="hi")
        with mock.patch("sms.routing.requests.post") as post, mock.patch("sms.routing.requests.get") as get:
            forward(m)
        post.assert_not_called()
        get.assert_not_called()
        m.refresh_from_db()
        self.assertEqual(m.client_code, "net:blocked")


class TestCopyUnchanged(SimpleTestCase):
    @override_settings(APP_ENV="staging", OUTBOUND_ALLOW_HOSTS=[])
    def test_test_copy_still_reaches_private_addresses(self):
        self.assertEqual(customer_url_problem("http://10.0.0.5/sms"), "")

    @override_settings(APP_ENV="staging", OUTBOUND_ALLOW_HOSTS=[])
    def test_test_copy_still_blocks_public_addresses(self):
        self.assertIn("copy", customer_url_problem("https://client.example.com/sms"))
