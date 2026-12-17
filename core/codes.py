"""Telecom status codes, every one with a plain-English meaning.

People who use the switch range from telecom engineers to beginners, so wherever a code is shown
we show the real code (what the carrier, client or switch actually sent) AND what it means.
The AI help agent reads the same tables to diagnose problems.

Each code is stored on a record as a short key: "<family>:<value>", for example
    smpp:0x58    SMPP command_status in a *_resp (SMPP 3.4 + 5.0)
    stat:UNDELIV delivery receipt state (SMPP 3.4 Appendix B / message_state TLV)
    err:027      the err: field of a receipt (SMSC specific; most use GSM MAP numbers)
    map:27       a GSM MAP error (3GPP TS 29.002)
    neterr:3:27  network_error_code TLV: network type and error
    http:503     HTTP status (IANA registry)
    sip:486      SIP response (IANA registry)
    q850:17      ISDN cause / hang-up cause (ITU-T Q.850)
    fs:MEDIA_TIMEOUT  FreeSWITCH hang-up cause that has no Q.850 number
    net:timeout  no protocol answer at all (timeout, refused connection, dropped link)

Sources, checked Dec 2026: SMPP v3.4 and v5.0 specs (smpp.org); IANA SIP response codes and HTTP
status codes registries; ITU-T Q.850 (incl. amendments); FreeSWITCH hang-up cause table
(developer.signalwire.com); 3GPP TS 29.002 MAP error codes.

Kinds say what a code means for the traffic, and colour the label:
    ok    it worked
    info  in progress, not a final answer
    temp  temporary: trying again later or on another route may work
    perm  permanent: retrying the same thing won't help; something needs fixing
"""
from dataclasses import dataclass

OK, INFO, TEMP, PERM = "ok", "info", "temp", "perm"
TONE = {OK: "ok", INFO: "free", TEMP: "warn", PERM: "bad"}
KIND_WORDS = {OK: "Worked.", INFO: "Still in progress.", TEMP: "Temporary: a retry or another route may work.",
              PERM: "Permanent: retrying won't help until the cause is fixed."}


# ---------------------------------------------------------------- SMPP command_status
# value: (name, short title, meaning, kind)
SMPP = {
    0x00: ("ESME_ROK", "OK", "Accepted. No error.", OK),
    0x01: ("ESME_RINVMSGLEN", "Message length invalid", "The message text is too long or its length field is wrong.", PERM),
    0x02: ("ESME_RINVCMDLEN", "Command length invalid", "The packet's length field doesn't match its contents. Usually a software bug on the sending side.", PERM),
    0x03: ("ESME_RINVCMDID", "Command not recognised", "The other side doesn't support this SMPP command.", PERM),
    0x04: ("ESME_RINVBNDSTS", "Wrong bind state", "Not allowed in the current bind state, for example sending before logging in, or sending on a receiver-only bind.", PERM),
    0x05: ("ESME_RALYBND", "Already bound", "This login is already connected, or has reached its session limit.", TEMP),
    0x06: ("ESME_RINVPRTFLG", "Priority flag invalid", "The priority setting on the message isn't allowed.", PERM),
    0x07: ("ESME_RINVREGDLVFLG", "Receipt flag invalid", "The delivery receipt request (registered_delivery) isn't allowed.", PERM),
    0x08: ("ESME_RSYSERR", "System error", "Something went wrong inside the other side's platform. Usually temporary.", TEMP),
    0x0A: ("ESME_RINVSRCADR", "Sender refused", "The sender ID (source address) isn't allowed or is badly formed.", PERM),
    0x0B: ("ESME_RINVDSTADR", "Destination refused", "The phone number sent to isn't valid or isn't covered.", PERM),
    0x0C: ("ESME_RINVMSGID", "Message ID invalid", "The message ID in the request isn't known.", PERM),
    0x0D: ("ESME_RBINDFAIL", "Bind failed", "Login refused. Often the IP isn't whitelisted or the account is switched off.", PERM),
    0x0E: ("ESME_RINVPASWD", "Wrong password", "The password for this login is wrong.", PERM),
    0x0F: ("ESME_RINVSYSID", "Username not recognised", "The username (system ID) doesn't exist on the other side.", PERM),
    0x11: ("ESME_RCANCELFAIL", "Cancel failed", "A request to cancel a message didn't work.", PERM),
    0x13: ("ESME_RREPLACEFAIL", "Replace failed", "A request to replace a message didn't work.", PERM),
    0x14: ("ESME_RMSGQFUL", "Queue full", "The other side's message queue is full. Slow down and retry.", TEMP),
    0x15: ("ESME_RINVSERTYP", "Service type invalid", "The service_type field isn't allowed.", PERM),
    0x33: ("ESME_RINVNUMDESTS", "Number of destinations invalid", "Too many or too few numbers in a multi-send.", PERM),
    0x34: ("ESME_RINVDLNAME", "Distribution list invalid", "The distribution list name isn't known.", PERM),
    0x40: ("ESME_RINVDESTFLAG", "Destination flag invalid", "A multi-send destination flag is wrong.", PERM),
    0x42: ("ESME_RINVSUBREP", "Submit-with-replace invalid", "The replace-if-present setting isn't allowed.", PERM),
    0x43: ("ESME_RINVESMCLASS", "esm_class invalid", "The message type flags (esm_class) aren't allowed.", PERM),
    0x44: ("ESME_RCNTSUBDL", "Can't submit to list", "Sending to a distribution list isn't allowed.", PERM),
    0x45: ("ESME_RSUBMITFAIL", "Submit failed", "The message was refused. A general refusal: the other side gives no more detail.", PERM),
    0x48: ("ESME_RINVSRCTON", "Sender number type invalid", "The sender's TON (number type) isn't accepted. Try International for numbers or Alphanumeric for names.", PERM),
    0x49: ("ESME_RINVSRCNPI", "Sender number plan invalid", "The sender's NPI (numbering plan) isn't accepted.", PERM),
    0x50: ("ESME_RINVDSTTON", "Destination number type invalid", "The destination's TON (number type) isn't accepted.", PERM),
    0x51: ("ESME_RINVDSTNPI", "Destination number plan invalid", "The destination's NPI (numbering plan) isn't accepted.", PERM),
    0x53: ("ESME_RINVSYSTYP", "System type invalid", "The system type sent at login isn't accepted.", PERM),
    0x54: ("ESME_RINVREPFLAG", "Replace flag invalid", "The replace_if_present flag isn't allowed.", PERM),
    0x55: ("ESME_RINVNUMMSGS", "Number of messages invalid", "The number of messages asked for isn't allowed.", PERM),
    0x58: ("ESME_RTHROTTLED", "Throttled", "Sending too fast for this connection's speed limit. Slow down and retry.", TEMP),
    0x61: ("ESME_RINVSCHED", "Scheduled time invalid", "The scheduled delivery time is wrong.", PERM),
    0x62: ("ESME_RINVEXPIRY", "Validity period invalid", "The validity (expiry) time is wrong.", PERM),
    0x63: ("ESME_RINVDFTMSGID", "Predefined message invalid", "The predefined (canned) message ID isn't known.", PERM),
    0x64: ("ESME_RX_T_APPN", "Temporary app error", "The other side's application had a temporary error. Retry later.", TEMP),
    0x65: ("ESME_RX_P_APPN", "Permanent app error", "The other side's application refused it for good.", PERM),
    0x66: ("ESME_RX_R_APPN", "Rejected by app", "The other side's application rejected the message.", PERM),
    0x67: ("ESME_RQUERYFAIL", "Query failed", "A status query for a message didn't work.", PERM),
    0xC0: ("ESME_RINVOPTPARSTREAM", "Optional fields corrupt", "The optional fields (TLVs) at the end of the packet are badly formed.", PERM),
    0xC1: ("ESME_ROPTPARNOTALLWD", "Optional field not allowed", "An optional field (TLV) was sent that isn't allowed here.", PERM),
    0xC2: ("ESME_RINVPARLEN", "Field length invalid", "An optional field (TLV) has the wrong length.", PERM),
    0xC3: ("ESME_RMISSINGOPTPARAM", "Required field missing", "A required optional field (TLV) is missing.", PERM),
    0xC4: ("ESME_RINVOPTPARAMVAL", "Field value invalid", "An optional field (TLV) has a value that isn't allowed.", PERM),
    0xFE: ("ESME_RDELIVERYFAILURE", "Delivery failure", "Delivery failed. Used for data_sm transactions.", PERM),
    0xFF: ("ESME_RUNKNOWNERR", "Unknown error", "The other side reported an error without saying what.", TEMP),
    # SMPP 5.0
    0x100: ("ESME_RSERTYPUNAUTH", "Service type not authorised", "This login isn't allowed to use that service type.", PERM),
    0x101: ("ESME_RPROHIBITED", "Prohibited", "This login isn't allowed to do that.", PERM),
    0x102: ("ESME_RSERTYPUNAVAIL", "Service type unavailable", "That service type isn't available right now.", TEMP),
    0x103: ("ESME_RSERTYPDENIED", "Service type denied", "That service type was refused.", PERM),
    0x104: ("ESME_RINVDCS", "Coding invalid", "The data coding (character set) of the message isn't supported.", PERM),
    0x105: ("ESME_RINVSRCADDRSUBUNIT", "Sender sub-unit invalid", "The source address sub-unit isn't valid.", PERM),
    0x106: ("ESME_RINVDSTADDRSUBUNIT", "Destination sub-unit invalid", "The destination address sub-unit isn't valid.", PERM),
    0x107: ("ESME_RINVBCASTFREQINT", "Broadcast frequency invalid", "Cell broadcast: the repeat interval isn't valid.", PERM),
    0x108: ("ESME_RINVBCASTALIAS_NAME", "Broadcast alias invalid", "Cell broadcast: the alias name isn't valid.", PERM),
    0x109: ("ESME_RINVBCASTAREAFMT", "Broadcast area format invalid", "Cell broadcast: the area format isn't valid.", PERM),
    0x10A: ("ESME_RINVNUMBCAST_AREAS", "Broadcast areas invalid", "Cell broadcast: the number of areas isn't valid.", PERM),
    0x10B: ("ESME_RINVBCASTCNTTYPE", "Broadcast content type invalid", "Cell broadcast: the content type isn't valid.", PERM),
    0x10C: ("ESME_RINVBCASTMSGCLASS", "Broadcast message class invalid", "Cell broadcast: the message class isn't valid.", PERM),
    0x10D: ("ESME_RBCASTFAIL", "Broadcast failed", "Cell broadcast request failed.", PERM),
    0x10E: ("ESME_RBCASTQUERYFAIL", "Broadcast query failed", "Cell broadcast status query failed.", PERM),
    0x10F: ("ESME_RBCASTCANCELFAIL", "Broadcast cancel failed", "Cell broadcast cancel failed.", PERM),
    0x110: ("ESME_RINVBCAST_REP", "Broadcast repeat invalid", "Cell broadcast: the repetitions number isn't valid.", PERM),
    0x111: ("ESME_RINVBCASTSRVGRP", "Broadcast service group invalid", "Cell broadcast: the service group isn't valid.", PERM),
    0x112: ("ESME_RINVBCASTCHANIND", "Broadcast channel invalid", "Cell broadcast: the channel indicator isn't valid.", PERM),
}


