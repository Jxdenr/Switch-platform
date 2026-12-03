"""Turns the facts from a capture (captures/pcap.py) into a plain-English verdict.

The verdict answers the question the person asks when a bind is down: whose side is the fault on?
  working   the bind was up and healthy during the capture
  theirs    the other side is the problem (they don't answer, refuse us, or send nothing)
  ours      our side is the problem (we don't connect, don't answer, or refuse them wrongly)
  settings  both sides work but the details don't match (password, username, allowed IP, port)
  unclear   not enough in the capture to say
"""
from datetime import datetime, timezone as dt_tz

from .pcap import STATUS, password_hash, status_name

VERDICTS = {
    "working": ("Working", "ok", "The bind was up and healthy during the capture."),
    "theirs": ("Their side", "bad", "The capture points to a problem on the other side."),
    "ours": ("Our side", "bad", "The capture points to a problem on our side."),
    "settings": ("Settings don't match", "warn", "Both sides are up, but the login details don't match."),
    "unclear": ("Not sure", "free", "There wasn't enough in the capture to tell."),
}


def _status(code):
    name, meaning = status_name(code)
    return f"{meaning} ({name})"


def _when(ts):
    return datetime.fromtimestamp(ts, dt_tz.utc).strftime("%H:%M:%S UTC") if ts else ""


