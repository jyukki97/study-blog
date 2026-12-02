---
title: "PostgreSQL에서 NULL을 포함한 고유성 계약 설계하기"
date: 2026-11-16T10:06:00+09:00
draft: false
topic: "Backend"
tags: ["PostgreSQL", "Database", "Constraint"]
categories: ["Backend"]
description: "선택적 값의 중복을 허용할지 결정하고 안전하게 제약 조건을 도입합니다."
---

회원의 외부 연동 ID는 선택 사항입니다. 아직 연결하지 않은 회원이 여러 명일 때 `NULL`을 중복으로 볼까요? 반대로 테넌트마다 기본 설정을 하나만 둘 때 `환경 = NULL`인 행은 한 개만 있어야 할 수 있습니다. 두 경우 모두 고유성이 필요하지만 NULL의 업무상 의미가 다릅니다. 인덱스를 추가하기 전에 무엇이 같은 값인지부터 정해야 합니다.

## 이 글에서 얻는 것

- 일반 UNIQUE와 `NULLS NOT DISTINCT`의 차이를 설명합니다.
- 부분 유니크 인덱스와 복합 키를 업무 규칙에 맞게 선택합니다.
- 기존 데이터 정리부터 동시 쓰기와 배포 검증까지 점검합니다.

선행 학습으로 [인덱스 최적화](/learning/qna/db-index-optimization-qna/), [동시성 제어](/learning/qna/concurrency-control-qna/), [PostgreSQL 예약 범위 제약](/learning/deep-dive/2026-11-14-postgresql-range-exclusion-booking/)을 참고하세요.

## 핵심 개념/이슈

SQL의 NULL은 보통 값이 없거나 알려지지 않았음을 나타내며, 일반적인 등호 비교로 참이라고 판정하지 않습니다. PostgreSQL의 기본 유니크 제약도 NULL끼리는 서로 다른 것으로 취급하므로 같은 컬럼에 NULL 행이 여러 개 있어도 됩니다. 예를 들어 이메일은 선택 사항이지만 입력된 이메일은 중복되면 안 된다면 이 동작이 자연스럽습니다. 다만 대소문자나 공백까지 같은 이메일로 볼지는 별도 정규화 규칙이 필요합니다.

반면 `(tenant_id, environment)`에서 environment가 NULL이면 해당 테넌트의 기본 설정이라고 정의할 수 있습니다. 이때 기본 유니크 제약은 동일 테넌트에 NULL 행 여러 개를 허용하므로 요구사항을 충족하지 못합니다. PostgreSQL 15 이상에서는 `UNIQUE NULLS NOT DISTINCT (tenant_id, environment)`로 NULL도 고유성 검사에서 같은 값으로 취급할 수 있습니다. 이는 모든 비교 연산의 NULL 의미를 바꾸는 것이 아니라 해당 제약의 중복 판단을 바꾸는 것입니다. [공식 제약 조건 문서](https://www.postgresql.org/docs/current/ddl-constraints.html)를 함께 확인하세요.

복합 키에서는 모든 구성 요소가 함께 검사됩니다. 같은 테넌트의 NULL 두 개는 충돌하지만 다른 테넌트의 NULL은 허용됩니다. tenant_id 자체가 NULL이면 그 조합 역시 영향을 받으므로 테넌트 필수 여부를 먼저 정하고 필요하면 `NOT NULL`로 강제해야 합니다.

## 실무 적용

신규 테이블에서는 업무 규칙을 제약에 직접 표현할 수 있습니다.

```sql
CREATE TABLE tenant_setting (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id bigint NOT NULL,
  environment text,
  payload jsonb NOT NULL,
  CONSTRAINT tenant_environment_unique
    UNIQUE NULLS NOT DISTINCT (tenant_id, environment)
);
```

이제 같은 테넌트에서 `production`이나 NULL을 각각 한 번만 저장할 수 있습니다. 애플리케이션에서 먼저 조회하고 없으면 INSERT하는 방식은 동시 요청 두 개가 동시에 없다고 판단할 수 있습니다. DB 제약을 최종 판정자로 두고 유니크 위반을 업무상 충돌로 변환하세요. 재시도 시 같은 요청인지 다른 설정을 덮으려는 요청인지도 구분해야 합니다.

기존 서비스에서는 우선 `GROUP BY tenant_id, environment HAVING count(*) > 1`로 충돌 후보를 조사합니다. `GROUP BY`는 NULL을 한 그룹으로 묶으므로 이 규칙의 후보 검출에 유용합니다. 운영자가 어떤 행을 남길지 결정하고 참조 관계와 변경 이력을 확인한 후 정리합니다. 조사가 끝난 뒤에도 새 중복이 유입될 수 있으므로 쓰기 경로를 먼저 조정하고 인덱스 생성 실패 시 재조사하는 배포 절차가 필요합니다.

큰 테이블은 잠금 시간과 디스크 여유를 사전 측정합니다. 예를 들어 스테이징에서 실제 규모에 가까운 데이터로 생성 시간과 쓰기 지연 p95를 측정하고, 운영 허용 지연을 20% 이내로 정했다면 이를 넘을 때 배포를 중단하는 기준을 둘 수 있습니다. 이는 보편적인 성능 보장이 아니라 팀이 정할 실험 기준입니다. 동시 인덱스 생성은 일반 트랜잭션 블록에서 실행할 수 없고 실패한 invalid 인덱스가 남을 수 있으므로 상태 점검과 복구 절차를 별도로 준비합니다.

## 트레이드오프/주의점

부분 유니크 인덱스는 `WHERE environment IS NULL`처럼 일부 행에만 규칙을 걸 때 적합합니다. 예컨대 기본 설정만 하나로 제한한다면 이 방식이 명확하지만, 환경명이 있는 행까지 유일해야 한다면 추가 제약이 필요합니다. 삭제된 행을 제외하는 soft delete 정책도 조건에 반영하되 복구 시 충돌을 처리해야 합니다.

NULL 대신 빈 문자열이나 특정 문자열을 넣으면 별도의 센티널 값과 실제 값이 충돌할 수 있습니다. 또한 기존 데이터와 클라이언트의 의미가 달라지므로 단순 치환으로 해결하지 마세요. PostgreSQL 15 미만에서는 부분 인덱스 조합 등 대안을 검토하고 버전별 지원 여부를 확인해야 합니다.

## 체크리스트 또는 연습

1. NULL이 미설정인지 기본값인지 정의하고 테넌트 경계를 적습니다.
2. 같은 테넌트의 NULL 두 건, 서로 다른 테넌트의 NULL, 같은 명시값 두 건을 각각 삽입해 예상 결과를 확인합니다.
3. 동시 INSERT 두 건에서 하나만 성공하는지와 오류 응답을 확인합니다.
4. 배포 전 중복 수, 인덱스 생성 시간, p95 지연, 롤백 절차를 기록합니다.
