---
title: "백엔드 커리큘럼 심화: HTTP 요청 스머글링을 프록시 경계 계약으로 막는 법"
date: 2026-11-04T10:06:00+09:00
lastmod: 2026-11-04T10:06:00+09:00
draft: false
topic: "Backend Security"
tags: ["Backend", "Security", "HTTP", "Reverse Proxy", "Request Smuggling", "Gateway"]
categories: ["Backend Deep Dive"]
module: "backend-security"
study_order: 1500
keywords: ["HTTP request smuggling", "HTTP desync", "reverse proxy security", "Content-Length Transfer-Encoding", "프록시 경계 보안"]
description: "HTTP 요청 스머글링을 헤더 하나의 취약점이 아니라 proxy·gateway·애플리케이션이 요청 경계를 다르게 해석할 때 생기는 계약 실패로 보고, 탐지와 차단 기준을 정리합니다."
summary: "요청 스머글링은 앞단과 뒷단이 한 TCP 연결의 다음 요청 시작점을 다르게 읽을 때 발생한다. 안전한 대응은 프로토콜 정규화·연결 재사용·관측·배포 검증을 같은 경계에서 관리하는 일이다."
key_takeaways:
  - "위험은 Content-Length 또는 Transfer-Encoding의 존재 자체가 아니라, 서로 다른 hop이 메시지 끝을 다르게 판정할 때 발생한다."
  - "edge, load balancer, service mesh, 애플리케이션 서버의 parser와 HTTP 변환 경로를 하나의 inventory로 관리해야 한다."
  - "모호하거나 중복된 framing 헤더는 upstream에 보내기 전에 거절하고, HTTP/2에서 HTTP/1.1로 내려가는 경계도 시험해야 한다."
  - "차단 규칙은 정상 트래픽의 호환성과 함께 canary에서 계측한 뒤 확대해야 한다."
learning_refs:
  - title: "Trusted Proxy와 Client IP 경계"
    href: "/learning/deep-dive/deep-dive-trusted-proxy-client-ip-boundary-playbook/"
    description: "전달 헤더를 누구의 주장으로 신뢰할지 정하는 원칙을 요청 경계에도 적용합니다."
  - title: "HTTP 응답 압축과 캐시 안전성"
    href: "/learning/deep-dive/deep-dive-http-response-compression-cache-safety-playbook/"
    description: "중간 계층이 HTTP 표현을 바꿀 때 캐시와 보안 계약을 함께 검증하는 방법입니다."
  - title: "End-to-End Deadline과 Cancellation"
    href: "/learning/deep-dive/deep-dive-end-to-end-deadline-cancellation-playbook/"
    description: "연결·요청·upstream timeout을 한 요청 수명주기로 나누는 기준입니다."
---

리버스 프록시 앞에 TLS 종료를 두고 뒤에 gateway와 애플리케이션 서버를 붙이면 대부분의 요청은 무난히 흐릅니다. 문제는 각 계층이 “이 바이트가 하나의 요청에서 어디까지인가”를 다르게 읽을 때입니다. 어떤 계층은 `Content-Length`를 따르고, 다른 계층은 `Transfer-Encoding: chunked`를 따르거나 중복 헤더를 합치는 방식이 다르면, 공격자는 앞단에는 정상처럼 보이는 바이트 뒤에 뒷단만 읽는 요청을 숨길 수 있습니다. 이를 HTTP 요청 스머글링, 또는 desynchronization이라고 합니다.

이 문제는 controller의 입력 검증만으로 막기 어렵습니다. 앞단이 이미 잘못된 경계로 연결을 재사용했을 수 있기 때문입니다. [trusted proxy 경계](/learning/deep-dive/deep-dive-trusted-proxy-client-ip-boundary-playbook/), [응답 압축·캐시 안전성](/learning/deep-dive/deep-dive-http-response-compression-cache-safety-playbook/), [end-to-end deadline](/learning/deep-dive/deep-dive-end-to-end-deadline-cancellation-playbook/)처럼 각 hop의 해석을 명시하고, 모호함을 전달하지 않는 방식으로 다뤄야 합니다.

## 이 글에서 얻는 것

- `Content-Length`, `Transfer-Encoding`, 중복 헤더, HTTP 버전 변환이 왜 요청 경계 문제로 이어지는지 설명할 수 있습니다.
- edge부터 application server까지 어떤 설정과 라이브러리 버전을 목록화해야 하는지 알 수 있습니다.
- 정상 요청을 훼손하지 않으면서 모호한 framing을 거절하는 운영 순서를 설계할 수 있습니다.
- 탐지 로그, synthetic probe, canary 기준을 사용해 차단 규칙을 검증하는 방법을 얻습니다.

## 핵심 개념/이슈

### 1) 위험한 것은 헤더의 존재가 아니라 해석 불일치다

