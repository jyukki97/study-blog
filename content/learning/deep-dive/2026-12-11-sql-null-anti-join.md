---
title: "SQL NULL과 반조인: NOT IN이 예상과 다르게 동작하는 이유"
date: 2026-12-11T10:06:00+09:00
draft: false
tags: ["SQL", "NULL", "Database", "Query"]
categories: ["Backend", "Database"]
description: "SQL의 3값 논리와 NOT IN, NOT EXISTS, LEFT JOIN 반조인의 차이를 실무 예제로 정리합니다."
module: "deep-dive"
---

주문은 있지만 결제 기록이 없는 주문을 찾거나, 차단 목록에 없는 사용자를 고르는 작업은 흔합니다. 그런데 테스트에서는 잘 보이던 `NOT IN` 쿼리가 운영 데이터에서 갑자기 0건을 반환하기도 합니다. 단순히 인덱스의 문제가 아니라 **NULL과 SQL의 3값 논리**를 이해해야 하는 경우입니다. [SQL 성능 튜닝 Q&A](/learning/qna/sql-performance-tuning-qna/), [인덱스 최적화](/learning/qna/db-index-optimization-qna/), [MySQL 인덱스 기초](/learning/examples/example-mysql-index-basics/)와 함께 읽으면 결과의 정확성과 실행 비용을 분리해 판단하기 좋습니다.

## 이 글에서 얻는 것

- NULL이 비교식과 WHERE 조건에 미치는 영향을 설명합니다.
- NOT IN, NOT EXISTS, LEFT JOIN 방식의 결과 차이를 예측합니다.
- 데이터 제약, 인덱스, 실행 계획을 어떤 순서로 검증할지 정합니다.

## 핵심 개념/이슈

### NULL은 비교 가능한 일반 값이 아니다

SQL의 조건식 결과는 참과 거짓 외에 **UNKNOWN**을 가질 수 있습니다. `NULL = 3`과 `NULL <> 3`은 모두 UNKNOWN이고, `WHERE`는 참인 행만 통과시킵니다. UNKNOWN에 NOT을 붙여도 UNKNOWN입니다. NULL을 찾을 때는 `= NULL`이 아니라 `IS NULL`을 사용해야 합니다. 또한 두 NULL을 같은 값으로 볼지 여부는 업무 규칙이며 데이터베이스의 NULL 안전 비교 연산자를 별도로 확인해야 합니다.

다음은 결과를 확인하기 위한 최소 예제입니다. `orders.id`는 NULL이 아닌 기본키라고 가정합니다.

```sql
CREATE TABLE orders (id integer PRIMARY KEY);
CREATE TABLE payments (order_id integer);
INSERT INTO orders VALUES (1), (2), (3);
INSERT INTO payments VALUES (1), (NULL);

SELECT id FROM orders
WHERE id NOT IN (SELECT order_id FROM payments);
```

결과는 2와 3이 아니라 **0행**입니다. 예를 들어 `2 NOT IN (1, NULL)`은 개념적으로 `2 <> 1 AND 2 <> NULL`입니다. 앞쪽은 참이지만 뒤쪽은 UNKNOWN이므로 전체도 UNKNOWN이 됩니다. 한 행의 NULL이 모든 후보에 영향을 주는 셈입니다. 빈 서브쿼리일 때는 이 사례와 결과가 다르므로 별도 테스트가 필요합니다.

### 존재하지 않음을 표현하기

```sql
SELECT o.id
FROM orders o
WHERE NOT EXISTS (
  SELECT 1 FROM payments p WHERE p.order_id = o.id
);
```

이 쿼리는 2와 3을 반환합니다. NULL인 `p.order_id`는 어떤 주문 ID와도 참으로 일치하지 않으므로 해당 주문을 제외하지 않습니다. 결제 행이 여러 개여도 주문 한 건은 한 번만 나옵니다. 반면 `NOT IN`을 계속 사용하려면 서브쿼리에서 `WHERE order_id IS NOT NULL`을 명시하거나 실제로 NOT NULL 제약을 보장해야 합니다. 바깥쪽 값이 NULL일 가능성까지 같아지는 것은 아니므로 별도 정책이 필요합니다.

