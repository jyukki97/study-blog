---
title: "백엔드 커리큘럼 심화: 정규표현식 검증을 자원 계약으로 다루기 — ReDoS와 입력 예산 플레이북"
date: 2026-11-03T10:06:00+09:00
lastmod: 2026-11-03T10:06:00+09:00
draft: false
topic: "Backend Security"
tags: ["Backend", "Security", "Regex", "ReDoS", "Input Validation", "Java", "Reliability"]
categories: ["Backend Deep Dive"]
module: "backend-security"
study_order: 1490
keywords: ["ReDoS 방어", "정규표현식 성능", "regex validation", "Java Pattern timeout", "입력 검증 자원 예산"]
description: "정규표현식 검증을 문법 검사 한 줄이 아니라 CPU·입력 길이·동시성 예산을 쓰는 실행 경로로 보고, ReDoS를 예방·탐지·완화하는 실무 기준을 정리합니다."
summary: "정규표현식은 짧아 보여도 특정 입력에서 긴 backtracking을 만들 수 있다. 안전한 검증은 복잡한 패턴을 금지하는 데서 끝나지 않고, 필드별 길이 상한·엔진 선택·실행 격리·부하 관측을 함께 계약하는 일이다."
key_takeaways:
  - "정규표현식 위험도는 패턴 길이가 아니라 모호한 반복, 비신뢰 입력 길이, 요청당 매칭 횟수, 동시 실행의 조합으로 결정된다."
  - "입력 길이 제한과 구조적 파싱을 먼저 적용하고, 고위험 입력에는 선형 시간 엔진 또는 별도 격리 경계를 검토한다."
  - "Java의 backtracking 정규표현식은 일반적인 Future timeout이나 thread interrupt만으로 안전하게 중단된다고 가정하면 안 된다."
  - "검증 실패율뿐 아니라 매칭 지연, CPU, 길이 분포, endpoint별 동시 실행 수를 함께 관측해야 한다."
learning_refs:
  - title: "Request Body Guardrail과 스트리밍 입력"
    href: "/learning/deep-dive/deep-dive-request-body-guardrail-streaming-playbook/"
    description: "정규표현식 실행 전, gateway부터 parser까지 입력 크기 예산을 나누는 기준입니다."
  - title: "API Rate Limit과 Backpressure"
    href: "/learning/deep-dive/deep-dive-api-rate-limit-backpressure/"
    description: "검증 비용이 큰 endpoint를 테넌트·요청 종류별 부하 제어와 연결합니다."
  - title: "PostgreSQL Timeout Budget"
    href: "/learning/deep-dive/deep-dive-postgresql-timeout-budget-session-guardrails-playbook/"
    description: "한 가지 timeout이 아닌 요청 전체 deadline에서 하위 단계 예산을 역산하는 방법을 비교합니다."
---

이메일, 사용자명, 검색어, 정규화된 식별자 검증에 쓰는 정규표현식은 흔히 단순한 입력 검사로 취급됩니다. 하지만 backtracking 엔진에서 모호한 반복이 긴 비신뢰 문자열과 만나면, 한 번의 매칭이 CPU를 오래 점유할 수 있습니다. 같은 endpoint에 그런 요청이 동시에 들어오면 DB나 외부 API가 정상이어도 worker와 event loop가 먼저 포화됩니다. 이것이 정규표현식 기반 서비스 거부(ReDoS)가 어려운 이유입니다.

핵심은 모든 regex를 없애는 일이 아닙니다. **문자열의 형식을 확인하는 일도 CPU·길이·동시성 예산을 쓰는 실행 경로**로 보고, 위험한 조합에만 더 강한 경계를 두는 것입니다. 이 글은 [큰 요청 본문 guardrail](/learning/deep-dive/deep-dive-request-body-guardrail-streaming-playbook/), [API rate limit과 backpressure](/learning/deep-dive/deep-dive-api-rate-limit-backpressure/), [DB timeout budget](/learning/deep-dive/deep-dive-postgresql-timeout-budget-session-guardrails-playbook/)의 원칙을 입력 검증으로 옮겨 정리합니다.

## 이 글에서 얻는 것

