from fastapi.testclient import TestClient

from docs.examples import installed_app_smoke


async def test_signed_app_smoke_uses_a_disposable_store(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    await installed_app_smoke.run_smoke(tmp_path / "chat.sqlite3")


def test_signed_chat_constructs_the_real_store_factory():
    def incompatible_store():
        raise TypeError("Store is missing a required method")

    app = installed_app_smoke.create_app(incompatible_store, b"test-signing-key")
    with TestClient(app, raise_server_exceptions=False) as client:
        session = client.post("/session")
        assert session.status_code == 200
        token = session.json()["token"]
        assert client.post("/chatkit", content="{").status_code == 401
        malformed = client.post(
            "/chatkit", content="{", headers={"Authorization": f"Bearer {token}"}
        )
        assert malformed.status_code == 400
        response = client.post(
            "/chatkit",
            json={"type": "threads.list", "params": {}},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 500