def smpp_info(value):
    """(name, title, meaning, kind) for any command_status, including ranges the spec reserves."""
    if value in SMPP:
        return SMPP[value]
    if 0x400 <= value <= 0x4FF:
        return (f"0x{value:08X}", "Carrier's own error",
                "A code in the range SMPP keeps for each SMSC's own errors (0x400-0x4FF). Only this carrier's "
                "documentation says what it means: ask them, and note it in their account.", PERM)
    return (f"0x{value:08X}", "Non-standard error",
            "Not a code from the SMPP standard. The other side made it up; ask them what it means.", PERM)


# ---------------------------------------------------------------- delivery receipt states
# stat word in receipt text -> (message_state number, title, meaning, kind)
DLR_STAT = {
    "ENROUTE": (1, "En route", "The message is on its way and the network will keep trying.", INFO),
    "DELIVRD": (2, "Delivered", "The handset received the message.", OK),
    "EXPIRED": (3, "Expired", "The network kept trying until the validity period ran out (often the phone was off or out of coverage).", TEMP),
    "DELETED": (4, "Deleted", "The message was deleted before it was delivered (cancelled by the sender or the network).", PERM),
    "UNDELIV": (5, "Undeliverable", "The network couldn't deliver it, for example the number doesn't exist or is barred. The err code says why.", PERM),
    "ACCEPTD": (6, "Accepted", "Someone accepted it on the subscriber's behalf (e.g. a customer service tool). Not proof of delivery.", INFO),
    "UNKNOWN": (7, "Unknown", "The final state isn't known. On our records it also means no receipt came back in time.", TEMP),
    "REJECTD": (8, "Rejected", "The network or carrier refused the message, often for the sender ID, content or a block on the route.", PERM),
    "SKIPPED": (9, "Skipped", "SMPP 5.0: the message was skipped, so not sent (e.g. part of a broadcast that didn't apply).", PERM),
}


