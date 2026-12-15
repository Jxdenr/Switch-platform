"""What each column of an uploaded bill or CDR file can hold, and the names other platforms use for it."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    help: str
    names: tuple  # normalised column names that mean this (see norm)


def norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


FIELDS = [
    Field("date", "Date and time",
          "When the SMS was sent or the call started. Used to leave out rows outside the period, compare day by "
          "day, and match single records.",
          ("date", "time", "datetime", "start", "begin", "callstarttime", "sent", "senton", "timestamp", "datesent", "senttime", "sentat", "submitdate", "submittime",
           "submittedat", "createdat", "starttime", "startdate", "callstart", "starttimestamp", "startstamp",
           "connecttime", "setuptime", "calldate", "receivedat", "receivedtime", "datereceived", "eventtime",
           "day", "billingdate", "smsdate", "messagedate", "cdrdate")),
    Field("number", "Phone number",
          "The number the SMS or call went to. We work out the country from it, and use it to match single records.",
          ("number", "destinationnumber", "destnumber", "dstnumber", "dst", "msisdn", "bnumber", "bparty",
           "callednumber", "called", "calledparty", "calledpartynumber", "numbercalled", "to", "tonumber",
           "recipient", "receiver", "destaddr", "destinationaddr", "destinationaddress", "did", "dnis", "cld",
           "phonenumber", "phone", "mobile", "mobilenumber", "handset", "gsm", "addr", "address")),
    Field("destination", "Destination name",
          "A country or destination name such as \"United Kingdom Mobile\", when the file has no phone numbers "
          "(typical on an invoice).",
          ("destination", "country", "countryname", "dest", "destinationname", "zone", "route", "routename",
           "description", "network", "operator", "networkname", "operatorname", "carrier", "region", "area",
           "countrynetwork", "breakout", "service")),
    Field("count", "How many",
          "Messages, message parts or calls on this row. Leave it unused for CDRs, where each row is one record.",
          ("count", "qty", "quantity", "messages", "msgs", "sms", "smscount", "totalsms", "totalmessages",
           "calls", "totalcalls", "attempts", "volume", "units", "parts", "segments", "nummessages",
           "numberofmessages", "numberofcalls", "noofsms", "noofcalls", "submitted", "billablemessages")),
    Field("seconds", "Duration in seconds",
          "Call length in seconds, or written as 0:01:23. For voice only.",
          ("duration", "seconds", "secs", "sec", "billsec", "billseconds", "billableseconds", "billedseconds",
           "durationsec", "durationseconds", "callduration", "billedduration", "billableduration", "talktime",
           "conversationtime", "length", "callsec")),
    Field("minutes", "Minutes",
          "Call minutes, for voice. Use this when the file gives minutes, not seconds.",
          ("minutes", "mins", "min", "billedminutes", "billableminutes", "totalminutes", "durationmin",
           "durationminutes", "minutesbilled", "mou", "billedmins")),
    Field("rate", "Rate",
          "Price per message or per minute. Used to work out the amount when the file has no amount column.",
          ("rate", "price", "unitprice", "priceperunit", "pricepersms", "ratepersms", "rateperminute",
           "pricepermin", "ratepermin", "tariff", "buyrate", "sellrate", "costpersms", "perunit")),
    Field("amount", "Amount",
          "What this row costs in money: the charge, total or line amount.",
          ("amount", "cost", "charge", "charges", "total", "totalamount", "totalcost", "totalcharge", "linetotal",
           "lineamount", "value", "sum", "billed", "billedamount", "revenue", "netamount", "subtotal", "price total",
           "pricetotal", "totalprice", "fee", "due", "amountdue")),
    Field("currency", "Currency",
          "The currency of the amounts, such as GBP or USD. Only used to warn you when it differs from ours.",
          ("currency", "curr", "ccy", "currencycode", "cur")),
    Field("company", "Company",
          "The customer, supplier or client each row belongs to on the old platform. Gives a company-by-company "
          "comparison.",
          ("company", "customer", "customername", "account", "accountname", "client", "clientname", "supplier",
           "suppliername", "vendor", "vendorname", "carrier name", "partner", "partnername", "reseller",
           "username", "systemid", "user", "esme")),
    Field("record_id", "Message or call ID",
          "Their ID for the SMS or call. Shown next to records that are only on one side, so you can quote it.",
          ("id", "messageid", "msgid", "smsid", "callid", "uuid", "cdrid", "recordid", "reference", "ref",
           "transactionid", "sessionid", "uniqueid")),
]
BY_KEY = {f.key: f for f in FIELDS}
LABELS = [(f.key, f.label) for f in FIELDS]


def match(header):
    """The field a column name means, or ''."""
    n = norm(header)
    if not n:
        return ""
    for f in FIELDS:
        if n in {norm(x) for x in f.names}:
            return f.key
    # Longer names that contain a known one, e.g. "Destination Number (B)", "Total Cost GBP".
    best, best_len = "", 0
    for f in FIELDS:
        for x in f.names:
            x = norm(x)
            if len(x) >= 4 and x in n and len(x) > best_len:
                best, best_len = f.key, len(x)
    return best


def auto_map(headers):
    """One field per column, each field used once (the first column that matches it wins)."""
    used, out = set(), []
    for h in headers:
        key = match(h)
        out.append(key if key and key not in used else "")
        used.add(key)
    return out
