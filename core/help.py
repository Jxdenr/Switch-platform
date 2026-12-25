"""Plain-English help for every page: a one-line summary, a key of the words used on the page,
and next steps. Also the shared glossary for column tooltips, the empty-state prompts, and the
"Get set up" checklist on the dashboard.

Keep it short. Every line here is read by someone who is new to the platform and in a hurry.
Entries marked "client" are what a client login sees instead (client logins see far less).
"""

# Short definitions shown when hovering or tapping a small (i) next to a column or figure.
GLOSSARY = {
    "due_in": "What suppliers owe us for SMS and calls to our numbers in this period.",
    "due_out": "What we owe clients for the traffic we passed on to them.",
    "margin": "What we keep: what we charge minus what it costs us.",
    "margin_pct": "Margin as a share of money in. 10% means we keep 10p of every pound that comes in.",
    "margin_per_msg": "What we keep on one message: the supplier's rate minus this client's rate. If the supplier "
                      "only pays for delivered messages, the rate is scaled down by this client's delivered %.",
    "both_ways": "A company can send us traffic (as a supplier) and carry our traffic (as a client). This adds "
                 "both, so you can see when losing on one side is made back on the other.",
    "month_gain": "About how much more we'd keep in a month if this traffic went to the cheaper client: what we "
                  "pay on average now minus their rate, times a month of this traffic at the current pace.",
    "wi_supplier": "The company that sends us this traffic and pays us for it. Suppliers with no rates yet "
                   "can't be picked.",
    "wi_country": "Only countries this supplier has a rate for or sent traffic to, busiest first. "
                  "\"No client rate\" means no client can carry it yet.",
    "money_in": "What comes in to us: what suppliers pay for the traffic they send us.",
    "money_out": "What goes out from us: what we pay clients to carry that traffic.",
    "month_change": "Change in a month's margin if all of this traffic went to this client instead, at the "
                    "current pace. A minus means we'd keep less.",
    "routing_uses_it": "Yes: routing can pick this client today. No: it's off, has no bind, isn't in the "
                       "supplier's route plan, or is below cost while Allow routing at a loss is off.",
    "delivered_pct": "Of messages with a final result, the share the network confirmed as delivered. "
                     "Taken from the real delivery receipts only.",
    "receipt": "A delivery receipt (DLR): the network's report of whether a message reached the phone.",
    "no_receipt": "Messages that never got a delivery receipt within the time limit. A high figure means "
                  "the route is losing messages, or its receipts don't reach us.",
    "receipt_delay": "Typical time from handing a message to the client until its receipt comes back. "
                     "Range in brackets is the fastest 10% to the slowest 10%.",
    "waiting": "Sent to a client, still waiting for its receipt.",
    "refused": "Messages we turned away before sending, e.g. no credit, blocked sender or over a cap. "
               "The supplier is not charged.",
    "asr_target": "Grouped by billing group, a range shows Below target when its real answer rate is under the "
                  "ASR target set on the group (once it has 20+ calls).",
    "acd_target": "Grouped by billing group, a range shows Below target when its real average call length is "
                  "under the ACD target set on the group (once it has 20+ calls).",
    "balance": "Money on account: top-ups minus charges. Only stops traffic if you turned on Prepaid or a credit limit.",
    "credit_limit": "Optional. Off: traffic never stops for money. Prepaid: stops at 0. "
                    "Credit limit: stops when they owe more than the limit.",
    "charge_on": "On client accept: charged as soon as a client takes the message. "
                 "On delivery: charged only for messages delivered (refunded otherwise).",
    "tps": "Maximum messages per second on this connection.",
    "peak": "The busiest single minute in the last 24 hours.",
    "bind": "A live connection (SMPP or HTTP) between us and another platform.",
    "unmatched": "Receipts the client sent whose message ID matched none of ours. Usually an ID format problem.",
    "route_plan": "Which clients a supplier's traffic may use, and how one is picked.",
    "share": "Split mode: the client's slice of the traffic. 70 and 30 sends about 70% to one and 30% to the other.",
    "priority": "Priority mode: 1 is tried first, then 2, and so on.",
    "warnings": "Signs a client's receipts may be generated rather than real. A reason to test the route "
                "with real phones, not proof.",
    "allocated": "Numbers given to a client. SMS to them are passed to that client.",
    "unrouted": "Inbound SMS to numbers with no client, so nobody received them.",
    "rate_in": "What the supplier pays us per SMS or per minute.",
    "rate_out": "What we pay the client per SMS or per minute.",
    "asr": "Answer-seizure ratio: the share of calls that were answered.",
    "acd": "Average call duration of answered calls.",
    "test": "Test traffic is never sent to a network. Receipts are simulated and labelled test.",
    "failure_codes": "The client's own error codes for failed messages (stat and err from the receipt).",
}


def _p(title, summary, key=(), steps=(), client=None):
    return {"title": title, "summary": summary, "key": list(key), "steps": list(steps), "client": client}