# ---------------------------------------------------------------- GSM MAP errors (3GPP TS 29.002)
# Most SMSCs report these numbers in a receipt's err: field and network_error_code TLV.
MAP = {
    1: ("unknownSubscriber", "Number doesn't exist", "The network has no such subscriber. The number is wrong, unallocated or cancelled.", PERM),
    3: ("unknownMSC", "Unknown switch", "The network switch (MSC) serving the phone isn't known.", TEMP),
    5: ("unidentifiedSubscriber", "Subscriber not identified", "The network couldn't identify the subscriber (often roaming or not registered).", TEMP),
    6: ("absentSubscriberSM", "Phone unreachable for SMS", "The phone is off, out of coverage, or not registered for SMS.", TEMP),
    7: ("unknownEquipment", "Unknown handset", "The handset (IMEI) isn't known to the network.", PERM),
    8: ("roamingNotAllowed", "Roaming not allowed", "The subscriber is roaming where they aren't allowed to.", PERM),
    9: ("illegalSubscriber", "Subscriber not allowed", "The subscriber failed authentication with the network.", PERM),
    10: ("bearerServiceNotProvisioned", "Service not set up", "The subscriber doesn't have this bearer service.", PERM),
    11: ("teleserviceNotProvisioned", "SMS not set up", "The subscriber's plan doesn't include receiving SMS.", PERM),
    12: ("illegalEquipment", "Handset blocked", "The handset is blacklisted (e.g. reported stolen).", PERM),
    13: ("callBarred", "Barred", "The subscriber is barred from receiving this (operator barring, unpaid bill or subscriber's own block).", PERM),
    14: ("forwardingViolation", "Forwarding not allowed", "The message would be forwarded in a way that isn't allowed.", PERM),
    15: ("cug-Reject", "Closed group refused", "Closed user group rules refused it.", PERM),
    16: ("illegalSS-Operation", "Illegal service operation", "A supplementary service operation wasn't allowed.", PERM),
    17: ("ss-ErrorStatus", "Service status error", "A supplementary service is in the wrong state.", PERM),
    18: ("ss-NotAvailable", "Service not available", "A supplementary service isn't available.", TEMP),
    19: ("ss-SubscriptionViolation", "Service subscription violation", "The subscriber's service subscription doesn't allow it.", PERM),
    20: ("ss-Incompatibility", "Service incompatible", "Two supplementary services clash.", PERM),
    21: ("facilityNotSupported", "Not supported", "The network or handset doesn't support this.", PERM),
    22: ("ongoingGroupCall", "Group call in progress", "A group call is in progress.", TEMP),
    25: ("noHandoverNumberAvailable", "No handover number", "Network handover resources ran out.", TEMP),
    26: ("subsequentHandoverFailure", "Handover failed", "A network handover failed.", TEMP),
    27: ("absentSubscriber", "Phone off or out of coverage", "The phone is switched off or has no signal. The network may retry until the message expires.", TEMP),
    28: ("incompatibleTerminal", "Handset incompatible", "The handset can't handle this kind of message.", PERM),
    29: ("shortTermDenial", "Refused for now", "Temporarily refused by the network.", TEMP),
    30: ("longTermDenial", "Refused long-term", "Refused by the network for the long term.", PERM),
    31: ("subscriberBusyForMT-SMS", "Phone busy", "The phone is busy with another message or call. Usually delivered on retry.", TEMP),
    32: ("sm-DeliveryFailure", "Delivery failure", "Delivery to the handset failed, often memory full or the SIM refused it.", TEMP),
    33: ("messageWaitingListFull", "Waiting list full", "Too many messages are already waiting for this phone.", TEMP),
    34: ("systemFailure", "Network system failure", "The mobile network had an internal failure.", TEMP),
    35: ("dataMissing", "Data missing", "Data the network needed was missing.", PERM),
    36: ("unexpectedDataValue", "Unexpected data", "The network got a value it didn't expect.", PERM),
    37: ("pw-RegistrationFailure", "Password registration failed", "Password registration failed.", PERM),
    38: ("negativePW-Check", "Password check failed", "Password check failed.", PERM),
    39: ("noRoamingNumberAvailable", "No roaming number", "No roaming number was available.", TEMP),
    40: ("tracingBufferFull", "Tracing buffer full", "The network's tracing buffer is full.", TEMP),
    42: ("targetCellOutsideGroupCallArea", "Outside group call area", "The cell is outside the group call area.", PERM),
    43: ("numberOfPW-AttemptsViolation", "Too many password attempts", "Too many password attempts.", PERM),
    44: ("numberChanged", "Number changed", "The subscriber's number has changed.", PERM),
    45: ("busySubscriber", "Subscriber busy", "The subscriber is busy.", TEMP),
    46: ("noSubscriberReply", "No reply", "The subscriber didn't reply.", TEMP),
    47: ("forwardingFailed", "Forwarding failed", "Forwarding failed.", TEMP),
    48: ("or-NotAllowed", "Optimal routing not allowed", "Optimal routing isn't allowed.", PERM),
    49: ("ati-NotAllowed", "Lookup not allowed", "Any-time-interrogation (subscriber lookup) isn't allowed.", PERM),
    50: ("noGroupCallNumberAvailable", "No group call number", "No group call number available.", TEMP),
    51: ("resourceLimitation", "Network busy", "The network is short of resources (congestion).", TEMP),
    52: ("unauthorizedRequestingNetwork", "Network not authorised", "The requesting network isn't authorised.", PERM),
    53: ("unauthorizedLCSClient", "Location client not authorised", "Location services client not authorised.", PERM),
    54: ("positionMethodFailure", "Position failed", "Positioning failed.", TEMP),
    58: ("unknownOrUnreachableLCSClient", "Location client unreachable", "Location services client unknown or unreachable.", PERM),
    59: ("mm-EventNotSupported", "Event not supported", "Mobility management event not supported.", PERM),
    60: ("atsi-NotAllowed", "Subscription lookup not allowed", "Any-time subscription interrogation isn't allowed.", PERM),
    61: ("atm-NotAllowed", "Modification not allowed", "Any-time modification isn't allowed.", PERM),
    62: ("informationNotAvailable", "Information not available", "The information asked for isn't available.", TEMP),
    71: ("unknownAlphabet", "Unknown alphabet", "The message's character set isn't known.", PERM),
    72: ("ussd-Busy", "USSD busy", "The phone is busy with a USSD session.", TEMP),
}

# network_error_code TLV (0x0423) first byte
NETWORK_TYPES = {1: "ANSI-136 access denied reason", 2: "IS-95 access denied reason", 3: "GSM",
                 4: "ANSI-136 cause code", 5: "IS-95 cause code", 6: "ANSI-41 error", 7: "SMPP error",
                 8: "Message centre specific"}


