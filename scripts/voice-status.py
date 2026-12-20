"""Loopback-only SIP Supplier and two rejecting Clients for the GitHub voice job."""
import re
import select
import socket
import sys
import time
import uuid

HOST = "127.0.0.1"
CODES = {404: "Not Found", 480: "Temporarily Unavailable", 486: "Busy Here", 503: "Service Unavailable"}


def udp(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((HOST, port))
    return sock


def header(packet, name):
    match = re.search(r"^" + name + r":\s*([^\r\n]+)", packet, re.I | re.M)
    if not match:
        raise AssertionError(f"Missing {name}")
    return match[1]


def reject(sock, request, peer, code):
    lines = [f"SIP/2.0 {code} {CODES[code]}"]
    for name in ("Via", "From", "To", "Call-ID", "CSeq"):
        tag = ";tag=fixture" if name == "To" else ""
        lines.append(f"{name}: {header(request, name)}{tag}")
    sock.sendto(("\r\n".join(lines) + "\r\nContent-Length: 0\r\n\r\n").encode(), peer)


def check(port, dest, code, cause=None):
    with udp(0) as caller, udp(5999) as first, udp(5998) as last:
        local = f"{HOST}:{caller.getsockname()[1]}"
        remote = (HOST, port)
        uri = f"sip:{dest}@{HOST}:{port}"
        token = uuid.uuid4().hex
        common = (f"Via: SIP/2.0/UDP {local};branch=z9hG4bK{token};rport\r\n"
                  f"From: <sip:447700900{code}@{local}>;tag={token}\r\n"
                  f"Call-ID: {token}@{local}\r\nMax-Forwards: 70\r\n")
        sdp = (f"v=0\r\no=test 1 1 IN IP4 {HOST}\r\ns=test\r\nc=IN IP4 {HOST}\r\n"
               "t=0 0\r\nm=audio 30000 RTP/AVP 0 8\r\n")
        invite = (f"INVITE {uri} SIP/2.0\r\n{common}To: <{uri}>\r\nCSeq: 1 INVITE\r\n"
                  f"Contact: <sip:test@{local}>\r\nContent-Type: application/sdp\r\n"
                  f"Content-Length: {len(sdp)}\r\n\r\n{sdp}")
        caller.sendto(invite.encode(), remote)
        seen = []
        end = time.monotonic() + 15
        while time.monotonic() < end:
            for sock in select.select([caller, first, last], [], [], 0.5)[0]:
                data, peer = sock.recvfrom(65535)
                packet = data.decode("ascii", "replace")
                if sock is not caller:
                    if packet.startswith("INVITE "):
                        if sock not in seen:
                            seen.append(sock)
                        reject(sock, packet, peer, 503 if sock is first else code)
                    continue
                status = int(packet.split()[1])
                if status < 200:
                    continue
                ack = (f"ACK {uri} SIP/2.0\r\n{common}To: {header(packet, 'To')}\r\n"
                       "CSeq: 1 ACK\r\nContent-Length: 0\r\n\r\n")
                caller.sendto(ack.encode(), remote)
                expected = [] if cause else ([first, last] if dest.startswith("33") else [last])
                print(dest, "expected", code, "received", status, "Client count", len(seen), flush=True)
                assert seen == expected and status == code
                if cause:
                    assert re.search(rf"Q\.850;\s*cause={cause}\b", header(packet, "Reason"), re.I)
                return
        raise AssertionError(f"No final SIP answer for {dest}")


if __name__ == "__main__":
    port = int(sys.argv[1])
    failures = []
    for number, codes in (("442079460990", CODES), ("33639980000", CODES),
                          ("442079460991", (404,)), ("442079469999", (503,))):
        for code in codes:
            try:
                check(port, number, code, {"442079460991": 1, "442079469999": 34}.get(number))
            except AssertionError as exc:
                failures.append((number, code, str(exc)))
    if failures:
        raise SystemExit(f"SIP failures: {failures}")