PAGES = {
    "dashboard": _p(
        "Dashboard",
        "A quick read of money and traffic for the period you pick at the top right.",
        [("Money in", GLOSSARY["money_in"]), ("Money out", GLOSSARY["money_out"]),
         ("Money wave", "Money in and Money out by day as two lines. The shaded gap between them is the margin you keep. Today is dashed because it isn't over yet."),
         ("Volume by supplier / client", "How this period's traffic splits between suppliers, or switch it to clients. SMS are counted as messages; on the Voice view it's minutes."),
         ("Delivered to clients", "Inbound SMS we passed on to a client without an error."),
         ("Unrouted", GLOSSARY["unrouted"]),
         ("Needs attention", "Only real problems from the last 24 hours, most serious first: connections down, a "
                             "supplier or client whose traffic dropped against the day before or the same day last "
                             "week, errors, and routes losing money. Each one links to the fix."),
         ("Loss is intentional", "On a losing route: you run it at a loss on purpose, so stop flagging it. Undo under "
                                 "Settings, Alerts.")],
        [("Allocate numbers", "/numbers/allocate/"), ("See SMS records", "/sms/records/")],
        client=_p("Dashboard", "What you've received and earned in the period picked at the top right.",
                  [("Traffic", "SMS and calls to your numbers."),
                   ("Earned", "What you're owed for that traffic, shown in Statements.")],
                  [("My numbers", "/numbers/"), ("Statements", "/statements/")])),
    "search": _p(
        "Find anything",
        "One search over this portal: numbers, billing groups, suppliers and clients. You only see areas your login can open.",
        [("Numbers", "Phone numbers that contain the digits you typed. Spaces, + and a leading 00 are ignored."),
         ("Billing groups", "Number ranges whose name, network or country matches."),
         ("Suppliers / Clients", "Companies whose name or tags match."),
         ("See all", "Opens that list with your search already filled in, for when there are more matches than shown.")],
        [("Numbers", "/numbers/"), ("Billing groups", "/billing-groups/")],
        client=_p("Find a number", "Search your own numbers by any part of them.",
                  [("Your numbers", "Numbers allocated to you that contain the digits you typed.")],
                  [("My numbers", "/numbers/")])),
    "suppliers": _p(
        "Suppliers",
        "Companies that send SMS and calls to our numbers. They pay us for that traffic.",
        [("Binds", GLOSSARY["bind"]), ("Billing groups", "The number ranges we hold from this supplier, with their rates."),
         ("Currency / terms", "What they're invoiced in, and how often.")],
        [("Add a supplier", "/accounts/new/?kind=supplier"), ("Check bind status", "/binds/")]),
    "clients": _p(
        "Clients",
        "Companies we pass traffic on to. We pay them for it.",
        [("Allocated", GLOSSARY["allocated"]), ("HTTP endpoint", "The web address we POST each SMS to."),
         ("Currency / terms", "What their statement is in, and how often.")],
        [("Add a client", "/accounts/new/?kind=client"), ("Allocate numbers", "/numbers/allocate/")]),
    "account": _p(
        "Account",
        "Everything about one company. Use the tabs: connections, voice, wholesale, details and statement.",
        [("SMS connections", "SMPP users (they bind to us), SMSCs (we bind to them) and HTTP endpoints."),
         ("Wholesale", "Turn this account into a supplier that sends us traffic, or a client we send traffic to."),
         ("Statement", "Monthly invoice or statement, ready to email.")]),
    "binds": _p(
        "Bind status",
        "Every connection in one list. Red means it should be up and isn't.",
        [("Bound", "Connected right now."), ("Not bound", "Enabled but not connected. Check with the other side."),
         ("Disabled", "Switched off on purpose. Not counted as down."),
         ("SMPP user", "They connect to us with a username and password."),
         ("SMSC", "We connect to them."),
         ("Connection history", "Every connect, drop and refused SMPP login, with the reason, for 90 days."),
         ("Login refused", "Someone tried to bind with one of your SMPP logins and we turned them away: wrong "
                           "password, an IP not on the allowed list, or the login is disabled.")]),
    "documents": _p(
        "Invoices and statements",
        "Every invoice and statement this portal has made, so you can see what is still owed and what is late.",
        [("Invoice", "A company owes you: suppliers for traffic they sent, Outbound SMS suppliers for messages."),
         ("Statement", "You owe a client for traffic you passed to them."),
         ("Due", "Sent, not marked paid, due date not passed yet."),
         ("Overdue", "Sent, not marked paid, and its due date has passed."),
         ("Draft", "Made but not emailed yet. Send it from the company's Statement tab."),
         ("Paid / Paid out", "You recorded the date the money moved. Use Not paid to undo a mistake.")],
        [("Suppliers", "/suppliers/"), ("Clients", "/clients/")]),
    "activity": _p(
        "Activity log",
        "Who changed what in this portal, and what it was before. Use it to settle a rate question or see why a "
        "connection stopped working.",
        [("Changes", "Each field that changed: the old value crossed out, then the new one."),
         ("Through", "Portal (someone on these pages), API, AI help, Claude connector or Import."),
         ("Hidden values", "Passwords and keys are never written down, only that they changed."),
         ("Download CSV", "The same list as a spreadsheet, one line per changed field.")],
        [("Logins", "/team/"), ("Settings", "/settings/")]),
    "alerts": _p(
        "Alerts",
        "We check every bind once a minute and email you (or post to a webhook) when one drops and when it's back.",
        [("Down", "Enabled, has connected before, and has now been disconnected for longer than your delay."),
         ("Back up", "A connection we reported down is connected again."),
         ("Keeps dropping", "It dropped 3 times within an hour. You get this one alert instead of a flood, then "
                            "nothing more until it has been steady for 30 minutes."),
         ("Steady again", "A connection that kept dropping has stayed the same way for 30 minutes."),
         ("New logins", "We don't alert about a bind that has never connected, so setting up a new customer "
                        "doesn't set off alarms."),
         ("Telegram", "Your own Telegram bot posts each alert to your chat or group. Works without any email account."),
         ("Webhook", "An address we post each alert to, so it lands in Slack, Discord, Teams or a phone app."),
         ("Flag a drop of", "How much lower a company's last 24 hours must be, against the 24 hours before or the "
                            "same day last week, before the dashboard lists it."),
         ("Flag again", "Undo a \"Loss is intentional\": the route is listed again whenever it loses money.")],
        [("See bind status", "/binds/")]),
    "platform_alerts": _p(
        "Platform alerts",
        "Tells you when one of the switch's own processes stops, and (if you choose) about every portal's binds.",
        [("Running", "The service is checking in on time."),
         ("Stopped", "It has missed its check-ins (3 to 5 minutes; statements 2 hours): it has crashed or the server is struggling. "
                     "Bind status from it can't be trusted until it's back."),
         ("/health/status/", "An address an outside uptime checker can watch. It answers 200 when everything is "
                             "running and 503 when something has stopped, and it says nothing about any portal."),
         ("Down / Back up", "The same bind alerts portal owners get, with the portal's name in front.")]),
    "platform": _p(
        "Master admin",
        "Everything on the switch at a glance. Red needs fixing now, amber soon, green is fine.",
        [("Needs attention", "Every current problem, most serious first, with a link to fix it."),
         ("Server", "Disk, memory and processor of the machine, and whether the database and Jasmin answer."),
         ("Background services", "The programs that run behind the portal. Each one checks in every 30 seconds "
                                 "(statements every hour)."),
         ("Traffic and money by portal", "How many SMS and minutes each portal handled in the period, what it "
                                         "charged its customers, what that cost and the margin. Click a portal for "
                                         "everything about it."),
         ("Money in", "What a portal charged its own customers. It's that portal's business, not money paid to you: "
                     "portals don't pay a platform fee yet."),
         ("Portals", "Each business on the switch with its binds, refused SMS and errors. You never see their "
                     "SMS text or phone numbers here, only counts and money."),
         ("Errors", "Problems the app logged. The same one is saved at most once a minute.")],
        [("All binds", "/platform/binds/"), ("Errors", "/platform/errors/"), ("Runbook", "/platform/runbook/")]),
    "platform_activity": _p(
        "Portal at a glance",
        "Everything about one portal in one place: traffic, money, binds, errors, alerts and invoices. "
        "Counts and money only; never SMS text or phone numbers.",
        [("Money in", "What this portal charged its customers in the period: suppliers paying for SMS and calls to "
                     "its numbers, and outbound customers paying per SMS. Test traffic isn't counted."),
         ("Money out", "What the portal paid out for that traffic: to its clients for inbound SMS and calls, and "
                  "for outbound SMS."),
         ("Margin", "Money in minus money out: what the portal kept."),
         ("Change", "The arrow compares with the period just before, of the same length."),
         ("Manage portal", "Logins, owners, branding and suspending.")],
        [("Back to master admin", "/platform/"), ("Its binds", "/platform/binds/")]),
    "platform_portals": _p(
        "Portals",
        "Create, brand and suspend the businesses on this switch, and invite their owners.",
        [("Portal", "A separate business with its own customers, numbers, traffic and logins."),
         ("Owner set", "Whether the portal has an owner who can manage it.")]),
    "platform_binds": _p(
        "All binds",
        "Every connection in every portal. Down ones come first.",
        [("Up", "Connected right now."), ("Down", "Enabled but not connected. See the runbook."),
         ("Turned off", "Disabled on purpose by the portal. Not counted as down."),
         ("They bind to us", "A supplier or client connects to our port 2775."),
         ("We bind to a carrier", "We connect out to a supplier's SMSC (through Jasmin)."),
         ("We bind to a client", "We connect out to a client to send outbound SMS."),
         ("We post to a client", "We pass SMS to the client's website. There's no live connection to watch.")],
        [("What to do when one is down", "/platform/runbook/#bind-down")]),
    "platform_errors": _p(
        "Errors",
        "What went wrong on the switch, newest first, plus SMS clients refused and emails that didn't send.",
        [("Error", "Something failed and may need fixing."),
         ("Warning", "Worth knowing, e.g. someone tried to bind with a wrong password."),
         ("Source", "Which part of the switch logged it: web (portal), worker, smpp, router, statements, bindstatus."),
         ("Whole switch", "Not tied to one portal.")],
        [("What to do about errors", "/platform/runbook/#errors")]),
    "platform_lists": _p(
        "Shared lists",
        "The lists every portal picks from. Only the platform admin changes them, because a change here "
        "changes every portal.",
        [("Currency", "Money a portal can bill in. Each account and billing group picks one."),
         ("Payment terms", "How often an account is invoiced (weekly or monthly) and how many days it has to pay."),
         ("Mobile network", "A network such as EE or Vodafone, known by its MCC/MNC codes and number prefixes.")]),
    "platform_runbook": _p(
        "Runbook",
        "Step-by-step fixes for when something goes wrong. Start with \"Before you start\".",
        [("Command", "Text you type into the Terminal on the server, exactly as shown, then press Enter."),
         ("Server", "The OVH machine the switch runs on. Reach it from Terminal with: ssh switch")]),
    "groups": _p(
        "Billing groups",
        "Each group is one supplier range: who it's from, the country, what it's for and the rates.",
        [("Rate in", GLOSSARY["rate_in"]), ("Rate out", GLOSSARY["rate_out"]),
         ("SMS / Voice / Both", "Which traffic the numbers in this group take."),
         ("Allocated", GLOSSARY["allocated"])],
        [("New billing group", "/billing-groups/new/"), ("Add numbers", "/numbers/add/")]),
    "group_form": _p(
        "Billing group",
        "One supplier range. The title appears on client statements.",
        [("Payment terms", "Up to three rate slots, so a supplier on weekly terms can pay a different rate from monthly."),
         ("Rules", "Blocking rules that apply to every number in this group.")]),
    "numbers": _p(
        "Numbers",
        "Every number we hold. Filter, tick some (or all matching), then allocate, move, block or export.",
        [("Free", "Not given to any client yet."), ("Allocated", GLOSSARY["allocated"]),
         ("Blocked", "SMS to this number are recorded but not passed on or paid."),
         ("Select all matching", "Acts on every number the filters match, not only this page.")],
        [("Allocate a quantity", "/numbers/allocate/"), ("Add numbers", "/numbers/add/")],
        client=_p("My numbers", "The numbers allocated to you. SMS to them come straight to your endpoint.",
                  [("Allocated on", "When the number became yours.")])),
    "addnumbers": _p(
        "Add numbers",
        "Put numbers into a billing group by range, pasted list or CSV. Duplicates are skipped.",
        [("Range", "From and to, e.g. 447700900000 to 447700900999."),
         ("Billing group", "Sets the supplier, country and rates for all of them.")],
        [("New billing group first", "/billing-groups/new/")]),
    "allocate": _p(
        "Allocate numbers",
        "Give a client numbers. Pick a client and a rate; numbers already allocated move across.",
        [("Rate out", GLOSSARY["rate_out"]),
         ("Quantity", "Takes the next free numbers from a range, so there's no need to tick them.")]),
    "records": _p(
        "SMS records",
        "Every inbound SMS. Filter by date, supplier, client or number. Export to CSV.",
        [("Status", "In plain words: Accepted (we took it from the Supplier, not passed on yet, or the Client "
                    "didn't take it), Rejected (we refused it, e.g. number not ours, or a block rule stopped it) or "
                    "Routed (passed on to a Client). Hover it for our reason and the real code."),
         ("Status code", "The real telecom code behind the status. Once we tried the Client, it's their answer "
                         "(e.g. 200 OK, 0x00 ESME_ROK, 503 Service Unavailable). Before that it's what we answered the "
                         "Supplier: 0x00 ESME_ROK accepted, 0x0B ESME_RINVDSTADR number not ours, or 200 / 404 on an "
                         "HTTP bind. Hover it for the meaning."),
         ("Our answer to supplier", "The code we sent back to the supplier when the SMS arrived (submit_sm_resp, "
                                    "or the HTTP status on an HTTP bind). Turn it on with Columns."),
         ("Client's answer", "The real code the client's system sent back: an HTTP status (e.g. 503 Service "
                             "Unavailable) or an SMPP status (e.g. 0x58 ESME_RTHROTTLED). Turn it on with Columns."),
         ("Columns", "Pick which columns to show with the Columns button.")],
        [("Blocking rules", "/sms/blocking/"), ("Live ticker", "/sms/ticker/"), ("Status codes", "/codes/")],
        client=_p("SMS records", "Every SMS to your numbers. Filter by date or number, export to CSV.",
                  [("Status", "Routed means we passed it to your system; Accepted means we have it but your "
                              "system hasn't taken it yet. Hover it for the reason."),
                   ("Status code", "The real code your system sent back, e.g. 200 OK. Hover it for what it means."),
                   ("Client's answer", "The real code your system sent back, e.g. 200 OK or 503 Service Unavailable. "
                                       "Hover it for what it means.")])),
    "ticker": _p("Live ticker", "SMS as they arrive, newest at the top. Updates every 3 seconds.",
                 [("Status", "Accepted, Rejected or Routed, as on SMS records, with the real code beside it.")]),
    "stats": _p(
        "SMS stats",
        "Totals by supplier, client, bind or day, for the dates you pick.",
        [("Due in", GLOSSARY["due_in"]), ("Due out", GLOSSARY["due_out"]), ("Margin", GLOSSARY["margin"]),
         ("Client answer codes", "How often each real code came back from clients' systems. Pick one to see those SMS.")]),
    "blocking": _p(
        "Blocking rules",
        "Stop SMS by sender, number, text or volume. Blocked SMS are kept on record but not passed on or paid.",
        [("Applies to", "Everyone, one supplier, one client, one outbound SMS supplier or one billing group."),
         ("Limit", "At most this many SMS to one number per hour. Stops floods."),
         ("Hits", "How many SMS the rule has stopped. Click to see them.")]),
    "cdrs": _p("Call records", "Every call to our numbers, with duration and money.",
               [("ASR", GLOSSARY["asr"]), ("ACD", GLOSSARY["acd"]),
                ("Hangup cause", "Why the call ended, as a Q.850 cause (e.g. 17 USER_BUSY), then the final SIP answer "
                                 "(e.g. SIP 486 Busy Here, SIP 503 Service Unavailable). Hover either for what it means.")],
               [("Status codes", "/codes/")]),
    "ivrs": _p(
        "IVRs",
        "Phone menus that answer calls to your numbers. Ready-made ones are included: \"Please wait\" in "
        "many languages (the default for new numbers) and two example menus with keys. Put any IVR on a "
        "number here, or pick one when you add numbers or allocate them to a Client.",
        [("Please wait", "Says \"Please wait and you will be connected in a moment\" in the caller's language, "
                         "again and again until the caller hangs up."),
         ("Greeting", "Typed words read by a natural voice, or a recording you upload (WAV or MP3)."),
         ("Keys", "What each key does: send the call to a Client or a SIP address, another menu, a message, "
                  "a voicemail, or hang up."),
         ("Numbers", "A number with a menu is answered by it instead of going straight to its Client."),
         ("Money", "Money in (from the Supplier) counts the whole call from when the menu answers. Money out (to a "
                   "Client) counts only the time they have the call after a key sends it to them.")]),
    "ivr_form": _p(
        "Phone menu",
        "Set the greeting, what each key does, and which numbers this menu answers. Save, then listen back.",
        [("No key pressed", "What happens when the caller presses nothing (or only wrong keys) after the greeting "
                            "has played the set number of times. Without one, the call is hung up."),
         ("Send the call to the number's Client", "The Client the number is given to for calls, tried at their "
                                                   "termination IPs in order, like a call with no menu.")]),
    "voicemail": _p(
        "Voicemail",
        "Messages callers left through a phone menu. Play them here or download the WAV.",
        [("New", "Not marked as heard yet."), ("From", "The caller ID their carrier sent. Withheld if none.")]),
    "supplier_traffic": _p(
        "Supplier traffic",
        "Everything a Supplier sends us on their bind, in one place. SMS and calls are shown separately (pick one "
        "under Traffic), never added together. Use Stream to see only our numbers or only wholesale. Read-only.",
        [("Our numbers", "Traffic to numbers we hold. The Supplier pays us their revenue share for each one "
                         "(the billing group's rate, else their Money in rate card)."),
         ("Own use", "Number blocks we keep for our own services. Money in from the Supplier, no Money out."),
         ("Wholesale: carried on", "Traffic to numbers that aren't ours that we passed to a Client, at the "
                                   "Supplier's outbound price."),
         ("Wholesale: sent back", "Traffic to numbers that aren't ours that we refused with the Supplier's "
                                  "send-back code. Only counted per day and country, never stored one by one."),
         ("Money in", GLOSSARY["money_in"]), ("Money out", GLOSSARY["money_out"]), ("Margin", GLOSSARY["margin"])],
        [("SMS stats", "/sms/stats/"), ("SMS margins", "/wholesale/profit/"), ("Voice margins", "/voice/margins/")]),
    "voice_margins": _p(
        "Voice margins",
        "Where calls make and lose money: each route (Supplier, country, Client), each company both ways, and the "
        "two voice products kept apart. Below cost is often on purpose. Read-only.",
        [("Calls to our numbers", "Calls to numbers you hold, passed to the numbers Client they're allocated to."),
         ("Calls carried on", "Calls to any number that a Supplier sends you and you carry on to a route Client."),
         ("Margin", GLOSSARY["margin"]), ("Margin %", GLOSSARY["margin_pct"]),
         ("Per minute", "Margin divided by billed minutes on that route."),
         ("ASR", GLOSSARY["asr"]), ("ACD", GLOSSARY["acd"]), ("Both ways", GLOSSARY["both_ways"])],
        [("Voice stats", "/voice/stats/"), ("Call records", "/voice/cdrs/"), ("SMS margins", "/wholesale/profit/")]),
    "voicestats": _p("Voice stats", "Call totals by supplier, client or day.",
                     [("ASR", GLOSSARY["asr"]), ("ACD", GLOSSARY["acd"]), ("Margin", GLOSSARY["margin"]),
                      ("Hang-up causes", "How often each Q.850 cause and SIP answer came up. Pick one to see those calls.")]),
    "codes": _p(
        "Status codes",
        "Every code the switch records, from the complete standards, with what it means in plain English.",
        [("SMPP command status", "The answer to every SMPP request. 0x00 is OK; anything else is an error."),
         ("Receipt states", "The stat: word in a delivery receipt, e.g. DELIVRD or UNDELIV."),
         ("GSM MAP errors", "Mobile network errors. Most clients use these numbers in a receipt's err: field, "
                            "but each client can have its own list."),
         ("SIP and Q.850", "SIP answers say how a call setup went (e.g. 486 Busy Here); Q.850 causes say why a call ended."),
         ("Colours", "Green worked. Amber is temporary: a retry or another route may work. "
                     "Red is permanent: fix the cause first. Grey is still in progress.")]),
    "statements": _p("Statements", "Statements of what you're owed, weekly or monthly.",
                     [("Statement", "One per month, with every number and its traffic.")]),
    # Outbound SMS (A2P)
    "ws_overview": _p(
        "Outbound SMS",
        "Suppliers send messages through us, we pass them to clients and send back the clients' real receipts.",
        [("Delivered", GLOSSARY["delivered_pct"]), ("Refused", GLOSSARY["refused"]),
         ("Peak", GLOSSARY["peak"]), ("Receipts to send", "Receipts waiting for the supplier to collect them."),
         ("Warnings", GLOSSARY["warnings"])],
        [("Set up a client", "/clients/"), ("Make a route plan", "/wholesale/routes/"),
         ("Client quality", "/wholesale/quality/")]),
    "ws_messages": _p(
        "Outbound messages",
        "Every message suppliers sent, with where it went and the receipt that came back.",
        [("Status", "With client: waiting for its receipt. Delivered / Undelivered / Expired: from the receipt. "
                    "Unknown: no receipt came back in time. Refused: we didn't send it."),
         ("Codes", "Under the status: the receipt state (stat) and error (err) exactly as the client sent them, the "
                   "network error if any, the code we answered the supplier for refusals, and the client's code when "
                   "it refused us. Hover any code for what it means."),
         ("Receipt", "Whether we've passed the receipt back to the supplier."),
         ("Test, not sent", GLOSSARY["test"])]),
    "my_sent": _p(
        "Sent SMS",
        "Every message you sent us, over HTTP or SMPP, with where it is now and every code the network gave back.",
        [("Message ID", "The ID we gave you when you sent it. Receipts and replies quote it."),
         ("Status", "Delivered, Undelivered, Expired, Refused and so on. The codes under it are the receipt state "
                    "(stat), the receipt error (err), the network's error if any, and our answer when we refused it. "
                    "Hover any code for what it means."),
         ("Money out", "What this message (or part) cost you."),
         ("Test, not sent", "Sent with a test key or login: it never reached a phone and the receipt is simulated.")],
        [("Sending setup", "/my/setup/"), ("Replies", "/my/replies/"), ("Status codes", "/codes/")]),
    "my_replies": _p(
        "Replies",
        "Texts people sent back to your messages. We pass each one to you on your SMPP bind or at your API key's "
        "Replies URL.",
        [("Reply to", "The message of yours that this phone answered."),
         ("Passed to you", "Yes once your system confirmed it. Retrying means your bind or URL didn't answer yet.")],
        [("Sent SMS", "/my/sent/")]),
    "my_setup": _p(
        "Sending setup",
        "Your balance and prices, and the API keys and SMPP logins you send with.",
        [("Balance", "Money on your account. Each message you send is taken off it."),
         ("API key", "Your password for the HTTP API. Keep it secret."),
         ("System ID", "Your SMPP username.")],
        [("Sent SMS", "/my/sent/")]),
    "ws_replies": _p(
        "Replies",
        "Texts that people sent back to a supplier's message (two-way SMS). The client passes them to us and we "
        "pass each one to the supplier whose message that phone last got from the same sender in the last 7 days.",
        [("From", "The phone that replied."),
         ("To", "The sender ID or number the phone replied to."),
         ("Supplier", "Who we passed it to: SMPP suppliers get it on their bind, HTTP suppliers at their key's "
                      "Replies URL."),
         ("Passed on", "The supplier confirmed they got it. The code under it is their answer."),
         ("Retrying", "The supplier wasn't bound or didn't confirm. We try again, waiting longer each time."),
         ("No supplier found", "No live message went to that phone from that sender recently, so nobody gets it."),
         ("Supplier has no Replies URL", "An HTTP supplier with no Replies URL on their key. Add one on the "
                                         "supplier's Outbound SMS tab to start passing replies on.")]),
    "ws_quality": _p(
        "Client quality",
        "How well each client delivers, from their real receipts. Use it to pick clients and spot bad routes.",
        [("Delivered", GLOSSARY["delivered_pct"]), ("No receipt", GLOSSARY["no_receipt"]),
         ("Receipt delay", GLOSSARY["receipt_delay"]), ("Top failure codes", GLOSSARY["failure_codes"]),
         ("Warnings", GLOSSARY["warnings"])]),
    "ws_profit": _p(
        "SMS margins",
        "Outbound SMS margins when you want to look: routes below cost, each company both ways, where you could "
        "earn more, and a what-if. Below cost is often on purpose. Read-only: change routes on Route plans.",
        [("Margin", GLOSSARY["margin"]), ("Margin %", GLOSSARY["margin_pct"]), ("Both ways", GLOSSARY["both_ways"]),
         ("Extra a month", GLOSSARY["month_gain"]), ("What if", "Pick a supplier and a country to see every client "
          "with a rate, what each would earn per message and in a month, and how well each delivers.")],
        [("Route plans", "/wholesale/routes/"), ("Client quality", "/wholesale/quality/")]),
    "ws_routes": _p(
        "Route plans",
        "Decide which clients carry a supplier's traffic. Give each supplier a plan on their Outbound SMS tab.",
        [("Least cost", "Cheapest client first."), ("Priority order", GLOSSARY["priority"]),
         ("Best delivery rate", "Client with the best real delivered % on that country in the last 24 hours first."),
         ("Split by percentage", GLOSSARY["share"]),
         ("Skip clients under %", "Leaves out clients delivering below this, once they've sent 50+ messages there."),
         ("Failover", "If a client refuses a message or is down, the next one in the plan is tried automatically."),
         ("Busy client", "If the first client is up but at its messages-per-second limit, a message waits up to 5 "
                         "seconds for it before moving to the next client, so busy moments don't spill onto a "
                         "dearer route.")]),
    "ws_networks": _p(
        "Networks",
        "Which number prefixes belong to which mobile network. Lets you price and route per network.",
        [("MCC / MNC", "The country and network codes every mobile network has."),
         ("Prefix", "The start of the number, in international format.")]),
    "ws_account": _p(
        "Outbound SMS for this account",
        "Settings, credit, connections and rates for this supplier or client.",
        [("Balance", GLOSSARY["balance"]), ("Credit limit", GLOSSARY["credit_limit"]),
         ("Charge", GLOSSARY["charge_on"]), ("Sell rates", "What this supplier pays us per message, by country or network."),
         ("Buy rates", "What we pay this client per message."), ("Test mode", GLOSSARY["test"])]),
    "rate_card": _p(
        "Rate card",
        "The SMS prices agreed with this Supplier or Client, by country or network. Change them by publishing a "
        "new version with a start date, and download any version to send them to confirm.",
        [("Money in", "What a Supplier pays us for each SMS that lands on our numbers."),
         ("Money out", "What we pay a Client for each SMS we pass to them."),
         ("Payout", "The price per SMS on the card."),
         ("Country Prefix", "The country's international dialling code, e.g. 20 for Egypt."),
         ("MCCMNC", "The mobile country code, plus the network code for a one-network price. 602 = all of Egypt, "
                    "60201 = Orange Egypt only."),
         ("Version", "Each published change gets the next number. The one in use is the latest whose start date has come."),
         ("Full stream", "The Supplier sends us a whole country. We keep what lands on our numbers, priced from this "
                         "card unless the billing group has its own rate, and send the rest back with their send-back code."),
         ("Billing group rate", "A rate set on a billing group is more exact and wins over the card for its numbers.")]),
    "capture_new": _p(
        "Capture a bind",
        "Record this bind's SMPP traffic for a few minutes to see why it's down, and get a PCAP file to share.",
        [("PCAP", "A standard file of the network packets. Opens in Wireshark; carriers and vendors ask for it."),
         ("Capture", "Our server records only this bind's connections, nothing else, while it runs."),
         ("Hidden", "Passwords and message text can be blanked out in the file before anyone downloads it.")]),
    "capture_detail": _p(
        "Capture",
        "What happened on this bind during the capture, whose side any fault is on, and the file to download.",
        [("Working", "The bind was up and healthy while we recorded."),
         ("Their side", "They didn't answer, refused us, or never connected. Send them the PCAP."),
         ("Our side", "Something on our platform didn't connect or answer. Check our services."),
         ("Settings don't match", "Both sides work but a password, username, IP or speed setting differs."),
         ("Not sure", "Not enough happened during the capture. Try a longer one.")]),
    "route_test_new": _p(
        "Test one connection",
        "Send one real test SMS, or place one real test call, on this connection only, and see exactly what came back.",
        [("This connection only", "No route plan and no failover: if it fails, nothing else is tried, so the "
                                  "result is this connection's own."),
         ("Real", "It really goes out, so the client may charge you for it. We don't charge anyone, and it never "
                  "shows in records, stats, statements or invoices."),
         ("Their answer", "The real code their system answered with: SMPP (e.g. 0x00 accepted, 0x45 refused), "
                          "HTTP (e.g. 200, 503) or SIP (e.g. 200 answered, 486 busy, 503 unavailable)."),
         ("Delivery receipt", "Outbound SMS only: the network's report of whether the phone got it, e.g. DELIVRD "
                              "or UNDELIV, exactly as the client sent it."),
         ("Call record", "Calls only: the SIP answer, hang-up cause (Q.850), post-dial delay and talk time.")],
        [("See all route tests", "/tests/")]),
    "route_test_detail": _p(
        "Route test result",
        "What happened to one test SMS or test call, step by step, with the real codes and timings.",
        [("After", "Milliseconds from sending to that step: how fast their system answered."),
         ("Delivered", "The receipt from the client says the phone got it (DELIVRD)."),
         ("No receipt", "The client accepted it but sent no delivery receipt within 30 minutes. A late one is "
                        "still recorded here."),
         ("Not connected", "The bind wasn't up when we tried, so nothing was sent (code: Not connected).")]),
    "route_tests": _p(
        "Route tests",
        "Start a test here: pick a Client and one of their connections, check the number and message we fill in, "
        "and send. Every test sent from this portal is listed below, newest first. Supplier connections can't be "
        "tested from our end, because Suppliers send traffic to us.",
        [("Route test", "One real SMS or call on one exact connection, to check it works before (or after) "
                        "sending real traffic over it."),
         ("Code", "The real answer: their delivery receipt for outbound SMS, otherwise their first answer.")],
        [("Find a client", "/clients/")]),
    "capture_list": _p(
        "Captures",
        "Every bind capture in this portal. Files are deleted automatically; the results stay.",
        [("Ready", "Finished. The file can be downloaded until it expires."),
         ("File deleted", "The file expired or was deleted. The summary is kept.")]),

    "assistant": _p(
        "AI help",
        "Ask about a bind, a message, a number or a bill. The AI reads this portal's live data and answers in seconds.",
        [("Proposed fix", "A change the AI suggests. Nothing happens until the portal owner (or a team member allowed "
                          "to change it) approves it."),
         ("Send to support", "Passes the whole chat to your portal's support team by email.")],
        [("Bind status", "/binds/")],
        client=_p("AI help", "Ask about your connections, messages, numbers or statements. Answers come in seconds.",
                  [("Proposed fix", "A change the AI suggests. Your provider approves it before anything changes."),
                   ("Send to support", "Passes the whole chat to your provider's support team.")])),
    "assistant_inbox": _p(
        "Support inbox",
        "Chats people sent to support, and fixes AI help proposed that are waiting for someone to approve them.",
        [("Approve", "Makes the change and logs it as made via AI help, approved by you. Can be undone."),
         ("Expires", "Fixes not approved within 24 hours expire, because things may have changed.")]),
    "assistant_chat": _p(
        "Chat",
        "One AI help conversation, exactly as the person saw it.",
        [("Mark as handled", "Takes it off the open list in the Support inbox.")]),
    "claude_connector": _p(
        "Claude connector",
        "Lets each login use their own Claude with this portal. Claude works with that login's rights only, "
        "and every change needs a yes in the chat first.",
        [("Connected Claudes", "Claude apps signed in to this portal. Disconnect signs one out for good."),
         ("Done via Claude connector", "Every change made through Claude, who confirmed it, and who asked for it."),
         ("Asked by", "Where the request came from, when Claude was told (e.g. an email from a supplier).")]),
    "assistant_change": _p(
        "Proposed fix",
        "A change AI help suggested. It only happens if someone allowed to change that area approves it.",
        [("Approve and apply", "Checks nothing changed since it was proposed, then makes the change."),
         ("Undo", "Puts the setting back, as long as nobody has changed it again since.")]),
    "womble": _p(
        "Number allocations",
        "Finds the ranges where a Supplier's traffic really lands and gives each Client test numbers there: one "
        "random number from every 1,000 in each busy 100k range. Every Client gets different ranges.",
        [("Range", "A block of 100,000 numbers: every digit but the last 5."),
         ("Every day, by itself", "Once a day it looks at the chosen Supplier's last 24 hours, takes every app seen "
                                  "more than the minimum, and builds, loads and allocates new ranges for each Client "
                                  "on the list."),
         ("Hit", "An SMS from the Supplier to one of these numbers that the Client took."),
         ("Expand on a hit", "On a hit, the whole 10,000 block around that number goes to the same Client at the same "
                             "rate. Numbers already held are skipped.")]),
    "womble_insights": _p(
        "Traffic insights",
        "What the Number allocations agent knows about the traffic: what came in from Suppliers and went out to "
        "Clients, the busiest destinations, ranges and numbers, the apps seen most, and which destination + app "
        "pairs look strong. Compared with the same length of time just before.",
        [("Pair", "One destination (country and network) with one app (sender ID)."),
         ("Lift", "How much more this app goes to this destination than its normal share. 2x means twice as "
                  "often as you'd expect; under 1x means less."),
         ("Strong", "At least 10 SMS, spread over 2 or more days (3 or more hours in a window of a day or less), "
                    "and either half or more of the app goes here or a lift of 1.2x or more."),
         ("Free range", "A busy 100k range that no Client has been given yet: the next sweep's best picks.")]),
    "womble_new": _p(
        "Build a run",
        "Picks the busiest new ranges in a Supplier's traffic for one Client and saves a draft. Nothing is "
        "allocated until you press Load and allocate.",
        [("Ranges", "100k blocks, busiest first. Blocks another run already used are skipped, so every Client "
                    "gets different ones."),
         ("Money in", GLOSSARY["money_in"]), ("Money out", GLOSSARY["money_out"])]),
    "womble_run": _p(
        "Run",
        "One set of test numbers for one Client: its ranges, the Client file to send, and any hits.",
        [("Load and allocate", "Adds the numbers to billing groups under the Supplier (one per range) and allocates "
                               "them to the Client at the Money out rate."),
         ("Client file", "Number, destination country, network, sender ID and content. No range columns, so it "
                         "can go straight to the Client.")]),
}

