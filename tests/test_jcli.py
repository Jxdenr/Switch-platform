"""jCli client: Jasmin 0.11 opens with telnet negotiation before it asks for a username."""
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
        # Like Jasmin, wait for the negotiation answer before asking for the username.
        while bytes([IAC, WONT, 1]) not in self.got:
            self.got += conn.recv(1)
        conn.sendall(b"Username: ")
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
        cli.sock.close()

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
