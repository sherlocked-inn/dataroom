from io import BytesIO

import pytest
from httpx import AsyncClient
from pypdf import PdfReader

from tests.conftest import make_sample_pdf


async def register_and_login(
    client: AsyncClient,
    email: str,
    password: str = "StrongPass123!",
    full_name: str = "Test User",
) -> dict[str, str]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": full_name, "password": password},
    )
    assert reg.status_code == 201, reg.text
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_health_and_auth_refresh(client: AsyncClient) -> None:
    health = await client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": "founder@acme.io", "full_name": "Founder", "password": "Password123!"},
    )
    assert reg.status_code == 201

    dup = await client.post(
        "/api/v1/auth/register",
        json={"email": "founder@acme.io", "full_name": "Founder", "password": "Password123!"},
    )
    assert dup.status_code == 409

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": "founder@acme.io", "password": "Password123!"},
    )
    tokens = login.json()

    me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json()["email"] == "founder@acme.io"

    refreshed = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert refreshed.status_code == 200
    assert "access_token" in refreshed.json()


@pytest.mark.asyncio
async def test_rbac_isolation_and_document_versioning(client: AsyncClient) -> None:
    owner_headers = await register_and_login(client, "owner@acme.io", full_name="Owner")
    viewer_headers = await register_and_login(client, "viewer@acme.io", full_name="Viewer")
    outsider_headers = await register_and_login(client, "outsider@other.io", full_name="Outsider")

    room_resp = await client.post(
        "/api/v1/rooms",
        json={"name": "Series A Data Room", "description": "Investor diligence files"},
        headers=owner_headers,
    )
    assert room_resp.status_code == 201
    room_id = room_resp.json()["id"]

    # Add viewer
    add_member = await client.post(
        f"/api/v1/rooms/{room_id}/members",
        json={"email": "viewer@acme.io", "role": "viewer"},
        headers=owner_headers,
    )
    assert add_member.status_code == 201

    # Outsider cannot list documents
    outsider_list = await client.get(
        f"/api/v1/rooms/{room_id}/documents",
        headers=outsider_headers,
    )
    assert outsider_list.status_code == 403

    # Viewer cannot upload documents (must log a DENIED audit entry)
    pdf_v1 = make_sample_pdf("Deck v1")
    viewer_upload = await client.post(
        f"/api/v1/rooms/{room_id}/documents",
        files={"file": ("pitch_deck.pdf", pdf_v1, "application/pdf")},
        headers=viewer_headers,
    )
    assert viewer_upload.status_code == 403

    # Owner uploads v1 and v2 of the same filename
    up1 = await client.post(
        f"/api/v1/rooms/{room_id}/documents",
        files={"file": ("pitch_deck.pdf", pdf_v1, "application/pdf")},
        headers=owner_headers,
    )
    assert up1.status_code == 201
    assert up1.json()["version"] == 1

    pdf_v2 = make_sample_pdf("Deck v2 updated")
    up2 = await client.post(
        f"/api/v1/rooms/{room_id}/documents",
        files={"file": ("pitch_deck.pdf", pdf_v2, "application/pdf")},
        headers=owner_headers,
    )
    assert up2.status_code == 201
    assert up2.json()["version"] == 2
    assert up2.json()["sha256_hash"] != up1.json()["sha256_hash"]

    # Viewer CAN download v2
    dl = await client.get(
        f"/api/v1/rooms/{room_id}/documents/{up2.json()['id']}/download",
        headers=viewer_headers,
    )
    assert dl.status_code == 200
    assert dl.content == pdf_v2

    # Denied upload attempt by viewer is captured in audit logs
    denied_logs = await client.get(
        f"/api/v1/rooms/{room_id}/audit-logs?status=denied",
        headers=owner_headers,
    )
    assert denied_logs.status_code == 200
    assert any(
        log["actor_email"] == "viewer@acme.io" and log["action"] == "document.upload"
        for log in denied_logs.json()
    )