# Empty tables: a friendly line and the one button that fixes it.
EMPTY = {
    "suppliers": ("No suppliers yet", "Add the first company that sends traffic to your numbers.",
                  "Add your first supplier", "/accounts/new/?kind=supplier"),
    "clients": ("No clients yet", "Add the first company you'll pass traffic on to.",
                "Add your first client", "/accounts/new/?kind=client"),
    "groups": ("No billing groups", "Create one for each supplier range, then add its numbers.",
               "Create a billing group", "/billing-groups/new/"),
    "numbers": ("No numbers here", "Add numbers to a billing group to get started.", "Add numbers", "/numbers/add/"),
    "records": ("No SMS in this range", "Try a wider date range, or check your binds are up.", "Bind status", "/binds/"),
    "stats": ("No traffic in this range", "Try a wider date range.", "", ""),
    "blocking": ("No rules yet", "Add one below to stop spam senders, keywords or floods.", "", ""),
    "cdrs": ("No calls in this range", "Try a wider date range.", "", ""),
    "ivrs": ("No IVRs yet", "Make one, then put it on your numbers for calls.", "New IVR", "/voice/menus/new/"),
    "voicemail": ("No voicemails", "They appear here when a caller leaves one through a phone menu.", "", ""),
    "ws_customers": ("No outbound suppliers yet",
                     "Open any account, choose the Outbound SMS tab and press “Make outbound supplier”.",
                     "Choose an account", "/suppliers/"),
    "ws_vendors": ("No clients yet",
                   "Open the account of a company with network connections, choose the Outbound SMS tab and press "
                   "“Make outbound client”.", "Choose an account", "/clients/"),
    "ws_messages": ("No messages in this range", "Try a wider date range, or send a test from a test bind.", "", ""),
    "my_sent": ("No messages in this range", "Try a wider date range. Messages you send over HTTP or SMPP show "
                "here within a second.", "", ""),
    "my_replies": ("No replies in this range", "Replies show here when people text back to your messages and the "
                   "route carries replies.", "", ""),
    "ws_replies": ("No replies in this range", "Replies appear when people text back to a supplier's message and "
                   "the client passes them on. Not every route carries replies: ask the client.", "", ""),
    "ws_quality": ("No client traffic yet", "Quality appears here once clients have carried live messages.",
                   "Messages", "/wholesale/messages/"),
    "ws_plans": ("No route plans yet",
                 "Without a plan, suppliers use every client with a rate, cheapest first. "
                 "Add a plan below to choose clients yourself.", "", ""),
    "vm_losing": ("No routes below cost", "Every voice route ran above cost in this period.", "", ""),
    "supplier_traffic": ("No traffic in this period", "Rows appear once a Supplier sends SMS or calls. Try a "
                         "longer period or another Stream.", "", ""),
    "vm_routes": ("No calls in this period", "Routes appear once calls go through.", "", ""),
    "vm_companies": ("No calls yet", "Each company's result appears once calls go through.", "", ""),
    "ws_losing": ("No routes below cost", "Every route ran above cost in this period.", "", ""),
    "ws_earning": ("No profit yet", "Routes appear here once live messages have been carried at a margin.",
                   "Messages", "/wholesale/messages/"),
    "ws_companies": ("No live outbound traffic yet", "Each company's result appears once live messages go through.",
                     "", ""),
    "ws_opportunities": ("No easy wins found", "No busy route has a cheaper client with about the same delivery.",
                         "", ""),
    "ws_whatif": ("No client has a rate for this country", "Add a rate on a client's Outbound SMS tab first.", "", ""),
    "ws_networks": ("No networks yet", "Rates and routes work per country until the platform admin adds some.", "", ""),
}


def page(key, is_client=False):
    p = PAGES.get(key)
    if p and is_client:
        p = p["client"] or {**p, "steps": []}
    return p


