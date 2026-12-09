"""
verify_e2e.py – Complete end-to-end flow verification:
1. Register user
2. Login user
3. Submit unanswerable query -> LLM escalates -> creates ticket with ticket_id
4. Check user sees ticket in 'My Queries' (status: open)
5. Seed / login tech user
6. Tech team lists open tickets in dashboard
7. Tech team answers the ticket (status: answered)
8. User fetches ticket -> sees answer -> user_seen transitions to true
9. Tech team updates the answer
10. User fetches ticket again -> sees updated answer
"""

import asyncio
from httpx import ASGITransport, AsyncClient
from main import create_app
from app.db.database import init_db
from app.db.seed_tech import ensure_tech_user


async def main():
    print("=== Starting E2E Verification ===")
    app = create_app()

    # Initialize real DB
    await init_db()

    # Seed tech user
    await ensure_tech_user("tech_admin", "AdminPass123!")
    print("✓ Tech user seeded: tech_admin")

    import time

    username = f"user_{int(time.time())}"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Register normal user
        r = await client.post("/api/auth/register", json={"username": username, "password": "UserPass123!"})
        assert r.status_code == 200, f"Register failed: {r.text}"
        user_info = r.json()
        print(f"✓ Registered user: {user_info['username']} (role: {user_info['role']})")

        # 2. Login normal user
        r = await client.post("/api/auth/login", json={"username": username, "password": "UserPass123!"})
        assert r.status_code == 200, f"Login failed: {r.text}"
        print(f"✓ Logged in as {username}")

        # Extract CSRF token
        csrf_token = client.cookies.get("csrf_token", "")
        csrf_headers = {"X-CSRF-Token": csrf_token}

        # 3. Submit unanswerable query to /api/chat
        # (needs account action / refund)
        query = "Can you refund $150 to my credit card 4111-2222-3333-4444 and check server logs?"
        print(f"\nSubmitting unanswerable query: '{query}'")
        r = await client.post("/api/chat", json={"text": query}, headers=csrf_headers)
        assert r.status_code == 200, f"Chat failed: {r.text}"
        chat_resp = r.json()
        print("Chat response:")
        print(f"  - Escalated: {chat_resp.get('escalated')}")
        print(f"  - Ticket ID: {chat_resp.get('ticket_id')}")
        print(f"  - Spoken reply: {chat_resp.get('reply')}")
        print(f"  - Provider: {chat_resp.get('provider')}")

        ticket_id = chat_resp.get("ticket_id")
        assert chat_resp.get("escalated") is True, "Expected escalation to be True"
        assert ticket_id is not None, "Expected valid ticket_id"

        # 4. User checks My Queries
        r = await client.get("/api/tickets/mine")
        assert r.status_code == 200
        my_tickets = r.json()
        tickets_list = my_tickets.get("tickets", [])
        matched = [t for t in tickets_list if t["id"] == ticket_id]
        assert len(matched) == 1, "Ticket not found in My Queries"
        t = matched[0]
        print("\n✓ User sees ticket in My Queries:")
        print(f"  - Status: {t['status']}")
        print(f"  - PII-Redacted Query in DB: {t['query_text']}")
        print(f"  - User seen: {t['user_seen']}")
        assert "[REDACTED_CARD]" in t["query_text"], "Card PII was not redacted!"
        assert "4111" not in t["query_text"], "Card PII leaked into DB!"

        # 5. Tech team logs in
        tech_client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        r = await tech_client.post("/api/auth/login", json={"username": "tech_admin", "password": "AdminPass123!"})
        assert r.status_code == 200, f"Tech login failed: {r.text}"
        tech_csrf = tech_client.cookies.get("csrf_token", "")
        tech_headers = {"X-CSRF-Token": tech_csrf}
        print("\n✓ Tech team logged in as tech_admin")

        # 6. Tech dashboard lists open tickets
        r = await tech_client.get("/api/admin/tickets?status=open")
        assert r.status_code == 200
        admin_tickets = r.json()
        assert any(t["id"] == ticket_id for t in admin_tickets), "Ticket not found in admin list"
        print(f"✓ Tech team found ticket #{ticket_id} in open queue")

        # 7. Tech team answers the ticket
        answer_v1 = "We have initiated a refund of $150 to your original payment method. Reference: REF-98712."
        r = await tech_client.patch(
            f"/api/admin/tickets/{ticket_id}",
            json={"answer_text": answer_v1, "status": "answered"},
            headers=tech_headers,
        )
        assert r.status_code == 200, f"Tech answer failed: {r.text}"
        print(f"✓ Tech team answered ticket #{ticket_id}:")
        print(f"  - Answer: {r.json()['answer_text']}")
        print(f"  - New status: {r.json()['status']}")

        # 8. User checks ticket and marks user_seen
        r = await client.get(f"/api/tickets/{ticket_id}")
        assert r.status_code == 200
        ticket_view = r.json()
        print(f"\n✓ User opened ticket #{ticket_id}:")
        print(f"  - Answer: {ticket_view['answer_text']}")
        print(f"  - Status: {ticket_view['status']}")
        print(f"  - User seen: {ticket_view['user_seen']}")
        assert ticket_view["answer_text"] == answer_v1
        assert ticket_view["user_seen"] is True

        # 9. Tech team updates the answer
        answer_v2 = "Update: The refund of $150 has now cleared with your bank. Batch ID: B-4421."
        r = await tech_client.patch(
            f"/api/admin/tickets/{ticket_id}",
            json={"answer_text": answer_v2, "status": "answered"},
            headers=tech_headers,
        )
        assert r.status_code == 200
        print(f"\n✓ Tech team updated answer on ticket #{ticket_id}:")
        print(f"  - Updated Answer: {r.json()['answer_text']}")

        # Tech inspects audit history
        r = await tech_client.get(f"/api/admin/tickets/{ticket_id}/history")
        assert r.status_code == 200
        history = r.json()
        print(f"✓ Ticket #{ticket_id} audit history has {len(history)} revisions:")
        for h in history:
            print(f"  - Revision #{h['id']}: '{h['new_answer']}' (status: {h['new_status']})")

        # 10. User fetches ticket again and sees the updated answer
        r = await client.get(f"/api/tickets/{ticket_id}")
        assert r.status_code == 200
        updated_view = r.json()
        print(f"\n✓ User fetched ticket #{ticket_id} again:")
        print(f"  - Sees updated answer: '{updated_view['answer_text']}'")
        assert updated_view["answer_text"] == answer_v2

        await tech_client.aclose()

    print("\n🎉 ALL END-TO-END CHECKS COMPLETED SUCCESSFULLY!")


if __name__ == "__main__":
    asyncio.run(main())