@pytest.mark.asyncio
async def test_share_link_watermark_quota_and_revocation(client: AsyncClient) -> None:
    owner_headers = await register_and_login(client, "ceo@startup.ai", full_name="CEO")

    room_id = (
        await client.post(
            "/api/v1/rooms",
            json={"name": "Due Diligence"},
            headers=owner_headers,
        )
    ).json()["id"]

    pdf_bytes = make_sample_pdf("Confidential Revenue Metrics 2026")
    doc_id = (
        await client.post(
            f"/api/v1/rooms/{room_id}/documents",
            files={"file": ("financials.pdf", pdf_bytes, "application/pdf")},
            headers=owner_headers,
        )
    ).json()["id"]

    # Create password + email-gated + watermarked + max_views=1 share link
    link_resp = await client.post(
        f"/api/v1/rooms/{room_id}/share-links",
        json={
            "document_id": doc_id,
            "label": "Sequoia Partner",
            "password": "deal-password",
            "allowed_emails": ["partner@vc.com"],
            "expires_in_hours": 24,
            "max_views": 1,
            "watermark_enabled": True,
        },
        headers=owner_headers,
    )
    assert link_resp.status_code == 201
    link_data = link_resp.json()
    token = link_data["share_token"]
    assert token.startswith("dr_")

    # Preview metadata
    info = await client.get(f"/api/v1/share/{token}")
    assert info.status_code == 200
    assert info.json()["requires_password"] is True
    assert info.json()["requires_email"] is True
    assert info.json()["remaining_views"] == 1

    # Wrong password -> 403
    bad_pw = await client.post(
        f"/api/v1/share/{token}/download",
        json={"password": "wrong", "recipient_email": "partner@vc.com"},
    )
    assert bad_pw.status_code == 403

    # Wrong email -> 403
    bad_email = await client.post(
        f"/api/v1/share/{token}/download",
        json={"password": "deal-password", "recipient_email": "intruder@evil.com"},
    )
    assert bad_email.status_code == 403

    # Valid download -> 200 + dynamically watermarked PDF!
    ok_dl = await client.post(
        f"/api/v1/share/{token}/download",
        json={"password": "deal-password", "recipient_email": "partner@vc.com"},
    )
    assert ok_dl.status_code == 200
    assert ok_dl.headers["X-Watermarked"] == "true"

    reader = PdfReader(BytesIO(ok_dl.content))
    extracted_text = reader.pages[0].extract_text()
    assert "Confidential Revenue Metrics 2026" in extracted_text
    assert "CONFIDENTIAL | partner@vc.com" in extracted_text

    # Second attempt exceeds max_views=1 -> 410 Gone
    second_dl = await client.post(
        f"/api/v1/share/{token}/download",
        json={"password": "deal-password", "recipient_email": "partner@vc.com"},
    )
    assert second_dl.status_code == 410

    # Create another link and test instant revocation
    link2 = (
        await client.post(
            f"/api/v1/rooms/{room_id}/share-links",
            json={"document_id": doc_id, "label": "Temp Advisor", "watermark_enabled": False},
            headers=owner_headers,
        )
    ).json()
    revoke = await client.post(
        f"/api/v1/rooms/{room_id}/share-links/{link2['id']}/revoke",
        headers=owner_headers,
    )
    assert revoke.status_code == 200
    assert revoke.json()["is_revoked"] is True

    after_revoke = await client.get(f"/api/v1/share/{link2['share_token']}")
    assert after_revoke.status_code == 410

    # Export audit logs as CSV
    csv_resp = await client.get(
        f"/api/v1/rooms/{room_id}/audit-logs/export",
        headers=owner_headers,
    )
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "share_link.downloaded" in csv_resp.text
    assert "partner@vc.com" in csv_resp.text


@pytest.mark.asyncio
async def test_folders_role_upgrade_and_soft_delete(client: AsyncClient) -> None:
    owner_headers = await register_and_login(client, "admin@firm.io", full_name="Admin")
    analyst_headers = await register_and_login(client, "analyst@firm.io", full_name="Analyst")

    room_id = (
        await client.post(
            "/api/v1/rooms",
            json={"name": "Legal Vault"},
            headers=owner_headers,
        )
    ).json()["id"]

    # Add analyst initially as viewer, then promote to editor
    member_id = (
        await client.post(
            f"/api/v1/rooms/{room_id}/members",
            json={"email": "analyst@firm.io", "role": "viewer"},
            headers=owner_headers,
        )
    ).json()["id"]

    upgrade = await client.patch(
        f"/api/v1/rooms/{room_id}/members/{member_id}",
        json={"role": "editor"},
        headers=owner_headers,
    )
    assert upgrade.status_code == 200
    assert upgrade.json()["role"] == "editor"

    # Promoted editor creates nested folders and uploads a document
    root_folder = (
        await client.post(
            f"/api/v1/rooms/{room_id}/folders",
            json={"name": "Contracts"},
            headers=analyst_headers,
        )
    ).json()
    sub_folder = (
        await client.post(
            f"/api/v1/rooms/{room_id}/folders",
            json={"name": "2026", "parent_id": root_folder["id"]},
            headers=analyst_headers,
        )
    ).json()
    assert sub_folder["parent_id"] == root_folder["id"]

    doc = (
        await client.post(
            f"/api/v1/rooms/{room_id}/documents",
            data={"folder_id": sub_folder["id"]},
            files={"file": ("nda.txt", b"Standard Mutual NDA", "text/plain")},
            headers=analyst_headers,
        )
    ).json()
    assert doc["folder_id"] == sub_folder["id"]

    # Soft delete hides the document from list and download
    delete_resp = await client.delete(
        f"/api/v1/rooms/{room_id}/documents/{doc['id']}",
        headers=analyst_headers,
    )
    assert delete_resp.status_code == 204

    docs_after = (
        await client.get(
            f"/api/v1/rooms/{room_id}/documents?folder_id={sub_folder['id']}",
            headers=owner_headers,
        )
    ).json()
    assert docs_after == []