def setup_steps():
    """The "Get set up" checklist on the dashboard: (label, done, url, why)."""
    from crm.models import Account, SmppUser, Smsc
    from inventory.models import Allocation, BillingGroup, Number
    from wholesale.models import BuyRate, Customer, SellRate, Vendor, VendorBind
    suppliers = Account.objects.filter(is_supplier=True)
    inbound = [
        ("Add a supplier", suppliers.exists(), "/accounts/new/?kind=supplier",
         "The company that sends traffic to your numbers."),
        ("Connect them", SmppUser.objects.filter(account__in=suppliers).exists()
         or Smsc.objects.filter(account__in=suppliers).exists(), "/suppliers/",
         "Open the supplier and add an SMPP user or SMSC."),
        ("Create a billing group", BillingGroup.objects.exists(), "/billing-groups/new/",
         "Their number range, country and rates."),
        ("Add numbers", Number.objects.exists(), "/numbers/add/", "By range, list or CSV."),
        ("Add a client", Account.objects.filter(is_client=True).exists(), "/accounts/new/?kind=client",
         "The company you pass the traffic on to."),
        ("Allocate numbers", Allocation.objects.filter(ends_at__isnull=True).exists(), "/numbers/allocate/",
         "Give the client numbers and a rate."),
    ]
    outbound = [
        ("Make a client", Vendor.objects.exists(), "/clients/", "Open an account, Outbound SMS tab, “Make outbound client”."),
        ("Connect to the client", VendorBind.objects.exists(), "/wholesale/",
         "On the client's Outbound SMS tab, add a bind."),
        ("Add buy rates", BuyRate.objects.exists(), "/wholesale/", "What the client charges, by country."),
        ("Make a supplier", Customer.objects.exists(), "/suppliers/",
         "Open an account, Outbound SMS tab, “Make outbound supplier”."),
        ("Add sell rates", SellRate.objects.exists(), "/wholesale/", "What the supplier pays you."),
    ]
    return [{"title": "Receive SMS on your numbers", "steps": inbound},
            {"title": "Send SMS for suppliers", "steps": outbound}]


# ---------------------------------------------------------------------------------------------
# Explanations for everything else on a page: column headers, figures, status pills, filters,
# dropdown options and buttons. static/js/guide.js adds them as (i) tips and hover text, and
# tests/test_explanations.py fails if anything on any page is missing here.
#
# Labels are matched after norm(): spaces collapsed, case ignored, a trailing currency like
# "(GBP)" dropped. A page's own entry (keyed by its URL name, e.g. "sms_records") wins over the
# shared one; CLIENT_* entries win for client logins.
# ---------------------------------------------------------------------------------------------
import re as _re

_CURRENCY = _re.compile(r"\s*\((?:(?!URL|TON|NPI|SMS)[A-Z]{3}|[£$€])\)$")
_NUM = _re.compile(r"\d[\d,.]*")


def norm(label):
    label = " ".join((label or "").split()).strip(" ↑↓▲▼↕")
    return _CURRENCY.sub("", label)


def norm_button(label):
    label = norm(label).lstrip("+ ").rstrip(" →›").lstrip("‹ ")
    return _NUM.sub("N", label)


def base_name(name):
    """Form controls inside a formset or prefixed form ("rates-0-rate_in", "rules-limit") -> "rate_in"."""
    return name.rsplit("-", 1)[-1]


def _look(table, key, page, is_client, client_table=None):
    key = key.casefold()
    for t in ([client_table.get(page, {}), client_table.get("*", {})] if is_client and client_table else []) + \
            [table.get(page, {}), table.get("*", {})]:
        if key in t:
            return t[key]
    return None


def _fold(d):
    """Lower-case the keys of {page: {label: text}} once, so lookups ignore case."""
    return {p: {k.casefold(): v for k, v in entries.items()} for p, entries in d.items()}


def term(label, page="*", is_client=False):
    """Explanation for a column header, figure or status pill. "Sent 02 Dec" also tries "Sent N"."""
    label = norm(label)
    numbered = _NUM.sub("N", label)
    for key in (label, numbered, numbered.rsplit(" ", 1)[0] if "N " in numbered else None):
        if key:
            found = _look(TERMS_F, key, page, is_client, CLIENT_TERMS_F)
            if found:
                return found
    return None


def control(name, page="*", is_client=False):
    return _look(CONTROLS_F, name, page, is_client, CLIENT_CONTROLS_F)


def option(name, value, page="*"):
    for p in (page, "*"):
        d = OPTIONS.get(p, {}).get(name)
        if d and str(value) in d:
            return d[str(value)]
    return None


def button(label, page="*"):
    return _look(BUTTONS_F, norm_button(label), page, False)


# Dropdowns whose options are records (a supplier, a country, a billing group...) or plain numbers:
# the option names explain themselves, so only the dropdown itself needs a line.
PICKERS = {"account", "billing_group", "client", "country", "currency", "customer", "group", "http_bind",
           "smpp_bind", "supplier", "vendor", "route_plan", "network", "payment_terms", "time_of_day",
           "number_type", "per", "title", "sections", "default_currency", "target_group", "blocked_countries",
           "portal", "daily_supplier", "seconds", "time_zone", "billing_time_zone", "code", "status_code", "supplier_code", "cause", "sip", "connection", "ivr"}  # code lists: each option carries its meaning as a title

_G = GLOSSARY
_SMS_STATUS = ("Accepted: we took it from the Supplier but it isn't passed on to a Client (yet). Rejected: we "
               "refused it (e.g. the number isn't ours) or a block rule stopped it. Routed: passed on to a Client. "
               "Hover it for our reason and the real code.")
_SMS_STATUS_CODE = ("The real telecom code behind the status: the Client's answer once we tried them, otherwise "
                    "what we answered the Supplier (0x00 accepted, 0x0B number not ours...). Hover it for the meaning.")
_WS_STATUS = ("With client: waiting for its receipt. Delivered / Undelivered / Expired / Rejected: what the "
              "receipt said. Unknown: no receipt in time. Refused by us: never sent.")

# Column headers, figures and status pills. "*" is shared by every page.
_ALERT_TERMS = {
    "When": "When the alert went out.", "Alert": "What happened: down, back up, keeps dropping, steady again or a test.",
    "Connection": "Which bind or process it was about.", "Details": "How long it was down, or since when.",
    "Sent to": "The email addresses (and webhook) it went to.",
    "Problem": "Why it couldn't be sent, if it couldn't. Blank means it went out.",
    "Down": "Disconnected for longer than your delay.", "Back up": "Connected again after a down alert.",
    "Keeps dropping": "Dropped 3 times in an hour. We go quiet about it until it's steady.",
    "Steady again": "Stayed the same way for 30 minutes after dropping repeatedly.",
    "Test": "A test alert someone sent from this page.",
}

# Columns, figures and pills on the route test pages (Send test SMS / Place test call).
_ROUTE_TEST_TERMS = {
    "Sent": "When the test was sent.", "To": "The phone number it went to.",
    "Result": "How it ended: Delivered, Accepted, Answered, or what went wrong.",
    "Code": "The real code that came back. Hover it for what it means.",
    "What happened": "The result in one sentence.", "Run by": "Who sent the test.",
    "Connection": "The exact bind, endpoint or IP the test went over.",
    "Account": "The client the connection belongs to.",
    "Step": "Each stage the test went through.", "When": "The time of that step, in UTC.",
    "After": "Milliseconds from sending until that step.", "Detail": "What we sent, or what came back, at that step.",
    "SIP answer": "The final SIP response to our call: 200 = answered; 4xx, 5xx or 6xx = refused, with the reason.",
    "Post-dial delay": "Time from dialling until their side started ringing or sent audio. Under 3 seconds is normal.",
    "Talk time": "Seconds the call was connected (answered).", "Total time": "Seconds from dialling to hang-up.",
    "Their audio from": "The IP their side sent the call's audio from.",
    "Audio quality": "MOS score from 1 to 5 for the audio we received. 4 or more is good.",
    "Delivered": "Their receipt says the phone got it (DELIVRD).",
    "Not delivered": "Their receipt says it didn't reach the phone.",
    "No receipt": "Accepted, but no delivery receipt came back.", "Accepted": "Their system took it (an OK answer).",
    "Not accepted": "Their system refused it, didn't answer, or wasn't connected.",
    "Answered": "The call was answered.", "Not answered": "The call was refused, busy or not picked up.",
    "Waiting to send": "Queued for this connection.", "Sent, waiting for an answer": "Sent; waiting for their reply.",
    "Accepted, waiting for the receipt": "They accepted it; waiting for the delivery receipt.",
    "Connected": "This bind is up right now.", "Not connected": "This bind is down right now, so a test can't go out.",
}

_WOMBLE_TERMS = {
    "Client": "The Client that gets these numbers.", "Supplier": "Whose traffic the ranges come from.",
    "Money out per SMS": "What we pay this Client per SMS to these numbers.",
    "Preferred apps": "Apps (sender IDs) this Client asked for. Ranges with them go to this Client first.",
    "Daily run": "On: the daily run builds new ranges for this Client. Paused: it skips them.",
    "On": "The daily run builds for this Client.", "Paused": "The daily run skips this Client.",
    "Made": "When the run was built, in UTC.", "Kind": "New ranges, or a 10k block opened after a hit.",
    "Ranges": "How many 100k blocks the numbers come from.", "Numbers": "Numbers in this run, not counting skipped ones.",
    "Hits": "SMS from the Supplier to these numbers that the Client took.",
    "Status": "Draft (not loaded yet), Loaded (allocated to the Client) or Cancelled.",
    "Loaded": "The numbers are on the switch and allocated to the Client.", "Draft": "Built but not loaded yet.",
    "Cancelled": "Never loaded. Its ranges are free for another run.",
    "Sent to Client": "When the Client was sent this run's file.",
    "When": "When the SMS came in, in UTC.", "Number": "Our number the SMS went to.",
    "Sender ID": "The app or sender that sent the SMS.",
    "Range": "The 100k block: every digit but the last 5.", "Country": "The range's country.",
    "Network": "The mobile network, from the shared prefix list (blank if it isn't known).",
    "SMS seen": "SMS the Supplier sent into this range in the time looked at.",
    "Sender IDs": "The apps seen most in this range.", "Content": "What those apps send, with every digit hidden as #.",
    "Billing group": "Where the numbers were loaded, under the Supplier.",
    "Skipped": "Numbers that were taken by the time the run was loaded, so they weren't given.",
}

