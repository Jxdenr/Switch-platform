"""Minimal client for Jasmin's jCli management console (telnet, port 8990).

Python 3.13 removed telnetlib, so this speaks the plain-text protocol over a socket.
Jasmin 0.11 opens with telnet option negotiation and "Authentication required.", then waits:
it only sends "Username: " after the client sends a line. Every DO/WILL is refused (WONT/DONT)
and negotiation bytes are stripped from the text.
"""
import re
import socket
import time

# jCli waits for input after "jcli : " (a command) or "> " (a field inside an add/update block). Nothing else
# is a prompt: an update ends with "Restarting connector [x] for updates to take effect ..." and only then,
# once the connector restarted, "Successfully updated" and "jcli : ". Stopping at the "..." left that answer
# unread, so every later command read the previous one's answer and a second update in the same session
# landed outside its block and was refused (lesson 15 in docs/connection-lessons.md).
PROMPT = re.compile(rb"(jcli : |> )$")
BLOCK_FAILED = re.compile(r"\b(error|unknown|invalid|cannot|failed)\b", re.I)

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240


class JCli:
    def __init__(self, host, port, user, password, timeout=10):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.timeout = timeout
        self._pending = b""
        banner = self._read_until(b"Username: ", also=b"Authentication required")
        if b"Username: " not in banner:
            self.sock.sendall(b"\r\n")
            self._read_until(b"Username: ")
        self._send(user)
        self._read_until(b"Password: ")
        self._send(password)
        out = self._read_prompt()
        if b"Incorrect" in out:
            raise PermissionError("jCli login failed")

    def _recv(self, size):
        """Read from the socket, answer telnet negotiation and return only the text.
        Returns None when the connection closed (b"" means only negotiation arrived)."""
        chunk = self.sock.recv(size)
        if not chunk:
            return None
        data, out, replies, i = self._pending + chunk, bytearray(), bytearray(), 0
        self._pending = b""
        while i < len(data):
            b = data[i]
            if b != IAC:
                out.append(b)
                i += 1
                continue
            if i + 1 >= len(data):
                self._pending = data[i:]
                break
            cmd = data[i + 1]
            if cmd == IAC:
                out.append(IAC)
                i += 2
            elif cmd in (DO, DONT, WILL, WONT):
                if i + 2 >= len(data):
                    self._pending = data[i:]
                    break
                opt = data[i + 2]
                if cmd == DO:
                    replies += bytes([IAC, WONT, opt])
                elif cmd == WILL:
                    replies += bytes([IAC, DONT, opt])
                i += 3
            elif cmd == SB:
                end = data.find(bytes([IAC, SE]), i + 2)
                if end < 0:
                    self._pending = data[i:]
                    break
                i = end + 2
            else:
                i += 2
        if replies:
            self.sock.sendall(bytes(replies))
        return bytes(out)

    def _send(self, line):
        self.sock.sendall(line.encode() + b"\r\n")

    def _read_until(self, marker, also=None):
        buf, end = b"", time.time() + self.timeout
        while marker not in buf and not (also and also in buf) and time.time() < end:
            chunk = self._recv(4096)
            if chunk is None:
                break
            buf += chunk
        return buf

    def _read_prompt(self):
        buf, end = b"", time.time() + self.timeout
        while time.time() < end:
            chunk = self._recv(65536)
            if chunk is None:
                break
            buf += chunk
            if PROMPT.search(buf.rstrip(b"\r\n") + b" ") or buf.endswith((b"jcli : ", b"> ")):
                break
        return buf

    def run(self, line):
        self._send(line)
        return self._read_prompt().decode(errors="replace")

    def block(self, opener, fields):
        """Run an interactive add/update block, e.g. smppccm -a, then 'ok'."""
        out = [self.run(opener)]
        for k, v in fields.items():
            out.append(self.run(f"{k} {v}"))
        done = self.run("ok")
        out.append(done)
        if BLOCK_FAILED.search(done):
            # Jasmin refused the object but keeps the add/update session open, so every later command
            # would land in it as a bad key ("Unknown Httpcc key: ..."). Abandon it.
            out.append(self.run("ko"))
        return "".join(out)

    def close(self):
        try:
            self._send("quit")
        finally:
            self.sock.close()