HTTP/1.1에서 body의 길이는 보통 `Content-Length` 또는 chunked encoding으로 정해집니다. 정상 구현은 둘이 모순되거나 같은 종류의 길이 헤더가 여러 개일 때 요청을 거절해야 합니다. 실제 경로에는 CDN, WAF, L7 load balancer, service mesh, framework server가 겹쳐 있고, 오래된 parser나 호환성 옵션이 헤더를 다르게 정규화할 수 있습니다. 앞단이 요청을 짧게 끝났다고 보고 다음 클라이언트 요청을 같은 upstream 연결로 보내면, 뒷단은 앞 요청에 남은 바이트를 다음 요청의 시작으로 취급할 수 있습니다.

| 관측 조건 | 위험 | 기본 조치 |
| --- | --- | --- |
| `Content-Length`와 `Transfer-Encoding`가 함께 존재 | 앞·뒤단 우선순위 차이 | edge에서 4xx로 거절, upstream 전달 금지 |
| 서로 다른 값의 `Content-Length` 반복 | 병합·첫 값·마지막 값 처리 차이 | 요청 전체를 거절하고 형태만 기록 |
| 비정상 공백·대소문자·obs-fold 계열 헤더 | parser별 정규화 차이 | 표준 형식만 허용, parser upgrade 확인 |
| HTTP/2 종료 후 HTTP/1.1 upstream 변환 | protocol downgrade 중 framing 재생성 | 변환 경로 전용 probe와 버전 고정 |

“모든 `Transfer-Encoding`를 없애자”는 처방은 충분하지 않습니다. streaming upload나 legacy upstream이 실제로 어떤 framing을 필요로 하는지 먼저 알아야 합니다. 목표는 기능을 임의로 없애는 일이 아니라 **한 요청을 표현하는 방법을 경계마다 하나로 정규화하고, 애매한 표현을 fail-closed로 처리하는 것**입니다.

### 2) HTTP/2가 앞에 있다고 자동으로 안전해지지 않는다

클라이언트가 HTTP/2로 edge와 통신하면 frame 길이가 명확하므로 HTTP/1.1의 고전적인 모호성은 줄어듭니다. 그러나 edge가 HTTP/1.1 upstream으로 연결하거나 내부 proxy가 연결 풀을 재사용하면 번역 경계가 다시 생깁니다. header 이름 정규화, 금지된 connection-specific header 제거, body 길이 생성, request trailer 처리가 모두 변환 구현에 달려 있습니다.

따라서 인터넷 공개 endpoint만 검사하지 말고 `client → CDN/WAF → gateway → mesh → app server`처럼 실제 경로를 그리세요. health check, admin endpoint, webhook receiver, 업로드 API가 다른 route 또는 다른 upstream pool을 쓰는지도 분리해야 합니다. 특정 API만 HTTP/1.1 fallback을 허용한다면 그 사실이 가장 우선적인 시험 대상입니다.

### 3) 연결 재사용이 영향 범위를 키운다

스머글링은 한 요청이 실패하는 문제에서 끝나지 않을 수 있습니다. 뒤에 연결된 다른 사용자의 요청이 잘못된 앞 요청의 잔여 바이트와 섞이면 cache poisoning, 인증 문맥 혼선, 응답 queue 오염처럼 보이는 현상으로 번질 수 있습니다. 재현이 간헐적인 이유도 connection pool, 동시성, upstream keep-alive 상태에 의존하기 때문입니다.

incident 조사에서 application access log만 보고 “정상 200”이라고 결론 내리면 안 됩니다. edge request ID, upstream connection ID(가능한 범위), protocol version, 거절 사유, upstream retry를 연결해 봐야 합니다. 개인정보나 cookie 원문을 로그에 남기지 말고 헤더 이름·중복 개수·정규화 결과·요청 길이 버킷만 보존하세요.

## 실무 적용

### 1) 요청 경계 inventory부터 만든다

먼저 공개 ingress와 내부 hop을 표로 기록합니다. 각 행에는 제품과 버전, listener protocol, upstream protocol, keep-alive 사용 여부, header normalization 규칙, 배포 owner를 둡니다. 추측으로 “우리 gateway가 처리할 것”이라고 적지 말고 실제 config와 runtime version을 기준으로 채웁니다.

우선순위는 다음 순서가 적절합니다.

1. 로그인·결제·관리자 API처럼 인증 문맥이 중요한 공개 HTTP/1.1 경로
2. CDN/WAF에서 HTTP/2를 받고 내부에서 HTTP/1.1로 변환하는 경로
3. 오래된 proxy library, custom gateway, service mesh sidecar가 섞인 경로
4. webhook·파일 업로드처럼 body와 keep-alive를 함께 많이 쓰는 경로

프록시가 중복 또는 충돌하는 framing을 거절하는지, 거절한 요청을 upstream으로 한 바이트도 보내지 않는지 확인합니다. 초기 운영 기준으로는 공개 edge에서 해당 형태의 요청을 **항상 400 또는 431로 끝내고**, 정상 client에서 같은 오류 비율이 기준선보다 0.1%p 이상 늘면 확대를 멈추는 식으로 둘 수 있습니다. 숫자는 서비스의 오류 예산에 맞춰 조정하되, 차단·관측·rollback 기준은 함께 정해야 합니다.

### 2) 테스트는 단일 서버가 아니라 실제 체인을 통과시킨다

