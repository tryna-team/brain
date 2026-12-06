import json
from unittest.mock import patch

import pytest
import requests

from app.services.recommendation.v3.error_diagnostics import provider_error_details
from app.services.recommendation.v3.llm_service import HarnessError, HarnessLLMService


def response(body):
    result = requests.Response()
    result.status_code = 403
    result._content = json.dumps(body).encode()
    return result


def test_http_error_details_and_redaction(caplog):
    result = response({"error": {"type": "permission_denied", "title": "Forbidden",
        "message": "No model access. private-key private-input Bearer other-secret\nhttps://host/?key=secret user@example.com",
        "request": "private-request"}, "headers": {"Authorization": "private-header"}})
    module = "app.services.recommendation.v3.llm_service"
    with patch(f"{module}.upstage_key_pool.acquire", return_value="private-key"), patch(
        f"{module}.requests.post", return_value=result
    ) as post:
        with pytest.raises(HarnessError) as exc:
            HarnessLLMService().generate([{"role": "user", "content": "private-input"}])
    assert exc.value.code == "REQUEST_FAILED"
    assert str(exc.value) == "LLM request failed."
    post.assert_called_once()
    assert "httpStatus=403" in caplog.text
    assert "permission_denied" in caplog.text and "No model access." in caplog.text
    for secret in ["private-", "other-secret", "https://host", "user@example.com"]:
        assert secret not in caplog.text


@pytest.mark.parametrize("body,field", [
    ({"title": "Forbidden", "detail": "Model is unavailable"}, "detail"),
    ({"error": "Permission denied"}, "error.message"),
    ({"code": 403, "message": "Denied"}, "code"),
])
def test_supported_shapes(body, field):
    details = provider_error_details(response(body), api_key="secret", messages=[])
    assert field in details


def test_non_json_oversized_and_absent_response():
    result = response({})
    result._content = b"<html>private-body</html>"
    assert provider_error_details(result, api_key="key", messages=[]) == {"bodyStatus": "NON_JSON"}
    result._content = b"x" * 65537
    assert provider_error_details(result, api_key="key", messages=[]) == {"bodyStatus": "TOO_LARGE"}
    assert provider_error_details(None, api_key="key", messages=[]) == {"bodyStatus": "NO_RESPONSE"}


def test_lengths_and_nested_values_are_bounded():
    details = provider_error_details(response({"message": "x" * 1000, "detail": {"private": "secret"}}), api_key="key", messages=[])
    assert len(details["message"]) == 500
    assert "detail" not in details


def test_timeout_keeps_contract(caplog):
    module = "app.services.recommendation.v3.llm_service"
    with patch(f"{module}.upstage_key_pool.acquire", return_value="key"), patch(
        f"{module}.requests.post", side_effect=requests.ReadTimeout("private-exception")
    ) as post:
        with pytest.raises(HarnessError) as exc:
            HarnessLLMService().generate([])
    assert exc.value.code == "TIMEOUT"
    post.assert_called_once()
    assert "NO_RESPONSE" in caplog.text
    assert "private-exception" not in caplog.text