# ---------------------------------------------------------------- HTTP (IANA registry)
HTTP = {
    100: ("Continue", "Keep sending the request.", INFO), 101: ("Switching Protocols", "Changing protocol.", INFO),
    102: ("Processing", "Still working on it.", INFO), 103: ("Early Hints", "A hint before the answer.", INFO),
    104: ("Upload Resumption Supported", "The upload can be resumed.", INFO),
    200: ("OK", "Accepted.", OK), 201: ("Created", "Accepted and stored.", OK),
    202: ("Accepted", "Accepted for processing.", OK),
    203: ("Non-Authoritative Information", "Accepted (answer came via a proxy).", OK),
    204: ("No Content", "Accepted, with nothing to say back.", OK), 205: ("Reset Content", "Accepted.", OK),
    206: ("Partial Content", "Accepted (partial answer).", OK), 207: ("Multi-Status", "Accepted, with several results.", OK),
    208: ("Already Reported", "Accepted (already reported).", OK), 226: ("IM Used", "Accepted.", OK),
    300: ("Multiple Choices", "The address points to several places. Fix the URL.", PERM),
    301: ("Moved Permanently", "The address has moved for good. Update the URL.", PERM),
    302: ("Found", "The address redirects elsewhere. Update the URL.", PERM),
    303: ("See Other", "The address redirects elsewhere. Update the URL.", PERM),
    304: ("Not Modified", "Nothing changed. The address isn't a message endpoint.", PERM),
    305: ("Use Proxy", "Must go through a proxy.", PERM),
    307: ("Temporary Redirect", "The address redirects for now. Update the URL.", PERM),
    308: ("Permanent Redirect", "The address has moved for good. Update the URL.", PERM),
    400: ("Bad Request", "Their system didn't understand what we sent. Check the parameter names on the endpoint.", PERM),
    401: ("Unauthorized", "Their system wants a login or key we didn't send.", PERM),
    402: ("Payment Required", "Their system wants payment first.", PERM),
    403: ("Forbidden", "Their system refused us. Often our IP isn't on their allowed list.", PERM),
    404: ("Not Found", "Nothing at that URL. Check the endpoint address.", PERM),
    405: ("Method Not Allowed", "Wrong method. Try switching between GET and POST on the endpoint.", PERM),
    406: ("Not Acceptable", "They can't give an answer in the format asked for.", PERM),
    407: ("Proxy Authentication Required", "A proxy in between wants a login.", PERM),
    408: ("Request Timeout", "Their server gave up waiting for us. Usually temporary.", TEMP),
    409: ("Conflict", "Clashes with something already on their side.", PERM),
    410: ("Gone", "That URL has been removed for good.", PERM),
    411: ("Length Required", "They need a length header.", PERM),
    412: ("Precondition Failed", "A condition in the request wasn't met.", PERM),
    413: ("Content Too Large", "The request was too big for them.", PERM),
    414: ("URI Too Long", "The URL was too long. Long messages over GET can cause this: try POST.", PERM),
    415: ("Unsupported Media Type", "They don't accept the format we sent.", PERM),
    416: ("Range Not Satisfiable", "Range not available.", PERM),
    417: ("Expectation Failed", "An expectation header couldn't be met.", PERM),
    418: ("(Unused)", "Not a real error code. Their server is misconfigured.", PERM),
    421: ("Misdirected Request", "Sent to a server that can't answer for that address.", PERM),
    422: ("Unprocessable Content", "They understood it but refused the values.", PERM),
    423: ("Locked", "The item is locked on their side.", TEMP),
    424: ("Failed Dependency", "Failed because something else failed.", TEMP),
    425: ("Too Early", "Sent too early; they won't risk a repeat.", TEMP),
    426: ("Upgrade Required", "They need a newer protocol (often HTTPS).", PERM),
    428: ("Precondition Required", "They need a conditional request.", PERM),
    429: ("Too Many Requests", "We're sending faster than they allow. They are throttling us.", TEMP),
    431: ("Request Header Fields Too Large", "Headers too big.", PERM),
    451: ("Unavailable For Legal Reasons", "Blocked for legal reasons.", PERM),
    500: ("Internal Server Error", "Their system crashed while handling it. Usually their bug; we retry.", TEMP),
    501: ("Not Implemented", "Their server doesn't support this.", PERM),
    502: ("Bad Gateway", "A proxy in front of their system got a bad answer from it.", TEMP),
    503: ("Service Unavailable", "Their system is down or overloaded. We retry.", TEMP),
    504: ("Gateway Timeout", "A proxy in front of their system timed out waiting for it.", TEMP),
    505: ("HTTP Version Not Supported", "HTTP version not supported.", PERM),
    506: ("Variant Also Negotiates", "Their server is misconfigured.", PERM),
    507: ("Insufficient Storage", "Their server is out of space.", TEMP),
    508: ("Loop Detected", "Their server went in a loop.", PERM),
    510: ("Not Extended", "Not extended.", PERM),
    511: ("Network Authentication Required", "A captive portal or network login is in the way.", PERM),
}