application server에 직접 보낸 malformed 요청이 거절됐다고 전체 경로가 안전한 것은 아닙니다. staging에서 production과 같은 protocol 변환과 connection reuse를 켠 뒤, 허용·거절 fixture를 edge로 보냅니다. 보안 테스트 도구의 payload를 그대로 production에 반복 발사하기보다 테스트 계정·전용 route·낮은 동시성에서 먼저 header 조합별 응답과 upstream access log의 일치 여부를 봐야 합니다.

최소 fixture는 네 가지입니다. 정상 `Content-Length` body와 정상 chunked body, `Content-Length`와 `Transfer-Encoding`가 공존하는 요청, 값이 서로 다른 중복 `Content-Length` 요청, HTTP/2 ingress에서 HTTP/1.1 upstream으로 가는 동일 endpoint 요청입니다. 기대 결과는 특정 응답 코드 하나가 아닙니다. 모호한 요청은 edge에서 거절되고, upstream에 route log나 side effect가 없고, 같은 pool의 뒤 요청이 정상 처리돼야 합니다. 이 세 조건이 맞아야 요청 경계가 닫혔다고 볼 수 있습니다.

### 3) 배포·관측·복구를 같은 runbook에 둔다

proxy upgrade나 WAF rule 변경은 normalizer 자체를 바꾸므로 security patch이면서 traffic change입니다. canary pool 하나에서 먼저 모호한 header 거절 수, 4xx 비율, upstream reset, client protocol 분포를 봅니다. 15~30분의 짧은 창이라도 baseline과 비교해 오류가 급증하지 않고 synthetic fixture가 모두 통과했을 때만 범위를 넓히세요.

대시보드는 `framing_rejected_total`을 header 종류와 edge route로, `upstream_request_started_total`을 별도로 보여 주는 편이 좋습니다. 전자는 늘어도 후자가 늘지 않아야 정상입니다. 특정 SDK 업데이트 뒤 `Transfer-Encoding` 거절이 급증한다면 공격 단정 대신 client 호환성 문제를 먼저 확인합니다. 반면 로그인 route와 connection reset이 동반되면 해당 upstream pool의 keep-alive를 임시로 좁히고 owner가 config·version을 대조하도록 escalation을 둡니다.

## 트레이드오프/주의점

엄격한 parser와 header 거절은 오래된 SDK, 사내 proxy, 특수한 streaming client를 깨뜨릴 수 있습니다. 그렇다고 legacy 호환성을 이유로 모호한 framing을 그대로 통과시키면 보안 경계를 열어 둔 채 재발했을 때 원인을 찾기 어려워집니다. 예외가 필요하면 전역 완화가 아니라 인증된 내부 route, 명시적인 client 버전, 만료 시각, owner를 갖는 좁은 예외로 만드세요.

connection reuse를 전부 끄는 것은 빠른 완화일 수 있지만 latency·소켓·TLS 비용을 크게 올릴 수 있습니다. 그것은 근본 수정이 아니라 incident containment입니다. parser와 proxy를 호환되는 버전으로 맞추고 불명확한 요청을 앞단에서 거절한 뒤에만 keep-alive 정책을 정상화해야 합니다. scan 도구의 “안전” 결과도 한 시점의 configuration만 뜻하므로, CDN·ingress·sidecar·upstream library 변경마다 fixture를 release gate에서 다시 실행해야 합니다.

## 체크리스트 또는 연습

- [ ] 공개 route별 `client → edge → upstream` protocol과 connection reuse 여부를 기록했다.
- [ ] `Content-Length`·`Transfer-Encoding` 충돌, 중복 길이 헤더, 비표준 whitespace를 edge에서 거절한다.
- [ ] 거절된 framing 요청이 upstream route나 데이터 변경을 만들지 않는지 확인했다.
- [ ] HTTP/2-to-HTTP/1.1 변환 경로와 admin·webhook·upload 경로를 별도 시험했다.
- [ ] 로그에는 cookie·body 원문 대신 헤더 형태, 길이 버킷, request ID, 거절 지표만 남긴다.
- [ ] canary의 4xx·reset·upstream 시작 수가 기준을 넘으면 확대를 중단할 기준이 있다.
- [ ] legacy 예외에는 route, client 조건, owner, 만료 시각이 있다.

연습으로 실제 요청 경로 하나를 골라 각 hop의 HTTP 버전과 keep-alive 정책을 적어 보세요. 그 뒤 staging edge에 중복 `Content-Length` 요청을 한 번 보내고 edge 거절 로그와 upstream 로그를 대조합니다. upstream에 흔적이 남는다면 controller 코드를 고치기 전에 proxy 경계의 정규화 규칙부터 확인해야 합니다.

## 관련 글

- [Trusted Proxy와 Client IP 경계](/learning/deep-dive/deep-dive-trusted-proxy-client-ip-boundary-playbook/)
- [HTTP 응답 압축·캐시 안전성](/learning/deep-dive/deep-dive-http-response-compression-cache-safety-playbook/)
- [End-to-End Deadline과 Cancellation](/learning/deep-dive/deep-dive-end-to-end-deadline-cancellation-playbook/)
