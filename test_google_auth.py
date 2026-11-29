"""Google sign-in, against the real database.

Google's own token verification is stubbed out — we cannot mint a token Google
would sign — so what is exercised here is everything we decide *after* the
signature checks out: which accounts get created, whose role is honoured, and
the rule that a tutor must hold a Bangladeshi academic address.

Run:  .venv\\Scripts\\python.exe test_google_auth.py
"""

import uuid

from fastapi.testclient import TestClient

from app import google_auth
from app.config import get_settings
from app.main import app
from fixture_guard import refuse_on_linked_database
from app.routers import auth as auth_router

client = TestClient(app)

OK = "  [ok]"


def check(label: str, condition: bool) -> None:
    if not condition:
        raise AssertionError(f"FAILED: {label}")
    print(f"{OK} {label}")


def stub_google(sub: str, email: str, name: str = "Test User", verified: bool = True):
    """Stand in for Google, returning the identity we want to test against."""

    def fake(_credential: str) -> google_auth.GoogleIdentity:
        return google_auth.GoogleIdentity(
            sub=sub, email=email, email_verified=verified, name=name
        )

    auth_router.verify_id_token = fake  # type: ignore[assignment]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def main() -> None:
    refuse_on_linked_database("test_google_auth.py")

    settings = get_settings()
    # The endpoint refuses outright when no client id is configured, which is
    # the case on a fresh checkout; set one so the rest of the path runs.
    restore_id = settings.google_client_id
    settings.google_client_id = restore_id or "test-client-id.apps.googleusercontent.com"
    real_verify = auth_router.verify_id_token

    tag = uuid.uuid4().hex[:8]

    try:
        print("\n-- the domain rule itself --")
        cases = {
            "student@buet.ac.bd": True,
            "student@cse.du.ac.bd": True,
            "student@nsu.edu.bd": False,
            "someone@gmail.com": False,
            # the domain must *end* with the suffix, not merely contain it
            "attacker@buet.ac.bd.evil.com": False,
            # and the dot matters, so a lookalike domain does not qualify
            "attacker@notac.bd": False,
            "attacker@ac.bd": False,
            "not-an-email": False,
        }
        for email, expected in cases.items():
            check(
                f"{email} -> {'accepted' if expected else 'rejected'}",
                google_auth.is_institutional_email(email) is expected,
            )

        print("\n-- a tutor needs an academic address --")
        stub_google(f"sub-tutor-bad-{tag}", f"someone{tag}@gmail.com")
        r = client.post("/auth/google", json={"credential": "x", "role": "tutor"})
        check("gmail tutor is refused", r.status_code == 403)
        check("the message names the rule", ".ac.bd" in r.json()["detail"])
        check(
            "no account was created",
            client.post("/auth/google", json={"credential": "x"}).status_code == 404,
        )

        print("\n-- the same address is fine for a guardian --")
        stub_google(f"sub-guardian-{tag}", f"parent{tag}@gmail.com", name="Rashed Karim")
        r = client.post("/auth/google", json={"credential": "x", "role": "guardian"})
        check("guardian signs up with gmail", r.status_code == 200)
        guardian = r.json()
        check("role is guardian", guardian["role"] == "guardian")

        print("\n-- a tutor with a university address --")
        stub_google(f"sub-tutor-{tag}", f"student{tag}@buet.ac.bd", name="Tanvir Ahmed")
        r = client.post("/auth/google", json={"credential": "x", "role": "tutor"})
        check("tutor signs up with .ac.bd", r.status_code == 200)
        tutor = r.json()
        check("role is tutor", tutor["role"] == "tutor")

        me = client.get("/auth/me", headers=auth(tutor["access_token"])).json()
        check("the name came from Google", me["full_name"] == "Tanvir Ahmed")
        check("the email was stored", me["email"] == f"student{tag}@buet.ac.bd")
        check("there is no phone yet", me["phone"] is None)

        print("\n-- signing in again --")
        r = client.post("/auth/google", json={"credential": "x"})
        check("returning tutor needs no role", r.status_code == 200)
        check("it is the same account", r.json()["user_id"] == tutor["user_id"])

        print("\n-- the role on the request cannot change an account --")
        r = client.post("/auth/google", json={"credential": "x", "role": "guardian"})
        check("still a tutor", r.json()["role"] == "tutor")

        print("\n-- an unverified Google email is refused --")
        stub_google(f"sub-unverified-{tag}", f"x{tag}@buet.ac.bd", verified=False)
        r = client.post("/auth/google", json={"credential": "x", "role": "tutor"})
        check("unverified address refused", r.status_code == 403)

        print("\n-- a tutor who leaves their university loses access --")
        # same Google account as the tutor above, now on a personal address
        stub_google(f"sub-tutor-{tag}", f"student{tag}@gmail.com")
        r = client.post("/auth/google", json={"credential": "x"})
        check("re-checked on every sign-in, not just signup", r.status_code == 403)

        print("\n-- the removed ways in --")
        for path, payload in [
            ("/auth/login", {"phone": "01712345678", "password": "secret123"}),
            ("/auth/signup", {"phone": "01712345678", "full_name": "X",
                              "password": "secret123", "role": "tutor"}),
            ("/auth/otp/request", {"phone": "01712345678"}),
            ("/auth/otp/verify", {"phone": "01712345678", "code": "123456"}),
            ("/auth/google/link", {"credential": "x"}),
        ]:
            r = client.post(path, json=payload)
            check(f"{path} is gone", r.status_code == 404)

        print("\n-- a phone number is a profile field now, not a credential --")
        stub_google(f"sub-phone-{tag}", f"parent2{tag}@gmail.com", name="Nusrat Jahan")
        acct = client.post("/auth/google", json={"credential": "x", "role": "guardian"}).json()
        me = client.get("/auth/me", headers=auth(acct["access_token"])).json()
        check("a new account starts without one", me["phone"] is None)

        saved = client.put("/profiles/guardian", headers=auth(acct["access_token"]),
                           json={"phone": "+8801712345678"}).json()
        check("it can be set from the profile", saved["phone"] == "01712345678")
        check(
            "and is normalised on the way in",
            client.get("/auth/me", headers=auth(acct["access_token"])).json()["phone"]
            == "01712345678",
        )

        print("\n-- the client cannot bypass verification --")
        auth_router.verify_id_token = real_verify
        r = client.post("/auth/google", json={"credential": "not-a-token", "role": "tutor"})
        check("a forged credential is rejected", r.status_code == 401)

        print("\nAll checks passed.\n")
    finally:
        auth_router.verify_id_token = real_verify
        settings.google_client_id = restore_id


if __name__ == "__main__":
    main()