- 어떤 패턴과 입력 조건이 ReDoS 위험을 만드는지, 단순한 패턴 길이와 구분해 판단할 수 있습니다.
- 필드별 최대 길이, 매칭 횟수, 엔진 선택, 요청 deadline을 하나의 입력 예산으로 설계할 수 있습니다.
- Java/Spring 서비스에서 pattern 재컴파일, 취소가 되지 않는 timeout, 로그 노출 같은 흔한 완화 실패를 피할 수 있습니다.
- 배포 전 adversarial test와 운영 중 지연 지표를 이용해 언제 패턴을 수정·격리·대체할지 결정할 수 있습니다.

## 핵심 개념/이슈

### 1) 위험은 `.*` 하나가 아니라 모호성·길이·반복의 곱이다

많은 정규표현식 엔진은 일치 후보가 여러 개일 때 가능한 경로를 되짚는 backtracking 방식을 씁니다. 예를 들어 `^(a+)+$`는 대부분의 입력에서 빨라 보이지만, 끝에 일치하지 않는 문자가 붙은 긴 `aaaa...!`를 받으면 안쪽과 바깥쪽 `+`의 분할을 매우 많이 다시 시도할 수 있습니다. `(a|aa)+$`, `(.+)*`, 구분자 없는 `.*.*`처럼 서로 겹치는 선택지와 반복도 같은 계열입니다.

| 위험 신호 | 왜 느려지는가 | 우선 대응 |
| --- | --- | --- |
| 중첩된 가변 반복 | 같은 문자를 여러 그룹이 나눠 소비할 수 있음 | 반복 하나를 제거하거나 상한을 둔다 |
| 겹치는 alternation | `a`와 `aa`처럼 동일 접두사가 여러 길이로 매칭됨 | 서로 배타적인 토큰으로 분리한다 |
| 실패가 끝에서야 드러남 | 엔진이 긴 입력 전체를 탐색한 뒤 되돌아감 | 길이 상한과 빠른 선행 검사를 둔다 |
| 한 요청 안의 다중 매칭 | CSV 행·배열 원소마다 비용이 누적됨 | 행 수·필드 수·총 문자 수 예산을 둔다 |

안전한 패턴도 10만 번 반복하면 비싸고, 모호한 패턴도 20자 고정 입력에는 문제가 없을 수 있습니다. 따라서 리뷰에서는 “이 regex가 복잡한가?”보다 **비신뢰 입력이 최대 몇 자인지, 요청당 몇 번 실행되는지, 실패 입력에서 비용이 커지는지**를 함께 물어야 합니다.

### 2) 검증은 parser보다 먼저 자원을 받아야 한다

정규표현식 앞에 길이 검사와 형식 분류를 두면 가장 싼 단계에서 많은 비용을 막을 수 있습니다. 예를 들어 초대 코드가 영문 대문자·숫자 8~12자라는 계약이면 전체 body를 받은 뒤 범용 패턴으로 검사하지 말고, endpoint·DTO·DB column에 같은 상한을 둡니다. 이메일 주소, URL, 검색어처럼 도메인별 길이가 다른 필드는 전역 `4KB` 같은 값 하나로 합치지 말고 해당 값이 실제로 필요한 최대치에서 정합니다.

```java
private static final int INVITE_CODE_MAX = 12;
private static final Pattern INVITE_CODE = Pattern.compile("^[A-Z0-9]{8,12}$");

boolean isValidInviteCode(String value) {
    if (value == null || value.length() > INVITE_CODE_MAX) return false;
    return INVITE_CODE.matcher(value).matches();
}
```

이 예시는 pattern을 매 요청마다 컴파일하지 않고, 가변 반복에도 상한을 줍니다. 더 복잡한 JSON·URI·날짜·국제화된 주소는 regex 한 줄로 전체 문법을 재현하려 하기보다 검증된 parser로 구조를 읽고, 필요한 도메인 규칙만 별도로 검사하는 편이 낫습니다. parser 역시 길이·깊이·토큰 수 제한이 없다면 안전하다는 뜻은 아니므로 [request body 예산](/learning/deep-dive/deep-dive-request-body-guardrail-streaming-playbook/)과 같은 경계가 필요합니다.

### 3) timeout은 마지막 방어선이며, 구현 위치가 중요하다

