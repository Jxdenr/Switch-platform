"""Loopback SIP Client for the disposable GitHub voice job."""
import os
import select
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

HOST = "127.0.0.1"


def fs(command):
    return subprocess.check_output(
        ["docker", "compose", "exec", "-T", "freeswitch", "fs_cli", "-x", command],
        timeout=25, text=True).strip()


def receive(stream):
    first = stream.readline().decode().strip()
    headers = {}
    while True:
        line = stream.readline()
        if not line:
            raise EOFError("TLS connection closed before SIP headers")
        if line == b"\r\n":
            break
        name, value = line.decode().split(":", 1)
        headers[name.lower()] = value.strip()
    stream.read(int(headers.get("content-length", 0)))
    return first.split()[0], headers


def answer(conn, port):
    with conn.makefile("rb") as stream:
        method, h = receive(stream)
        assert method == "INVITE" and h["via"].startswith("SIP/2.0/TLS")
        sdp = ("v=0\r\no=ci 1 1 IN IP4 127.0.0.1\r\ns=ci\r\nc=IN IP4 127.0.0.1\r\n"
               "t=0 0\r\nm=audio 19640 RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\n")
        response = ("SIP/2.0 200 OK\r\n"
                    f"Via: {h['via']}\r\nFrom: {h['from']}\r\nTo: {h['to']};tag=ci\r\n"
                    f"Call-ID: {h['call-id']}\r\nCSeq: {h['cseq']}\r\n"
                    f"Contact: <sip:ci@127.0.0.1:{port};transport=tls>\r\n"
                    f"Content-Type: application/sdp\r\nContent-Length: {len(sdp)}\r\n\r\n{sdp}")
        conn.sendall(response.encode())
        method, ack = receive(stream)
        assert method == "ACK" and ack["call-id"] == h["call-id"]


def check(folder, name, port):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(folder / f"{name}.crt", folder / f"{name}.key")
    addr = (HOST, port)
    with socket.socket() as listener, socket.socket(type=socket.SOCK_DGRAM) as udp:
        listener.bind(addr)
        udp.bind(addr)
        listener.listen()
        listener.settimeout(12)
        command = ("originate {process_cdr=false,originate_timeout=8}"
                   f"sofia/citls/447700900123@{HOST}:{port};transport=tls &sleep(500)")
        with subprocess.Popen(["docker", "compose", "exec", "-T", "freeswitch", "fs_cli", "-x", command],
                              stdout=subprocess.PIPE, text=True) as proc:
            with listener.accept()[0] as raw:
                raw.settimeout(10)
                assert raw.recv(1, socket.MSG_PEEK) == b"\x16", "plaintext TCP fallback"
                try:
                    with ctx.wrap_socket(raw, server_side=True) as conn:
                        if name == "good":
                            answer(conn, port)
                        else:
                            # Sofia can reject the chain after the TLS handshake, before any SIP bytes.
                            conn.settimeout(3)
                            try:
                                data = conn.recv(8)
                            except (BrokenPipeError, ConnectionResetError):
                                data = b""
                            assert data == b"", f"untrusted peer received {data!r}"
                            print("Switch closed the untrusted connection without sending SIP")
                except ssl.SSLError as error:
                    if name != "bad" or "UNKNOWN_CA" not in str(error):
                        raise
                    print("Rejected unknown CA")
            output = proc.communicate(timeout=15)[0].strip()
            print(name, output)
            assert output.startswith("+OK" if name == "good" else "-ERR")
            assert not select.select([udp], [], [], 0.3)[0], "UDP fallback"
            while select.select([listener], [], [], 0)[0]:
                with listener.accept()[0] as retry:
                    retry.settimeout(2)
                    assert retry.recv(1) == b"\x16", "plaintext retry"


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("Only for the disposable voice job")
    for _ in range(15):
        if any("citls" in line and "RUNNING" in line for line in fs("sofia status").splitlines()):
            break
        time.sleep(1)
    else:
        raise RuntimeError("Synthetic TLS profile did not start")
    check(Path(sys.argv[1]), "good", 15962)
    check(Path(sys.argv[1]), "bad", 15963)
