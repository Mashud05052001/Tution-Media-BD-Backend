"""
End-to-end check against the real Neon database.

Walks the product's main path — guardian posts, two tutors bid, guardian
accepts one — and asserts the rules that matter, especially that a phone
number only ever reaches the accepted tutor.

It writes as it goes: accounts, posts, bids, threads, messages. Point it at a
Neon branch rather than the linked database — fixture_guard refuses the latter,
so a stray run cannot repopulate the live site with Rashed Karim.

Run:  DATABASE_URL="<branch>" DATABASE_URL_UNPOOLED="<branch>" \\
      .venv\\Scripts\\python.exe smoke_test.py
"""

from fastapi.testclient import TestClient

from app import google_auth
from app.config import get_settings
from app.main import app
from fixture_guard import refuse_on_linked_database
from app.routers import auth as auth_router

client = TestClient(app)


def sign_in(sub: str, email: str, name: str, role: str) -> dict:
    """Create or resume an account the way the app now does: through Google.

    Google's signature check is stubbed — a token they would sign cannot be
    minted here — so what this exercises is everything after it.
    """
    auth_router.verify_id_token = lambda _credential: google_auth.GoogleIdentity(
        sub=sub, email=email, email_verified=True, name=name
    )
    return client.post("/auth/google", json={"credential": "stub", "role": role}).json()