TERMS = {
    "womble": _WOMBLE_TERMS, "womble_run": _WOMBLE_TERMS, "womble_new": _WOMBLE_TERMS,
    "womble_insights": _WOMBLE_TERMS | {
        "SMS in": "SMS this Supplier sent us in the time span.", "Accepted": "SMS a Client took.",
        "Sent back": "SMS we refused back to the Supplier with its send-back code (number not ours).",
        "Blocked": "SMS a blocking rule stopped.", "Accepted %": "Accepted as a share of all SMS in.",
        "SMS out": "SMS we passed to this Client.", "Failed": "SMS this Client refused or never answered.",
        "App": "The sender ID, e.g. PayPal. Upper and lower case count as one.",
        "SMS": "How many SMS in the time span.", "Share %": "This row's share of the total.",
        "Change %": "Against the same length of time just before. A dash means there was none then.",
        "Mostly to": "The destinations this app goes to most, with their share.",
        "Destination": "Country and mobile network of the number.",
        "Strength": "Strong, Rising (1.5x or more on before), New (none before), Steady, Fading (half or less of "
                    "before) or Thin (under 5 SMS).",
        "Lift": "How much more this app goes to this destination than its normal share. Over 1x is a real pairing.",
        "Share of app %": "How much of this app's traffic goes to this destination.",
        "Spread": "Different days (or hours, for a day or less) the pair was seen. Steady pairs are spread out.",
        "Ranges": "Different 100k ranges these SMS went to.", "Range": "A block of 100,000 numbers.",
        "Numbers": "Different numbers these SMS went to.", "Top apps": "The apps seen most here.",
        "New": "Traffic now, none in the time just before.", "Given to": "Clients already given numbers in this range.",
        "Free": "No Client has numbers in this range yet.",
        "Number": "A number the Supplier sent to more than once.",
        "Taken": "SMS to these numbers the Client took (hits).",
        "Taken %": "Taken as a share of all SMS to these numbers.",
        "Hour": "Hour of the day, UTC.", "Share of the busiest hour": "This hour against the busiest one.",
        "Supplier": "Whose traffic to look at. Every Supplier adds them all together.",
        "Rising": "1.5x or more on the time just before.", "Steady": "About the same as before.",
        "Fading": "Half or less of before.", "Thin": "Under 5 SMS: too few to call.",
        "Strong": "Plenty of SMS, spread out, and this destination is where the app really goes."},
    "route_test_new": _ROUTE_TEST_TERMS, "route_test_detail": _ROUTE_TEST_TERMS, "route_tests": _ROUTE_TEST_TERMS,
    "claude_connector": {
        "Login": "The portal login that connected Claude. Claude only gets that login's rights.",
        "App": "The app that connected, as it named itself (normally Claude).",
        "Access": "Read only, or the login's own rights (changes still need a yes in the chat).",
        "Connected": "When the login pressed Allow.",
        "Last used": "The last time that Claude looked something up or made a change.",
        "When": "When it happened, in this portal's time zone.",
        "What": "What was done.",
        "Asked by": "Where the request came from, when Claude was told (for example an email from a supplier).",
    },
    "*": {
        # Bind captures
        "Ready": "The capture finished. Open it to read the result and download the file.",
        "Capturing": "Recording now. The page updates by itself.",
        "Waiting to start": "Waiting for the capture tool on the server to begin.",
        "File deleted": "The file expired or was deleted. The summary is kept.",
        "Working": "The bind was up and healthy during the capture.",
        "Their side": "The capture points to a problem on the other side.",
        "Our side": "The capture points to a problem on our side.",
        "Settings don't match": "Both sides are up but the login or speed settings differ.",
        "Not sure": "Not enough happened during the capture to tell.",
        # Money
        "We answered": "The code we sent back to the supplier when we refused it.",
        "Due in": _G["due_in"], "Due out": _G["due_out"], "Margin": _G["margin"],
        "Total due in": "Due in for SMS and calls together.", "Total due out": "Due out for SMS and calls together.",
        "SMS due in": "What suppliers owe us for SMS in this period.",
        "SMS due out": "What we owe clients for SMS in this period.",
        "Voice due in": "What suppliers owe us for calls in this period.",
        "Voice due out": "What we owe clients for calls in this period.",
        "Earned": "What we owe the client for this traffic.", "Charged": "What the supplier was charged.", "Money in": "What the supplier paid us for this traffic.",
        "Money out": "What we paid out for this traffic.", "Charged when": _G["charge_on"],
        "Balance": _G["balance"], "Credit limit": _G["credit_limit"],
        "Rate": "Price per message.", "Rate in": _G["rate_in"], "Rate out": _G["rate_out"],
        "Supplier pays us": _G["rate_in"], "We pay the client": _G["rate_out"],
        "Currency": "The currency these amounts are in. Amounts in different currencies are never added together.",
        "Amount": "Money for this line, in the document's currency.",
        "SMS amount": "Money for the SMS on this line.", "Voice amount": "Money for the calls on this line.",
        "Total": "SMS and voice money added together.",
        "%": "This row's share of the total in the table.",
        # Who and what
        "Supplier": "The company that sends traffic to us: to our numbers, or outbound SMS for us to deliver.",
        "Client": "The company we send traffic on to: the one a number is allocated to, or the one that "
                  "delivers our outbound SMS.",
        "Account": "The supplier or client company.",
        "Billing group": "The supplier range the number belongs to. It sets the supplier, country and rates.",
        "Billing groups": "How many supplier ranges this supplier has.",
        "Country": "Country of the number.", "Network": "Mobile network, where known.",
        "Number": "Phone number in international format, without the +.",
        "Numbers": "How many numbers.",
        "Name": "The name shown across the portal.", "Title": "Your own label for this item.",
        "ID": "The platform's reference number for this record.",
        "Tags": "Your own labels for this account.", "Notes": "Private notes for your team.",
        "Email": "Email address.", "Kind": "What sort of item this is.",
        "Service": "What the line is for.", "Volume": "How many SMS or minutes.",
        "Code": "Reference number.", "Prefix": "Start of a phone number, in international format.",
        "Prefixes": "Number starts that belong to this network.",
        "MCC": "Mobile country code: 3 digits for the country, e.g. 234 for the UK.",
        "MNC": "Mobile network code: identifies the network within the country, e.g. 30 for EE.",
        "Channel": "SMS or voice.", "Routing": "Whether these numbers take SMS, calls or both.",
        "Usable for": "Whether the number takes SMS, calls or both.",
        "Terms": "Payment terms: how often the client is paid, e.g. 30/45 means every 30 days, due 45 days later.",
        "Payment terms": "How often we bill and how long they have to pay, e.g. 30/45 = every 30 days, due 45 days later.",
        "Terms slot": "Which of up to three rate sets this is. Lets one range have weekly and monthly prices.",
        "Time of day": "When this rate applies, e.g. weekends. All day if blank.",
        "Rate for": "Whether this rate is per SMS or per minute of a call.",
        # Status and dates
        "Status": "The current state of this row. Hover the coloured label for what it means.",
        "Date": "When it happened, in the portal's time zone.", "Time": "When it arrived.",
        "Start": "When the call began.", "Since": "When this started.", "Updated": "When this was last changed.",
        "Last used": "When the last SMS or call to this range arrived.",
        "Day": "One row per day.", "Month": "One row per calendar month.",
        "Date allocated": "When the number was given to its current client.",
        "Allocated to": "The client who has this number now.",
        "Free": "Numbers not given to any client yet.", "Allocated": _G["allocated"],
        "Blocked": "Numbers whose traffic we record but don't pass on or pay for.",
        "Enabled": "Whether this is switched on. Off means it's kept but not used.",
        "Active": "Whether this is in use. Inactive items are kept but ignored.",
        # SMS
        "SMS": "Number of SMS.", "Messages": "Number of messages.", "Count": "Number of SMS.",
        "Source": "Who the SMS is from: a phone number or a sender name.",
        "Destination": "The number the SMS was sent to: one of our numbers.",
        "From": "Sender ID the supplier used: a number or a name.", "To": "The phone the message was sent to.",
        "Message": "The SMS text.", "Text": "The message text.",
        "Forward failures": "SMS the client's system refused. We keep retrying; these still need a look.",
        "Bind": "The connection the traffic used.", "Binds": "How many connections this supplier has to us.",
        "Receipt": "Whether we've passed the delivery receipt back to the supplier.",
        "Delivered": _G["delivered_pct"], "No receipt": _G["no_receipt"], "Waiting": _G["waiting"],
        "Receipt delay": _G["receipt_delay"], "Warnings": _G["warnings"], "Failed": "Messages the client reported as not delivered.",
        "Sent": "Messages sent to the client.", "Sent, 24h": "Messages sent to this client in the last 24 hours.",
        "24h": "Messages this supplier sent in the last 24 hours.",
        "Refused by us": _G["refused"], "Claims": "What the client says its route is, e.g. Direct or SIM. Unverified until you test it.",
        "Binds up": "Connections to this client that are live now, out of the total.",
        "Route plan": _G["route_plan"], "Top failure codes": _G["failure_codes"],
        "Failure code": "The client's error code for failed messages.",
        "Share of failures": "This code's share of all failed messages.",
        "Unmatched receipts": _G["unmatched"], "Priority": _G["priority"], "Share": _G["share"],
        "Max/s": _G["tps"], "Mode": "Live sends real messages. Test never reaches a phone.",
        "Key": "The API key the supplier sends with each message.",
        "Receipts to": "Where we send this supplier's delivery receipts.",
        "Rule": "What the rule stops.", "Applies to": "Whose traffic the rule covers.",
        "Blocked (30d)": "SMS this rule stopped in the last 30 days.",
        "Messages blocked": "SMS this rule stopped.",
        # Connections
        "Direction": "Whether they send SMS to us (supplier) or receive SMS from us (client).",
        "Username": "The login name for this connection (SMPP system ID).",
        "Allowed IPs": "Only these IP addresses may connect. Blank means any.",
        "Host": "Their server address.", "Port": "Their server port. Usually 2775.",
        "Checked": "When we last checked this connection.", "Last SMS": "When the last SMS came over this connection.",
        "URL": "The web address we send each SMS to.", "Method": "How we send to their web address: POST or GET.",
        "Bound": "Connected right now.", "Role": "What this login is for: sending to us, receiving from us, or outbound SMS.",
        "System type": "An optional code some SMPP servers ask for. Usually blank.",
        "IP": "The IP address allowed to connect.", "API key": "The key they send with every message.",
        "Name for the recipient": "The name their system uses for the recipient number.",
        "Name for the sender": "The name their system uses for the sender.",
        "SMPP user": "They connect to our server with a username and password.", "SMSC": "We connect to their server.",
        "Receives SMS by": "How we pass SMS on to this client: over the web (HTTP) or an SMPP connection.",
        "Numbers allocated": "Numbers this client has now.", "Statements": "Whether statements are emailed automatically.",
        # Voice
        "Calls": "Number of calls.", "Connected": "Calls that were answered.",
        "Minutes": "Billable minutes of answered calls.", "Billable min": "Minutes we bill, after the billing-block rounding.",
        "Billable minutes": "Minutes we bill, after the billing-block rounding.",
        "Duration": "How long the call was connected.", "Billable": "Seconds we bill, after rounding to the billing blocks.",
        "Caller ID": "The number the call came from (A-number).", "Number called": "Our number that was called (B-number).",
        "Hangup cause": "Why the call ended (Q.850 cause) and the final SIP answer. Hover a code for what it means.",
        "Client's answer": "The real code the client's system sent back (HTTP or SMPP status). Hover it for what it means.",
        "Our answer to supplier": "The code we sent back to the supplier when the SMS arrived. Hover it for what it means.",
        "Meaning": "What the code means, in plain English.",
        "Standard name": "The code's name in the standard it comes from.",
        "MOS": "Call audio quality, 1 (bad) to 5 (excellent). 4 and above is good.",
        "PDD": "Post-dial delay: seconds from dialling until it rang. Under 3 is good.",
        "ASR %": _G["asr"], "ACD": _G["acd"], "Min": "Minutes of answered calls.",
        "Origination IP": "Calls come to us from this address.", "Termination IP": "We send calls to this address.",
        "IP type": "Whether this address is checked against the called number (B) or the caller's number (A).",
        # Contacts and bank
        "First name": "Contact's first name.", "Surname": "Contact's last name.", "Telephone": "Phone number.",
        "Address line 1": "First line of the address.", "Address line 2": "Second line, optional.",
        "Address line 3": "Third line, optional.", "Postcode": "Postcode or ZIP.",
        "Bank name": "Name of the bank.", "Account name": "The name the bank account is in.",
        "IBAN": "International bank account number.", "SWIFT": "The bank's SWIFT/BIC code.",
        # Logins
        "Can see": "The areas of the portal this login can open.", "Two-factor": "Whether they sign in with an authenticator code too.",
        "Logins": "People who can sign in to this portal.", "Owners": "Logins that can change everything, including other logins.",
        # Pills
        "OK": "Working normally.", "Up": "Connected now.", "Down": "Should be connected but isn't.", "Not bound": "Enabled but not connected. Check with the other side.",
        "Disabled": "Switched off on purpose.", "On": "Switched on.", "Off": "Switched off.", "Check": "Needs a look.",
        "Inactive": "Paused. Kept, but not used.", "Suspended": "Nobody in this portal can sign in.",
        "Invited": "Invite sent, password not set yet.", "No owner": "Nobody can manage this portal's logins.",
        "Draft": "Made but not emailed yet.", "Not sent": "Emailing failed. Hover for why.", "Sent N": "Emailed on this date.",
        "Not created yet": "No statement for this period yet.", "Monthly email": "A statement is emailed at the start of each month (or each Monday on weekly terms).",
        "Not set up": "Nothing configured yet.", "Nothing": "None.", "No bind": "No connection to this client yet.",
        "Low balance": "Balance is under the alert level you set.", "Out of credit": "Can't send until topped up.",
        "Delivery low": "Delivered % has dropped under the alert level you set.",
        "N to check": "Warnings worth testing with real phones.", "Test, not sent": _G["test"], "Test": _G["test"],
        "connected": "The supplier's receiver is connected and collecting receipts.",
        "not connected": "The supplier's receiver isn't connected, so receipts wait.",
        "Also a client": "This company is also one of your clients.", "Also a supplier": "This company is also one of your suppliers.",
        "Received": "Arrived, not passed on yet.", "Forwarded": "Passed on to the client.",
        "Forward failed": "The client's system refused it. We retry automatically.",
        "No route": "The number has no client, so it wasn't passed on.",
        "Queued": "Waiting to be sent to a client.", "With client, waiting for receipt": _G["waiting"],
        "Undelivered": "The network said it couldn't deliver it.", "Expired": "The network gave up before it was delivered.",
        "Rejected": "The client or network refused it.", "Unknown": "No final receipt came back in time.",
        "Sending": "Sending the receipt to the supplier now.", "To send": "Receipt waiting to go to the supplier.",
        "Retrying": "Passing the receipt back failed; we're retrying.", "Not requested": "The supplier didn't ask for a receipt.",
        "Least cost": "Cheapest client first.", "Priority order": _G["priority"],
        "Best delivery rate": "Client with the best real delivered % first.", "Split by percentage": _G["share"],
        "↗": "Opens the full list.",
        # Optional SMS record columns
        "Receipt asked for": "Whether the supplier asked for a delivery receipt for this SMS.",
        "Sender number type": "SMPP type of the sender, e.g. International, or Name for a brand like MYBRAND.",
        "Recipient number type": "SMPP type of the number it was sent to. Usually International.",
        "Sender number plan": "SMPP numbering plan of the sender. Usually Phone (E.164).",
        "Recipient number plan": "SMPP numbering plan of the recipient. Usually Phone (E.164).",
        # Connection and detail panels on the account page (labels from crm.views.PANEL_TEXT)
        "What this login is for": "Whether they send us SMS, receive SMS from us, or send outbound SMS through us.",
        "Username (System ID)": "The login name used on the SMPP connection.",
        "Allowed IP addresses": "Only these addresses may connect. Blank means any.",
        "Their server address": "The IP address or host name of their SMPP server.",
        "Their web address (URL)": "Where we deliver each SMS.", "Send as": "POST (usual) or GET.",
        "Name for the message text": "The name their system uses for the SMS text.",
        "Name for the message ID": "The name their system uses for our message ID.",
        "Delivery receipt URL": "Where we send delivery receipts.",
        "Send and receive on one connection (transceiver)": "Yes: one connection both ways. No: receive only.",
        "Connection type": "One connection both ways, or separate send and receive connections.",
        "Messages in flight": "How many messages we send before waiting for replies.",
        "Sender number type (TON)": "SMPP type of the sender. Automatic unless they asked.",
        "Recipient number type (TON)": "SMPP type of the recipient number. Automatic unless they asked.",
        "IP address": "The address their calls come from.", "IP address or host": "Where we send their calls.",
        "Match calls by": "Which number on a call this address is checked against.",
        "Order": "1 is tried first, then 2 if it fails.", "Last name": "Contact's last name.",
        "SWIFT / BIC": "The bank's international code.", "Account number": "Local account number.",
        "Sort code": "UK bank branch code.", "Number prefix": "The start of this supplier's numbers.",
        "Notification URL": "Their web address for account notifications.",
        "Price per message": "What the supplier pays us per message.", "Cost per message": "What we pay the client per message.",
        "Recipient field": "The name their system uses for the recipient number. Usually \"to\".",
        "Sender field": "The name their system uses for the sender. Usually \"from\".",
        "Match by": "Whether calls from this address are matched by the number dialled (B) or the caller (A).",
        "Address": "First line of the address.", "Line 2": "Second line of the address.",
        "Line 3": "Third line of the address.", "Skype": "Skype name.", "Telegram": "Telegram username.", "Whatsapp": "WhatsApp number.",
        "Address line 1": "Building and street.",
    },
    "dashboard": {"SMS": "SMS in this period.", "Min": "Minutes of answered calls in this period.",
                  "Messages": "SMS to our numbers in this period."},
    "group_list": {"Numbers": "Numbers in this range.", "Status": "Active, or blocked (traffic recorded but not paid)."},
    "supplier_list": {"Numbers": "Numbers in this supplier's ranges.", "Status": "Active or paused."},
    "client_list": {"Status": "Active or paused."},
    "number_list": {"Status": "Free, allocated to a client, or blocked."},
    "account_detail": {"Total": "What the statement or invoice adds up to, including any VAT.",
                       "Status": "Whether it has been emailed.",
                       "Period": "The week or month it covers. Weekly or monthly comes from the account's payment terms.",
                       "Due by": "When payment is due: the end of the period plus the days in the payment terms. "
                                 "A dash means no due date (statements, or no payment terms set).",
                       "Number": "The statement or invoice number.", "Since": "When the client got this number.",
                       "Title": "Your own label for this item.", "Priority": "Lower numbers are tried first."},
    "client_statements": {"Number": "The statement number, or one of your numbers when grouping by number.",
                          "Period": "The week or month the statement covers.",
                          "Total": "Everything you earned on this line."},
    "sms_records": {"Status": _SMS_STATUS, "Status code": _SMS_STATUS_CODE},
    "sms_ticker": {"Status": _SMS_STATUS},
    "ws_messages": {"Status": _WS_STATUS, "Date": "When the supplier sent it."},
    "my_sent": {"Date": "When we accepted it from you.", "From": "The sender ID or number you sent from.",
                "To": "The phone you sent to.", "Country / network": "Where the number belongs.",
                "Status": "Where the message is now, with the codes from our answer and the delivery receipt.",
                "Text": "What you sent. Long messages show each part."},
    "my_replies": {"Date": "When the reply reached us.", "From": "The phone that replied.",
                   "To": "The sender ID or number they replied to.", "Text": "The reply."},
    "my_setup": {"Key name": "Your label for this key.", "Mode": "Live sends to phones. Test never does.",
                 "Name": "Your label for this login.", "Port": "Our SMPP port.", "Password": "Your SMPP password.",
                 "Now": "Whether you're bound to us right now.", "Country": "Where the number is.",
                 "Date": "When it happened.", "Note": "What it was for.",
                 "Amount": "Added (top-up) or taken off (adjustment)."},
    "ws_replies": {"Date": "When the client passed the reply to us.", "From": "The phone that replied.",
                   "To": "The sender ID or number the phone replied to.",
                   "Supplier": "Who we passed it to, and how (SMPP bind or HTTP Replies URL).",
                   "Client": "The client that passed it to us.",
                   "Status": "Passed on, retrying, or why it couldn't go to anyone.",
                   "Text": "The reply. Cleared after the same number of days as message text."},
    "status_codes": {"Code": "The code as it appears on records. Hover it for what it means."},
    "ws_overview": {"Status": "Whether this supplier can send now."},
    "ws_account": {"Status": "Whether this connection is live.", "Messages": "Failed messages with this code.",
                   "Bind": "The SMPP connection's name.", "Updated": "When this rate last changed.",
                   "Mode": "Live sends real messages. Test never reaches a phone."},
    "bind_status": {"When": "When it happened.", "Connection": "Which bind: its name and login or address.",
                    "Type": "SMPP login to us (they connect in), or our bind to their SMSC or a client (we connect out).",
                    "What happened": "Connected, dropped, or a login we refused.",
                    "Why": "The reason, in plain words: who closed it, a wrong password, an IP not allowed, and so on.",
                    "From IP": "The address the other side connected from (SMPP logins to us only).",
                    "Connected": "The bind came up.", "Dropped": "The bind went down.",
                    "Login refused": "We turned the login away. The reason says why.","Status": "Bound: connected now. Not bound: enabled but not connected. Disabled: off on purpose.",
                    "Title": "Your name for this connection."},
    "team": {"Status": "Active, invited (no password yet) or disabled.", "Kind": "Owner, team member or client login."},
    "platform_portals": {"Status": "Whether people in this portal can sign in.", "Name": "The portal's name.",
                         "Portal": "A separate business on this switch, with its own data and logins.",
                         "Created": "When the portal was made.",
                         "Owner set": "Whether the portal has an owner login."},
    "platform_portal": {"Status": "Whether this owner can sign in.",
                        "AI chat answers": "Answers the Ask anything chat gave in this portal that month.",
                        "AI imports": "Uploaded files whose columns AI matched that month.",
                        "AI cost": "What those AI calls cost us at Anthropic's list prices, in US dollars.",
                        "To charge": "The AI cost plus this portal's AI markup: the amount to put on its invoice."},
    "platform_lists": {
        "Code": "The currency's 3-letter ISO code.", "Currency": "The currency's name.",
        "Symbol": "Shown before amounts. A dash means only the code is shown.",
        "Terms": "The payment terms' short name, as picked on each account.",
        "Invoice": "How often accounts on these terms get an invoice or statement: weekly (Monday to Sunday) or monthly.",
        "Pay within (days)": "Days after the period ends that payment is due. Printed on the invoice as its due date.",
        "Country": "The network's country.", "Network": "The mobile network's name.",
        "MCC": "Mobile country code: 3 digits for the country, e.g. 234 for the UK.",
        "MNC": "Mobile network code: identifies the network within the country.",
        "Prefixes": "How many number prefixes belong to this network.",
        "Monthly (one invoice per calendar month)": "One invoice or statement per calendar month.",
        "Weekly (one invoice per week, Monday to Sunday)": "One invoice or statement per week, Monday to Sunday.",
    },
    "platform_email": {
        "Status": "On: emails really go out. Off: nothing is emailed yet; set it up in the server's .env file.",
        "On": "Emails are being sent through the provider below.",
        "Off": "Nothing is emailed yet. Invoices wait, invite links show on screen instead.",
        "Provider": "The email service that delivers our emails (for example Postmark or Resend).",
        "Mail server": "The provider's server address and port we hand emails to.",
        "Sent from": "The address emails come from. It must be on a domain you own and have set up with the provider.",
        "Sent (24h)": "Emails the provider accepted in the last 24 hours.",
        "Failed (24h)": "Emails the provider refused or that couldn't reach it in the last 24 hours. The reason is in the list below.",
        "Invoices waiting": "Invoices and statements not sent yet because of an error. They retry every hour.",
        "When": "When we tried to send it (server time).", "Type": "What the email was: invoice, invite, reset, alert or test.",
        "To": "Who it was sent to.", "Subject": "The email's subject line.",
        "Portal": "Which portal it was for. A dash means the platform itself (e.g. a test).",
        "Result": "Sent: the provider accepted it. Failed: it didn't go, with the reason. Email off: not sent because email isn't set up.",
        "Sent": "The provider accepted it for delivery.", "Failed": "It didn't go. The reason is next to it.",
        "Email off": "Not sent because email isn't set up on this server yet.",
    },
    "alert_settings": _ALERT_TERMS,
    "platform_alerts": {**_ALERT_TERMS, "Process": "One of the switch's background programs.",
                        "Status": "Running: checking in on time. Stopped: it has missed its check-ins.",
                        "Last report": "When the process last said it was alive.",
                        "Running": "Checking in on time.", "Stopped": "Has missed its check-ins for too long.",
                        "Portal": "Which portal the alert was about. Platform means our own processes."},
    "platform_activity": {
        "Money in": "What its customers were charged in this period.",
        "Margin": "Money in minus money out: what the portal kept.",
        "Money out": "What the portal paid out for this traffic (to its clients).",
        "SMS in": "SMS to this portal's numbers that were passed to a client. Unrouted and blocked ones aren't counted.",
        "SMS out": "Outbound SMS its customers sent that we accepted. Test and refused ones aren't counted.",
        "Customer": "A company paying this portal: a supplier sending to its numbers, or an outbound SMS customer.",
        "What they do": "Which kind of traffic they bring.",
        "Volume": "How many SMS, calls or minutes.",
        "Service": "Inbound SMS to numbers, outbound (wholesale) SMS, or voice calls.",
        "Got through": "Inbound SMS: share passed to clients. Outbound: share delivered, from real receipts. Voice: share of calls answered.",
        "Name": "The portal's name for this connection, and whose it is.",
        "Kind": "Who connects to whom, and how.",
        "State": "Up: connected now. Down: enabled but not connected. Turned off: disabled on purpose.",
        "Checked": "When the state was last updated.",
        "Up": "Connected right now.", "Down": "Enabled but not connected.", "Turned off": "Disabled on purpose.",
        "Web address": "We post SMS to a web address. There's no live connection to watch.",
        "When": "When it happened.", "Source": "Which part of the switch logged it.",
        "What happened": "The error, in the app's words.", "Warning": "Worth knowing, not necessarily broken.",
        "Alert": "What the alert said: a bind went down, came back, keeps dropping, or a test.",
        "About": "The connection the alert was about.",
        "Back up": "The connection reconnected.", "Keeps dropping": "It went down several times in an hour.",
        "Steady again": "It stopped dropping.", "Test": "A test alert someone sent.",
        "Document": "The invoice or statement and its number.", "Account": "The customer it was for.",
        "Period": "The dates it covers.", "Total": "The amount on it.",
        "Emailed": "Sent: emailed. Failed: couldn't be emailed, retried hourly. Waiting: not sent yet.",
        "Sent": "Emailed to the customer.", "Failed": "Couldn't be emailed. Retried every hour.",
        "Waiting": "Not emailed yet.",
        "Customers owing": "Outbound customers whose balance is below zero, and how much they owe in total.",
        "Unsent invoices": "Invoices and statements that failed to email.",
        "OK": "Nothing wrong here.", "Suspended": "Nobody in this portal can sign in. Traffic keeps flowing.",
    },
    "platform": {
        "SMS in": "Inbound SMS to the portal's numbers that were passed to a client in the period.",
        "SMS out": "Outbound SMS the portal's customers sent that we accepted. Test and refused ones aren't counted.",
        "Voice minutes": "Billable minutes of calls passed to the portal's clients.",
        "Money in": "What the portal charged its own customers. It's the portal's business, not money paid to you.",
        "Money out": "What the portal paid out for that traffic: to its clients.",
        "Margin": "Money in minus money out: what the portal kept.",
        "Margin %": "Margin as a share of money in.",
        "Suspended": "Nobody in this portal can sign in. Traffic keeps flowing.",
        "Check": "What is being checked on the server.", "Reading": "What the check found just now.",
        "Service": "A program that runs behind the portal.",
        "Last check-in": "When the service last said it was alive.",
        "Running since": "When the service last started. A recent time means it restarted.",
        "Portal": "A separate business on this switch.",
        "Health": "Green: fine. Amber: refused SMS, errors or no owner. Red: binds down. Grey: suspended.",
        "Logins": "People who can sign in to this portal.",
        "Binds up": "Enabled connections that are connected now.",
        "Binds down": "Enabled connections that aren't connected.",
        "Refused SMS (24 hr)": "Inbound SMS the client's system refused in the last 24 hours. We retry them.",
        "Errors (24 hr)": "Errors logged in this portal in the last 24 hours.",
        "Last SMS in": "When this portal last received an inbound SMS.",
        "When": "When it happened.", "Source": "Which part of the switch logged it.",
        "What happened": "The error, in the app's words.",
        "Running": "Checking in on time.", "Not responding": "Hasn't checked in for too long. Restart it.",
        "Never reported": "Hasn't checked in since this page was added. Normal until the next update goes live.",
        "Needs a look": "Working, but has refused SMS, errors or no owner.",
        "Look soon": "Working, but close to a limit. Have a look soon.",
        "Warning": "Worth knowing, not necessarily broken.",
        "No report": "Nothing has reported yet.",
    },
    "platform_binds": {
        "Portal": "The business this connection belongs to.", "Kind": "Who connects to whom, and how.",
        "Direction": "Which way the SMS travel on it.", "Name": "The portal's name for this connection.",
        "Connects to": "The username, or the address and port we connect to.",
        "State": "Up: connected now. Down: enabled but not connected. Turned off: disabled on purpose.",
        "Checked": "When the state was last updated.",
        "Up": "Connected right now.", "Down": "Enabled but not connected.",
        "Turned off": "Disabled on purpose. Not counted as down.",
        "Web address": "We post SMS to this web address. There's no live connection to watch.",
    },
    "platform_errors": {
        "When": "When it happened.", "Level": "Error: something failed. Warning: worth knowing.",
        "Source": "Which part of the switch logged it.", "Portal": "The business it happened in.",
        "What happened": "The error, in the app's words. Open Technical detail for what to send the developer.",
        "Error": "Something failed.", "Warning": "Worth knowing, e.g. a refused bind.",
        "Client": "The client whose system refused the SMS.",
        "Refused SMS": "How many SMS their system refused in the last 24 hours.",
        "Latest": "When the newest refused SMS arrived.",
        "Latest error": "What their system answered last time.",
        "Account": "The customer the document is for.", "Document": "The invoice or statement number.",
    },
    "voice_stats": {"Connected": "Calls that were answered.", "Calls": "Calls in this period, or with this code.",
                    "Code": "A Q.850 hang-up cause or SIP answer. Hover it for what it means.",
                    "Share": "This code's share of all calls in the period."},
    "sms_stats": {"Count": "SMS in this period.", "Code": "A real code a client's system sent back. Hover it for what it means.",
                  "Messages": "SMS that got this answer on their last delivery try.",
                  "Share": "This code's share of all delivery answers in the period."},
    "capture_new": {"Failed": "The capture couldn't run. Open it to see why.", "Started": "When the capture began.", "Length": "How long it recorded for.",
                    "Result": "The one-line answer from the capture."},
    "capture_list": {"Failed": "The capture couldn't run. Open it to see why.", "Started": "When the capture began.", "Bind": "The connection that was recorded.",
                     "Result": "The one-line answer from the capture.", "Run by": "Who started the capture."},
    "capture_detail": {
        "Failed": "The capture couldn't run. Open it to see why.", "Started": "When this connection began (UTC).",
        "Their address": "The other side's IP address and port.",
        "Our address": "Our server's IP address and port.",
        "Opened by": "Who started this connection. 'Before capture' means it was already open.",
        "Login": "The username (system ID) used to log in (bind).",
        "Login result": "What the other side answered to the login. Codes are the SMPP standard's names.",
        "Packets": "Packets on this connection in the file.",
        "Packets kept": "Packets in the file. Only this bind's connections are kept.",
        "File size": "Size of the PCAP file.", "Deleted": "When the file is deleted automatically.",
        "Downloads": "How many times the file has been downloaded.",
    },

    "assistant_inbox": {
        "Proposed": "When AI help suggested the fix.", "Fix": "Exactly what would change.",
        "Asked by": "Whose chat the fix came from.", "Expires": "After this it can't be approved.",
        "Sent": "When they pressed Send to support.", "Who": "The login that asked.",
        "About": "Their first question.", "Note": "What they added for the support team.",
        "Result": "What happened to the fix.", "Decided by": "Who approved or declined it.",
        "Last message": "When the chat last changed.", "Rating": "Whether the person said the answer helped.",
        "AI cost": "What the AI charged for this chat, in US dollars (approximate).",
    },
}