# ---------------------------------------------------------------- SIP (IANA registry)
SIP = {
    100: ("Trying", "The next hop has the call and is working on it.", INFO),
    180: ("Ringing", "The phone is ringing.", INFO),
    181: ("Call Is Being Forwarded", "The call is being forwarded.", INFO),
    182: ("Queued", "The call is queued.", INFO),
    183: ("Session Progress", "Early audio (ringback or an announcement) is playing.", INFO),
    199: ("Early Dialog Terminated", "One early branch of the call ended.", INFO),
    200: ("OK", "Answered.", OK),
    202: ("Accepted", "Accepted (deprecated code).", OK),
    204: ("No Notification", "Accepted, nothing to report.", OK),
    300: ("Multiple Choices", "The number can be reached at several addresses.", PERM),
    301: ("Moved Permanently", "The number has moved for good.", PERM),
    302: ("Moved Temporarily", "Redirected to another address for now.", PERM),
    305: ("Use Proxy", "Must go through a given proxy.", PERM),
    380: ("Alternative Service", "The call should use another service.", PERM),
    400: ("Bad Request", "The other side couldn't understand our call request. Usually a format or header problem.", PERM),
    401: ("Unauthorized", "The other side wants a login (digest auth) for this call.", PERM),
    402: ("Payment Required", "The other side wants payment (often out of credit with them).", PERM),
    403: ("Forbidden", "Refused: often our IP isn't allowed, the route is closed or the account is blocked.", PERM),
    404: ("Not Found", "The number doesn't exist or isn't routed on the other side.", PERM),
    405: ("Method Not Allowed", "That SIP method isn't allowed there.", PERM),
    406: ("Not Acceptable", "The other side can't accept the call as offered.", PERM),
    407: ("Proxy Authentication Required", "A proxy wants a login for this call.", PERM),
    408: ("Request Timeout", "No final answer in time. The far end or the route didn't respond.", TEMP),
    410: ("Gone", "The number used to exist but no longer does.", PERM),
    412: ("Conditional Request Failed", "A condition in the request wasn't met.", PERM),
    413: ("Request Entity Too Large", "The request was too big.", PERM),
    414: ("Request-URI Too Long", "The address was too long.", PERM),
    415: ("Unsupported Media Type", "The audio or message format isn't supported.", PERM),
    416: ("Unsupported URI Scheme", "The address type isn't supported.", PERM),
    417: ("Unknown Resource-Priority", "The priority header isn't understood.", PERM),
    420: ("Bad Extension", "The other side doesn't support a SIP extension we required.", PERM),
    421: ("Extension Required", "The other side needs a SIP extension we didn't offer.", PERM),
    422: ("Session Interval Too Small", "The session timer was set too short.", PERM),
    423: ("Interval Too Brief", "The expiry time was too short.", PERM),
    424: ("Bad Location Information", "The location information was wrong.", PERM),
    425: ("Bad Alert Message", "The alert message was wrong.", PERM),
    428: ("Use Identity Header", "An identity (STIR/SHAKEN) header is required.", PERM),
    429: ("Provide Referrer Identity", "A referrer identity is required.", PERM),
    430: ("Flow Failed", "The connection used for this call failed.", TEMP),
    433: ("Anonymity Disallowed", "Calls with a hidden caller ID aren't accepted.", PERM),
    436: ("Bad Identity Info", "The identity (STIR/SHAKEN) information is invalid.", PERM),
    437: ("Unsupported Credential", "The identity certificate isn't supported.", PERM),
    438: ("Invalid Identity Header", "The identity (STIR/SHAKEN) header is invalid.", PERM),
    439: ("First Hop Lacks Outbound Support", "The first hop doesn't support SIP outbound.", PERM),
    440: ("Max-Breadth Exceeded", "Too many parallel branches.", PERM),
    469: ("Bad Info Package", "The INFO package isn't supported.", PERM),
    470: ("Consent Needed", "The recipient hasn't consented.", PERM),
    480: ("Temporarily Unavailable", "The person or route isn't available right now (phone off, not registered, no answer, or no capacity).", TEMP),
    481: ("Call/Transaction Does Not Exist", "The other side doesn't know this call.", PERM),
    482: ("Loop Detected", "The call went round in a loop. A routing mistake.", PERM),
    483: ("Too Many Hops", "The call passed through too many hops. Often a routing loop.", PERM),
    484: ("Address Incomplete", "The number was too short or incomplete.", PERM),
    485: ("Ambiguous", "The number matched more than one destination.", PERM),
    486: ("Busy Here", "The person called is busy.", TEMP),
    487: ("Request Terminated", "The call was cancelled before answer, usually the caller hung up.", TEMP),
    488: ("Not Acceptable Here", "No shared audio codec, or the media offer was refused.", PERM),
    489: ("Bad Event", "The event package isn't supported.", PERM),
    491: ("Request Pending", "A request clashed with one already in progress.", TEMP),
    493: ("Undecipherable", "An encrypted part couldn't be read.", PERM),
    494: ("Security Agreement Required", "A security agreement is required.", PERM),
    500: ("Server Internal Error", "The other side's switch had an internal error.", TEMP),
    501: ("Not Implemented", "The other side doesn't support that request.", PERM),
    502: ("Bad Gateway", "A gateway along the way got a bad answer from the next hop.", TEMP),
    503: ("Service Unavailable", "The carrier's switch couldn't take the call (overloaded, down or no route/capacity).", TEMP),
    504: ("Server Time-out", "A server along the way timed out waiting for the next hop.", TEMP),
    505: ("Version Not Supported", "SIP version not supported.", PERM),
    513: ("Message Too Large", "The SIP message was too big.", PERM),
    555: ("Push Notification Service Not Supported", "The push notification service isn't supported.", PERM),
    580: ("Precondition Failure", "Call preconditions (e.g. reserved bandwidth) couldn't be met.", PERM),
    600: ("Busy Everywhere", "The person is busy on every device.", TEMP),
    603: ("Decline", "The person or their network declined the call.", PERM),
    604: ("Does Not Exist Anywhere", "The number doesn't exist anywhere.", PERM),
    606: ("Not Acceptable", "The call as offered can't be accepted anywhere.", PERM),
    607: ("Unwanted", "The person marked this call as unwanted (spam).", PERM),
    608: ("Rejected", "An intermediary (e.g. a spam filter) rejected the call.", PERM),
}


