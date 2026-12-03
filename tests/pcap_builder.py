"""Builds small fake SMPP captures for the capture tests: Ethernet + IPv4 + TCP + SMPP."""
import struct

from captures.pcap import write_new_pcap

SYN, ACK, FIN, RST, PSH = 0x02, 0x10, 0x01, 0x04, 0x08


def _ip(a):
    return bytes(int(x) for x in a.split("."))


def packet(src, sport, dst, dport, flags, seq, payload=b"", ack=0):
    tcp = struct.pack(">HHIIBBHHH", sport, dport, seq & 0xFFFFFFFF, ack, 5 << 4, flags, 65535, 0, 0) + payload
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp), 1, 0x4000, 64, 6, 0, _ip(src), _ip(dst)) + tcp
    return b"\x00\x11\x22\x33\x44\x55\x66\x77\x88\x99\xaa\xbb\x08\x00" + ip


def pdu(cmd, status, seq, body=b""):
    return struct.pack(">IIII", 16 + len(body), cmd, status, seq) + body


def bind(system_id, password, cmd=0x09, seq=1, system_type=""):
    body = system_id.encode() + b"\0" + password.encode() + b"\0" + system_type.encode() + b"\0" + b"\x34\x00\x00\x00"
    return pdu(cmd, 0, seq, body)


def bind_resp(status, seq=1, cmd=0x09, system_id="SMSC"):
    return pdu(cmd | 0x80000000, status, seq, b"" if status else system_id.encode() + b"\0")


def submit(text, seq=2, cmd=0x04, esm=0):
    t = text.encode()
    body = (b"\0" + b"\x01\x01" + b"447700900001\0" + b"\x01\x01" + b"447700900002\0"
            + bytes([esm, 0, 0]) + b"\0" + b"\0" + b"\x01\x00\x00\x00" + bytes([len(t)]) + t)
    return pdu(cmd, 0, seq, body)


class Conversation:
    """One TCP connection. `client` opens it to `server`."""

    def __init__(self, client, cport, server, sport, t=1000.0):
        self.c, self.cp, self.s, self.sp = client, cport, server, sport
        self.cseq, self.sseq, self.t, self.packets = 1000, 5000, t, []

    def _add(self, from_client, flags, payload=b""):
        self.t += 0.01
        if from_client:
            self.packets.append((self.t, packet(self.c, self.cp, self.s, self.sp, flags, self.cseq, payload)))
            self.cseq += len(payload) + (1 if flags & (SYN | FIN) else 0)
        else:
            self.packets.append((self.t, packet(self.s, self.sp, self.c, self.cp, flags, self.sseq, payload)))
            self.sseq += len(payload) + (1 if flags & (SYN | FIN) else 0)
        return self

    def syn(self):
        return self._add(True, SYN)

    def synack(self):
        return self._add(False, SYN | ACK)

    def handshake(self):
        return self.syn().synack()._add(True, ACK)

    def client_sends(self, data):
        return self._add(True, PSH | ACK, data)

    def server_sends(self, data):
        return self._add(False, PSH | ACK, data)

    def rst_from_server(self):
        return self._add(False, RST | ACK)

    def fin_from_server(self):
        return self._add(False, FIN | ACK)

    def fin_from_client(self):
        return self._add(True, FIN | ACK)


def save(path, *conversations):
    pkts = sorted((p for c in conversations for p in c.packets), key=lambda x: x[0])
    write_new_pcap(path, pkts)
    return path
