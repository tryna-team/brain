import re
from datetime import date, timedelta
from uuid import uuid4

from pydantic import ValidationError

from app.schemas.recommendation.v3.recommendation import HarnessItem, Issue, RawHarnessOutput, RecommendationItem
from app.services.recommendation.v3.llm_service import HarnessError

# 의미 평가를 문자열 규칙으로 대체하지 않는다. 날짜 및 명확한 형식만 검증한다.
DAY_NAMES = {"당일": 0, "하루 전": 1, "이틀 전": 2, "일주일 전": 7}


def offset_days(remind: str) -> int:
    text = " ".join(remind.split())
    if text in DAY_NAMES:
        return DAY_NAMES[text]
    match = re.fullmatch(r"([1-9][0-9]{0,3})\s*(일|주)\s*전", text)
    if not match:
        raise ValueError("Unsupported relative date.")
    return int(match[1]) * (7 if match[2] == "주" else 1)


def validate_output(output: RawHarnessOutput, start_date: date, today: date):
    if not output.items:
        if output.message is not None:
            raise HarnessError("INVALID_OUTPUT", "Empty items require a null message.")
        return None, [], []
    if not output.message or not output.message.strip() or '\n' in output.message.strip():
        raise HarnessError("INVALID_OUTPUT", "Items require one non-empty message line.")
    items = []
    warnings = []
    seen = set()
    structurally_valid = 0
    for index, raw in enumerate(output.items):
        try:
            item = HarnessItem.model_validate(raw)
            if any(char in item.title for char in ('·', 'ㆍ', '\n', '|')):
                raise ValueError("Invalid title punctuation.")
            due = start_date - timedelta(days=offset_days(item.remind))
        except (ValidationError, ValueError, OverflowError):
            warnings.append(Issue(code="INVALID_ITEM", message=f"Item at index {index} failed validation."))
            continue
        structurally_valid += 1
        # 실행 가능성을 서버가 임의 추정해 당일로 옮기지 않고 지난 준비일은 제외한다.
        if due < today:
            warnings.append(Issue(code="PAST_DUE_DATE", message=f"Item at index {index} has a past preparation date."))
            continue
        key = re.sub(r"\s+", "", item.title)
        if key in seen:
            warnings.append(Issue(code="DUPLICATE_ITEM", message="A duplicate action was omitted."))
            continue
        seen.add(key)
        if len(items) >= 4:
            warnings.append(Issue(code="ITEM_LIMIT", message="An item beyond the limit of four was omitted."))
            continue
        items.append(RecommendationItem(id=uuid4(), title=item.title, due_date=due))
    if structurally_valid == 0:
        raise HarnessError("INVALID_OUTPUT", "All generated items failed validation.")
    # 부분 제거 시 원문 메시지가 삭제된 항목을 설명할 수 있어 조건부 중립 문장으로 대체한다.
    message = ("일정에 맞는 준비라면 확인해요!" if warnings else output.message) if items else None
    return message, items, warnings