# ---------------------------------------------------------------- Q.850 causes
# value: (FreeSWITCH name or Q.850 description in caps, title, meaning, kind, SIP code FreeSWITCH sends)
Q850 = {
    0: ("UNSPECIFIED", "No cause given", "No cause was given.", TEMP, 480),
    1: ("UNALLOCATED_NUMBER", "Number doesn't exist", "The number called isn't assigned to anyone.", PERM, 404),
    2: ("NO_ROUTE_TRANSIT_NET", "No route to that network", "A network along the way has no route to the destination network.", PERM, 404),
    3: ("NO_ROUTE_DESTINATION", "No route to destination", "There's no route to the number called.", PERM, 404),
    4: ("SEND_SPECIAL_INFORMATION_TONE", "Special tone", "The network played a special information tone (the number can't be reached).", PERM, None),
    5: ("MISDIALLED_TRUNK_PREFIX", "Misdialled trunk prefix", "A trunk prefix (like a leading 0) was dialled by mistake.", PERM, None),
    6: ("CHANNEL_UNACCEPTABLE", "Channel unacceptable", "The line offered for the call isn't acceptable to the other side.", TEMP, 480),
    7: ("CALL_AWARDED_DELIVERED", "Call delivered elsewhere", "The call was given to a user on an already established channel.", INFO, 480),
    8: ("PREEMPTION", "Pre-empted", "A higher priority call took the line.", TEMP, None),
    9: ("PREEMPTION_CIRCUIT_RESERVED", "Pre-empted (line reserved)", "The line is reserved for reuse.", TEMP, None),
    14: ("QOR_PORTED_NUMBER", "Ported number query", "The number was ported (query on release).", PERM, None),
    16: ("NORMAL_CLEARING", "Ended normally", "Answered, then one side hung up.", OK, None),
    17: ("USER_BUSY", "Busy", "The person called was on another call.", TEMP, 486),
    18: ("NO_USER_RESPONSE", "No response", "The phone didn't respond in time.", TEMP, 408),
    19: ("NO_ANSWER", "No answer", "It rang but nobody picked up.", TEMP, 480),
    20: ("SUBSCRIBER_ABSENT", "Phone off", "The phone is switched off or out of coverage.", TEMP, 480),
    21: ("CALL_REJECTED", "Rejected", "The person called, or their network, refused the call.", PERM, 603),
    22: ("NUMBER_CHANGED", "Number changed", "The number has changed. The caller should dial the new one.", PERM, 410),
    23: ("REDIRECTION_TO_NEW_DESTINATION", "Redirected", "The call was redirected to another number.", PERM, 410),
    24: ("CALL_REJECTED_FEATURE_AT_DESTINATION", "Rejected by a feature", "A feature at the destination (e.g. call screening) refused it.", PERM, None),
    25: ("EXCHANGE_ROUTING_ERROR", "Routing error", "A switch along the way couldn't route it (often a loop).", PERM, 483),
    26: ("NON_SELECTED_USER_CLEARING", "Answered elsewhere", "Another device answered first.", OK, None),
    27: ("DESTINATION_OUT_OF_ORDER", "Destination out of order", "The phone or line called isn't working.", TEMP, 502),
    28: ("INVALID_NUMBER_FORMAT", "Bad number format", "The number is incomplete or in the wrong format.", PERM, 484),
    29: ("FACILITY_REJECTED", "Facility refused", "A service the call asked for was refused.", PERM, 501),
    30: ("RESPONSE_TO_STATUS_ENQUIRY", "Status reply", "Reply to a status enquiry.", INFO, 480),
    31: ("NORMAL_UNSPECIFIED", "Ended", "Ended without a specific reason.", TEMP, 480),
    34: ("NORMAL_CIRCUIT_CONGESTION", "No line free", "No circuit or channel was free on the route.", TEMP, 503),
    38: ("NETWORK_OUT_OF_ORDER", "Network down", "A network along the way isn't working.", TEMP, 503),
    39: ("PERMANENT_FRAME_MODE_OOS", "Connection out of service", "A permanent connection is out of service.", TEMP, None),
    40: ("PERMANENT_FRAME_MODE_OPERATIONAL", "Connection back", "A permanent connection is working again.", INFO, None),
    41: ("NORMAL_TEMPORARY_FAILURE", "Temporary failure", "A network problem along the way. Usually worth retrying.", TEMP, 503),
    42: ("SWITCH_CONGESTION", "Switch congested", "A switch along the way is overloaded.", TEMP, 503),
    43: ("ACCESS_INFO_DISCARDED", "Info discarded", "Some call information was dropped along the way.", TEMP, 480),
    44: ("REQUESTED_CHAN_UNAVAIL", "Channel unavailable", "The line asked for isn't available.", TEMP, 503),
    45: ("PRE_EMPTED", "Pre-empted", "The call was pushed off by a higher priority one.", TEMP, 480),
    46: ("PRECEDENCE_CALL_BLOCKED", "Priority call blocked", "Blocked by a priority (precedence) call.", TEMP, None),
    47: ("RESOURCE_UNAVAILABLE_UNSPECIFIED", "Resource unavailable", "A resource needed for the call isn't available.", TEMP, None),
    49: ("QUALITY_OF_SERVICE_NOT_AVAILABLE", "Quality not available", "The quality of service asked for isn't available.", TEMP, None),
    50: ("FACILITY_NOT_SUBSCRIBED", "Not subscribed", "The caller hasn't subscribed to a service the call needs.", PERM, 480),
    52: ("OUTGOING_CALL_BARRED", "Outgoing calls barred", "The caller is barred from making this call.", PERM, 403),
    53: ("OUTGOING_CALLS_BARRED_WITHIN_CUG", "Outgoing barred in group", "Outgoing calls barred within the closed user group.", PERM, None),
    54: ("INCOMING_CALL_BARRED", "Incoming calls barred", "The person called is barred from receiving this call.", PERM, 403),
    55: ("INCOMING_CALLS_BARRED_WITHIN_CUG", "Incoming barred in group", "Incoming calls barred within the closed user group.", PERM, None),
    57: ("BEARERCAPABILITY_NOTAUTH", "Call type not allowed", "The caller isn't allowed this type of call.", PERM, 403),
    58: ("BEARERCAPABILITY_NOTAVAIL", "Call type unavailable", "This type of call isn't available right now.", TEMP, 503),
    62: ("INCONSISTENT_OUTGOING_ACCESS", "Inconsistent access", "Outgoing access information doesn't match the subscriber class.", PERM, None),
    63: ("SERVICE_UNAVAILABLE", "Service unavailable", "The service asked for isn't available.", TEMP, 480),
    65: ("BEARERCAPABILITY_NOTIMPL", "Call type not supported", "This type of call (e.g. the codec) isn't supported.", PERM, 488),
    66: ("CHAN_NOT_IMPLEMENTED", "Channel type not supported", "The channel type isn't supported.", PERM, 480),
    69: ("FACILITY_NOT_IMPLEMENTED", "Facility not supported", "A service the call asked for isn't supported.", PERM, 501),
    70: ("ONLY_RESTRICTED_DIGITAL", "Restricted digital only", "Only restricted digital calls are available.", PERM, None),
    79: ("SERVICE_NOT_IMPLEMENTED", "Service not supported", "The service asked for isn't supported.", PERM, 501),
    81: ("INVALID_CALL_REFERENCE", "Unknown call reference", "A message referred to a call that doesn't exist.", PERM, 480),
    82: ("IDENTIFIED_CHANNEL_NOT_EXIST", "Channel doesn't exist", "The channel named doesn't exist.", PERM, None),
    83: ("SUSPENDED_CALL_EXISTS", "Suspended call mismatch", "A suspended call exists, but not with this identity.", PERM, None),
    84: ("CALL_IDENTITY_IN_USE", "Call identity in use", "The call identity is already in use.", PERM, None),
    85: ("NO_CALL_SUSPENDED", "No call suspended", "There's no suspended call to resume.", PERM, None),
    86: ("CALL_IDENTITY_CLEARED", "Call already cleared", "The call with that identity has ended.", PERM, None),
    87: ("USER_NOT_MEMBER_OF_CUG", "Not in group", "The caller isn't a member of the closed user group.", PERM, None),
    88: ("INCOMPATIBLE_DESTINATION", "Incompatible", "The two sides couldn't agree on how to carry the call.", PERM, 488),
    90: ("NON_EXISTENT_CUG", "Group doesn't exist", "The closed user group doesn't exist.", PERM, None),
    91: ("INVALID_NETWORK_SELECTION", "Bad network selection", "The transit network chosen isn't valid.", PERM, None),
    95: ("INVALID_MSG_UNSPECIFIED", "Invalid message", "A signalling message was invalid.", PERM, 480),
    96: ("MANDATORY_IE_MISSING", "Required field missing", "A required part of a signalling message was missing.", PERM, 480),
    97: ("MESSAGE_TYPE_NONEXIST", "Unknown message type", "A signalling message type isn't known.", PERM, 480),
    98: ("WRONG_MESSAGE", "Message out of order", "A signalling message arrived at the wrong point in the call.", PERM, 480),
    99: ("IE_NONEXIST", "Unknown field", "A signalling message had a field that isn't known.", PERM, 480),
    100: ("INVALID_IE_CONTENTS", "Invalid field", "A signalling message had an invalid field value.", PERM, 480),
    101: ("WRONG_CALL_STATE", "Wrong call state", "A message didn't fit the call's current state.", PERM, 480),
    102: ("RECOVERY_ON_TIMER_EXPIRE", "Timed out", "The other side stopped responding.", TEMP, 504),
    103: ("MANDATORY_IE_LENGTH_ERROR", "Field length error", "A signalling field was missing or the wrong length.", PERM, 480),
    110: ("MESSAGE_WITH_UNRECOGNIZED_PARAMETER", "Unknown parameter discarded", "A message with an unknown parameter was dropped.", PERM, None),
    111: ("PROTOCOL_ERROR", "Protocol error", "A signalling protocol error.", PERM, 480),
    127: ("INTERWORKING", "Interworking", "A network along the way didn't pass on the real reason (common when SIP meets older networks).", TEMP, 480),
}

