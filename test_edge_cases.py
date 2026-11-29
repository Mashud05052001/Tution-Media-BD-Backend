"""Edge cases the smoke test walks past, against a real database.

The smoke test follows the happy path. This covers the corners where bugs
were found and fixed — a shortlisted bid that lost its shortlist when edited,
a withdrawal that dodged the rebid fee, a post with a subject listed twice —
and the features that arrived after the smoke test was written: night as a
time of day, gender-restricted posts, paid rebids and ratings.

Like the others it writes, so it refuses to run against the linked database.

Run:  DATABASE_URL="<branch>" DATABASE_URL_UNPOOLED="<branch>" \\
      .venv\\Scripts\\python.exe test_edge_cases.py
"""

import uuid

from fastapi.testclient import TestClient

from app import google_auth
from app.config import get_settings
from app.main import app
from app.routers import auth as auth_router
from fixture_guard import refuse_on_linked_database

client = TestClient(app)
OK = "  [ok]"


def sign_in(sub: str, email: str, name: str, role: str) -> dict:
    auth_router.verify_id_token = lambda _credential: google_auth.GoogleIdentity(
        sub=sub, email=email, email_verified=True, name=name
    )
    return client.post("/auth/google", json={"credential": "stub", "role": role}).json()


def auth(account: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {account['access_token']}"}


def check(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(f"FAILED: {label}")
    print(f"{OK} {label}")


def a_post(guardian: dict, phone: str, **overrides) -> dict:
    body = {
        "area": "Zindabazar",
        "address": "House 12, Road 3",
        "days": ["sat", "mon"],
        "duration_hours": 1.5,
        "time_of_day": "evening",
        "budget": 5000,
        "contact_phone": phone,
        "gender_pref": "any",
        "students": [
            {"class_label": "Class 9", "curriculum": "bangla", "medium": "Bangla",
             "gender": "boy", "subjects": ["Physics"]},
        ],
    }
    body.update(overrides)
    return client.post("/tuitions", headers=auth(guardian), json=body)


def bid(tutor: dict, post_id: int, amount: int):
    return client.post(f"/tuitions/{post_id}/bids", headers=auth(tutor),
                       json={"amount": amount, "message": "Hello"})


def main() -> None:
    refuse_on_linked_database("test_edge_cases.py")

    settings = get_settings()
    settings.google_client_id = settings.google_client_id or "test.apps.googleusercontent.com"

    tag = uuid.uuid4().hex[:8]
    phone = f"017{uuid.uuid4().int % 100_000_000:08d}"
    g = sign_in(f"g-{tag}", f"g{tag}@gmail.com", "Edge Guardian", "guardian")
    t1 = sign_in(f"t1-{tag}", f"a{tag}@sust.ac.bd", "Edge Tutor One", "tutor")
    t2 = sign_in(f"t2-{tag}", f"b{tag}@sust.ac.bd", "Edge Tutor Two", "tutor")
    tf = sign_in(f"tf-{tag}", f"f{tag}@sust.ac.bd", "Edge Tutor Female", "tutor")
    client.put("/profiles/tutor", headers=auth(t1), json={"gender": "male"})
    client.put("/profiles/tutor", headers=auth(t2), json={"gender": "male"})
    client.put("/profiles/tutor", headers=auth(tf), json={"gender": "female"})

    print("\n-- posting --")
    r = a_post(g, phone, students=[{
        "class_label": "Class 9", "curriculum": "bangla", "medium": "Bangla",
        "gender": "boy", "subjects": ["Physics", "physics", " Physics "],
    }])
    check("a subject listed three ways posts instead of a 500", r.status_code == 201)
    check("and is stored once", r.json()["students"][0]["subjects"] == ["Physics"])

    r = a_post(g, phone, area="   ")
    check("a blank area is refused", r.status_code == 422)
    r = a_post(g, phone, note="x" * 501)
    check("an over-long note is refused", r.status_code == 422)

    night = a_post(g, phone, time_of_day="night", area=f"Nightarea{tag}").json()
    check("night is a time of day", night["time_of_day"] == "night")
    board = client.get("/tuitions", params={"time_of_day": "night", "q": f"Nightarea{tag}"},
                       headers=auth(t1)).json()
    check("the board filters by night, and search finds the area by name",
          [p["id"] for p in board] == [night["id"]])

    print("\n-- profile input --")
    r = client.put("/profiles/guardian", headers=auth(g), json={"phone": "123"})
    check("a three-digit phone is refused", r.status_code == 422)
    r = client.put("/profiles/guardian", headers=auth(g),
                   json={"phone": "+880 1712 345678 99999"})
    check("an over-long phone is refused rather than a 500", r.status_code == 422)
    r = client.put("/profiles/guardian", headers=auth(g), json={"phone": phone})
    check("a real one is saved", r.status_code == 200 and r.json()["phone"] == phone)
    r = client.put("/profiles/tutor", headers=auth(t1), json={"rate_from": 7000, "rate_to": 4000})
    check("a rate range upside down is refused", r.status_code == 422)

    print("\n-- gender-restricted posts --")
    female_only = a_post(g, phone, gender_pref="female").json()
    seen_by_male = client.get("/tuitions", params={"limit": 100}, headers=auth(t1)).json()
    check("a male tutor does not see a female-only post",
          female_only["id"] not in [p["id"] for p in seen_by_male])
    check("and cannot bid on it", bid(t1, female_only["id"], 5000).status_code == 403)
    check("a female tutor can", bid(tf, female_only["id"], 5000).status_code == 201)

    print("\n-- editing a shortlisted bid --")
    post = a_post(g, phone).json()
    first = bid(t1, post["id"], 5000).json()
    client.post(f"/bids/{first['id']}/shortlist", headers=auth(g))
    edited = bid(t1, post["id"], 4500).json()
    check("the shortlist survives a price change", edited["status"] == "shortlisted")
    notes = client.get("/notifications", headers=auth(g)).json()
    check("and the guardian is told the new price",
          any("changed their bid to ৳4,500" in n["title"] for n in notes))
    thread = client.post("/chat/threads", headers=auth(t1), json={"post_id": post["id"]})
    check("so the chat stays open to the tutor", thread.status_code == 201)

    print("\n-- withdrawing --")
    mine = client.get(f"/tuitions/{post['id']}", headers=auth(g)).json()
    check("a shortlist puts the post under review", mine["status"] == "reviewing")
    r = client.delete(f"/bids/{first['id']}", headers=auth(t1))
    check("a shortlisted bid can be withdrawn", r.status_code == 204)
    mine = client.get(f"/tuitions/{post['id']}", headers=auth(g)).json()
    check("and with nobody left shortlisted the post is open again", mine["status"] == "open")

    second = bid(t2, post["id"], 5200).json()
    client.post(f"/bids/{second['id']}/decline", headers=auth(g))
    r = client.delete(f"/bids/{second['id']}", headers=auth(t2))
    check("a declined bid cannot be withdrawn", r.status_code == 409)
    check("so bidding again still needs the unlock",
          bid(t2, post["id"], 5100).status_code == 402)
    client.post(f"/tuitions/{post['id']}/rebid-unlock", headers=auth(t2))
    again = bid(t2, post["id"], 5100).json()
    check("after the unlock the bid is back in the running", again["status"] == "pending")
    check("and costs one attempt", again["attempts"] == 2)
    check("the unlock is spent", bid(t2, post["id"], 5000).json()["status"] == "pending")

    print("\n-- rating --")
    r = client.put(f"/tuitions/{post['id']}/review", headers=auth(g), json={"rating": 5})
    check("no rating before anyone is hired", r.status_code == 409)
    client.post(f"/bids/{second['id']}/accept", headers=auth(g))
    r = client.put(f"/tuitions/{post['id']}/review", headers=auth(g),
                   json={"rating": 4, "comment": "Punctual"})
    check("the hired tutor can be rated", r.status_code == 200 and r.json()["rating"] == 4)
    client.put(f"/tuitions/{post['id']}/review", headers=auth(g), json={"rating": 5})
    profile = client.get("/profiles/tutor", headers=auth(t2)).json()
    check("an edit replaces the rating rather than adding one",
          profile["review_count"] == 1 and float(profile["rating"]) == 5.0)
    r = client.put(f"/tuitions/{post['id']}/review", headers=auth(g), json={"rating": 6})
    check("six stars is refused", r.status_code == 422)
    rated = [n for n in client.get("/notifications", headers=auth(t2)).json()
             if n["title"].startswith("You were rated")]
    check("the tutor is told once, with a kind the bell can route",
          len(rated) == 1 and rated[0]["kind"] == "review" and rated[0]["post_id"] == post["id"])

    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
