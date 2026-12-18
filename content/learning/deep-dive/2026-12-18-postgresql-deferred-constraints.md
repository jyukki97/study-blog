---
title: "PostgreSQL 지연 제약: 커밋 시점에 무결성 검사하기"
date: 2026-12-18T10:06:00+09:00
draft: false
tags: ["PostgreSQL", "Transaction", "Backend"]
categories: ["Backend"]
description: "중간 상태와 최종 상태의 무결성을 구분하고 지연 제약의 실패 경계를 설계합니다."
---

두 항목의 순서를 맞바꾸는 작업을 생각해 봅시다. 같은 목록에서 순서 값은 중복되면 안 되지만, 첫 행을 바꾸는 순간 두 행이 같은 값을 가질 수 있습니다. 최종 결과가 유효해도 각 명령 직후 검사하는 제약은 중간 상태에서 작업을 거절합니다. 이때 검사를 없애는 대신 트랜잭션의 어느 시점에 검사할지 정할 수 있습니다.

## 이 글에서 얻는 것

- 즉시 검사와 지연 검사의 차이를 순서 교환 예제로 이해합니다.
- 실패가 UPDATE가 아니라 COMMIT에서 발생할 때 서비스 경계를 설계합니다.
- 제약 적용 전 확인할 호환성과 운영 비용을 정리합니다.

함께 읽기: [트랜잭션 경계](/learning/deep-dive/deep-dive-jpa-transaction-boundaries/), [조건부 갱신](/learning/deep-dive/2026-11-29-postgresql-upsert-conditional-update/), [온라인 DDL](/learning/deep-dive/deep-dive-online-ddl-expand-contract/).

## 핵심 개념/이슈

PostgreSQL에서 `DEFERRABLE`로 선언한 UNIQUE, PRIMARY KEY, EXCLUDE, 외래 키 제약은 검사 시점을 조정할 수 있습니다. NOT NULL과 CHECK는 이 방식으로 지연할 수 없습니다. `INITIALLY IMMEDIATE`는 기본적으로 즉시 검사하고, 트랜잭션에서 `SET CONSTRAINTS`로 미룰 수 있습니다. `INITIALLY DEFERRED`는 기본적으로 트랜잭션 종료 시 검사합니다. 지연 가능하다는 것은 무결성을 포기한다는 뜻이 아니라 허용 가능한 중간 상태의 범위를 넓힌다는 뜻입니다.

```sql
CREATE TABLE list_item (
  id bigint PRIMARY KEY,
  list_id bigint NOT NULL,
  position integer NOT NULL CHECK (position > 0),
  CONSTRAINT list_position_unique UNIQUE (list_id, position)
    DEFERRABLE INITIALLY IMMEDIATE
);

BEGIN;
SET CONSTRAINTS list_position_unique DEFERRED;
UPDATE list_item SET position = 2 WHERE list_id = 10 AND id = 101;
UPDATE list_item SET position = 1 WHERE list_id = 10 AND id = 102;
SET CONSTRAINTS list_position_unique IMMEDIATE;
COMMIT;
```

예제는 두 행의 원래 위치가 각각 1과 2이고, 해당 목록의 다른 행이 그 위치를 차지하지 않는다고 가정합니다. 마지막 `SET CONSTRAINTS ... IMMEDIATE`는 미뤄진 검사를 그 자리에서 수행하며 위반이면 실패합니다. 이 명령을 생략하면 커밋에서 검사합니다. 트랜잭션 밖에서 따로 실행하면 원하는 여러 UPDATE를 하나의 검사 경계로 묶지 못합니다.

## 실무 적용

먼저 제약이 표현해야 할 범위를 적습니다. 목록마다 위치가 유일해야 한다면 `(list_id, position)`을 함께 묶고 둘 다 NULL을 허용하지 않습니다. 이후 교환할 두 행이 해당 목록의 예상 위치에 있는지 확인하고, 경쟁 변경이 가능한 경우 일관된 순서로 행을 잠그거나 버전 조건으로 충돌을 감지합니다. 제약은 중복 결과를 막지만 사용자 의도대로 교환했는지, 대상 행이 존재했는지까지 보장하지 않습니다. 각 UPDATE의 영향 행 수가 기대한 1개인지 검사하세요.

서비스는 트랜잭션 커밋이 성공하기 전에는 성공 응답이나 외부 알림을 확정하지 않아야 합니다. ORM이 flush에 성공해도 커밋에서 유일성 위반이 나올 수 있습니다. 트랜잭션 관리자의 실제 커밋 경계 바깥에서 예외를 처리하고, 충돌과 연결 장애를 구분합니다. 외부 발송이 필요하면 커밋된 outbox를 별도 전달하는 설계를 검토합니다.

도입 검증은 세 가지로 시작합니다. 정상 교환이 성공하는지, 중복을 남긴 커밋이 실패하는지, 동시에 같은 목록을 변경할 때 한쪽 실패를 올바르게 처리하는지 확인합니다. 예를 들어 동시 세션 2개로 동일 항목을 교환하고 결과의 유일성, 대기 시간, 예외를 기록합니다. 테스트에서 커밋 대신 항상 롤백만 하면 지연된 위반을 놓칠 수 있으니 실제 커밋 테스트가 필요합니다.

## 트레이드오프/주의점

지연 제약은 오류가 원인이 된 SQL과 다른 시점에 나타나므로 추적이 어려워집니다. 필요한 작업에서만 `INITIALLY IMMEDIATE`를 명시적으로 전환하면 실패 범위를 좁히기 쉽습니다. 트랜잭션을 길게 유지하면 잠금 대기와 장애 영향이 커질 수 있으므로 외부 네트워크 호출은 그 안에 넣지 않습니다.

또한 지연 가능한 유일 제약은 `INSERT ... ON CONFLICT`의 충돌 중재자로 사용할 수 없습니다. 기존 UPSERT가 해당 유일 인덱스에 의존하는지 먼저 확인하고, 별도 즉시 유일 키가 필요한지 설계하세요. 기존 제약의 교체는 락과 인덱스 생성 비용을 수반할 수 있으므로 운영 데이터 규모의 복제 환경에서 측정하고 배포 및 되돌리기 절차를 마련합니다.

## 체크리스트 또는 연습

- [ ] 최종 상태의 불변식과 허용할 중간 상태를 구분했나요?
- [ ] 두 UPDATE의 대상과 영향 행 수를 확인했나요?
- [ ] 커밋 실패와 동시 변경을 실제 트랜잭션으로 테스트했나요?
- [ ] 기존 UPSERT 및 외부 발송의 경계를 점검했나요?
- [ ] 연습: 세 항목의 위치를 순환 이동하고, 하나를 빠뜨렸을 때 커밋이 실패하는지 확인하세요.
