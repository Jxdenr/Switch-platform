"""Fake staff and a month of fake correspondence for a TEST portal, so the AI can be tried on the
questions a boss asks ("what's going on with Kestrel's invoice?", "who's handling the Nigeria rate rise?").

Everything is invented. Company names match core/demo_volume.py, so a portal filled with
`demo_data --volume` links each thread to its account; without them the threads still load, unlinked.
Addresses use example.com / .example domains, which can never reach a real inbox.
"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from core.models import Profile
from crm.models import Account

from .models import Correspondence, StaffMember

OUR_DOMAIN = "ourco.example"

# key: (name, job title, department, reports to (key) or None, sections for their login)
STAFF = {
    "sarah": ("Sarah Okafor", "Head of SMS", "sms", None, ["customers", "numbers", "sms", "wholesale", "money"]),
    "daniel": ("Daniel Reyes", "Voice and Routing Manager", "voice", None, ["customers", "voice", "wholesale"]),
    "priya": ("Priya Nair", "Finance Manager", "finance", None, ["customers", "money"]),
    "tom": ("Tom Whitlock", "NOC Lead", "noc", "daniel", ["customers", "sms", "voice", "wholesale"]),
    "leah": ("Leah Moretti", "Account Manager", "sales", "sarah", ["customers", "sms", "wholesale"]),
}

# Accounts each person manages (Account manager field), by title.
MANAGES = {
    "sarah": ["Tamarind Telecom", "Halcyon Mobile", "Marlowe Routes", "Kinetica SMS", "Verdant Link", "Orbis OTP"],
    "daniel": ["Aldwych Premium", "Corvus Wholesale", "Fennick Routes", "Meridian Direct", "Brightwave Telecom"],
    "leah": ["Kestrel Messaging", "Vantor SMS", "Cobalt Verify", "Lantern Apps", "Sablewire"],
}

# Outside people: key -> (name, address, company)
OUTSIDE = {
    "tamarind": ("Chidi Eze", "rates@tamarind-telecom.example", "Tamarind Telecom"),
    "kestrel": ("Mark Holloway", "accounts@kestrel-messaging.example", "Kestrel Messaging"),
    "orbis": ("Anja Kowalski", "noc@orbis-otp.example", "Orbis OTP"),
    "harbourline": ("Ravi Menon", "+44 7700 900461", "Harbourline Mobile"),
    "aldwych": ("Grace Lindqvist", "+44 7700 900472", "Aldwych Premium"),
    "vantor": ("Felix Brandt", "billing@vantor-sms.example", "Vantor SMS"),
    "halcyon": ("Owen Pryce", "noc@halcyon-mobile.example", "Halcyon Mobile"),
    "sablewire": ("Maya Santos", "carrier@sablewire.example", "Sablewire"),
}

# Each thread: channel, mailbox, thread name, company it's about (account title or prospect),
# then messages: (days ago, hour, who, to, text). who = a STAFF or OUTSIDE key.
THREADS = [
    ("email", "rates@", "Rate notice: Nigeria MTN increase from 5 January", "Tamarind Telecom", [
        (12, 9, "tamarind", "rates@",
         "Dear partner,\n\nPlease note our rate for Nigeria MTN (621 30) changes from GBP 0.0420 to GBP 0.0470 per "
         "SMS, effective 5 January 00:00 UTC. All other destinations unchanged. Updated deck attached.\n\n"
         "Regards,\nChidi Eze\nCarrier Relations, Tamarind Telecom"),
        (11, 14, "sarah", "rates@tamarind-telecom.example",
         "Hi Chidi,\n\nThanks. That's a 12% rise on our biggest Nigeria range. Can you hold 0.0440 if we commit to "
         "2M a month through Q1?\n\nSarah"),
        (6, 10, "tamarind", "sarah@" + OUR_DOMAIN,
         "Hi Sarah,\n\nBest we can do is 0.0455 with 2M/month committed, reviewed end of March. Let me know by "
         "the 2nd so I can update the deck.\n\nChidi"),
    ]),
    ("teams", "#sms-team", "Tamarind Nigeria rise", "Tamarind Telecom", [
        (6, 11, "sarah", "#sms-team",
         "Tamarind offering 0.0455 for Nigeria MTN if we commit 2M/month. We do about 1.6M now. Daniel, can we pass "
         "the rise on to Orbis and Cobalt?"),
        (6, 12, "daniel", "#sms-team",
         "Cobalt yes, they're on 7 days notice. Orbis is fixed until 31 Jan, so we'd eat it on their traffic for "
         "about 4 weeks. Roughly GBP 1,900 of margin by my maths."),
        (5, 9, "sarah", "#sms-team",
         "OK. Committing to 2M is a stretch without a new customer. Need a decision from the top before the 2nd."),
    ]),
    ("email", "billing@", "Invoice INV-2026-11-0148 overdue", "Kestrel Messaging", [
        (21, 9, "priya", "accounts@kestrel-messaging.example",
         "Hello Mark,\n\nInvoice INV-2026-11-0148 for GBP 38,420.55 was due on 30 November and is still open. "
         "Could you confirm a payment date?\n\nKind regards,\nPriya Nair\nFinance"),
        (19, 16, "kestrel", "billing@",
         "Hi Priya, apologies, it's in this Friday's payment run. Mark"),
        (8, 10, "priya", "accounts@kestrel-messaging.example",
         "Hello Mark,\n\nWe still haven't received the GBP 38,420.55. It is now 13 days past the date you gave. "
         "Please send remittance today or we will need to review your credit limit.\n\nPriya"),
    ]),
    ("teams", "#finance", "Kestrel not paid", "Kestrel Messaging", [
        (4, 15, "priya", "#finance",
         "Kestrel still haven't paid the November invoice, 21 days overdue now, and they've used 91% of their "
         "credit limit with December traffic. Leah, do you know what's going on there?"),
        (4, 16, "leah", "#finance",
         "Mark told me on the phone they're waiting on a big client to pay them. I don't want to cap them, they're "
         "our biggest UK customer. Can we give them to the 31st?"),
        (3, 9, "priya", "#finance",
         "Not my call. If we cap them we lose about GBP 1,200 a day of margin, if they default we lose 38k plus "
         "December. Flagging up."),
    ]),
    ("email", "noc@", "Kenya delivery dropped since Tuesday", "Orbis OTP", [
        (9, 8, "orbis", "noc@",
         "Hi NOC,\n\nOur delivery rate to Kenya Safaricom fell from 94% to about 70% since Tuesday morning. Many "
         "messages show no receipt at all. Please check your route.\n\nAnja Kowalski\nOrbis OTP NOC"),
        (9, 10, "tom", "noc@orbis-otp.example",
         "Hi Anja,\n\nConfirmed: the Client we use for Kenya (Corvus Wholesale) is returning receipts for only 71% "
         "of messages. We've moved Kenya to Brightwave Telecom as of 09:50 UTC. Delivery should recover within "
         "the hour.\n\nTom Whitlock\nNOC"),
        (8, 9, "orbis", "noc@", "Thanks Tom, back above 93% now."),
    ]),
    ("teams", "#routing", "Fennick receipts look too fast", "Fennick Routes", [
        (15, 13, "tom", "#routing",
         "Fennick Routes receipts are coming back in 0.2 to 0.6 seconds on every destination, even Saudi and UAE. "
         "Real handsets don't answer that fast. Smells like fake DLRs."),
        (15, 14, "daniel", "#routing",
         "Agreed. Cut their share to 10% on GB, DE and FR from today. I'll ask Saltmarsh for a quote to replace "
         "them. Don't tell Fennick yet."),
        (2, 11, "tom", "#routing",
         "Ran 20 test SMS to our own handsets via Fennick: 6 never arrived but all 20 got DELIVRD. That settles it."),
    ]),
    ("whatsapp", "Sales WhatsApp Business", "Harbourline Mobile", "Harbourline Mobile", [
        (10, 18, "harbourline", "Leah",
         "Hi Leah, good meeting you at the Dubai event. We have about 2M OTP SMS a month to India. Can you do "
         "0.0035 GBP?"),
        (10, 19, "leah", "Ravi",
         "Hi Ravi, great to hear from you. Our India floor is 0.0041 right now but I'll see what I can do for 2M."),
        (7, 12, "harbourline", "Leah",
         "Our current provider is at 0.0037. If you can match that we can start a test next week."),
        (7, 13, "leah", "Ravi", "Understood, I'll come back to you by Friday."),
    ]),
    ("teams", "#sales", "Harbourline pricing", "Harbourline Mobile", [
        (7, 14, "leah", "#sales",
         "Harbourline Mobile wants 2M/month India at 0.0037. Our cost on Corvus is 0.0031 but Corvus delivery is "
         "shaky. On Brightwave it's 0.0039, so we'd lose money. Sarah, worth it to get them in the door?"),
        (7, 15, "sarah", "#sales",
         "2M would also get us to the Tamarind commitment if some of it is Nigeria later. But below cost needs the "
         "boss. Write it up."),
    ]),
    ("whatsapp", "Routing WhatsApp Business", "Aldwych Premium (Grace)", "Aldwych Premium", [
        (13, 11, "daniel", "Grace",
         "Hi Grace, we're running Nigeria and Indonesia through you at a loss to keep quality up. Any room on "
         "price?"),
        (12, 9, "aldwych", "Daniel",
         "Hi Daniel, I can do 5% off NG and ID if you send at least 500k a month combined. Currently you're at "
         "about 310k."),
        (12, 10, "daniel", "Grace", "Thanks, let me look at what we can move over."),
    ]),
    ("email", "billing@", "Dispute: November statement volumes", "Vantor SMS", [
        (17, 11, "vantor", "billing@",
         "Hello,\n\nOur records show 1,211,904 SMS sent to you in November, your statement says 1,262,330. "
         "Please explain the difference of 50,426 before we pay.\n\nFelix Brandt\nBilling, Vantor SMS"),
        (16, 15, "priya", "billing@vantor-sms.example",
         "Hello Felix,\n\nWe ran a bill check against your CDRs. The difference is long messages: we bill each "
         "part (as in our agreement, clause 4.2) and your file counts each message once. 48,977 of your messages "
         "had 2 parts, 1,449 had 3. Detail attached.\n\nPriya Nair"),
        (14, 10, "vantor", "billing@", "Thanks Priya, understood. Payment will follow this week."),
    ]),
    ("teams", "#sms-team", "Verdant Link margin", "Verdant Link", [
        (20, 10, "leah", "#sms-team",
         "Margins page shows Verdant Link losing about 8% on every SMS we pass them. Is that a mistake?"),
        (20, 11, "sarah", "#sms-team",
         "No, on purpose until their renewal in February. They brought us Kestrel. Don't change it."),
    ]),
    ("email", "noc@", "RFO: bind outage Saturday 02:10 to 02:55 UTC", "Halcyon Mobile", [
        (16, 8, "halcyon", "noc@",
         "Reason for outage: a firewall change on our side blocked port 2775 between 02:10 and 02:55 UTC on "
         "Saturday. Rolled back at 02:55. Apologies.\n\nOwen Pryce, NOC, Halcyon Mobile"),
        (16, 9, "tom", "#noc",
         "Halcyon RFO in. 45 minutes down, about 3,800 SMS to our UK numbers queued on their side and delivered "
         "after 02:55. No loss on our side."),
    ]),
    ("email", "sales@", "Adding Vietnam numbers", "Sablewire", [
        (5, 13, "sablewire", "sales@",
         "Hi team, we can offer Vietnam Viettel ranges from January, about 300k SMS a month expected. Interested? "
         "Maya Santos, Sablewire"),
        (5, 16, "leah", "carrier@sablewire.example",
         "Hi Maya, yes please send the ranges and the revenue share. I'll check which Client can take Vietnam. Leah"),
    ]),
]


def _address(key):
    if key in STAFF:
        return f"{key}@{OUR_DOMAIN}"
    return OUTSIDE[key][1]


@transaction.atomic
def fill(tenant, now=None):
    """(Re)create the fake staff and correspondence in the current portal. Safe to run again:
    old fake messages are replaced with fresh ones dated relative to now."""
    now = now or timezone.now()
    User = get_user_model()
    people = {}
    for key, (name, title, dept, _, sections) in STAFF.items():
        email = f"{key}@{OUR_DOMAIN}"
        person, _ = StaffMember.objects.update_or_create(email=email, defaults={
            "name": name, "job_title": title, "department": dept, "is_demo": True})
        if person.login_id is None:
            username = f"demo-{key}-{tenant.pk}"
            user = User.objects.filter(username=username).first()
            if user is None:
                user = User.objects.create_user(username, email)
                user.set_unusable_password()  # fake person: nobody can sign in as them
                user.first_name, user.last_name = name.split(" ", 1)
                user.save()
            Profile.objects.filter(user=user).update(tenant=tenant, role=Profile.ROLE_MEMBER,
                                                     sections=sections, can_edit=False)
            person.login = user
            person.save(update_fields=["login"])
        people[key] = person
    for key, (_, _, _, boss, _) in STAFF.items():
        StaffMember.objects.filter(pk=people[key].pk).update(reports_to=people[boss] if boss else None)
    for key, titles in MANAGES.items():
        Account.objects.filter(title__in=titles).update(account_manager=people[key].login)

    accounts = {a.title: a for a in Account.objects.all()}
    Correspondence.objects.filter(is_demo=True).delete()
    rows = []
    for channel, mailbox, thread, company, messages in THREADS:
        for days, hour, who, to, text in messages:
            staff = people.get(who)
            if staff:
                name = staff.name
                direction = Correspondence.INTERNAL if to.startswith("#") else Correspondence.OUT
            else:
                name, direction = OUTSIDE[who][0], Correspondence.IN
            # A note posted in a Teams channel shows that channel as its mailbox.
            box = to if channel == "teams" or (staff and to.startswith("#")) else mailbox
            rows.append(Correspondence(
                channel=Correspondence.TEAMS if box.startswith("#") else channel, mailbox=box, thread=thread,
                direction=direction, sender_name=name, sender_address=_address(who), recipients=to,
                staff=staff, account=accounts.get(company), company=company, body=text, is_demo=True,
                sent_at=(now - timedelta(days=days)).replace(hour=hour, minute=(len(text) * 7) % 60, second=0,
                                                             microsecond=0)))
    Correspondence.objects.bulk_create(rows)
    return len(people), len(rows)
