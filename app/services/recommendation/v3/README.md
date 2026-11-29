# 하네스 v0.12.1 연동 계약

`POST /api/v3/recommendations`는 하네스의 `message/items`를 반환한다.
기존 `/api/v2/recommendations`의 `context/candidates` 계약은 유지한다.
새 하네스가 만들지 않는 Activity·Entity·reason을 가공해 채우지 않는다.
Spring에서 새 경로로 전환할 때 요청·응답 DTO를 함께 변경해야 한다.
인증은 기존 내부 API 키 인증을 그대로 사용한다.

## 요청

```json
{
  "requestId": "test-001",
  "ownerId": "42",
  "tempEventId": "draft-001",
  "draftRevision": 0,
  "originalText": "1월 12일 희원이랑 약속",
  "event": {
    "title": "희원이랑 약속",
    "startDate": "2027-01-12",
    "timezone": "Asia/Seoul"
  }
}
```

- `tempEventId` 또는 `eventId` 중 하나만 필수다. `requestId`, `ownerId`, `draftRevision`, `event.startDate`도 필수다.
- `event`가 최신 기준이다. `originalText`, 기존 `parsingResult`는 선택적 참고 자료다. 기존 파싱 로직은 변경하지 않는다.
- `timezone` 생략 시 `Asia/Seoul`. 제목·시각은 생략 가능하며 날짜만 있어도 가짜 자정 시각을 넣지 않는다.
- 날짜는 ISO 권장, `YYMMDD`(20YY), `YYYYMMDD`도 정규화한다. `startTime/endTime`은 오프셋 없는 현지 시각이다.
- `endTime`에는 `endDate/startTime`이 필요하다. 종일 일정은 시각을 허용하지 않는다. 잘못된 날짜·시간대·역전 구간은 HTTP 422다.
- 선택 입력: `origin`, `userContext`, `nearbyEvents`(event 구조, 최대 10개), `mapContext`(`location/summary`), `weatherContext`(`location/summary/validFrom/validUntil`).
- 날씨 유효 시각은 오프셋 포함 ISO 형식이다. 장소가 일치하고 일정 구간 전체를 포함하는 예보만 전달한다. 지도도 장소 일치 시에만 전달한다. 외부 조회는 수행하지 않는다.
- `history`, `allowCommonKnowledgeProposal`은 지원하지 않는다.

## 응답

| 필드 | 계약 |
| --- | --- |
| `contractVersion` / `harnessVersion` | `3.0` / `0.12.1` |
| 식별자·`draftRevision`·`event` | 요청 기준으로 반환, ownerId는 반환하지 않음 |
| `status` | `READY`: 추천 있음, `PARTIAL`: 일부 제거 후 추천 있음, `EMPTY`: 추천 없음, `ERROR`: 처리 실패 |
| `message` | 추천 전체에 대한 안내. EMPTY/ERROR는 null |
| `items` | 최대 4개, 각 항목은 `id`(서버 UUID), `title`, `dueDate`, `dueTime`(항상 null) |
| `warnings` / `error` | `{code, message}` 목록 / 오류 객체 또는 null |
| `processing` | `durationMs`, `llmDurationMs`, `llmAttemptCount` |

모델은 `message/items[{title,remind}]`만 생성한다. 서버가 일정 현지 시작 날짜에서 `당일`, `하루 전`, `이틀 전`, `일주일 전`, `N일 전`, `N주 전`을 빼서 dueDate를 계산한다. 실행 시각이나 시간대를 항목에 추가하지 않는다.

지난 준비일, 형식 오류, 같은 문구, 4개 초과 항목은 제외하고 경고를 남긴다. 일부 제외 시 안내 문장이 삭제된 항목을 설명하지 않도록 중립적인 조건부 문장으로 대체한다. 모든 항목이 형식 오류면 ERROR이며, 유효한 항목이 모두 과거 준비일이면 EMPTY다. 의미 중복·추천 적합성은 모델 판단 및 별도 평가 대상이다.

명시된 종료시각 또는 종료 날짜가 지난 일정은 EMPTY로 반환하며 호출하지 않는다. 그 외 정상 요청은 모델 1회 호출, 자동 재시도 없음. 키 미설정도 호출 0회다. 모델 오류는 HTTP 200 + ERROR로 반환하며 인증/요청 형식 오류는 401/422다. DB 저장·조회·알림 예약은 수행하지 않는다.

## 정책 및 검증

전달받은 정책·few-shot 원문은 `prompts/harness/solar_v0.12.1.md`에 보존한다. API용 JSON 출력 지시만 추가한다. acceptance 사례는 프롬프트에 넣지 않는다. 기존 Upstage 모델·키 풀·타임아웃 설정을 재사용한다.

```sh
.venv/bin/python -m pytest tests/test_recommendation_v3.py -q
.venv/bin/python scripts/evaluate_recommendation_harness.py
# 실제 유료 모델 호출: 17개 사례를 각 3회 평가하고 결과를 파일에 보존
.venv/bin/python scripts/evaluate_recommendation_harness.py --run --repeats 3
```

평가 도구만 사례의 고정 now를 사용한다. 공개 API는 서버 현재 시각을 사용한다. 테스트용 가상 예보 외에 실제 날씨를 조회하지 않는다. 평가 파일의 expected/forbidden과 출력 내용을 사람이 비교해야 하며, 스키마 통과는 추천 품질 통과를 뜻하지 않는다. 실측 지연 10초 목표와 반복 일관성도 별도 확인한다.