# Client logins see their own side of the money.
CLIENT_TERMS = {
    "*": {"Earned": "What you're owed for this traffic.", "Total earned": "SMS and calls together.",
          "SMS earned": "What you're owed for SMS in this period.", "Voice earned": "What you're owed for calls in this period.",
          "Client": "Your account.", "Due out": "What you're owed.",
          "Terms": "How often you're paid, e.g. 30/45 means every 30 days, paid 45 days later.",
          "Total": "Everything you earned on this line.", "Forward failures": "SMS your system refused. We keep retrying."},
}

# Filters and controls that aren't Django form fields, by their name="...".
CONTROLS = {
    "*": {
        "q": "Search by name, number or text.", "date_range": "From and to, e.g. 2026-11-01 00:00 - 2026-11-30 23:59. Or press the calendar button next to the box and pick the days.",
        "supplier": "Only show this supplier's traffic.", "client": "Only show this client's traffic.",
        "customer": "Only show this outbound supplier's messages.", "vendor": "Only show messages sent to this client.",
        "country": "Only show numbers in this country.", "group": "Only show this billing group.",
        "billing_group": "Only show this billing group.", "routing": "Only show numbers for SMS, or for calls.",
        "status": "Only show rows with this status.",
        "outcome": "Only show SMS we accepted, rejected or routed on to a Client.", "blocked": "Show blocked ranges, unblocked ranges or both.",
        "source": "The sender number or name, or the start of it.",
        "destination": "One of our numbers, or the start of it.", "number": "Our number that was called, or the start of it.",
        "caller": "The caller's number, or the start of it.", "connected": "Only answered or only unanswered calls.",
        "refused": "Show all calls or only calls we refused or could not connect.",
        "invalid": "Only calls to invalid numbers (a Supplier's test calls, answered with that country's message), or leave them out.",
        "smpp_bind": "Only SMS that came in over this SMPP connection.",
        "http_bind": "Only SMS passed on over this web (HTTP) connection.",
        "by": "How to group the rows.", "channel": "SMS, voice or both.",
        "test": "Live messages, test messages, or both.", "id": "Our message ID or the client's.",
        "per": "Rows per page.", "col": "Tick the columns to show in the table.",
        "ids": "Tick to include this row in the action below.", "all": "Tick to select every row on this page.",
        "select_all_matching": "Act on every row the filters match, not only this page.",
        "csv": "A CSV file from your computer.", "colourway": "Colour scheme for your own view of the portal.",
        "layout": "Where the menu sits: down the side, along the top, or as icons only.",
        "DELETE": "Tick to delete this rate when you save.", "remove_rule": "Tick to remove this rule when you save.",
        "globalsearch": "Find a number, billing group, supplier or client. Matches show as you type; Enter shows them all. Shortcut: Ctrl+K.",
        "code": "Only show rows with this status code. Only codes that happened in this period are listed.",
        "status_code": "Only show SMS with this status code: the Client's answer once we passed it on, otherwise what we answered the Supplier. Only codes that happened in this period are listed.",
        "supplier_code": "Only show SMS where we gave the Supplier this answer when it arrived. Only codes that happened in this period are listed.",
        "text": "Only show SMS whose text contains this.",
        "cause": "Only calls that ended with this hang-up cause.", "sip": "Only calls with this final SIP answer.",
        "family": "Only show one kind of code.",
    },
    "ws_networks": {"csv": "CSV with columns: country, network, MCC, MNC, prefixes."},
    "platform_binds": {"portal": "Only show this portal's connections.", "state": "Only show connections in this state.",
                       "kind": "Only show this kind of connection."},
    "platform_errors": {"portal": "Only show errors from this portal.",
                        "source": "Only show errors from this part of the switch."},
    "number_bulk": {"use_for": "Take back SMS, calls or both. Numbers used for both can keep one.",
                    "target_group": "The range to move them into. Future traffic uses its supplier and rates."},
    "ws_account": {"csv": "CSV with columns: country, network (optional), rate."},
}
CLIENT_CONTROLS = {"*": {"destination": "One of your numbers, or the start of it."}}