`LEFT JOIN payments p ON p.order_id = o.id WHERE p.order_id IS NULL`도 위 조건에서는 같은 결과를 만들 수 있습니다. 다만 존재 여부를 검사하는 열이 실제 매칭 행에서 NULL일 수 있으면 오판합니다. 보통 결제 테이블의 NOT NULL 기본키로 검사하고, 매칭 조건은 ON 절에 둡니다. 오른쪽 테이블 필터를 WHERE에 잘못 두면 NULL로 확장된 행이 제거되어 반조인 의도를 잃을 수 있습니다.

## 실무 적용

먼저 업무 의미를 적습니다. 예를 들어 “취소되지 않은 결제가 하나도 없는 주문”이라면 상태 조건은 서브쿼리 안에 있어야 합니다.

```sql
SELECT o.id
FROM orders o
WHERE NOT EXISTS (
  SELECT 1 FROM payments p
  WHERE p.order_id = o.id AND p.status = 'ACTIVE'
);
```

결제가 없거나 취소된 결제만 있는 주문은 포함되고, 활성 결제가 하나라도 있으면 제외됩니다. `payments(order_id, status)` 같은 복합 인덱스는 후보가 될 수 있지만 항상 최선은 아닙니다. 데이터 분포와 다른 쿼리까지 고려해 실제 엔진의 실행 계획과 부하를 측정하세요. 기준선으로 전체 주문 10만 건, 결제의 활성 비율과 주문당 결제 수를 운영에 가깝게 만들고, 실행 시간뿐 아니라 읽은 행과 인덱스 사용 여부를 기록합니다. 이는 실험 예시이지 보편적인 성능 보장은 아닙니다.

배포 전에는 결과 정확성을 먼저 확인합니다. NULL 1건, 매칭 0건, 1건, 여러 건, 취소된 행만 있는 경우를 각각 독립적인 테스트 데이터로 만듭니다. 그다음 기존 쿼리와 새 쿼리의 ID 집합 차이를 비교합니다. 건수만 같아도 서로 다른 주문이 빠질 수 있습니다. 데이터가 변하는 환경에서는 동일한 스냅샷이나 고정된 테스트 데이터에서 비교해야 합니다.

## 트레이드오프/주의점

`NOT EXISTS`는 의도를 잘 보여 주지만 무조건 빠른 문법은 아닙니다. 옵티마이저는 여러 형태를 유사한 반조인 계획으로 바꿀 수 있고, 인덱스나 통계가 없으면 느릴 수 있습니다. 실행 계획을 보고 실제 행 수와 추정치 차이가 크면 통계와 데이터 편향을 확인합니다. `LEFT JOIN`은 기존 조회와 결합하기 편하지만 오른쪽 테이블 조건의 위치와 NULL 판정 열을 잘못 선택하기 쉽습니다.

NULL을 제거하는 데이터 정제는 업무 의미를 바꿀 수 있습니다. 미확정 결제와 잘못된 결제를 같은 것으로 취급하지 말고 제약 추가 전 기존 데이터와 입력 경로를 먼저 점검하세요. 정합성이 중요한 청구나 정산에는 테스트 통과뿐 아니라 변경 전후 대상 ID의 차이와 검토 기록이 필요합니다.

## 체크리스트 또는 연습

1. 안쪽과 바깥쪽 비교 열에 NULL이 가능한지 스키마와 실제 데이터 양쪽을 확인했나요?
2. 매칭 없음과 상태 조건을 문장으로 정의하고 NOT EXISTS 안에 정확히 넣었나요?
3. 중복 매칭, NULL, 빈 테이블을 포함한 최소 5개 사례에서 결과 ID를 검증했나요?
4. 운영과 유사한 분포에서 실행 계획, 읽기량, 지연을 변경 전후 비교했나요?
5. 연습: 위 예제에 `(2, 'CANCELLED')`와 `(3, 'ACTIVE')`를 추가할 수 있도록 status 열을 만든 뒤 결과를 직접 예측하고 실행해 보세요.