OK = "  [ok]"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def check(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(f"FAILED: {label}")
    print(f"{OK} {label}")


def main() -> None:
    refuse_on_linked_database("smoke_test.py")

    import uuid

    # Eight digits, so "019" + suffix is the 11 a Bangladeshi mobile has.
    # It was seven, which made a 10-digit number the API now rightly refuses.
    suffix = uuid.uuid4().int % 100_000_000
    tag = uuid.uuid4().hex[:8]
    guardian_phone = f"019{suffix:08d}"
    tutor_phone = f"018{suffix:08d}"

    settings = get_settings()
    restore_id = settings.google_client_id
    settings.google_client_id = restore_id or "test-client-id.apps.googleusercontent.com"
    real_verify = auth_router.verify_id_token

    print("\n-- sign in with Google --")
    g = sign_in(f"g-{tag}", f"rashed{tag}@gmail.com", "Rashed Karim", "guardian")
    ta = sign_in(f"ta-{tag}", f"arif{tag}@buet.ac.bd", "Arif Hossain", "tutor")
    tb = sign_in(f"tb-{tag}", f"tanvir{tag}@du.ac.bd", "Tanvir Ahmed", "tutor")
    check("three accounts created", all("access_token" in x for x in (g, ta, tb)))
    check("a guardian may use any address", g["role"] == "guardian")
    check("tutors came in on .ac.bd", ta["role"] == "tutor" and tb["role"] == "tutor")

    r = client.post("/auth/google", json={"credential": "stub"})
    check("password and OTP endpoints are gone",
          client.post("/auth/login", json={}).status_code == 404
          and client.post("/auth/signup", json={}).status_code == 404
          and client.post("/auth/otp/request", json={}).status_code == 404)
    check("returning users need no role", r.status_code == 200)

    print("\n-- a guardian adds the number tutors will be given --")
    prof = client.put("/profiles/guardian", headers=auth(g["access_token"]),
                      json={"phone": guardian_phone}).json()
    check("the number is saved on the profile", prof["phone"] == guardian_phone)

    print("\n-- guardian posts a two-student tuition --")
    post = client.post("/tuitions", headers=auth(g["access_token"]), json={
        "area": "Dhanmondi",
        "address": "House 42, Road 9/A - near Rapa Plaza",
        "days": ["sat", "mon", "wed"],
        "duration_hours": 1.5,
        "time_of_day": "evening",
        "budget": 5000, "contact_phone": guardian_phone,
        "gender_pref": "any",
        "note": "Needs help before half-yearly exams.",
        "students": [
            {"class_label": "Class 9", "curriculum": "bangla", "medium": "Bangla",
             "gender": "boy", "subjects": ["Physics", "Higher Math"]},
            {"class_label": "Class 6", "curriculum": "english", "medium": "English",
             "gender": "girl", "subjects": ["Mathematics", "Science"]},
        ],
    }).json()
    post_id = post["id"]
    check("post created with a code", post["code"].startswith("TB-"))
    check("two students stored", len(post["students"]) == 2)
    check("siblings keep separate curricula",
          {s["curriculum"] for s in post["students"]} == {"bangla", "english"})

    print("\n-- privacy before acceptance --")
    seen = client.get(f"/tuitions/{post_id}", headers=auth(ta["access_token"])).json()
    check("tutor sees the address", "Rapa Plaza" in seen["address"])
    check("tutor does NOT see the phone", "guardian_phone" not in seen)
    owner = client.get(f"/tuitions/{post_id}", headers=auth(g["access_token"])).json()
    check("owning guardian DOES see the phone", owner.get("guardian_phone") == guardian_phone)

    # Every account created through Google starts without a phone number, so a
    # guardian can own posts before their account has one. This whole path used
    # to 500 on them, because the response model required the phone to be a
    # string rather than letting it be absent - and the browser reported that
    # as a blocked request, not an error. The checks above cannot catch it:
    # they set a number on the account first.
    #
    # The number now comes from the post instead, which is what closes the gap:
    # the account stays empty and the hired tutor still gets something to call.
    nophone = sign_in(f"g-nophone-{suffix}", f"nophone{suffix}@example.com",
                      "No Phone Guardian", "guardian")
    np_auth = auth(nophone["access_token"])
    np_phone = f"017{suffix:08d}"
    np_post = client.post("/tuitions", headers=np_auth, json={
        "area": "Uttara", "address": "Sector 7, Road 3",
        "days": ["sat"], "duration_hours": 1.0, "time_of_day": "evening",
        "budget": 4000, "gender_pref": "any", "contact_phone": np_phone,
        "students": [{"class_label": "Class 6", "curriculum": "bangla",
                      "medium": "bangla", "gender": "boy", "subjects": ["Math"]}],
    })
    check("a guardian whose account has no phone can post", np_post.status_code == 201)
    me = client.get("/profiles/guardian", headers=np_auth).json()
    check("and posting did not quietly set one on their account", me["phone"] is None)

    mine = client.get("/tuitions/mine", headers=np_auth)
    check("they can load their own posts", mine.status_code == 200)
    check("and get them all", len(mine.json()) == 1)
    one = client.get(f"/tuitions/{np_post.json()['id']}", headers=np_auth)
    check("their own post serialises, not a 500", one.status_code == 200)
    check("and carries the number they gave on the post",
          one.json()["guardian_phone"] == np_phone)

    print("\n-- bidding --")
    b1 = client.post(f"/tuitions/{post_id}/bids", headers=auth(ta["access_token"]),
                     json={"amount": 5000, "message": "I teach Physics at HSC level."})
    check("tutor A bids", b1.status_code == 201)
    b2 = client.post(f"/tuitions/{post_id}/bids", headers=auth(tb["access_token"]),
                     json={"amount": 5500, "message": "Four years with SSC groups."})
    check("tutor B bids", b2.status_code == 201)

    again = client.post(f"/tuitions/{post_id}/bids", headers=auth(ta["access_token"]),
                        json={"amount": 4800, "message": "Revised."})
    check("re-bidding updates instead of duplicating", again.status_code == 201)
    listed = client.get(f"/tuitions/{post_id}/bids", headers=auth(g["access_token"])).json()
    check("still exactly two bids", len(listed) == 2)
    check("amount was updated", any(b["amount"] == 4800 for b in listed))

    r = client.get(f"/tuitions/{post_id}/bids", headers=auth(ta["access_token"]))
    check("a tutor cannot read the bid list", r.status_code in (403, 404))

    print("\n-- board filters --")
    board = client.get("/tuitions", params={"area": "Dhanmondi"}).json()
    check("area filter finds the post", any(p["id"] == post_id for p in board))
    board = client.get("/tuitions", params={"q": "Higher Math"}).json()
    check("subject search finds it", any(p["id"] == post_id for p in board))
    board = client.get("/tuitions", params={"curriculum": "english"}).json()
    check("curriculum matches on any student", any(p["id"] == post_id for p in board))
    board = client.get("/tuitions", params={"min_budget": 99999}).json()
    check("min_budget excludes it", all(p["id"] != post_id for p in board))

    print("\n-- saving --")
    client.post(f"/tuitions/{post_id}/save", headers=auth(tb["access_token"]))
    saved = client.get("/tuitions/saved", headers=auth(tb["access_token"])).json()
    check("save works", any(p["id"] == post_id for p in saved))
    client.delete(f"/tuitions/{post_id}/save", headers=auth(tb["access_token"]))
    saved = client.get("/tuitions/saved", headers=auth(tb["access_token"])).json()
    check("unsave works", all(p["id"] != post_id for p in saved))

    print("\n-- acceptance --")
    bid_a = next(b for b in listed if b["amount"] == 4800)
    r = client.post(f"/bids/{bid_a['id']}/accept", headers=auth(g["access_token"]))
    check("guardian accepts tutor A", r.status_code == 200)

    after = client.get(f"/tuitions/{post_id}/bids", headers=auth(g["access_token"])).json()
    statuses = {b["tutor"]["name"]: b["status"] for b in after}
    check("A is accepted", statuses["Arif Hossain"] == "accepted")
    check("B is auto-declined", statuses["Tanvir Ahmed"] == "declined")

    print("\n-- privacy after acceptance --")
    a_view = client.get(f"/tuitions/{post_id}", headers=auth(ta["access_token"])).json()
    check("accepted tutor NOW sees the phone", a_view.get("guardian_phone") == guardian_phone)

    # The number asked for on the post is the one handed over, and a post
    # cannot be made without one.
    r = client.post("/tuitions", headers=auth(g["access_token"]), json={
        "area": "Dhanmondi", "address": "No phone here",
        "students": [{"class_label": "Class 9", "curriculum": "bangla",
                      "medium": "Bangla", "gender": "boy", "subjects": ["Math"]}],
        "days": ["sat"], "duration_hours": 1.5, "time_of_day": "evening", "budget": 4000,
    })
    check("a post without a contact number is refused", r.status_code == 422)

    r = client.post("/tuitions", headers=auth(g["access_token"]), json={
        "area": "Dhanmondi", "address": "Bad number",
        "students": [{"class_label": "Class 9", "curriculum": "bangla",
                      "medium": "Bangla", "gender": "boy", "subjects": ["Math"]}],
        "days": ["sat"], "duration_hours": 1.5, "time_of_day": "evening", "budget": 4000,
        "contact_phone": "12345",
    })
    check("and so is one that is not a mobile number", r.status_code == 422)
    b_view = client.get(f"/tuitions/{post_id}", headers=auth(tb["access_token"])).json()
    check("declined tutor still cannot", "guardian_phone" not in b_view)
    anon = client.get(f"/tuitions/{post_id}").json()
    check("signed-out visitor cannot", "guardian_phone" not in anon)

    board = client.get("/tuitions").json()
    check("a filled post is off the board", all(p["id"] != post_id for p in board))

    # The page a hired tutor actually lands on. Declaring the narrower response
    # model here used to strip the number back out after the rule had allowed
    # it, so the contact line on My Bids could never appear.
    mine = client.get("/bids/mine/posts", headers=auth(ta["access_token"])).json()
    check("My Bids carries the number for the hired tutor",
          next(p for p in mine if p["id"] == post_id).get("guardian_phone") == guardian_phone)
    b_mine = client.get("/bids/mine/posts", headers=auth(tb["access_token"])).json()
    check("and withholds it from the declined one",
          "guardian_phone" not in next(p for p in b_mine if p["id"] == post_id))

    print("\n-- profiles --")
    prof = client.put("/profiles/tutor", headers=auth(ta["access_token"]), json={
        "institution": "BUET - EEE, 3rd year", "experience_years": 3,
        "rate_from": 4000, "rate_to": 8000,
        "free_days": ["sat", "sun", "mon"],
        "subjects": ["Physics", "Higher Math", "ICT"],
        "areas": ["Dhanmondi", "Mohammadpur"],
    }).json()
    check("tutor profile saved", prof["subjects"] == ["Higher Math", "ICT", "Physics"])
    check("areas saved", prof["areas"] == ["Dhanmondi", "Mohammadpur"])

    r = client.get("/profiles/tutor", headers=auth(g["access_token"]))
    check("guardian blocked from tutor profile", r.status_code == 403)

    prof = client.put("/profiles/tutor", headers=auth(ta["access_token"]), json={
        "full_name": "Arif Hossain Khan",
        "phone": tutor_phone,
        "classes": ["Class 9", "Class 10 / SSC"],
        "curricula": ["bangla", "english"],
    }).json()
    check("classes saved", prof["classes"] == ["Class 9", "Class 10 / SSC"])
    check("curricula saved", prof["curricula"] == ["bangla", "english"])
    check("name change reached the user row", prof["full_name"] == "Arif Hossain Khan")
    me = client.get("/auth/me", headers=auth(ta["access_token"])).json()
    check("/auth/me agrees", me["full_name"] == "Arif Hossain Khan")
    check("/auth/me carries created_at", bool(me.get("created_at")))

    gp = client.put("/profiles/guardian", headers=auth(g["access_token"]), json={
        "area": "Dhanmondi", "default_address": "House 42, Road 9/A",
        "email": "rashed@example.com", "preferred_language": "Either",
    }).json()
    check("guardian settings saved", gp["area"] == "Dhanmondi")
    check("guardian email saved", gp["email"] == "rashed@example.com")

    print("\n-- notifications --")
    notes = client.get("/notifications", headers=auth(g["access_token"])).json()
    check("guardian was told about the bids", len(notes) >= 2)
    # The bell links to what happened, so every row the API writes has to name
    # the post. A notification with no target is just text in a dropdown.
    check("and the notification points at the post",
          all(n["post_id"] is not None for n in notes))
    check("they start unread", any(n["read_at"] is None for n in notes))
    tutor_notes = client.get("/notifications", headers=auth(ta["access_token"])).json()
    check("accepted tutor was told", any("accepted" in n["title"] for n in tutor_notes))

    one = client.post(f"/notifications/{notes[0]['id']}/read",
                      headers=auth(g["access_token"])).json()
    check("one can be marked read", one["read_at"] is not None)

    client.post("/notifications/read", headers=auth(g["access_token"]))
    notes = client.get("/notifications", headers=auth(g["access_token"])).json()
    check("mark-all leaves nothing unread", all(n["read_at"] for n in notes))

    r = client.post(f"/notifications/{notes[0]['id']}/read",
                    headers=auth(ta["access_token"]))
    check("a stranger cannot read someone else's notification", r.status_code == 404)

    unread = client.get("/notifications", params={"unread_only": True},
                        headers=auth(g["access_token"])).json()
    check("unread_only filters", unread == [])

    check("a decision carries its kind", any(n["kind"] == "bid_accepted" for n in tutor_notes))

    print()
    print("-- messaging --")
    # Accepting opened a thread for the pair, so neither of them has to find
    # the other first.
    threads = client.get("/chat/threads", headers=auth(ta["access_token"])).json()
    check("accepting opened a thread", len(threads) == 1)
    thread_id = threads[0]["id"]
    check("the thread knows it is a hire", threads[0]["hired"] is True)
    check("and reveals the guardian's number", threads[0]["other"]["phone"] == guardian_phone)

    # Idempotent: asking again lands in the same thread rather than making one.
    again = client.post("/chat/threads", headers=auth(ta["access_token"]),
                        json={"post_id": post_id}).json()
    check("re-opening finds the same thread", again["id"] == thread_id)

    r = client.post("/chat/threads", headers=auth(tb["access_token"]),
                    json={"post_id": post_id})
    check("a declined tutor cannot start a thread", r.status_code == 403)

    # Shortlisting is what opens a conversation (e870ada), from either side.
    # This tutor was declined, so the guardian is refused too — the rule used
    # to let a guardian message anyone who bid, and this check still asserted
    # that after the rule changed.
    r = client.post("/chat/threads", headers=auth(g["access_token"]),
                    json={"post_id": post_id, "tutor_id": tb["user_id"]})
    check("nor may the guardian, without a shortlist", r.status_code == 403)

    sent = client.post(f"/chat/threads/{thread_id}/messages",
                       headers=auth(g["access_token"]),
                       json={"body": "Can you start on Saturday?"})
    check("guardian sends a message", sent.status_code == 201)

    unread = client.get("/chat/unread", headers=auth(ta["access_token"])).json()
    check("the tutor has one unread", unread["unread"] == 1)

    tutor_notes = client.get("/notifications", headers=auth(ta["access_token"])).json()
    msg_note = next((n for n in tutor_notes if n["kind"] == "message"), None)
    check("a message notification was written", msg_note is not None)
    check("and it points at the thread", msg_note["thread_id"] == thread_id)

    body = client.get(f"/chat/threads/{thread_id}/messages",
                      headers=auth(ta["access_token"])).json()
    check("the tutor reads it", len(body) == 1 and "Saturday" in body[0]["body"])
    unread = client.get("/chat/unread", headers=auth(ta["access_token"])).json()
    check("reading the thread clears the unread count", unread["unread"] == 0)

    client.post(f"/chat/threads/{thread_id}/messages",
                headers=auth(ta["access_token"]), json={"body": "Yes, Saturday works."})
    gthreads = client.get("/chat/threads", headers=auth(g["access_token"])).json()
    mine = next(t for t in gthreads if t["id"] == thread_id)
    check("the guardian's list shows the reply", mine["last_message"] == "Yes, Saturday works.")
    check("and counts it unread", mine["unread"] == 1)

    r = client.get(f"/chat/threads/{thread_id}/messages", headers=auth(tb["access_token"]))
    check("an outsider cannot read a thread", r.status_code == 404)

    print()
    print("-- updates --")
    tu = client.get("/updates", headers=auth(ta["access_token"])).json()
    check("the hired tutor has one engagement", len(tu["engagements"]) == 1)
    eng = tu["engagements"][0]
    check("it names the guardian", eng["other"]["name"] == "Rashed Karim")
    check("with their number", eng["other"]["phone"] == guardian_phone)
    check("and the thread to reach them", eng["thread_id"] == thread_id)
    check("it records when it was decided", eng["decided_at"] is not None)

    gu = client.get("/updates", headers=auth(g["access_token"])).json()
    check("the guardian sees the same arrangement", len(gu["engagements"]) == 1)
    check("from the other side", gu["engagements"][0]["other"]["phone"] == tutor_phone)

    bu = client.get("/updates", headers=auth(tb["access_token"])).json()
    check("the declined tutor has none", bu["engagements"] == [])

    auth_router.verify_id_token = real_verify
    settings.google_client_id = restore_id

    print("\nAll checks passed.\n")


if __name__ == "__main__":
    main()