“별도 thread에서 실행하고 100ms 뒤 `Future.get`을 timeout 처리하면 된다”는 완화는 응답을 돌려줄 수는 있어도 CPU 작업을 반드시 멈춘다는 보장이 아닙니다. Java의 일반 `Pattern` 매칭은 thread interrupt를 협조적으로 확인하는 취소 모델이 아닙니다. 타임아웃 난 thread가 계속 계산하면 요청 thread만 늘리고 CPU 포화를 숨길 수 있습니다.

비신뢰 입력에 복잡한 정규표현식이 꼭 필요하다면 선택지는 위험도 순서대로 다릅니다.

1. 패턴을 선형 시간으로 다시 쓰고 입력 길이·횟수를 제한한다.
2. backtracking을 피하는 엔진(예: RE2 계열)을 검토한다. 단, lookaround·backreference 같은 문법 호환성은 별도 확인한다.
3. 격리된 worker 또는 process에 엄격한 CPU·동시성 한도를 두고 실패를 빠르게 반환한다.
4. endpoint 전체 deadline, rate limit, admission control을 결합해 같은 테넌트의 폭주가 다른 요청을 밀어내지 않게 한다.

어느 경우든 “정규식 timeout” 하나를 장애 해결책으로 홍보하면 안 됩니다. timeout 뒤에는 패턴 교체, 입력 축소, 격리 작업의 회수 여부까지 확인해야 합니다.

## 실무 적용

### 1) 입력 검증 inventory를 비용 기준으로 만든다

먼저 repository에서 `Pattern.compile`, `matches`, `replaceAll`, `split`과 validator annotation을 찾고, 각 항목에 네 가지를 기록합니다: 입력 출처, 최대 길이, 요청당 호출 수, 실패 시 행동. 비밀번호 정책·로그 파싱·관리자 검색·CSV import처럼 신뢰 수준과 반복 횟수가 다른 경로를 같은 등급으로 두지 마세요.

우선순위는 다음과 같이 잡을 수 있습니다.

1. 인터넷에 공개되어 있고 길이 상한이 없는 필드
2. 한 요청에서 수백 행 이상 반복하는 import·batch 검증
3. backreference, 중첩 quantifier, 넓은 wildcard를 사용하는 패턴
4. 로그인·검색처럼 트래픽이 높거나 실패 요청도 비싼 endpoint

예를 들어 일반 API 검증의 매칭 p99 목표를 5ms 이하, 요청당 전체 검증 예산을 20ms 이하로 시작할 수 있습니다. 이는 보편적인 정답이 아니라 서비스의 요청 deadline에서 정하는 초기 가드레일입니다. p99가 목표를 넘으면 DB·네트워크를 보기 전에 입력 길이 분포와 pattern별 호출 횟수부터 확인해야 합니다.

### 2) 패턴 변경은 정상 fixture만이 아니라 실패 fixture로 시험한다

테스트는 유효한 이메일·전화번호만 넣고 끝내기 쉽습니다. 각 패턴에는 긴 반복 문자 뒤에 마지막 불일치를 붙인 입력, 선택지가 겹치는 경계 문자열, 최대 길이와 최대 길이+1 문자열을 둡니다. 중요한 것은 절대 시간 한 번이 아니라, 동일 환경에서 패턴 수정 전후의 증가 비율과 요청 처리 예산을 비교하는 것입니다.

```text
pattern: ^(a+)+$
valid: "aaaaaaaa"
near-miss: "aaaaaaaaaaaaaaaaaaaaaaaa!"
boundary: 12자, 13자
expected: near-miss도 endpoint 검증 예산 안에서 4xx로 종료
```

CI에서 매우 빡빡한 wall-clock assertion 하나만 두면 공유 runner의 노이즈로 flaky해질 수 있습니다. 대신 입력 길이를 단계적으로 늘려 비용이 급격히 커지지 않는지, 최대 길이 guard가 parser·matcher보다 먼저 실행되는지, 부하 테스트에서 worker CPU와 queue 대기가 증가하지 않는지를 조합합니다.

### 3) 거절 응답과 관측 데이터를 공격 표면으로 취급한다