# FreeSWITCH hang-up causes with no Q.850 number: name -> (title, meaning, kind, SIP)
FS_EXTRA = {
    "SUCCESS": ("Success", "Ended successfully.", OK, None),
    "ORIGINATOR_CANCEL": ("Caller hung up", "The caller gave up before it was answered.", TEMP, 487),
    "CRASH": ("Switch crashed", "The switch crashed during the call.", TEMP, None),
    "SYSTEM_SHUTDOWN": ("Switch shut down", "The switch was shutting down.", TEMP, None),
    "LOSE_RACE": ("Lost race", "Another leg of the call answered first.", OK, None),
    "MANAGER_REQUEST": ("Ended by admin", "An operator or API ended the call.", OK, None),
    "BLIND_TRANSFER": ("Transferred", "The call was transferred (blind).", OK, None),
    "ATTENDED_TRANSFER": ("Transferred", "The call was transferred (attended).", OK, None),
    "ALLOTTED_TIMEOUT": ("Time limit", "The call hit its time limit.", OK, None),
    "USER_CHALLENGE": ("Login asked", "The call was challenged for a login.", PERM, None),
    "MEDIA_TIMEOUT": ("Audio stopped", "No audio arrived for too long, so the call was dropped.", TEMP, None),
    "PICKED_OFF": ("Picked up elsewhere", "Another phone picked the call up.", OK, None),
    "USER_NOT_REGISTERED": ("Not registered", "The device called isn't registered.", TEMP, 480),
    "PROGRESS_TIMEOUT": ("No progress", "No ringing or answer in time.", TEMP, None),
    "INVALID_GATEWAY": ("Invalid gateway", "The gateway set for this route isn't valid.", PERM, 484),
    "GATEWAY_DOWN": ("Gateway down", "The gateway for this route is down.", TEMP, 503),
    "INVALID_URL": ("Invalid address", "The destination address isn't valid.", PERM, 484),
    "INVALID_PROFILE": ("Invalid profile", "The SIP profile isn't valid.", PERM, 502),
    "NO_PICKUP": ("No pickup", "Nobody picked up.", TEMP, None),
    "SRTP_READ_ERROR": ("Encryption error", "Encrypted audio (SRTP) couldn't be read.", TEMP, None),
    "BOWOUT": ("Bowed out", "The switch stepped out of the call path.", OK, None),
    "BUSY_EVERYWHERE": ("Busy everywhere", "Busy on every device.", TEMP, 600),
    "DECLINE": ("Declined", "Declined by the person called.", PERM, 603),
    "DOES_NOT_EXIST_ANYWHERE": ("Doesn't exist", "The number doesn't exist anywhere.", PERM, 604),
    "NOT_ACCEPTABLE": ("Not acceptable", "The call can't be accepted as offered.", PERM, 606),
    "UNWANTED": ("Unwanted", "Marked unwanted (spam).", PERM, 607),
    "NO_IDENTITY": ("No identity", "No caller identity (STIR/SHAKEN) header.", PERM, 428),
    "BAD_IDENTITY_INFO": ("Bad identity", "Caller identity info is invalid.", PERM, 429),
    "UNSUPPORTED_CERTIFICATE": ("Unsupported certificate", "Identity certificate not supported.", PERM, 437),
    "INVALID_IDENTITY": ("Invalid identity", "Caller identity header is invalid.", PERM, 438),
    "STALE_DATE": ("Stale identity", "The identity header's date is too old.", PERM, 403),
    "REJECT_ALL": ("Rejected", "Rejected.", PERM, 603),
}
Q850_BY_NAME = {v[0]: k for k, v in Q850.items()}


# ---------------------------------------------------------------- no protocol answer at all
NET = {
    "timeout": ("No answer in time", "The other side didn't answer before our time limit. Their system may be slow or down.", TEMP),
    "noresp": ("No response", "We sent it but no response came back before the time limit.", TEMP),
    "refused": ("Connection refused", "Their server refused the connection. Wrong address or port, or the service is down.", TEMP),
    "conn": ("Couldn't connect", "We couldn't reach their server (address, DNS, network or firewall problem).", TEMP),
    "disconnect": ("Disconnected", "The connection closed before they confirmed.", TEMP),
    "tls": ("Secure connection failed", "The HTTPS certificate or secure connection failed.", PERM),
    "blocked": ("Not sent (test copy)", "This test copy never sends to real systems.", INFO),
    "nobind": ("Nowhere to send", "No enabled endpoint or bind to deliver on.", PERM),
    "expired": ("Gave up waiting", "The Client didn't take it in time (server down or never connected), so we stopped trying.", PERM),
    "down": ("Not connected", "The bind wasn't connected at the time, so nothing was sent.", TEMP),
}


# ---------------------------------------------------------------- one interface for all of it

@dataclass(frozen=True)
class Code:
    key: str      # as stored, e.g. "sip:503"
    family: str   # "SMPP", "SIP", ...
    label: str    # short, as shown: "503 Service Unavailable"
    meaning: str  # one or two plain sentences
    kind: str     # ok / info / temp / perm
    name: str = ""  # standard name where one exists, e.g. "ESME_RTHROTTLED"

    @property
    def tone(self):
        return TONE.get(self.kind, "free")

    @property
    def tip(self):
        head = f"{self.name}: " if self.name and self.name not in self.label else ""
        return f"{head}{self.meaning} {KIND_WORDS.get(self.kind, '')}".strip()

    def as_dict(self):
        return {"code": self.key, "family": self.family, "label": self.label, "meaning": self.meaning,
                "kind": self.kind, "retry_may_help": self.kind == TEMP, "name": self.name}


def smpp_key(value):
    return f"smpp:0x{int(value):02X}"


def _int(s, base=10):
    try:
        return int(s, base)
    except (TypeError, ValueError):
        return None


def explain(key):
    """Code for a stored key. Unknown or malformed keys still come back, labelled honestly."""
    key = (key or "").strip()
    fam, _, val = key.partition(":")
    fam = fam.lower()
    if fam == "smpp":
        v = _int(val, 16) if val.lower().startswith("0x") else _int(val)
        if v is not None:
            name, title, meaning, kind = smpp_info(v)
            known = v in SMPP
            return Code(key, "SMPP", f"0x{v:02X} {name if known else title}", f"{title}. {meaning}", kind,
                        name if known else "")
    elif fam in ("http", "sip"):
        table = HTTP if fam == "http" else SIP
        v = _int(val)
        if v is not None:
            phrase, meaning, kind = table.get(v, _class_fallback(fam, v))
            return Code(key, fam.upper(), f"{v} {phrase}".strip(), meaning, kind)
    elif fam == "q850":
        v = _int(val)
        if v is not None:
            if v in Q850:
                name, title, meaning, kind, _sip = Q850[v]
                return Code(key, "Q.850", f"{v} {name}", f"{title}. {meaning}", kind, name)
            return Code(key, "Q.850", f"{v}", "Not a standard Q.850 cause. The network sent its own value.", TEMP)
    elif fam == "fs":
        name = val.upper()
        if name in Q850_BY_NAME:
            return explain(f"q850:{Q850_BY_NAME[name]}")
        if name in FS_EXTRA:
            title, meaning, kind, _sip = FS_EXTRA[name]
            return Code(key, "FreeSWITCH", name, f"{title}. {meaning}", kind, name)
        return Code(key, "FreeSWITCH", name or "?", "A hang-up cause the switch reported that isn't in the standard lists.", TEMP)
    elif fam == "stat":
        st = val.upper()
        if st in DLR_STAT:
            _n, title, meaning, kind = DLR_STAT[st]
            return Code(key, "Receipt", st, f"{title}. {meaning}", kind, st)
        return Code(key, "Receipt", st or "?", "Not a standard receipt state. The vendor used their own word.", TEMP)
    elif fam == "err":
        return _err(key, val)
    elif fam == "map":
        v = _int(val)
        if v is not None:
            if v in MAP:
                name, title, meaning, kind = MAP[v]
                return Code(key, "GSM MAP", f"{v} {name}", f"{title}. {meaning}", kind, name)
            return Code(key, "GSM MAP", str(v), "Not a standard GSM MAP error number.", TEMP)
    elif fam == "neterr":
        t, _, c = val.partition(":")
        t, c = _int(t), _int(c)
        if t is not None and c is not None:
            net = NETWORK_TYPES.get(t, f"network type {t}")
            if t == 3 and c in MAP:
                name, title, meaning, kind = MAP[c]
                return Code(key, "Network error", f"GSM {c} {name}", f"{title}. {meaning}", kind, name)
            if t == 7:
                inner = explain(smpp_key(c))
                return Code(key, "Network error", f"SMPP {inner.label}", inner.meaning, inner.kind, inner.name)
            return Code(key, "Network error", f"{net} {c}",
                        f"Error {c} from a {net} network. Only the vendor's network documentation gives its exact meaning.", PERM)
    elif fam == "net":
        if val in NET:
            title, meaning, kind = NET[val]
            return Code(key, "Connection", title, meaning, kind)
    return Code(key, "Other", key or "—", "Code not recognised.", TEMP)


