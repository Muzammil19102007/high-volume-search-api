from unittest.mock import patch


def test_health_status(client):
    response = client.get("/health")
    assert response.status_code == 200


def test_health_response(client):
    response = client.get("/health")
    data = response.json()

    assert data["status"] == "ok"
    assert data["database"] == "up"
    assert data["version"] == "0.1.0"


def test_database_unavailable(client):
    with patch(
        "app.routers.health.check_database",
        return_value=False
    ):
        response = client.get("/health")

        assert response.status_code == 503
        assert response.json()["status"] == "degraded"
        assert response.json()["database"] == "down"


def test_swagger_docs(client):
    response = client.get("/docs")
    assert response.status_code == 200


def test_openapi_schema(client):
    response = client.get("/openapi.json")

    assert response.status_code == 200
    assert "/health" in response.json()["paths"]