# What each fixed option in a dropdown or radio list means, by the control's name.
_BLOCKED = {"0": "Ranges that pass traffic normally.", "1": "Ranges whose traffic is recorded but not paid or passed on."}
_SOURCES = {"web": "The portal website.", "worker": "Passes inbound SMS on to clients.",
            "smpp": "Our SMPP server, where suppliers and clients bind to us.",
            "router": "Our binds out to clients for outbound SMS.", "statements": "Monthly invoice emails.",
            "bindstatus": "The every-minute check of carrier binds in Jasmin.",
            "core": "The portal's own logic.", "crm": "Customers and statements.", "sms": "Inbound SMS handling.",
            "wholesale": "Outbound SMS handling."}
OPTIONS = {
    "platform_portal": {"ai_plan": {
        "basic": "Claude Haiku 5.5: the cheapest, well under a cent a question. Good for look-ups and simple set-ups.",
        "standard": "Claude Sonnet 5.6: about 3 to 8 cents a question. Better at investigations that take several look-ups.",
        "premium": "Claude Opus 5.6: about 5 to 20 cents a question. The most thorough."}},
    "route_test_new": {"hold_seconds": {"5": "Hang up 5 seconds after they answer.", "10": "Hang up 10 seconds after they answer.",
                                        "30": "Hang up 30 seconds after they answer.", "60": "Hang up a minute after they answer."}},
    "platform_lists": {
        "cycle": {"monthly": "One invoice or statement per calendar month, sent after the month ends.",
                  "weekly": "One invoice or statement per week (Monday to Sunday), sent the following Monday."},
    },
    "platform_binds": {
        "state": {"": "Show every connection.", "down": "Only connections that should be up and aren't.",
                  "up": "Only connections that are connected.", "disabled": "Only ones turned off on purpose."},
        "kind": {"to_us": "A supplier or client connects to our port 2775.",
                 "smsc": "We connect out to a supplier's SMSC.",
                 "vendor": "We connect out to a client to send outbound SMS.",
                 "http": "We pass SMS to a client's web address."},
    },
    "platform_errors": {"source": _SOURCES},
    "*": {
        "down_after": {"1": "Alert after 1 minute down. Fastest, but a quick restart on their side may alert you.",
                       "2": "Alert after 2 minutes down.", "3": "Alert after 3 minutes down (suggested).",
                       "5": "Alert after 5 minutes down.", "10": "Alert after 10 minutes down.",
                       "15": "Alert after 15 minutes down.", "30": "Alert after 30 minutes down. Only long outages."},
        "keep_records_months": {
            "3": "Single SMS and call records are cleared once they are more than 3 full months old.",
            "6": "Cleared once they are more than 6 full months old.",
            "12": "Cleared once they are more than 12 full months old (suggested: long enough for billing disputes).",
            "24": "Cleared once they are more than 2 years old.", "36": "Cleared once they are more than 3 years old.",
            "0": "Never cleared. The portal slows down and backups grow as records pile up."},
        "routing": {"sms": "Numbers that take SMS.", "voice": "Numbers that take calls."},
        "routing_type": {"sms": "The numbers in this range only take SMS.", "voice": "They only take calls.",
                         "both": "They take SMS and calls. You can set a rate for each."},
        "blocked": _BLOCKED,
        "status": {"free": "Not given to any client yet.", "allocated": "Given to a client.",
                   "blocked": "Traffic recorded but not passed on or paid.",
                   "received": "Arrived, not passed on yet.", "forwarded": "Passed on to the client.",
                   "failed": "The client's system refused it. We retry.", "no_route": "The number has no client.",
                   "refused": _G["refused"], "queued": "Waiting to be sent to a client.",
                   "submitted": _G["waiting"], "delivered": "The network confirmed it reached the phone.",
                   "undelivered": "The network couldn't deliver it.", "expired": "The network gave up before delivering it.",
                   "rejected": "The client or network refused it.", "unknown": "No final receipt came back in time."},
        "outcome": {"accepted": "We took it from the Supplier but haven't passed it on to a Client (yet).",
                    "rejected": "We refused it (e.g. number not ours) or a block rule stopped it.",
                    "routed": "We passed it on to a Client."},
        "connected": {"1": "Calls that were answered.", "0": "Calls that weren't answered."},
        "refused": {"1": "Calls we refused or carried on without connecting to a Client."},
        "invalid": {"1": "Only calls to numbers that aren't real numbers: a Supplier's test calls.",
                    "0": "Every call except the ones to invalid numbers."},
        "test": {"0": "Real traffic only.", "1": "Test traffic only. It never reaches a phone."},
        "by": {"supplier_client": "One row per supplier and client pair.", "supplier": "One row per supplier.",
               "client": "One row per client.", "bind": "One row per connection the SMS came in on.",
               "day": "One row per day.", "group": "One row per billing group.", "month": "One row per month.",
               "country": "One row per country.", "number": "One row per number."},
        "channel": {"all": "SMS and calls.", "sms": "SMS only.", "voice": "Calls only."},
        "colourway": {"harbour": "Teal accents.", "graphite": "Dark grey with amber accents.", "paper": "Light, with blue accents.", "mist": "Dark graphite grey with pale Mist Blue buttons and highlights. Same layout as Midnight.", "midnight": "Dark navy with blue accents, and a dashboard with one strip of figures and a full-width chart."},
        "layout": {"sidebar": "Menu down the left.", "top": "Menus along the top.", "rail": "Narrow strip of icons on the left."},
        "mode": {"lcr": "Cheapest client with a rate first, then the next cheapest.",
                 "priority": "Clients in the order you set: 1 first, then 2.",
                 "quality": "Client with the best real delivered % on that country in the last 24 hours first.",
                 "split": "Spread traffic between clients by the percentages you set.",
                 "range": "Type the first number and how many follow it.", "list": "Paste numbers, one per line.",
                 "csv": "Upload a spreadsheet saved as CSV."},
        "rule_type": {"sender": "Stops SMS from one sender name or number.",
                      "prefix": "Stops SMS to numbers starting with these digits.",
                      "number": "Stops SMS to one of our numbers.",
                      "limit": "Stops SMS to a number after this many in an hour. Stops floods.",
                      "content": "Stops SMS whose text contains these words."},
        "scope": {"all": "Every SMS on the platform.", "supplier": "Only SMS from one supplier.",
                  "client": "Only SMS to one client's numbers.", "customer": "Only one outbound supplier's messages.",
                  "group": "Only numbers in one billing group."},
        "use_for": {"both": "SMS and calls, whatever each number supports.", "sms": "Only SMS are passed to the client.",
                    "voice": "Only calls are passed to the client."},
        "credit_mode": {"off": "Default. Their balance is tracked, but traffic never stops for money.",
                        "prepaid": "We refuse messages once their balance would go below 0.",
                        "limit": "We refuse messages once they would owe more than the credit limit."},
        "no_answer_retries": {"0": "Default. No second client, so no risk of a duplicate. The supplier gets an "
                                   "UNKNOWN receipt and can send again if they want.",
                              "1": "Send it once more through the next client in the plan. Fewer lost messages, "
                                   "but the phone may get it twice if the first client did send it.",
                              "2": "Up to two more clients. Best for codes that must arrive; most duplicate risk."},
        "charge_on": {"accepted": "Charge as soon as a client takes the message.",
                      "delivered": "Charge only for messages the network confirms as delivered."},
        "role": {"member": "Sees only the areas you tick.", "client": "Sees only one client account's own data.",
                 "owner": "Sees and changes everything, including logins.",
                 "supplier": "They send us SMS over this login.", "client_rx": "They receive SMS from us over this login.",
                 "wholesale": "An outbound supplier sends us messages to route to clients."},
        "slot": {"1": "The first set of rates.", "2": "A second set, e.g. for weekly payment terms.",
                 "3": "A third set."},
        "ip_type": {"B": "Check calls by the number dialled (our number).", "A": "Check calls by the caller's number."},
        "method": {"POST": "Sends the SMS in the body of the request. Suits almost everyone.",
                   "GET": "Sends the SMS in the web address. Only if they ask for it."},
        "bind_mode": {"trx": "Send and receive on one connection. Most clients want this.",
                      "tx_rx": "One connection to send and another to receive. Only if they ask."},
        "src_ton": {"": "Picks the right type for each sender.", "0": "Type not stated.", "1": "Full international number.",
                    "2": "Number in national format.", "3": "Network-specific number.", "4": "Subscriber number.",
                    "5": "A name, e.g. MYBRAND.", "6": "A short code."},
        "dst_ton": {"": "Picks the right type for each number.", "0": "Type not stated.", "1": "Full international number.",
                    "2": "Number in national format.", "3": "Network-specific number.", "4": "Subscriber number.",
                    "5": "A name.", "6": "A short code."},
        "src_npi": {"": "Picks the right plan for each sender.", "0": "Plan not stated.", "1": "Normal phone numbering (E.164).",
                    "8": "National numbering.", "9": "Private numbering."},
    },
}

# Buttons and button-style links, by their text. Shown as hover text.
from core.codes import FAMILIES as _CODE_FAMILIES  # noqa: E402
OPTIONS["status_codes"] = {"family": {k: about for k, _t, about in _CODE_FAMILIES}}
# How we refuse a supplier's traffic for numbers that aren't ours (crm.Account.send_back_*).
OPTIONS["*"]["send_back_smpp"] = {
    "0x0B": "The number isn't one we can deliver to. The usual answer; most systems then try their next route.",
    "0x45": "A general \"couldn't take this message\". Many systems try their next route on it.",
    "0x08": "Something went wrong on our side. Some systems retry us, others move on.",
    "0x14": "We're full right now. Most systems hold the message and resend it to us later.",
    "0x58": "Slow down. Systems resend to us later at a lower speed, so traffic isn't re-routed. Rarely right here.",
    "0x1F7": "503 as a number (0x000001F7). Not a standard SMPP code: systems that map SMPP answers to \"503\" read it as try elsewhere.",
    "0x503": "503 written as hex digits (0x00000503). Not a standard SMPP code: for systems that expect the digits 503.",
    "custom": "Send back any code you type in the box below, e.g. one the supplier asks for.",
}
OPTIONS["*"]["send_back_http"] = {
    "404": "Not found: this number isn't here. The usual answer.",
    "400": "Bad request: we won't take this one.",
    "503": "Unavailable right now. Many systems try their next route, some retry us later.",
}
OPTIONS["*"]["send_back_sip"] = {
    "404": "Not found: this number isn't here. Some switches stop trying on it.",
    "503": "Can't take the call. Most switches try their next route on it; the usual choice for a full stream.",
    "480": "Temporarily unavailable. Most switches try their next route.",
    "403": "Forbidden: we won't take it. Most switches stop trying.",
    "502": "Bad gateway: the next hop failed. Most switches try their next route.",
    "604": "This number doesn't exist anywhere. Switches stop trying everywhere, so use it only if asked.",
}
OPTIONS["*"]["client_kind"] = {
    "numbers": "They only get SMS and calls to the numbers we give them (their DDIs). Least-cost routing never "
               "picks them for other traffic. Most service companies are this.",
    "route": "A termination route: they take SMS or calls to any number at the prices on their rate card. "
             "Least-cost routing may pick them. They don't get numbers of their own.",
    "both": "One company that has our numbers and also takes traffic to any number. Both rules apply.",
}
OPTIONS["*"]["caller_id_format"] = {
    "": "Pass the caller ID through without changing it.",
    "digits": "Send international digits only, for example 442079460000.",
    "plus": "Put + before the country code, for example +442079460000.",
    "national": "Use the caller’s national format, for example 02079460000 in the UK.",
}
OPTIONS["*"]["number_format"] = {
    "international": "Read incoming numbers with the country code. A leading + or 00 is optional.",
    "": "Send the country code and number as digits, for example 442079460000.",
    "plus": "Add + before the country code, for example +442079460000.",
    "00": "Add 00 before the country code, for example 00442079460000.",
    "national": "Use the destination country's local dialling format, for example 02079460000 in the UK.",
}
# Number searches on records pages and Numbers (core/numsearch.py): Starts with / Contains.
_NUMBER_MATCH = {"starts": "Only numbers that begin with what you type, e.g. 44 finds UK numbers. + and 00 are ignored.",
                 "contains": "Numbers with what you type anywhere in them."}
for _match_param in ("number_match", "caller_match", "destination_match", "source_match", "q_match"):
    OPTIONS["*"][_match_param] = _NUMBER_MATCH
OPTIONS["*"]["transport"] = {
    "": "Send call setup messages over UDP, the usual setting for this switch.",
    "tcp": "Use a TCP connection for call setup when the Client requires it.",
}
OPTIONS["*"]["drop_percent"] = {
    "5": "Flag even a small fall of 5% against both the day before and the same day last week. For close watching.",
    "10": "Flag a fall of 10% or more against both comparisons.",
    "15": "Flag a fall of 15% or more against both comparisons.",
    "20": "Flag a fall of a fifth or more against both comparisons.",
    "25": "Flag a supplier or client whose last 24 hours fell by a quarter or more. Catches more, including normal dips.",
    "30": "Flag a fall of 30% or more against both the day before and the same day last week (suggested).",
    "40": "Flag a fall of 40% or more against both comparisons.",
    "50": "Flag when traffic has halved or worse.", "60": "Flag a fall of 60% or more.",
    "75": "Flag only big falls: three quarters or more gone.", "90": "Flag only when traffic has nearly stopped."}