class Explainer:
    def __init__(self, capture, bind, facts):
        self.c, self.bind, self.f = capture, bind, facts
        self.side = capture.side
        self.findings = []   # (level, text): level is ok / warn / bad / info
        self.verdict = None
        self.headline = ""

    def say(self, level, text):
        self.findings.append((level, text))

    def decide(self, verdict, headline):
        if self.verdict is None:
            self.verdict, self.headline = verdict, headline

    # -- helpers --
    @property
    def peer(self):
        b = self.bind
        if self.side == "out":
            return f"{b.ip if hasattr(b, 'ip') else b.host}:{b.port}"
        return "them"

    def password_matches(self, bind_fact):
        saved = getattr(self.bind, "password", None)
        if saved is None:
            return None
        return password_hash(self.c.token.hex, saved) == bind_fact["password_hash"]

    # -- the walk through what happened --
    def run(self):
        f, conns = self.f, self.f.get("connections", [])
        if not getattr(self.bind, "enabled", True):
            self.say("warn", "This bind is switched off on our side (Enabled is unticked), so we won't "
                             + ("connect to them." if self.side == "out" else "accept their login."))
        if not conns:
            self.nothing(f)
        for i, cn in enumerate(conns, 1):
            self.connection(i, cn, many=len(conns) > 1)
        if f.get("other_logins") and self.side == "in":
            self.say("info", f"{f['other_logins']} other login attempt(s) on our SMPP port used a different "
                             f"username. If the other side says they're trying, check they use \"{self.bind.username}\".")
        if f.get("truncated"):
            self.say("info", "The capture hit its packet limit and stopped early.")
        if any(cn.get("gap") for cn in conns):
            self.say("info", "Some packets were missed while capturing, so a few messages may not be read.")
        if self.verdict is None:
            self.decide("unclear", "Nothing in the capture shows a clear fault.")
        self.findings = self._merge(self.findings)
        title, tone, _ = VERDICTS[self.verdict]
        return {"verdict": self.verdict, "verdict_label": title, "tone": tone, "headline": self.headline,
                "findings": self.findings}

    @staticmethod
    def _merge(findings):
        """Reconnect attempts repeat the same story: say it once, with how many connections it happened on."""
        import re
        counts, order = {}, []
        for level, text in findings:
            key = (level, re.sub(r"^Connection \d+: ", "", text))
            if key not in counts:
                order.append(key)
            counts[key] = counts.get(key, 0) + 1
        return [(lvl, t + (f" (on {counts[(lvl, t)]} connections)" if counts[(lvl, t)] > 1 else ""))
                for lvl, t in order]

    def nothing(self, f):
        if self.side == "out":
            if getattr(self.bind, "enabled", True):
                self.decide("ours", f"We didn't try to connect to {self.peer} at all during the capture.")
                self.say("bad", "No packets went from us to their address. The part of our platform that "
                                "connects out may be stopped, or it's waiting a while before retrying. "
                                "Try again in a minute; if it's still empty, it's on our side.")
            else:
                self.decide("ours", "We didn't connect because the bind is switched off here.")
            return
        ips = [x.strip() for x in (self.bind.ip or "").split(",") if x.strip()]
        self.decide("theirs", "Nothing arrived from them during the capture.")
        self.say("bad", "No connection attempts reached our SMPP port"
                        + (f" from {', '.join(ips)}" if ips else " using this bind's username")
                        + ". They're not trying to connect, are pointing at the wrong address or port, "
                          "or a firewall in between is blocking them.")
        if ips:
            self.say("info", "If they've moved to a new IP address, their attempts won't show here until it's "
                             "added to Allowed IPs.")
        else:
            self.say("info", "This bind accepts any IP, so we can only spot their attempts by username. "
                             "Add their IP to Allowed IPs to also catch attempts that never got as far as logging in.")
        if getattr(self.bind, "bound", False):
            self.say("info", "The bind shows as up, so it may have connected before the capture started. "
                             "Captures only see connections that send something while they run.")

    def connection(self, i, cn, many):
        pre = f"Connection {i}: " if many else ""
        we_open = self.side == "out"
        if not cn["established"]:
            if we_open:
                if cn.get("reset_by") == "them":
                    self.decide("theirs", f"Their server refused the connection on {self.peer}.")
                    self.say("bad", pre + "We knocked and their server said nobody is listening on that port "
                                          "(TCP reset). Check the port with them, or their SMPP service is down.")
                else:
                    self.decide("theirs", f"Their server at {self.peer} didn't answer.")
                    self.say("bad", pre + f"We tried to connect {cn['syn']} time(s) and got no reply at all. "
                                          "Usually their firewall hasn't whitelisted our IP "
                                          f"({', '.join(self.f.get('our_ips') or []) or 'our server IP'}), "
                                          "or the address is wrong.")
            else:
                if cn.get("reset_by") == "us":
                    self.decide("ours", "They reached us but our SMPP service refused the connection.")
                    self.say("bad", pre + "Their connection arrived and our server reset it. Our SMPP service "
                                          "is probably stopped.")
                else:
                    self.decide("ours", "Their connection attempts reach us but we don't answer.")
                    self.say("bad", pre + f"They tried {cn['syn']} time(s) and our server never replied. "
                                          "Check our SMPP service is running and our firewall allows their IP.")
            return
        binds = cn["binds"]
        if not binds:
            if cn.get("not_smpp"):
                self.decide("settings", "The data on this connection isn't SMPP.")
                self.say("warn", pre + "Something connected but didn't speak SMPP. Often it's TLS/SSL or HTTP "
                                       "pointed at an SMPP port.")
            elif cn["opened_by"] is None:
                self.say("info", pre + "This connection was already open before the capture started.")
            else:
                opener_is_us = cn["opened_by"] == "us"
                self.decide("ours" if opener_is_us else "theirs",
                            "The connection opened but no login was sent.")
                self.say("bad", pre + ("We" if opener_is_us else "They") + " connected but never sent a login "
                                      "(bind) during the capture.")
        for b in binds:
            self.login(pre, b)
        self.session(pre, cn)

    def login(self, pre, b):
        ours = b["by"] == "us"
        who, other = ("We", "they") if ours else ("They", "we")
        detail = (f"{who} logged in as \"{b['system_id']}\" ({b['mode']}, SMPP {b['version'] or '?'}) "
                  f"with a {b['password_len']}-character password")
        if b["password_len"] > 8:
            self.say("warn", pre + f"The password sent is {b['password_len']} characters. SMPP allows 8, so "
                                   "many platforms cut it short and the login fails.")
        match = self.password_matches(b)
        if b["status"] is None:
            self.decide("theirs" if ours else "ours", "The login got no answer.")
            self.say("bad", pre + detail + f", and {other} never answered it.")
            return
        if b["status"] == 0:
            self.say("ok", pre + detail + ". Accepted" + (f" in {b['reply_secs']}s." if b.get("reply_secs") is not None else "."))
            return
        code = b["status"]
        self.say("bad", pre + detail + f". {other.capitalize()} refused it: {_status(code)}.")
        saved_len = len(getattr(self.bind, "password", "") or "")
        if code == 0x0E:   # wrong password
            if ours:
                self.decide("settings", "They rejected our password.")
                self.say("info", f"We sent the password saved here ({saved_len} characters). Ask them to confirm "
                                 "the password for this account, or reset it.")
            else:
                self.decide("theirs" if match is False else "settings", "They're using the wrong password.")
                self.say("info", f"They sent {b['password_len']} characters; the password saved here is "
                                 f"{saved_len}." + (" They don't match." if match is False else ""))
        elif code == 0x0F:   # username not known
            if ours:
                self.decide("settings", "They don't recognise our username.")
                self.say("info", f"Ask them to confirm the system ID; we sent \"{b['system_id']}\".")
            else:
                self.decide("ours" if not getattr(self.bind, "enabled", True) else "settings",
                            "We refused their username.")
        elif code == 0x0D:   # bind failed
            if ours:
                self.decide("theirs", "They refused our login without a specific reason.")
                self.say("info", "Most often our IP isn't on their allow list for this account, or the account "
                                 "is switched off their side.")
            else:
                ips = self.bind.ip or "any"
                self.decide("settings", "Their IP isn't in this bind's Allowed IPs.")
                self.say("info", f"They connected from {self._them_ip()}; Allowed IPs here: {ips}. "
                                 "If their IP changed, update Allowed IPs.")
        elif code == 0x05:
            self.decide("theirs" if ours else "settings", "Too many sessions on this login.")
            self.say("info", "The login is already in use. An old session may still be open; ask them to drop it, "
                             "or allow more sessions.")
        else:
            self.decide("theirs" if ours else "ours", f"The login was refused: {_status(code)}.")

    def _them_ip(self):
        cn = (self.f.get("connections") or [{}])[0]
        return (cn.get("them") or "?").rsplit(":", 1)[0]

    def session(self, pre, cn):
        if not any(b["status"] == 0 for b in cn["binds"]) and cn["opened_by"] is not None:
            return
        e, msgs = cn["enquire"], cn["messages"]
        if e["us_sent"] and e["us_answered"] < e["us_sent"]:
            missed = e["us_sent"] - e["us_answered"]
            self.decide("theirs", "They stopped answering our keep-alive checks.")
            self.say("bad", pre + f"{missed} of our {e['us_sent']} keep-alive checks (enquire_link) got no answer.")
        if e["them_sent"] and e["them_answered"] < e["them_sent"]:
            missed = e["them_sent"] - e["them_answered"]
            self.decide("ours", "We didn't answer their keep-alive checks.")
            self.say("bad", pre + f"We didn't answer {missed} of their {e['them_sent']} keep-alive checks.")
        if e["us_sent"] or e["them_sent"]:
            if e["us_answered"] == e["us_sent"] and e["them_answered"] == e["them_sent"]:
                self.say("ok", pre + f"Keep-alive checks answered both ways ({e['us_sent'] + e['them_sent']}).")
        sent = msgs["us_sent"] + msgs["them_sent"]
        if sent:
            self.say("ok" if not cn["errors"] else "warn",
                     pre + f"Messages: we sent {msgs['us_sent']} ({msgs['us_ok']} accepted), they sent "
                           f"{msgs['them_sent']} ({msgs['them_ok']} accepted).")
        for key, n in sorted(cn["errors"].items()):
            by, code = key.split(":")
            code = int(code)
            refuser = "They" if by == "them" else "We"
            self.say("warn", pre + f"{refuser} refused {n} message(s): {_status(code)}.")
            if code == 0x58 and by == "them":
                self.decide("settings", "They're throttling us: we send faster than they allow.")
                self.say("info", "Lower Max messages per second on this bind to the rate they give you.")
        if cn["unbind_by"]:
            who = "They" if cn["unbind_by"][0] == "them" else "We"
            self.say("warn", pre + f"{who} logged out (unbind).")
            self.decide("theirs" if who == "They" else "ours", f"{who} ended the session.")
        if cn["reset_by"]:
            who = "They" if cn["reset_by"] == "them" else "We"
            self.say("warn", pre + f"{who} cut the connection (TCP reset).")
            self.decide("theirs" if who == "They" else "ours", f"{who} cut the connection.")
        elif cn["closed_by"]:
            who = "They" if cn["closed_by"] == "them" else "We"
            self.say("warn", pre + f"{who} closed the connection.")
            self.decide("theirs" if who == "They" else "ours", f"{who} closed the connection.")
        if cn["nack_by"]:
            who = "They" if cn["nack_by"][0] == "them" else "We"
            self.say("warn", pre + f"{who} sent {len(cn['nack_by'])} generic_nack(s): a message the other side "
                                   "couldn't read.")
        if not cn["reset_by"] and not cn["closed_by"] and not cn["unbind_by"]:
            self.decide("working", "The bind was up and healthy during the capture.")


def explain(capture, bind, facts):
    return Explainer(capture, bind, facts).run()


def connection_rows(facts):
    """Rows for the table of connections on the capture page."""
    rows = []
    for cn in facts.get("connections", []):
        b = cn["binds"][-1] if cn["binds"] else None
        rows.append({
            "them": cn["them"], "us": cn["us"], "start": _when(cn["start"]),
            "opened_by": {"us": "Us", "them": "Them"}.get(cn["opened_by"], "Before capture"),
            "login": (b["system_id"] if b else "None sent"),
            "result": ("No answer" if b and b["status"] is None else
                       "Accepted" if b and b["status"] == 0 else
                       STATUS.get(b["status"], (f"0x{b['status']:X}",))[0] if b else
                       ("No reply to connect" if not cn["established"] else "-")),
            "packets": cn["packets"],
        })
    return rows
