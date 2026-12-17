"""jCli client: Jasmin 0.11 opens with telnet negotiation and "Authentication required.", and only
asks for a username after the client sends a line."""
import socket
import threading

from django.test import SimpleTestCase

from sms.jcli import DO, DONT, IAC, WILL, WONT, JCli


class FakeJasmin(threading.Thread):
    def __init__(self, chunks_before_login):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.chunks = chunks_before_login
        self.got = b""

    def _read_line(self, conn):
        while not self.got.endswith(b"\r\n"):
            self.got += conn.recv(1)

    def run(self):
        conn, _ = self.srv.accept()
        for c in self.chunks:
            conn.sendall(c)
        # Like Jasmin 0.11: nothing more until the client sends a line.
        self._read_line(conn)
        self.negotiation_answered = bytes([IAC, WONT, 1]) in self.got
        conn.sendall(b"\r\r\r\nUsername: ")
        self.got = b""
        self._read_line(conn)
        conn.sendall(b"Password: ")
        self.got = b""
        self._read_line(conn)
        conn.sendall(b"Welcome to Jasmin console\r\njcli : ")
        self.got = b""
        self._read_line(conn)
        conn.sendall(b"#Connector id  Status\r\n" + bytes([IAC, IAC]) + b"\r\njcli : ")
        conn.close()


class JCliNegotiationTests(SimpleTestCase):
    def test_answers_negotiation_and_logs_in(self):
        # Negotiation split across packets, including mid-command.
        srv = FakeJasmin([bytes([IAC, DO]), bytes([1, IAC, WILL, 3]) + b"Authentication required.\r\n\r\n"])
        srv.start()
        cli = JCli("127.0.0.1", srv.port, "jcliadmin", "jclipwd", timeout=3)
        out = cli.run("smppccm -l")
        self.assertIn("#Connector id", out)
        self.assertTrue(srv.negotiation_answered)
        cli.sock.close()

    def test_username_sent_straight_away(self):
        """Older Jasmin asks for the username at once: no extra line is sent."""
        class Eager(FakeJasmin):
            def run(self):
                conn, _ = self.srv.accept()
                conn.sendall(b"Username: ")
                self._read_line(conn)
                self.user_line = self.got
                conn.sendall(b"Password: ")
                self.got = b""
                self._read_line(conn)
                conn.sendall(b"jcli : ")
                conn.close()
        srv = Eager([])
        srv.start()
        JCli("127.0.0.1", srv.port, "jcliadmin", "jclipwd", timeout=3).sock.close()
        srv.join(3)
        self.assertEqual(srv.user_line, b"jcliadmin\r\n")

    def test_refuses_every_option(self):
        a, b = socket.socketpair()
        cli = JCli.__new__(JCli)
        cli.sock, cli.timeout, cli._pending = a, 1, b""
        b.sendall(bytes([IAC, DO, 24, IAC, WILL, 1]) + b"hi")
        self.assertEqual(cli._recv(100), b"hi")
        self.assertEqual(b.recv(100), bytes([IAC, WONT, 24, IAC, DONT, 1]))
        b.close()
        self.assertIsNone(cli._recv(100))
        a.close()


class UpdateRestartsTheConnector(SimpleTestCase):
    """Jasmin answers an update with "Restarting connector [x] for updates to take effect ..." and only later
    "Successfully updated" + "jcli : ". Reading stopped at the "...", so every later command got the previous
    one's answer, and a second update in the same session was refused outside its block (Dec 2026 preflight)."""

    def test_reads_up_to_the_real_prompt(self):
        a, b = socket.socketpair()
        cli = JCli.__new__(JCli)
        cli.sock, cli.timeout, cli._pending = a, 3, b""

        def jasmin():
            b.recv(100)  # "ok"
            b.sendall(b"Restarting connector [smsc1] for updates to take effect ...\r\r\r\n")
            import time
            time.sleep(0.3)
            b.sendall(b"Successfully updated connector [smsc1]\r\r\r\njcli : ")
            b.recv(100)  # next command
            b.sendall(b"smppccm -1 smsc1\r\nSuccessfully started connector id:smsc1\r\njcli : ")
        threading.Thread(target=jasmin, daemon=True).start()
        self.assertIn("Successfully updated", cli.run("ok"))
        self.assertIn("started connector", cli.run("smppccm -1 smsc1"))
        a.close()
        b.close()
