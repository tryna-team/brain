from datetime import date, datetime
from unittest.mock import patch

import pytest

from app.schemas.recommendation.v3.recommendation import RawHarnessOutput, RecommendationRequest
from app.services.recommendation.v3.recommendation_service import recommend


@pytest.mark.parametrize("fixed_now", [False, True])
def test_preparation_date_when_generation_crosses_local_midnight(fixed_now):
    before = datetime.fromisoformat("2026-11-29T14:59:55+00:00")
    after = datetime.fromisoformat("2026-11-29T15:00:05+00:00")
    request = RecommendationRequest.model_validate({
        "requestId": "midnight-test", "ownerId": "test", "tempEventId": "draft",
        "draftRevision": 0,
        "event": {"title": "회의", "startDate": "2026-11-30", "timezone": "Asia/Seoul"},
    })
    output = RawHarnessOutput(message="회의 준비를 확인해요!", items=[
        {"title": "자료 정리", "remind": "하루 전"},
        {"title": "자료 열기", "remind": "당일"},
    ])
    module = "app.services.recommendation.v3.recommendation_service"
    with patch(f"{module}.datetime", wraps=datetime) as clock, patch(
        f"{module}.HarnessLLMService.generate", return_value=(output, 10000)
    ) as generate:
        clock.now.side_effect = [before, after]
        result = recommend(request, **({"now": before} if fixed_now else {}))
        assert clock.now.call_count == (0 if fixed_now else 2)
        generate.assert_called_once()
    assert result.processing.llm_attempt_count == 1
    if fixed_now:
        assert result.status == "READY"
        assert [item.due_date for item in result.items] == [date(2026, 11, 29), date(2026, 11, 30)]
        assert not result.warnings
    else:
        assert result.status == "PARTIAL"
        assert [item.due_date for item in result.items] == [date(2026, 11, 30)]
        assert [warning.code for warning in result.warnings] == ["PAST_DUE_DATE"]