def _class_fallback(fam, v):
    """Unregistered HTTP/SIP codes are read by their first digit, as both standards say."""
    if fam == "sip":
        words = {1: ("", "Still in progress.", INFO), 2: ("", "Success.", OK), 3: ("", "Redirected.", PERM),
                 4: ("", "Refused by the other side (request problem).", PERM),
                 5: ("", "The other side's server failed.", TEMP), 6: ("", "Refused everywhere.", PERM)}
    else:
        words = {1: ("", "Still in progress.", INFO), 2: ("", "Accepted.", OK), 3: ("", "Redirected. Update the URL.", PERM),
                 4: ("", "Refused by their system (request problem).", PERM),
                 5: ("", "Their server failed. We retry.", TEMP)}
    phrase, meaning, kind = words.get(v // 100, ("", "Not a standard code.", PERM))
    return phrase, f"Not a registered code. {meaning}", kind


def _err(key, val):
    """A receipt's err: field. The SMPP standard leaves it to each SMSC, but most use GSM MAP
    numbering (000 = no error). We say which reading we used."""
    v = val.strip()
    n = _int(v) if v.isdigit() else _int(v, 16) if v and all(ch in "0123456789abcdefABCDEF" for ch in v) else None
    if n == 0:
        return Code(key, "Receipt error", v, "No error.", OK)
    if n is not None and v.isdigit() and n in MAP:
        name, title, meaning, kind = MAP[n]
        return Code(key, "Receipt error", f"{v} {name}",
                    f"{title}. {meaning} (Read as a GSM MAP error, which most vendors use. Their own list may differ.)",
                    kind, name)
    return Code(key, "Receipt error", v or "—",
                "The vendor's own error code. SMPP leaves err: to each vendor; ask them for their list.", TEMP)


# ---------------------------------------------------------------- reading codes from raw values

def sip_from_cause(proto_specific=""):
    """FreeSWITCH proto_specific_hangup_cause "sip:503" -> 503."""
    p = (proto_specific or "").strip().lower()
    return _int(p[4:]) if p.startswith("sip:") else None


def hangup_key(cause_name="", q850=None):
    """Stored key for a call's hang-up cause: the Q.850 number when there is one."""
    if q850 is not None and q850 in Q850 and (not cause_name or Q850[q850][0] == cause_name.upper()
                                              or cause_name.upper() not in FS_EXTRA):
        return f"q850:{q850}"
    if cause_name:
        n = Q850_BY_NAME.get(cause_name.upper())
        return f"q850:{n}" if n is not None else f"fs:{cause_name.upper()}"
    return f"q850:{q850}" if q850 is not None else ""


def from_exception(e):
    """A requests/asyncio exception -> net:* key."""
    n = type(e).__name__
    if "Timeout" in n:
        return "net:timeout"
    if "SSL" in n:
        return "net:tls"
    if "ConnectionRefused" in n or "refused" in str(e).lower():
        return "net:refused"
    return "net:conn"


# ---------------------------------------------------------------- reference lists (help page, AI)

FAMILIES = [
    ("smpp", "SMPP command status", "The answer to every SMPP request (submit_sm_resp, deliver_sm_resp, bind_resp). 0x00 means OK."),
    ("stat", "Delivery receipt states", "The stat: word in a delivery receipt (DLR), saying what finally happened to a message."),
    ("map", "GSM MAP errors", "Mobile network errors. Most vendors put these numbers in a receipt's err: field."),
    ("sip", "SIP responses", "What the next switch answered when a call was set up."),
    ("q850", "Q.850 hang-up causes", "Why a call ended, as telephone networks report it."),
    ("fs", "Switch hang-up causes", "Reasons our voice switch (FreeSWITCH) gives that have no Q.850 number."),
    ("http", "HTTP status", "What a client's web endpoint answered when we passed an SMS or receipt on."),
    ("net", "No answer at all", "When nothing came back: timeouts, refused or dropped connections."),
]


def catalogue(family):
    """Every code in a family as Code objects, in order."""
    if family == "smpp":
        return [explain(smpp_key(v)) for v in SMPP]
    if family == "stat":
        return [explain(f"stat:{s}") for s in DLR_STAT]
    if family == "map":
        return [explain(f"map:{v}") for v in MAP]
    if family == "sip":
        return [explain(f"sip:{v}") for v in SIP]
    if family == "q850":
        return [explain(f"q850:{v}") for v in Q850]
    if family == "fs":
        return [explain(f"fs:{n}") for n in FS_EXTRA]
    if family == "http":
        return [explain(f"http:{v}") for v in HTTP]
    if family == "net":
        return [explain(f"net:{n}") for n in NET]
    return []


def search(text, limit=20):
    """Find codes by number, name or words, for the AI agent and the reference page."""
    t = (text or "").strip().lower()
    if not t:
        return []
    out = []
    for fam, _, _ in FAMILIES:
        for c in catalogue(fam):
            hay = f"{c.key} {c.label} {c.name} {c.meaning}".lower()
            if t in hay:
                out.append(c)
    return out[:limit]


def breakdown(pairs):
    """[(key, count)] -> [(Code, count, % of total)], most common first, keys merged."""
    merged = {}
    for k, n in pairs:
        if k:
            merged[k] = merged.get(k, 0) + n
    total = sum(merged.values())
    rows = sorted(merged.items(), key=lambda kv: -kv[1])
    return [(explain(k), n, round(n * 100 / total, 1) if total else 0) for k, n in rows]