검증 실패는 대개 `400` 또는 `422`로 끝내지만, 응답에 원문 입력이나 상세 regex를 돌려주면 로그와 API가 새 노출 경로가 됩니다. 클라이언트에는 안정적인 오류 코드(`INVALID_INVITE_CODE`, `VALUE_TOO_LONG`)만 주고, 운영 로그에는 길이 버킷·endpoint·pattern version·trace ID처럼 진단에 필요한 최소 정보만 남기세요.

대시보드에는 endpoint별 검증 지연 p95/p99, 길이 상한 거절 수, pattern별 매칭 수, CPU, rate-limit 거절을 함께 둡니다. 특정 API의 `VALUE_TOO_LONG`이 급증하고 CPU가 동반 상승하면 단순 UX 문제보다 자동화된 탐색이나 우회 시도로 볼 근거가 생깁니다. 반대로 거절 수만 늘고 CPU가 안정적이면 client 배포 오류일 수 있으므로, 두 신호를 섞지 않는 것이 중요합니다.

## 트레이드오프/주의점

정규표현식을 전부 parser로 바꾸면 코드가 길어지고, RE2 계열로 바꾸면 기존 pattern 문법을 그대로 쓸 수 없을 수 있습니다. 따라서 정적이고 짧은 내부 데이터까지 무조건 무거운 격리 worker로 보낼 필요는 없습니다. **비신뢰 입력, 높은 반복, 실패 비용이 큰 패턴**에만 강한 방어를 집중하는 편이 비용 대비 효과가 큽니다.

반대로 입력 길이만 줄였다고 안전하다고 결론 내릴 수도 없습니다. 1KB 이하여도 요청당 수천 번 매칭하거나, 여러 tenant가 동시에 같은 비싼 endpoint를 호출하면 서비스 영향은 커집니다. 길이 상한, 호출 횟수, 동시성, 요청 deadline, [backpressure](/learning/deep-dive/deep-dive-api-rate-limit-backpressure/)를 같은 변경으로 검토하세요.

마지막으로 regex lint 도구의 “안전” 판정은 유용한 신호이지만 배포 승인 자체는 아닙니다. 런타임 엔진, matcher API, 입력 상한, 호출 루프가 바뀌면 같은 패턴도 다른 비용을 냅니다. 패턴 원문뿐 아니라 어느 endpoint에서 어떤 예산으로 실행되는지를 코드 리뷰와 운영 문서에 남겨야 합니다.

## 체크리스트 또는 연습

- [ ] 공개 endpoint의 regex 검증마다 입력 출처, 최대 길이, 요청당 호출 수, 실패 응답을 기록했다.
- [ ] 중첩 quantifier·겹치는 alternation·넓은 wildcard가 있는 패턴은 실패 입력으로 비용을 시험했다.
- [ ] 길이·행 수·총 문자 수 제한이 parser와 matcher보다 먼저 적용된다.
- [ ] Java backtracking 매칭을 thread interrupt만으로 안전하게 취소할 수 있다고 가정하지 않는다.
- [ ] 고위험 패턴은 단순화, 선형 시간 엔진, 격리 worker 중 하나와 동시성 상한을 선택했다.
- [ ] 검증 지연 p95/p99, CPU, 길이 상한 거절, pattern별 매칭 수를 같은 대시보드에서 본다.
- [ ] 오류 응답·로그에 원문 입력과 세부 패턴을 불필요하게 남기지 않는다.

연습으로 서비스의 공개 입력 필드 하나를 고르세요. 길이 상한, 유효 문자열, 마지막 한 글자만 틀린 긴 문자열, 요청당 호출 횟수를 적습니다. 그다음 최대 길이를 두 배로 늘렸을 때도 검증 비용이 완만한지 측정하고, 그렇지 않다면 패턴을 단순화하거나 구조적 parser로 옮길지 결정해 보세요.

## 관련 글

- [Request Body Guardrail: 큰 요청 본문을 안전하게 받는 법](/learning/deep-dive/deep-dive-request-body-guardrail-streaming-playbook/)
- [API 레이트 리밋과 백프레셔 심화](/learning/deep-dive/deep-dive-api-rate-limit-backpressure/)
- [PostgreSQL Timeout Budget: 쿼리·락·유휴 트랜잭션 가드레일](/learning/deep-dive/deep-dive-postgresql-timeout-budget-session-guardrails-playbook/)