BUTTONS = {
    "womble": {"Build a run": "Pick the busiest new ranges in a Supplier's traffic for one Client.",
               "Save settings": "Save the daily run settings.", "Add Client": "Put this Client on the daily run.",
               "Save Client": "Save this Client's rate and apps.", "Open": "See this run, its ranges and its file.",
               "Traffic insights": "What's coming in and out, top apps and the strongest destination + app pairs."},
    "womble_insights": {"Show": "Reload with this Supplier.",
                        "Back to Number allocations": "Go back to the runs, Clients and daily settings."},
    "womble_new": {"Build the draft": "Pick the numbers and save them as a draft. Nothing is allocated yet.",
                   "Cancel": "Go back without building anything."},
    "womble_run": {"Download the Client file": "The Excel to send the Client: their numbers, network, sender ID "
                                               "and content, plus the note to test them all.",
                   "Cancel run": "Throw this draft away. Its ranges become free for another run.",
                   "Load and allocate": "Add the numbers under the Supplier and allocate them to the Client now.",
                   "Mark as sent": "Note that the Client has been sent this file."},
    "route_test_new": {"Send test SMS": "Send one real SMS on this connection only and open the result.",
                       "Place test call": "Call the number now, straight to this IP, and open the result.",
                       "Open": "See this test's result step by step."},
    "route_test_detail": {"Test again": "Send another test on the same connection."},
    "route_tests": {"Open": "See this test's result step by step.",
                    "Next: check and send": "Open the test form for this connection, with the number and message filled in.",
                    "Go to Clients": "Open your Clients list, to add a connection to one of them."},
    "platform_lists": {"Add currency": "Add this currency to the list every portal picks from.",
                       "Add terms": "Add these payment terms for every portal.",
                       "Save terms": "Save the change. Invoices already made keep their due dates.",
                       "Edit": "Change these payment terms.",
                       "Import": "Read the file and add or update its networks for every portal.",
                       "Show all currencies": "List every currency on the switch."},
    "*": {
        "Save": "Save your changes.", "Cancel": "Go back without saving.", "Log out": "Sign out of the portal.",
        "Menu": "Open the menu.", "Password and two-factor": "Change your password or turn on authenticator codes.",
        "Telegram": "Link your own Telegram chat: ask AI help from your phone and get a morning briefing.",
        "Search": "Apply the filters.", "Filter": "Apply the filters.", "Show": "Apply the choices.",
        "Clear": "Remove all filters.", "Next": "Next page.", "Previous": "Previous page.", "Prev": "Previous page.",
        "Export CSV": "Download these rows as a spreadsheet (CSV).", "Export N to CSV": "Download every matching row as a spreadsheet (CSV).",
        "CSV": "Download this month as a spreadsheet (CSV).", "View / print": "Open the document to read, print or save as PDF.",
        "Print / save as PDF": "Print it, or choose Save as PDF in the print window.",
        "Email now": "Email this month's document to the account's billing email now.",
        "Columns": "Choose which columns the table shows.", "Live ticker": "Watch SMS arrive in real time.",
        "Pause": "Stop updating so you can read. Press again to resume.", "Resume": "Start updating again.",
        "Add": "Add another one.", "Add one": "Add another one.", "Remove": "Remove this.", "Delete": "Delete for good.",
        "Edit": "Change this.", "Edit account": "Change this company's details.", "Import": "Load the chosen CSV file.",
        "New supplier": "Add a company that sends traffic to your numbers.", "New client": "Add a company you pass traffic on to.",
        "New billing group": "Add a supplier range with its country and rates.", "Billing group": "Add a range from this supplier.",
        "Create a billing group": "Add a range from this supplier.", "Save billing group": "Save the range and its rates.",
        "Add another rate": "Add one more rate line.", "Add rates for other payment terms": "Set extra rates, e.g. a different rate for suppliers on weekly terms.",
        "Add numbers": "Put numbers into a billing group.", "Allocate numbers": "Give numbers to a client.",
        "Allocated numbers": "See the numbers this client has.", "Allocate a quantity": "Give a client a number of free numbers without ticking them.",
        "Allocate": "Give the numbers to the client.", "Allocate to client": "Give the ticked numbers to a client.",
        "Unallocate": "Take the ticked numbers back from their client.", "Move group": "Move the ticked numbers to another billing group.",
        "Block": "Keep recording traffic but stop passing it on or paying for it.", "Unblock": "Start passing traffic on again.",
        "SMS records": "See this account's SMS.", "Add rule": "Save this blocking rule.",
        "Add plan": "Create the route plan.", "New plan": "Create a new route plan.", "Add client": "Add this client to the plan.",
        "Messages": "See outbound messages.", "Messages sent": "See this supplier's messages.",
        "Messages carried": "See messages this client carried.", "Client quality": "See how well each client delivers.",
        "From an account": "Make an existing account an outbound supplier or client.",
        "Make outbound client": "Let this account carry outbound messages for you.",
        "Make outbound supplier": "Let this account send messages through you.",
        "Add to balance": "Add credit to the balance. A minus amount takes it off.",
        "Create an HTTP key": "Make a key so they can send messages over the web.",
        "New login": "Invite someone to sign in.", "Create and send invite": "Create the login and email them a link to set a password.",
        "Disable": "Stop this person signing in. Nothing is deleted.", "Enable": "Let this person sign in again.",
        "Resend invite": "Email the set-password link again.", "Reset two-factor": "Turn off their authenticator so they can set it up again.",
        "Change password": "Save your new password.", "Save username": "Save the short name you can sign in with instead of your email.", "Turn on two-factor": "Ask for an authenticator code at every sign-in.",
        "Turn off two-factor": "Stop asking for an authenticator code.",
        "Last N days ▾": "Pick the period the figures cover.", "Today ▾": "Pick the period the figures cover.",
        "This month ▾": "Pick the period the figures cover.", "Last month ▾": "Pick the period the figures cover.",
        "Manage portal": "Logins, owners, branding, and suspending this portal.",
        "Traffic and money": "This portal's traffic, revenue, margin, binds, errors, alerts and invoices on one page.", "New ▾": "Add a new supplier, client or range.",
        "Resend": "Try passing this SMS to the client again.", "Hide": "Hide this card.", "Show setup": "Show the setup checklist again.",
        "New portal": "Create a portal for a new business.", "Create portal": "Create the portal and invite its owner.",
        "Sign in": "Sign in with your email and password.", "Verify": "Check the code.",
        "Send reset link": "Email a link to choose a new password.", "Send link": "Email a link to choose a new password.",
        "Yes, move N": "Move them now.", "Yes, unallocate N": "Take them back from the client now.",
        "Yes, delete N": "Delete them now. Numbers with history are kept.", "Yes, block N": "Block them now.",
        "Yes, unblock N": "Unblock them now.",
        "Allocate N numbers": "Give the ticked numbers to the client at this rate.",
        "Create portal and invite owner": "Create an empty portal and email its owner a link to set a password.",
        "Send a test alert": "Send one test alert now so you can check it arrives.",
        "See bind status": "See every connection and its history.",
        "Refresh": "Check everything again now.", "Runbook": "Step-by-step fixes for when something goes wrong.",
        "A bind is down: what to do": "Open the runbook steps for a bind that's down.",
        "What to do about errors": "Open the runbook steps for errors.",
        "Copy": "Copy this command, ready to paste into Terminal.",
        "Add owner and send invite": "Add another owner login and email them a link to set a password.", "Set password": "Save your password.",
        "Start capture": "Start recording this bind's traffic now.",
        "Download PCAP": "Download the capture file. Open it in Wireshark or send it to the other side.",
        "Delete now": "Delete the file now. The written result is kept.",
        "Stop and delete": "Stop recording and throw away the file.",
        "Capture again": "Record this bind again.", "Captures": "See every bind capture.",
        "Email": "Check email sending is working, send a test, and see every email sent or failed.",
        "Send test email": "Send one email now to the address above, to check sending works.",
    },
}


def _build():
    global TERMS_F, CLIENT_TERMS_F, CONTROLS_F, CLIENT_CONTROLS_F, BUTTONS_F
    TERMS_F, CLIENT_TERMS_F = _fold(TERMS), _fold(CLIENT_TERMS)
    CONTROLS_F, CLIENT_CONTROLS_F = _fold(CONTROLS), _fold(CLIENT_CONTROLS)
    BUTTONS_F = {p: {norm_button(k).casefold(): v for k, v in d.items()} for p, d in BUTTONS.items()}



# Voice pages use the same short explanations for visible headings and hover tips.
TERMS.setdefault("ivr_list", {}).update({
    "Menu": "The name of this phone menu.",
    "Greeting": "What callers hear before choosing a key.",
    "Keys": "How many keys have an action.",
    "Changed": "When the menu was last saved.",
    "IVR": "The IVR's name. Only you see it.",
    "Language": "The language a ready-made IVR speaks. Blank for IVRs you made.",
    "Listen": "Play the greeting exactly as callers hear it.",
    "Default": "Picked for numbers unless you choose another IVR when adding or allocating them.",
    "Ready-made": "Comes with every portal. Edit or delete it like your own.",
})
TERMS.setdefault("ivr_edit", {}).update({
    "Key": "The key the caller can press.",
    "Does": "What happens when the caller presses this key.",
    "Where to / what to say": "The destination or words for the selected action.",
    "For": "Your own note about the key. Callers don't hear it.",
})
TERMS.setdefault("ivr_new", {}).update(TERMS["ivr_edit"])
TERMS.setdefault("voicemail", {}).update({
    "When": "When the caller left the message.",
    "Menu": "The phone menu that took the message.",
    "Length": "The recording length in seconds.",
    "Listen": "Play the recording here.",
})
TERMS.setdefault("voice_margins", {}).update({
    "ASR": GLOSSARY["asr"],
    "Per minute": "Margin divided by billed minutes for this route.",
    "Product": "Calls to our numbers or calls carried on to a route Client.",
    "Company": "The Supplier or Client whose calls are counted.",
    "Calls they sent us": "Calls this company sent to our switch.",
    "Margin as Supplier": "Money in less money out for calls they sent us.",
    "Calls we sent them": "Calls our switch sent to this company.",
    "Margin as Client": "Margin on calls sent to this Client.",
    "Overall": "Combined margin for this company in both directions.",
})

BUTTONS.setdefault("*", {}).update({
    "New menu": "Create a phone menu with a greeting and a choice for each key.",
    "Save menu": "Save the greeting and key actions.",
    "Back to IVRs": "Go back to the list of IVRs.",
    "Explain route": "Preview the Client and retry order without placing a call.",
    "Save Client": "Save this Client's preference for the destination.",
    "Add plan": "Add a plan for matching carried calls.",
    "Delete plan and blocks": "Remove the plan and all its Client preferences and blocks.",
    "Clear preference": "Remove this Client's preference or block.",
    # Quick date choices in a records table's Date column (core/headfilters.py).
    "Last hour": "Show only the last hour. Your other filters stay.",
    "Today": "Show only today, from midnight. Your other filters stay.",
    "Last N hours": "Show only the last 24 hours. Your other filters stay.",
    "Last N days": "Show only these last days. Your other filters stay.",
})

_build()


# SMPP number types and plans, by the code a message carries.
TON = {0: "Unknown", 1: "International", 2: "National", 3: "Network specific", 4: "Subscriber",
       5: "Name (letters)", 6: "Short code", 7: "Abbreviated"}
NPI = {0: "Unknown", 1: "Phone (E.164)", 3: "Data", 4: "Telex", 6: "Land mobile", 8: "National",
       9: "Private", 10: "ERMES", 14: "Internet (IP)", 18: "WAP client ID"}

# Why a call ended: the code FreeSWITCH reports -> (name shown, what it means).
HANGUP = {
    "NORMAL_CLEARING": ("Ended normally", "Answered, then one side hung up."),
    "USER_BUSY": ("Busy", "The person called was on another call."),
    "NO_ANSWER": ("No answer", "It rang but nobody picked up."),
    "NO_USER_RESPONSE": ("No response", "The phone didn't respond in time."),
    "CALL_REJECTED": ("Rejected", "The person called, or their network, refused the call."),
    "ORIGINATOR_CANCEL": ("Caller hung up", "The caller gave up before it was answered."),
    "UNALLOCATED_NUMBER": ("Number doesn't exist", "The number called isn't in service."),
    "NO_ROUTE_DESTINATION": ("No route", "We had nowhere to send the call."),
    "NORMAL_TEMPORARY_FAILURE": ("Temporary failure", "A network problem along the way. Usually worth retrying."),
    "NETWORK_OUT_OF_ORDER": ("Network down", "A network along the way isn't working."),
    "RECOVERY_ON_TIMER_EXPIRE": ("Timed out", "The other side stopped responding."),
    "INCOMPATIBLE_DESTINATION": ("Incompatible", "The two sides couldn't agree on how to carry the call."),
    "MEDIA_TIMEOUT": ("Audio stopped", "No audio arrived for too long, so the call was dropped."),
    "DESTINATION_OUT_OF_ORDER": ("Phone unreachable", "The phone or line called isn't reachable."),
    "SUBSCRIBER_ABSENT": ("Phone off", "The phone is switched off or out of coverage."),
    "NORMAL_UNSPECIFIED": ("Ended", "Ended without a specific reason."),
}


def ui_payload():
    """Everything static/js/guide.js needs, as one cacheable script (served at /help.js)."""
    import hashlib
    import json
    data = {"terms": TERMS_F, "clientTerms": CLIENT_TERMS_F, "controls": CONTROLS_F,
            "clientControls": CLIENT_CONTROLS_F, "options": OPTIONS, "buttons": BUTTONS_F}
    body = "window.HELP=" + json.dumps(data, separators=(",", ":"), ensure_ascii=False) + ";"
    return body, hashlib.sha1(body.encode()).hexdigest()[:10]

# Needs attention on the dashboard (core/attention.py): the button on each problem.
BUTTONS.setdefault("dashboard", {}).update({
    "Open connection": "Open the company's page, where this connection and its settings are.",
    "Open company": "Open this supplier's or client's page: its connections, rates and traffic.",
    "See them": "Open the records list showing only the failed messages.",
    "See why": "Open the outbound messages we refused, each with the reason.",
    "See all": "Open Bind status to see every connection and which ones are down.",
    "Check rates": "Open the rates behind this route (for outbound SMS, the What-if for this supplier and country).",
    "Loss is intentional": "You run this route at a loss on purpose. It stops being flagged; undo under Settings, Alerts.",
})
