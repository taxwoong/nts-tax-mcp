# 데이터 소스 사양서 — 호출 가능 목록 정리

`nts-tax-mcp` 서버가 다루는 세 데이터 소스의 실제 호출 가능 범위, 컬렉션/카테고리 목록,
반환 필드, 코드표를 실측 기반으로 정리한 문서입니다. NTS/OLTA는 2026-07 조사 기준,
law.go.kr(법제처)은 2026-08 서버컴퓨터 이전 시 `server_ext.py`로 통합된 내용 기준입니다.

---

## 1. 국세법령정보시스템 (taxlaw.nts.go.kr)

### 호출 방식
- 엔드포인트: `POST https://taxlaw.nts.go.kr/action.do`
- 요청: `actionId=ASEISA001MR01` + `paramData`(JSON)
- 응답: **JSON** (구조화된 데이터, 파싱 안정성 높음)
- 인증: JSESSIONID 쿠키 (검색화면 GET 1회로 확보)

### 호출 가능한 컬렉션 (7개)

| 컬렉션 코드 | 한글명 | 내용 | MCP 도구에서의 키 |
|---|---|---|---|
| `question` | 질의 | **사전답변 + 서면질의 + 질의회신** (국세청/기재부) | `ruling` |
| `precedent` | 판례 | **조세심판원 심판(국세) + 국세청 심사·이의·적부 + 법원판례(1심~대법원)** | `precedent` |
| `statute` | 법령 | 세법 조문·기본통칙·집행기준·국세청 훈령·고시·조세조약의 **검색 조각**(조문 전체가 아님 — 정확한 문안은 `law_article_as_of`). 제목·요약·구분은 v5.8에서 채움, 종류 필터는 v5.9 (아래 표) | `statute` |
| `appendForm` | 별표서식 | 별표·서식 | `form` |
| `formerLibrary` | 전자도서관 | 구 법령해석 자료 · 연도별 책자(세목별 집행기준·세법해석 사례집 등, `LBL1_NM`=책자) | `old_ruling` |

### statute 컬렉션 내 문서 종류 (2026-10-18 실측)

검색 요청 `paramData.mainIdCtl`에 `MAIN_ID`를 넣으면 서버가 그 종류만 돌려준다(`total_count`도 그 종류 기준).
**`mainIdCtl`은 요청 전체에 걸려** 같은 요청의 다른 컬렉션(`question`·`precedent` 등)이 0건이 되므로,
`statute_types`를 쓰면 `statute`만 따로 요청한다. 없는 ID(`BM001` 같은 앞부분만, `BM021_02` 등)는 0건.

| `statute_types` 값 | `MAIN_ID` | `LBL1_NM` | 본문(`TEXT_KRN_CNTN`) |
|---|---|---|---|
| 법령 | `LBM001_999` | 법령 | 있음(일부 조각은 없음) |
| 기본통칙 | `BM001_04` | 통칙 | 있음 — HTML 이스케이프된 채 옴 |
| 집행기준 | `BM001_05` | 집행 | **없음** — 번호·제목(`TEXT_KRN_NM`, 예: `41-0-1 부당행위계산`)만. 검색어 6개로 나온 44건 전부. 본문은 책자에서 채움(아래) |
| 훈령 | `BM021_03` | 훈령 | 있음 |
| 고시 | `BM021_01` | 고시 | 있음 |
| 조세조약 | `BL027_00` | 조약 | 있음 |

집행기준 본문은 검색 응답에 없고, 문서번호도 없어 붙임 조회(`nts_ruling_get_full_text`)로도 못 읽는다.
본문은 `formerLibrary`의 연도별 집행기준 책자(붙임 파일) 쪽에만 있다 → 아래 "집행기준 책자"로 받아 채운다 (v5.9).

### 집행기준 책자 — 전자도서관(formerLibrary) PDF (2026-10-18 실측, `nts_enforcement.py`)

- 목록: `formerLibrary`에서 `집행기준` 검색 → 147건 = **12종 × 판**(2014·2017·2018·2020·2022·2024). 책 이름은
  `NTST_PLCN_BK_TTL`, 판은 `PLCN_DT`, 파일은 `NTST_FLE_ID`. 최신판은 12종 모두 **2024.10.31**.
- 내려받기: 붙임 전문과 같은 2단계(`ACMCMA001MR02` 메타 → `fleDwldUri`). 전부 **PDF**, 권당 2~7MB(합계 약 55MB),
  60~232쪽. 12권 받기+쪼개기 약 90초.
- **'종합부동산세 집행기준'과 '증권거래세 집행기준'은 같은 파일**(SHA-1 같음)인 합본이다. 그 밖의 합본: '개별소비세,
  인지세, 주세, 주류면허법', '국제조세'(국조법·법인세법·소득세법 3부). 합본은 법마다 번호가 1-0-1부터 다시 시작한다.
- 항목 수: 3,536건(합본 중복 뺌), 14개 법. 국세청 검색의 집행기준 1,613건(검색어 36개로 모은 것) 전부가 책자 항목과
  맞고(제목 일치 1,602건, 나머지는 검색 쪽 오탈자·책자 쪽 줄바꿈), 본문을 채울 수 있다.
- **국세청 검색이 법을 잘못 단 항목**: 주류면허법 항목 28건이 `국세기본법`으로, 국제조세 책의 법인세법 65건·소득세법
  14건이 `국제조세조정에 관한 법률`로 붙어 있다. 번호만으로 찾으면 엉뚱한 항목(예: 국세기본법 12-0-1 '송달의 효력발생'
  ↔ 주류면허법 12-0-1 '면허의 양도･대여')이 나오므로 제목을 먼저 맞춘다.
- 번호 형식: `법 조문-시행령 조문-일련번호`(0 = 해당 시행령 조문 없음). 가지번호(`88-152의3-1`), 일련번호 가지(`44-0-3의2`),
  법 조문 범위(`75∼75의9-0-1` — 검색 쪽은 `75-75의9-1`로 적음)가 있다.
- PDF 구조(글꼴 이름은 책마다 달라 — 법인세 책은 전부 `Haansoft Batang` — 글자 크기·위치로 가른다): `집행기준` 표시 12pt,
  번호 11.5pt(조각이 `88-152`·`의`·`3-1`로 갈라져 오기도 함 — 번호는 추출 텍스트에서 읽음), 제목 12pt(번호와 같은 줄,
  길면 다음 줄로), 본문 11.5pt 이하, 절 제목 12pt(표시 바로 윗줄). 본문 속 인용 `(집행기준 15-6-7)`은 본문 글자 크기라
  표시와 구분된다. 홀수 쪽 머리글은 장·부 이름(`✲ 인지세 _55`), 짝수 쪽 머리글은 책 제목. 합본의 부는 짝수 쪽에서
  시작하기도 해 부 첫 줄(`✲증권거래세`)로도 가른다. 끝의 신구조문 대비표·뒤표지는 뺀다.
- 갱신: 판(`PLCN_DT`)·`file_id`가 같으면 받지 않는다. 새로 쪼갠 건수가 이전의 절반 아래면 형식이 바뀐 신호로 보고 옛 것을 둔다.
| `intEpn` | 국제해설 | 국제조세 해설 (검색시 대부분 0건) | `intl` |
| `hometaxCnslThan` | 홈택스 상담사례 | 홈택스 Q&A | `hometax` |

### question 컬렉션 내 문서유형 (NTST_DCM_CL_NM)

| 문서유형 | 의미 | 샘플 문서번호 |
|---|---|---|
| 질의 | 서면질의·질의회신 | 서면-2019-법규재산-4276, 기획재정부 재산세제과-73 |
| 사전 | 사전답변 | 사전-2026-법규국조-0669 |

### precedent 컬렉션 내 문서유형 (NTST_DCM_CL_NM)

| 문서유형 | 의미 | 샘플 문서번호 |
|---|---|---|
| 심판 | 조세심판원 심판결정례 (국세) | 조심-2025-인-2268 |
| 심사 | 국세청 심사청구 결정례 | 심사-양도-2021-0067 |
| 이의 | 이의신청 결정례 | 이의-부산청-2024-0105 |
| 적부 | 과세전적부심사 결정례 | 적부-국세청-2024-0265 |
| 판례 | 법원 판결 | 아래 코드표 참조 |

### 출처기관 코드 (NTST_DCM_SRCS_ORGN_CL_CD)

| 코드 | 기관 |
|---|---|
| 01 | 국세청 |
| 02 | 기획재정부 |
| 03 | 법제처 |
| 04 | 조세심판원 |
| 51 | 지방법원 (1심) |
| 52 | 행정법원 |
| 53 | 고등법원 |
| 54 | 대법원 |

### 항목별 주요 반환 필드

| 서버 원본 필드 | MCP 반환 키 | 설명 |
|---|---|---|
| TTL | title | 제목 |
| NTST_DCM_CL_NM | doc_type | 문서유형 (질의/사전/심판/심사/이의/적부/판례) |
| NTST_DCM_DSCM_CNTN | doc_no | 문서번호/사건번호 |
| NTST_DCM_SRCS_ORGN_CL_CD | source_org | 출처기관 (코드→한글 변환) |
| DCM_RGT_DTM_S / DATE | date | 문서일자 (YYYYMMDD) |
| NTST_TLAW_CL_NM | tax_type | 세목명 |
| GIST_CNTN | summary | 요지 |
| CNTN | content | **전문이 아님** — 심판·심사는 전건 `"결정내용은 붙임과 같습니다."` 상수(15자). 질의·사전은 짧은 회신문 |
| FILE_CN | detail_content | **전문이 아님** — 검색엔진이 잘라주는 검색어 주변 500~900자 스니펫(앞뒤에 `...`) |
| DOC_ID | doc_id | 내부 문서 ID |
| NTST_FLE_ID | file_id | **붙임 파일 ID — 결정 이유·사실관계 전문은 여기에만 있다** (아래 참조) |

### 붙임(첨부) 전문 조회 — 2단계 (2026-09-10 확인)

검색 API는 본문을 주지 않는다. 결정문·판결문의 실제 내용(주문·처분개요·청구주장·
처분청 의견·심리 및 판단, 질의회신의 사실관계)은 전부 붙임 HWP 파일에 들어 있다.

```
NTST_FLE_ID (검색 응답에 이미 포함)
  ① POST /action.do  actionId=ACMCMA001MR02  paramData={"fleId": "..."}
       → fleDwldUri = /downloadFile.do?fleId=...&fleSn=...
         (fleXsnNm=hwp, fleSz=120~300KB, orcFleNm은 대개 공백)
  ② GET  {fleDwldUri}   (Referer: 검색화면 필요)
       → HWP 5.0 = OLE 복합문서 (매직 D0 CF 11 E0 A1 B1 1A E1)
  ③ hwp_text.extract_text() — BodyText/Section* zlib(-15) 해제 후
     HWPTAG_PARA_TEXT(67) 레코드에서 문단 텍스트 추출
```

- `fleSn`(파일 일련번호)은 ①로만 얻을 수 있어 2회 요청이 불가피하다.
- `ACMCMA001MR02`는 사이트 `/js/common/common.js`의 파일 컴포넌트가 쓰는 액션이다.
- 실측(12건, 판례·심판·심사·사전·질의 / 2000년~2026년 문서): **전건 성공**.
  추출 분량은 1,800~17,400자로 스니펫 대비 8~28배.
- 실측 2차(2026-09-30, 197건 / 1964년~2026년): **전부 HWP 5.0**, 배포용·암호 문서 0건,
  자동 문단번호는 사실상 미사용(2건, 글머리표). 데이터 표(2행·2열 이상)가 있는 문서 31건(16%) —
  심사 결정문은 31%(세액 비교표). 글자 없는 빈 HWP 12건(주로 1960~70년대 질의, 일부 기재부 회신) —
  이 경우 회신은 검색 응답 `CNTN`에 들어 있다.
- 표: `CTRL_HEADER('tbl ')` > `TABLE`(오프셋 4: 행·열 수 UINT16×2) > 셀마다 `LIST_HEADER`
  (오프셋 8: 열·행·열병합·행병합 UINT16×4) 뒤에 그 셀의 문단이 **같은 level로** 이어진다.
  v5.6부터 Markdown 표로 복원한다(아무 칸도 가르지 않는 격자선은 지우고, 행 절반 이상이
  모든 열로 갈린 표만 데이터 표로 본다 — 38열 격자에 칸을 병합해 만든 서식형 표 제외).
- MCP 도구: `nts_ruling_get_full_text` (v5.5)

### 지원되는 검색 옵션 (서버측)
- 정렬: `SCORE/DESC`(정확도), `DCM_RGT_DTM/DESC·ASC`(문서일자)
- 페이지네이션: `startCount`, `viewCount`
- **주의**: 기간 필터를 서버에 직접 전달하는 파라미터는 확인되지 않음 (통합검색 화면에 기간 UI 자체가 없음).
  MCP 도구의 `date_from/date_to`는 결과 수신 후 클라이언트단에서 필터링.
- 세목 서버측 필터(`ntstTlawClCdList`): 코드 매핑표 미확정 → 클라이언트단 `tax_type_filter` 사용.

### 이 시스템에 **없는** 것
- 지방세(취득세·재산세 등) 사건 — 조세심판원 결정례도 국세 사건만 색인됨
- 감사원 심사청구

---

## 2. 지방세법령정보시스템 (olta.re.kr)

### 호출 방식 (v5.15 — 카테고리별 목록 화면으로 이전)
- **v5.14까지의 통합검색(`/search/PU_0003_search.jsp`)은 robots.txt가 막는 경로라 v5.15에서 쓰지 않는다**
  (2026-12-08 확인: `Disallow: /e-book/, /search/, /mobile/, /video/`). 지금은 허용 경로인 카테고리별 목록 화면과
  세목별검색을 부른다.
- 목록: `POST https://olta.re.kr/explainInfo/<목록화면>.do` — 폼 `searchType=1, detailSearchIsOnOff=on, query,
  startCount(10건 단위), sort(RANK/DATE), collection, startDate/endDate(YYYY.MM.DD), searchField=ALL, range=ALL`.
  응답은 **HTML**(`p.count span` 총건수, `ul.search_out > li` 항목). 카테고리별 화면은 아래 코드표.
- 자치단체 질의회신: `GET /itemInfo/taxItemInfoList.do?menuNo=10010000&upperMenuId=10000000&lawItem=80000&taxNo=`
  (전 세목) `&srchWrd=&sdate=&edate=(YYYYMMDD)&pageIndex=&pageUnit=10&taxItemInfoAlign=0`(최신순). 약 3,700건, 최신 2021년.
- 카테고리는 동시에(4개 스레드) 부르고, 실패한 카테고리만 status를 PARSE_ERROR/UPSTREAM_ERROR로 표시한다.
- 주의: `www.olta.re.kr`은 일부 환경에서 DNS 문제 발생 → **`olta.re.kr`(www 없이) 사용**

> 아래 '카테고리'·'반환 필드'·'검색 옵션' 표는 v5.14까지의 통합검색 기준 기록이다. v5.15 기준:
> 7개 카테고리(아래 6개 + `local_gov_ruling` 자치단체 질의회신) 모두 페이지·기간·정렬을 지원하고(카테고리당 최대 10건/쪽),
> 모든 카테고리의 본문을 `olta_get_detail`로 본다(법원판례 doc_id는 `관계번호_문서번호` 두 숫자).

### 호출 가능한 카테고리 (6개, 통합검색 결과 화면 기준)

| MCP 키 | 화면 표기 (p.se_title) | 내용 | 문서번호 예시 |
|---|---|---|---|
| `tax_tribunal` | 조세심판원 결정례 | 조세심판원 결정 (지방세) | 조심2026지0284 |
| `audit` | 감사원 결정례 | 감사원 심사청구 결정 | 감심2022-433 |
| `constitutional` | 헌법재판소 결정례 | 헌재 결정 | 2017헌바363 |
| `court` | 법원판례 | 대법원 + 하급심 판결 | 서울고등법원 2023구합50233 |
| `mole_ruling` | 법제처해석 | 법제처 유권해석 | 법제처24-0772 |
| `moi_ruling` | 행정안전부 유권해석 | 행안부 유권해석 | 부동산세제과-1666 |

**참고**: 사이트 내부 코드표에는 "자치단체 질의회신"(코드 80000)이 정의되어 있으나,
**통합검색 결과 화면에는 카테고리로 노출되지 않아 현재 호출 불가**. 별도 목록 페이지가
있는지는 추후 조사 대상.

### 항목별 반환 필드

| MCP 반환 키 | 설명 | 비고 |
|---|---|---|
| title | 제목 | |
| doc_no | 사건번호 | |
| date | 날짜 (YYYYMMDD로 정규화) | 법원판례는 원본이 2025.08.14 형식 → 변환됨 |
| tax_type | 세목 (취득세/재산세/등...) | |
| result | 처리결과 (기각/합헌/처분청 승소 등) | 심판·헌재·법원만 제공, 유권해석은 null |
| summary | 요지 (미리보기 텍스트) | 법원판례는 빈 경우 많음 |
| doc_id | 팝업 문서 ID | 상세 페이지 접근용 (팝업 URL 미구현) |
| court_level | 법원 급 (대법원/하급심) | 법원판례에만 존재 |

### 지원되는 검색 옵션
- **키워드 검색만 지원** (통합검색 미리보기 방식)
- 카테고리당 **미리보기 3건**만 반환됨 — `view_count`를 크게 줘도 3건 초과 확보 불가
- 정렬/기간/페이지네이션: 통합검색 단계에서는 미지원
  (각 카테고리의 전용 목록 페이지 `~List.do`에 상세검색 폼이 존재하므로, 페이지네이션이
  필요하면 그쪽 엔드포인트를 추가 분석해야 함 — 다음 개선 후보 1순위)

### 이 시스템에 **없는** 것
- 국세(양도세·법인세·부가세 등) 사건
- 행안부 유권해석 외의 사전답변류 (지방세는 사전답변 제도 운영 방식이 다름)

---

## 3. 국가법령정보센터 law.go.kr Open API (`server_ext.py`에서만 노출)

### 호출 방식
- 베이스: `http://www.law.go.kr/DRF`
- 검색: `GET lawSearch.do` / 본문: `GET lawService.do`
- 요청: `OC`(기관코드, 환경변수 `LAW_API_OC` — law.go.kr 가입 시 발급, 필수) + `type=XML` + `target`(대상 구분) 등
- 응답: **XML** (JSON 지원이 target마다 들쭉날쭉해 XML로 통일 후 정규식으로 경량 파싱)
- 인증: **IP 화이트리스트**. `open.law.go.kr` → OpenAPI 신청내역에 서버 공인 IP를
  사전 등록해야 하며, 미등록 IP는 응답 앞부분에 "인증"+"실패" 문자열이 포함되어
  클라이언트가 이를 감지해 명시적 오류로 변환한다 (`LawGoKrError`).

### `target`별 MCP 도구 매핑 (8개)

| `target` | 내용 | 대응 MCP 도구 |
|---|---|---|
| `prec` | 판례 (대법원·하급심) | `court_case_search`, `court_case_detail` |
| `expc` | 법령해석례 | `law_interpretation_search` |
| `law` | 현행 법령 검색 / MST 공포 당시 원문 (개정이유·개정문, 과거 기준일 대조용 공포본_참고, 시행 전 개정의 부칙, 통합본 폴백) | `law_history_search`(current_only), `law_revision_reason`, `law_article_as_of`(과거 기준일 대조), `law_addenda_search`(시행 전 개정·mst 헤더) |
| `eflaw` | 법령 연혁(전체 시행본 목록 — 이름 검색은 그 이름 시절만 주므로 개명된 법은 `LID=<법령ID>`로 보강, v5.8) / 시행본(MST + 시행일자)의 **시행일 기준 통합본** (v5.7.2) | `law_history_search`, `law_article_as_of`·`law_article_diff`·`law_addenda_search` 내부 |
| `admrul` | 행정규칙 (훈령·예규·고시 — **기본통칙·집행기준은 없음**: '기본통칙'·'통칙'·'법인세법 기본통칙' 검색 0건, 2026-10-18) | `admin_rule_search` |
| `trty` | 조약 (조세조약 포함) | `treaty_search` |
| `ordin` | 자치법규 (조례·규칙) | `ordinance_search` |
| `ttSpecialDecc` | 조세심판원 특별행정심판재결례 — 조세심판원·옛 국세심판원(국심) 결정 141,627건(2026-11-23), 국세·지방세(조심YYYY지) 함께, 최신 의결분이 열흘 안쪽에 반영. **국세법령정보시스템에 없는 심판례가 있다**(조심 2020중2305). 검색은 `search=1` 사건명(청구번호 포함)·`2` 본문, `sort=ddes` 최신순, 의결일 범위 `rslYd`. 청구번호 검색어는 붙여 써야 걸림('2020중2305' O, '2020-중-2305' X) (v5.10) | `tax_tribunal_decision_search`, `nts_ruling_get_by_doc_no`·`nts_ruling_get_full_text`·`verify_citations` 보충 조회 |

### 항목별 주요 반환 필드

| 대상 | 목록 조회 필드 | 본문 조회 필드 |
|---|---|---|
| 판례(`prec`) | 판례일련번호, 사건명, 사건번호, 법원명, 선고일자, 판결유형, 사건종류명 | 판시사항, 판결요지, 참조조문, 참조판례, 판례내용 |
| 법령해석례(`expc`) | 해석례일련번호, 안건명, 안건번호, 회신기관, 회신일자 | 질의요지, 회답, 이유 |
| 법령(`law`/`eflaw`) | 법령명, 법령ID, MST(법령일련번호), 시행일자, 공포일자, 공포번호, 제개정구분 | 조문 원문(조번호 기준 슬라이스, 〈개정 …〉 주석 보존), 조문제목, 시행예정_부분, 공포본_참고 (조문시행일자는 공포 당시 원문 경로에서만 — 통합본에서는 늘 시행본 시행일자라 뺌, v5.7.2) |
| 법령 부칙(시행본 통합본 내 `<부칙단위>`) | 공포일자, 공포번호, 시행일 요약 (헤더 `<조문시행일자문자열>` = 그 MST 공포 당시의 조문별 시행일) | 부칙 전문 (시행일·적용례·경과조치), 조문 언급 항 발췌 |
| 행정규칙(`admrul`) | 일련번호, 행정규칙명, 종류, 소관부처, 발령일자, 발령번호, 시행일자 | 본문 전체(길이 포함) |
| 조약(`trty`) | 조약일련번호, 조약명, 조약구분, 서명일자, 발효일자 | 본문 전체(길이 포함) |
| 조세심판원 재결례(`ttSpecialDecc`) | 특별행정심판재결례일련번호, 사건명, 청구번호(예: '조심 2020중2305'), 의결일자(YYYY.MM.DD), 재결청, 재결구분명('조세'), 데이터기준일시 | 사건명, 의결일자(YYYYMMDD), 세목, 재결요지, 따른결정, 참조결정, 주문, 청구취지, 이유(처분개요·청구주장·처분청의견·심리및판단), 관련법령 — **본문 응답의 청구번호·사건번호는 빈칸**이라 목록 행의 청구번호를 덧붙인다 |
| 자치법규(`ordin`) | 일련번호(=MST), 자치법규ID, 자치법규명, 지자체, 공포일자, 시행일자, 제개정구분 | 본문(조문+부칙, 길이 포함, `max_chars`/`start_char`로 이어 읽기). **본문은 `lawService target=ordin&MST=<일련번호>`** — `ID=`는 자치법규ID라 다른 번호 체계 (v5.8) |

### 도구별 구현 특이사항 (실측)
- **`court_case_search`**: `search=2`(본문 포함 검색), `curt`(법원 필터), `prncYd`(선고일자
  범위, 미지정시 `19450815~20991231`)로 동작.
- **`law_article_as_of`**: `eflaw`로 연혁 시행본 목록을 받아 `as_of_date` 이하 최대
  시행일자 행(MST + 시행일자)을 고른 뒤, `lawService target=eflaw&MST=…&efYd=<그 행의 시행일자>`로
  **시행일 기준 통합본**을 받아 `<조문번호>` 태그 **위치 기준 순차 슬라이스**로 조문을
  잘라낸다 (단순 `<조문>…</조문>` 정규식은 실패함을 확인, 2026-07-21). 가지조문(`104의3`
  형식)도 `<조문가지번호>`로 매칭. `law_id`를 안 주면 이름이 정확히 같은 법령으로 좁힌다.
  **통합본으로 바꾼 이유 (v5.7.2, 2026-10-09 실측)**: `target=law&MST=…`는 그 MST가 공포될
  당시의 원문이라, 같은 MST가 더 늦은 시행일자 행(단계 시행·타법개정의 늦은 시행일)으로
  현행이 되면 그 MST보다 늦게 공포됐지만 이미 시행된 개정이 통째로 빠지고, 아직 시행 전인
  문안은 미리 들어 있었다. 오늘 기준 전 조문 대조에서 소득세법 23개(제59조의2 '8세 이상' vs
  통합본 '13세 이상' 등), 조세특례제한법 19개, 상속세 및 증여세법 10개(2025.12.23 개정 누락),
  부가가치세법 4개 조문이 달랐다. 늦게 공포된 개정이 없는 법령도 시행 전 문안이 섞여 법인세법 5개,
  국세기본법 2개, 지방세법 2개, 소득세법 시행령 17개, 법인세법 시행령 5개가 달랐다. 통합본으로
  바꾼 뒤 이 10개 법령 전 조문(2,460개)에서 0개.
  통합본의 성질(실측): 같은 시행일자 행은 MST가 달라도 문안이 같다 · 부칙은 그날까지 시행된
  개정의 것만 있다 · 조문 일부만 늦게 시행되면 문안을 미리 싣고 `<조문참고자료>`에
  `[시행일: 2027.1.1] …`을 단다(→ 응답 `시행예정_부분`·`주의`) · efYd가 그 MST의 연혁 행
  시행일자가 아니면 '일치하는 법령이 없습니다'(HTTP 200). 통합본 조회가 실패하면 공포 당시
  원문으로 폴백하고 `주의`로 알린다(접속·인증 실패는 폴백하지 않음).
  **시행본 선택 주의**: ① 같은 시행일자에 여러 공포본이 온다(소득세법 20250101에 MST 6개)
  — 정렬 키 (시행일자, 공포일자, 공포번호)로 그 그룹의 최신 공포본을 고른다(v5.4).
  ② v5.4의 단계 시행 소급(`<조문시행일자>`가 기준일보다 미래면 이전 시행본으로)은 v5.7.2에서
  뺐다 — 통합본 조문의 `<조문시행일자>`는 늘 그 시행본의 시행일자라(7개 법령 시행본 70개,
  늦은 조문 0개) 소급 조건이 생기지 않고, 헤더 `<조문시행일자문자열>`은 MST 공포 당시
  일정이 그대로 실려 있어 기준으로 쓸 수 없다.
- **`law_history_search`**: `eflaw`를 페이지당 100건씩 최대 10페이지(최대 500행)까지
  수집. v5.4에서 수집 기본 상한을 100행→500행으로 확대 — 100행에서 끊으면 소득세법
  같은 다개정 법령은 2011년 이전 연혁이 통째로 누락되어 `law_article_as_of`·
  `law_article_diff`의 과거 시점 조회가 깨졌다 (2026-08-28 실측: 소득세법 224행,
  1949년부터 전체 커버).
- **`law_article_diff`** (v5.4): 두 기준일의 시행본을 각각 고른 뒤 조문 블록에서
  조문내용·항·호·목 CDATA만 추출해 줄 단위 unified diff. 메타데이터(조문키·
  조문시행일자 태그)를 비교에서 빼야 문안이 같은 시행본이 '변경'으로 오판되지 않는다.
  변경 시점 특정은 A~B 사이 시행본 이진탐색(왕복 log2(N)회, 10분 캐시 공유).
  같은 MST라도 시행일자 행마다 통합본 문안이 다르므로 상태는 (MST, 시행일자)로 구분한다.
  통합본은 같은 시행일자면 MST가 달라도 문안이 같아 이진탐색은 그 그룹의 첫 행에 멈추므로,
  이 조문을 실제로 고친 공포본은 ① 새로 붙은 개정 주석 날짜와 공포일자 ② 각 공포본의
  개정문 언급으로 고르고 `현행_문안_시작.특정근거`에 밝힌다(못 가리면 '추정'). 타법개정은
  개정문 본문이 '[본문 생략]'인 경우가 있다(소득세법 MST 280411). 개정문 대조는 이 법령을
  고치는 부분('<법령명> 일부를 다음과 같이 개정한다' 뒤 ~ '② 및 ③ 생략'·다른 법령 개정·그 개정의 부칙
  앞)에서만 한다 — 타법개정 개정문에는 다른 법의 부칙 조번호('제2조부터 제48조까지 생략',
  '제49조(다른 법률의 개정)')와 「다른 법」 인용 조문이 섞여 있다(v5.7.2). 통합본 개정문은 CDATA 조각
  사이에 줄바꿈이 없어 조각을 줄바꿈으로 이어 붙인 뒤 대조한다.
  **과거 통합본 시대착오 (v5.7.2, 2026-10-09 실측)**: 법제처 과거 통합본은 시행 전 규정이 뒤에 다시
  개정·폐지되면 그 결과를 소급해 싣는다(소득세법 제81조의11 20240101·20250101, 법인세법 제75조의7
  20250101 통합본에 2025.12.23 개정 문안 — 그 시점 공포본은 종전 문안. 소득세법 제87조의2·제87조의18
  20240101 통합본에는 2025.1.1 시행 예정이던 금융투자소득 조문이 없음 — 2024.12.31 폐지). [시행일] 표시도
  그 뒤 바뀐 일정이 실린다(제81조의11 20230101 통합본 2026.1.1, 당시 부칙 2024.1.1). 그래서
  `law_article_as_of`는 과거 기준일에 조문 개정 주석 날짜가 기준일보다 늦거나 통합본에 조문이 없거나
  '삭제'면 기준일 이전 마지막 공포본(`target=law`)과 대조해 `공포본_참고`를 붙이고, `law_article_diff`는
  B 문안에 '현행_문안_시작'보다 늦은 주석이 있으면 특정근거를 '불확실'로 바꾸고 그 날짜 공포본을
  `뒤_개정_후보`로 준다. 같음 판정은 표 괘선·전각 기호·공백을 무시한 키로 한다(소득세법 제35조 실측:
  '－'와 '-' 차이만으로 '개정'으로 나왔다).
- **`law_addenda_search`**: 시행본 통합본 응답의 `<부칙>` 섹션을 파싱
  (2026-08-26 실측: 소득세법 현행본에 `<부칙단위>` 114건 — 각각 `<부칙공포일자>`·
  `<부칙공포번호>`·`<부칙내용>`(CDATA) 보유. 시행령도 동일 구조, 208건). 공포번호는
  "04803"처럼 0 패딩돼 오므로 비교 시 정규화. 조문 슬라이스와 같은 XML을 쓰므로
  10분 캐시를 공유한다 — 조문 조회 직후 부칙 조회는 HTTP 왕복 없음.
  통합본에는 그날까지 시행된 개정의 부칙만 있다(v5.7.2 실측: 소득세법 20260701 통합본 115건 —
  2027년 시행 예정 2023.7.18 타법개정 부칙은 없음). 공포됐지만 아직 시행 전인 개정은
  `promul_no`로 찾으면 그 공포본의 공포 당시 원문에서 가져오고 `주의`로 알린다. 응답의
  `부칙범위`가 어느 기준인지 밝힌다. 목록·`article_no` 모드는 기준일 현재 공포됐지만 시행 전인 개정을
  연혁(공포번호별 연혁 행의 시행일자가 모두 기준일 뒤)에서 찾아 `시행전_개정`으로 나열하고, `article_no`
  모드는 기준일 이전 마지막 공포본 원문(그때까지 공포된 개정의 부칙이 다 들어 있음) 한 건을 더 받아
  그 개정들의 부칙에서 조문 언급을 `시행전_개정_부칙_언급`으로 발췌한다(v5.7.2). `mst`만 주면 v5.7.2부터
  그 MST의 연혁 행(기준일 이하 마지막 시행일자)의 통합본을 쓴다 — 헤더의 법령명·법령ID로 연혁을 받는다.
- **`ordinance_search`**의 `region` 필터는 **서버측이 아닌 클라이언트단 후처리**
  (반환된 지자체기관명에 문자열 포함 여부로 필터링).
- **`treaty_search`**: API 응답의 아이템 태그가 `Trty`/`trty`로 대소문자가 섞여 오는
  경우가 있어 두 태그를 모두 파싱해 합친다.

### 이 시스템에 **없는** 것 / 제한
- 국세청/기재부의 사전답변·서면질의·질의회신 (이건 NTS `nts_ruling_search`가 담당)
- 지방세 조세심판원·감사원·자치단체 질의회신 (이건 OLTA 쪽이 담당 — law.go.kr은
  판례·법령·해석례·행정규칙·조약·자치법규만 제공)
- IP 미등록 상태에서는 이 7개 target 전체가 "인증 실패"로 막힘 — 부분 등록(target별
  개별 허용) 개념은 없음.

---

## 4. 세 시스템 관계 정리

| 항목 | NTS (국세) | OLTA (지방세) | law.go.kr (법제처) |
|---|---|---|---|
| 조세심판원 결정례 | 국세 사건만 (조심-YYYY-지역-NNNN) | 지방세 사건만 (조심YYYY지NNNN) | 없음 |
| 감사원 | 없음 | 있음 (감심YYYY-NNN) | 없음 |
| 헌법재판소 | 없음 | 있음 | 없음 |
| 법원판례 | 있음 (국세 사건, taxlaw.nts.go.kr 자체 색인) | 있음 (지방세 사건) | 있음 (전체 법원 판례 DB, 세목 무관) |
| 사전답변/질의회신 | 있음 (국세청·기재부) | 행안부 유권해석으로 대응 | 없음 (대신 법령해석례 `expc`) |
| 법령 원문·연혁 | 현행 조문만 (`statute` 컬렉션) | 없음 | 있음 — 연혁 시행본 + 특정 시점 조문(`law_article_as_of`) |
| 기본통칙·집행기준 | 있음 (`statute` 컬렉션, `statute_types` — 집행기준 본문은 전자도서관 책자에서, `nts_enforcement_standard`) | 없음 | 없음 |
| 행정규칙(훈령·고시) | 검색 조각 (`statute` 컬렉션) | 없음 | 있음 — 본문 전체 (`admin_rule_search`) |
| 조세조약 | 국제조세 해설(`intl`)만, 조약 원문은 없음 | 없음 | 있음 (`treaty_search`, 조약 원문·발효일) |
| 자치법규(조례) | 없음 | 없음 | 있음 (`ordinance_search`) |

→ **NTS/OLTA 조세심판원 사건번호 체계가 완전히 달라 실제 중복은 발생하지 않음** (실측 확인).
`nts_and_olta_precedent_search`의 중복 제거는 만일을 위한 안전장치. law.go.kr의 판례(`prec`)는
NTS/OLTA의 법원판례와 **별도 DB**라 문서번호 체계도 다르고 중복 제거 대상에도 포함되지 않는다.

---

## 4-2. 하급심 판결 보관소 (v5.12, `precedent_archive.py`·`court_boards.py`)

2026-11-26~27 조사(Aside 브라우저 에이전트 + 직접 확인)로 고른, **로그인·결제 없이 자동 수집이 허용되는** 하급심 원천만 모은다.

| 원천 | 규모(2026-11) | 본문 | 비고 |
|---|---|---|---|
| 법제처 판례 API `org=400202`, `datSrcNm=대법원` | 29,061 | `lawService` XML `<판례내용>` | 법원이 고른 하급심(민사·행정·형사) |
| 〃 `datSrcNm=근로복지공단산재판례` | 25,754 | 〃 | 목록의 사건번호는 빈칸, 본문에 있음 |
| 〃 `datSrcNm=지방세법령정보시스템` | 1,783 | 〃 | |
| 〃 `datSrcNm=국세법령정보시스템` | 43,241 | 법제처는 "일치하는 판례가 없습니다" → 국세청 붙임 HWP 전문(`get_full_text`) | 목록에 법원명이 빈칸 — 사건번호 앞부분에서 채움 |
| 대법원 '전국법원 주요판결' `www.scourt.go.kr/portal/dcboard/DcNewsListAction.work?gubun=44` | 23,852 게시물(2005~) | 첨부 `file.scourt.go.kr/dcboard/<파일ID>` (PDF·HWP) | EUC-KR, 목록 행 `fn_view('<seqnum>','<법원코드>')`. 서울중앙·부산 등은 글자 없는 스캔 PDF → Windows OCR(`ko`, pypdfium2로 2배 렌더) |

- **속도(실측)**: 법제처 본문 1건 약 0.6초, 국세청 붙임 전문 1.5~9초, 게시판 1건(상세+첨부) 약 2초, OCR 1건 약 2초.
- **간격**: 법제처 0.4초(`NTS_ARCHIVE_LAW_INTERVAL`), 게시판 1초(`NTS_ARCHIVE_BOARD_INTERVAL`), 국세청은 클라이언트 기본 0.5초.
  연속 실패 15회(게시판 8회)면 10~15분 쉬고, 세 번 반복되면 그 단계를 이번 실행에서 접는다.
- **허용 근거**: 법제처 공동활용 이용안내(영리 포함 자유 활용·출처 표시), 법원 저작권보호정책(저작권법 제24조의2 — 출처 표시 자유 이용,
  판결은 제7조 비보호), robots.txt(`www.scourt.go.kr`는 `/portal/` 허용, `file.scourt.go.kr`는 `/dcboard/`만 허용 — 다운로드 버튼의
  `/AttachDownload`는 쓰지 않음).
- **모으지 않는 곳**: 엘박스(약관 제11조 자동 수집 금지), 판결서 인터넷열람(실명·결제), 종합법률정보(수집 규정 불명확, 법제처와 상당 부분 겹침),
  AI허브(학습용·제3자 제공 금지), lbox-open(CC BY-NC).
- **저장**: `data/archive/precedents.sqlite`(WAL, FTS5 `trigram`), 게시판 첨부 원본은 `data/archive/files/`. 커밋하지 않는다.

---

## 5. MCP 서버 노출 도구 요약 (현재 v5.15, `server_ext.py` 기준 28개)

### 기본 9개 (`server.py`)

| 도구 | 소스 | 주요 파라미터 |
|---|---|---|
| `nts_ruling_search` | NTS (+ law.go.kr ttSpecialDecc) | keyword, collections, page, view_count(기본 5), date_from/to(서버단 `bltnStrtDtm`/`bltnEndDtm`, v5.15), date_base(decision 생산일 / registered 등록일 `schDtBase`, v5.15), sort(+registered_desc), 결과에 '해석정비' 표시(v5.15), tax_type_filter, include_full_text(기본 false), statute_types(서버측 `mainIdCtl`, v5.9). precedent 검색 시 `law_tax_tribunal` 묶음(법제처 조세심판원 결정, 의결일 최신순, 이번 결과와 겹치는 건 제외, v5.11) |
| `nts_ruling_get_by_doc_no` | NTS (+ law.go.kr ttSpecialDecc) | doc_no — 요지·스니펫만. 조심·국심 번호가 NTS에 없으면 법제처 재결례로 (v5.10) |
| `nts_ruling_get_full_text` | NTS (+ law.go.kr ttSpecialDecc) | doc_no, max_chars, start_char — 붙임 HWP 전문 (v5.5). 조심·국심이 NTS에 없거나 붙임이 없으면 법제처 재결례 전문 (v5.10) |
| `nts_enforcement_standard` | NTS 전자도서관 책자(로컬 보관) | law_name, number(전체 번호=전문 / 앞부분=목록 / 생략=조문별 건수), max_items (v5.9) |
| `olta_ruling_search` | OLTA | keyword, categories(7개, `local_gov_ruling` 포함), view_count(기본 5, 최대 10), tax_type_filter — 카테고리별 목록 화면 동시 호출 (v5.15) |
| `olta_collection_search` | OLTA | keyword(빈 값+date_desc = 최근 자료), category, page, view_count, date_from/to(서버단), sort |
| `olta_get_detail` | OLTA | category(7개 모두), doc_id, max_chars, start_char (v5.15) |
| `nts_and_olta_precedent_search` | NTS·OLTA·law.go.kr | keyword, view_count, tax_type_filter — `law_tax_tribunal` 묶음 포함(국세·지방세 결과와 겹치는 건 제외, v5.11) |
| `verify_citations` | NTS·OLTA·law.go.kr | doc_nos(최대 10), search_local_tax — 문서번호 실존 일괄 검증 (v5.4). 조심·국심은 NTS 다음에 법제처 재결례 확인 (v5.10). text·as_of_date — 글 속 조문 인용(법령명 해석은 target=law 현행 검색의 이름 정확 일치) 실존·삭제·숫자 대조 + 부칙 특례 숫자 (v5.13) |

`verify_citations` 매칭 규칙: 정규화(공백·하이픈 제거) 후 ① 완전일치 → ② **접미 일치**
(6자 이상·숫자 포함). 접미로 한정하는 이유는 실무 축약이 앞쪽 기관명을 생략하는 형태
("기획재정부 재산세제과-73" → "재산세제과-73")이기 때문이며, 이 규칙이 두 오탐을 동시에
막는다 — "조심2023"처럼 연도까지만 있는 접두부 입력(그 해 아무 사건에나 매치), 그리고
"재산세제과73"이 "…재산세제과732"에 걸리는 숫자 경계 문제. `nts_ruling_get_by_doc_no`도
같은 정규화 기준으로 비교한다(v5.4 — 이전에는 원문 완전일치라 표기 변형이 부존재로 나갔음).

### 확장 13개 (`server_ext.py`에서만, law.go.kr 12개 + 로컬 보관소 1개)

| 도구 | target | 주요 파라미터 |
|---|---|---|
| `court_case_search` | prec | keyword, case_no(사건번호 정확 조회 `nb`, v5.11.2), court(`대법원`·`하위법원`→`org` 400201·400202, 개별 법원명→`curt` — v5.11.1까지 '하위법원'을 `curt`로 넘겨 늘 0건), date_from/to, display, page. 하급심은 일부만 수록 · ref_law(참조법령 `JO` — query와 함께 주면 법제처가 query를 참조법령명으로 바꿔 JO를 무시하므로 단독, v5.13) |
| `court_case_detail` | prec | case_serial, max_chars |
| `court_case_archive_search` | (로컬) precedents.sqlite | query(FTS5 trigram·bm25, 2글자는 LIKE), case_no, court, source, date_from/to, limit, offset, doc_id, max_chars, start_char (v5.12) |
| `tax_tribunal_decision_search` | ttSpecialDecc | keyword(search_body=False 사건명·청구번호 / True 본문), doc_no, serial, date_from/to(`rslYd`), display, page, max_chars, start_char — 의결일 최신순(`sort=ddes`) (v5.10) |
| `law_interpretation_search` | expc | keyword, display, serial |
| `law_history_search` | law/eflaw | law_name, law_id, current_only |
| `law_article_as_of` | eflaw(목록)→eflaw(통합본) | law_name, article_no, as_of_date(생략 시 오늘, v5.7.3), law_id, query, addenda_check — 부칙_확인(통합본 부칙 중 그 조문 언급 항 선별, v5.13), 별표·서식(통합본 XML `<별표단위>`: 별표번호·가지번호·별표구분·별표제목·별표내용·별표서식PDF파일링크, v5.13) |
| `law_article_diff` | eflaw(목록)→eflaw(통합본) | law_name, article_no, date_from, date_to, law_id, max_chars, find_change (v5.4) |
| `law_addenda_search` | eflaw(목록·통합본 부칙) / law(시행 전 개정의 공포본 부칙, 폴백) | law_name/mst, law_id, as_of_date, promul_no, article_no, recent, max_chars |
| `admin_rule_search` | admrul | keyword, serial, display |
| `treaty_search` | trty | keyword, serial, display |
| `ordinance_search` | ordin | keyword, region(클라단 필터), serial, display |

### 추가 수집원 6개 (`server_more.py`, v5.15 — 파싱은 `extra_sources.py`)

| 도구 | 원천 (2026-12-08 실측) | 주요 파라미터 |
|---|---|---|
| `nts_interpretation_changes` | NTS `ASIQTF001MR01` 세법해석정비 1,003건 — 하루 한 번 통째로 받아 `data/nts_interpretation_maintenance.json`(`nts_maintenance.py`) | keyword, doc_no, tax, status(완료/예정), page, view_count. 같은 색인으로 검색·조회·인용 검증 결과에 '해석정비' 표시, 정비로 삭제돼 NTS에서 사라진 문서는 verify_citations 판정 '정비삭제' |
| `nts_notice_search` | NTS 고시 `ASISTF001MR01{ntarClCd:01}`(207)·훈령(`03`, 147), 연혁 `ASISTA011PR03`, 본문 `ASISTA011PR02`, 붙임 HWP | keyword, kind, notice_id, version_id, include_attachment, max_chars, start_char — 본문이 붙임뿐(경비율 고시 등)이면 붙임 글자 자동. 담당자 이름·전화(`ntstJrsdDnoCnoCntn`)는 싣지 않음 |
| `nts_special_case_search` | NTS 납보위 심의사례 `ASIPRC019MR02{ntstDcmClCd:14}`(174, 붙임 HWP) · 감사원 심사청구 `ASIPDM001MR01{lnkClCd:02}`(3,129, 붙임 PDF) — 목록 전체를 하루 캐시 | source, keyword, case_no, tax, date_from/to, file_id(→전문), max_chars, start_char. 납보위 `fnm`(담당자 이름)은 싣지 않음 |
| `nts_tax_summary_table` | NTS 세목별 요약정보 — 화면 `USEBGG001M.do`가 불러 쓰는 정적 표 `/html/U_<코드>.html`(39종: 고시이자율·세율·가산세·조세조약 제한세율 등) | code, keyword — 안내용이라 근거 조문 대조 안내 |
| `olta_reference` | OLTA 운영예규 `/ordinance/basicGeneralPrincipleView.do?LawType=BGP_LTB·BGP_LTB_2·BGP_LT·BGP_LTAECA`(289·235·121·26개) · 게시판 `/cop/bbs/selectBoardList.do`(bbsId 171 훈령예규고시 110 · 214 시가표준액 50 · 242 입법예고 260 · 241 별표서식 811 · 261 참고자료 73), 글 `selectBoardArticle.do`, 첨부 `/cmm/fms/FileDown.do` | kind, keyword, law, article, rule_no, article_id, attachment_no, page, view_count, max_chars, start_char. 첨부 HWP·HWPX·HWPML(XML 한글)·PDF와 압축 안의 문서 글자를 읽음(20MB 상한) |
| `ministry_interpretation_search` | law.go.kr `target={기관}CgmExpc` — 행안부 mois 3,322 · 관세청 kcs 503 · 국토부 molit 116 · 고용부 moel 100 등. 재정경제부 moef·국세청 nts는 목록만(상세는 국세법령정보시스템 링크) | org, keyword, serial, body_search(`search=2`), date_from/to(`explYd`), sort(`ddes`/`dasc`/`lasc`), page, display |

전체 파라미터 설명은 `README.md`의 "도구 파라미터 참고" 참고.

### 오류 응답 계약 (v5.4)

모든 도구 응답에 `status` 필드가 붙는다 — 원천 장애를 '0건'과 구분하지 않으면
LLM이 자료 부존재로 단정하는 사고가 나기 때문.

| status | 의미 | LLM 해석 |
|---|---|---|
| `OK` | 정상, 결과 있음 | 그대로 사용 |
| `NOT_FOUND` | 검색·조회는 성공, 결과 0건 | 자료 부존재로 판단 가능 |
| `UPSTREAM_ERROR` | 원천 사이트 접속 실패 | **부존재 단정 금지**, 재시도 안내 |
| `PARSE_ERROR` | 응답을 받았으나 구조 해석 실패(개편 의심) | **부존재 단정 금지**, 관리자 알림 |
| `AUTH_ERROR` | law.go.kr 인증 실패(OC·IP 미등록) | 부존재와 무관, 관리자 확인 |
| `INVALID_INPUT` | 입력 형식 오류 | 파라미터 수정 후 재호출 |

OLTA 특수 처리: olta.re.kr의 0건 페이지는 결과 섹션(`p.se_title`) 자체가 없어
단일 응답만으로 0건/구조변경을 구분할 수 없다 (2026-08-28 실측). 파싱 결과가
비면 보증 키워드("취득세")로 **카나리 검색**을 1회 수행해(정상 판정 10분·실패
판정 60초 캐시) 파서 생존이 확인될 때만 NOT_FOUND로 판정하고, 카나리도 실패하면
PARSE_ERROR를 반환한다.

### 파서 회귀 테스트 (v5.4, `tests/`)

| 스크립트 | 역할 |
|---|---|
| `refresh_fixtures.py` | 세 원천의 실제 응답을 `fixtures/*.gz`로 캡처. 저장 전 민감정보 자동 스크러빙 — law.go.kr 검색 응답에 에코되는 OC 키, 그리고 NTS `debugMsg`에 담긴 **국세청 내부망 IP·포트**(사설 IP 대역 마스킹). 실제 도구 경로(`law_article_diff`·`law_article_as_of`)를 그대로 태워 캡처하므로 테스트가 요구하는 시행본이 빠짐없이 담기고, 기준일(`date_to`)을 manifest에 고정해 오프라인 테스트가 실행 날짜에 흔들리지 않는다 |
| `test_parsers.py` | 픽스처만으로 파싱 로직 오프라인 검증 (16개 테스트, pytest 불필요). 절 첫 조문·가지조문·마지막 조문 부칙 혼입·공포번호 패딩·오류 계약 등 역대 버그를 회귀 커버 |
| `compare_with_site.py` | 픽스처 캡처 때와 같은 검색을 라이브로 보내 구조 일치를 확인 — 사이트 개편 조기 경보 (주기 실행 권장, DRIFT 시 픽스처 갱신→파서 수정→오프라인 테스트) |

### 서버 모드
- **stateful streamable-http** (`stateless_http=False`) — initialize 시 `Mcp-Session-Id` 헤더로
  세션 ID가 발급되며, 이후 모든 요청에 이 헤더를 포함해야 함. 세션 없는 요청은
  `400 Missing session ID`로 거부됨.
- 세션은 서버 프로세스 메모리에 저장되므로 **단일 인스턴스 전제**. 예전엔 Railway
  단일 replica가 이 전제를 충족했고, 2026-08 이전 후에는 서버컴퓨터에서 `server_ext.py`
  프로세스 1개를 상시 구동하는 방식(Tailscale Funnel로 노출)으로 동일한 전제를
  유지한다. 프로세스 재시작 시 기존 세션은 무효화되며 클라이언트가 다시 initialize 해야 함.
- 직접 호출(curl/스크립트) 시 필수 헤더: `Accept: application/json, text/event-stream`,
  그리고 initialize 후 받은 `Mcp-Session-Id`.

## 6. 개선 이력 (v5까지 반영)

1. ~~OLTA 페이지네이션~~ → **완료.** `collection` 파라미터(screen/evaluation/ordinance/
   sentencing/legal/authoritative) + `startCount`(10건 단위) + `startDate/endDate`
   (YYYY.MM.DD) + `sort`(RANK/DATE)를 실측으로 확보. `olta_collection_search` 도구로 노출.
2. ~~OLTA 문서 본문 조회~~ → **완료.** 팝업 URL 패턴 확보:
   조세심판원 `/explainInfo/judgeDecisionDetail.do?num={doc_id}`,
   헌재 `/explainInfo/constitutionDcnDetail.do?num={doc_id}`.
   `olta_get_detail` 도구로 노출. (법원판례는 인자 2개 필요 구조라 미지원)
3. ~~NTS 세목 코드 매핑~~ → **완료.** 세목 코드표(301 국세기본 ~ 315 교육세) 실측 확보,
   `ntstTlawClCdList` 서버측 필터 동작 검증. `tax_type_filter`에 정확한 세목명을 주면
   자동으로 서버측 필터를 사용하고, 그 외 문자열이면 클라이언트단 후처리로 동작.
4. ~~NTS 기간 서버 필터~~ → **완료 (v5.15).** 통합검색 화면 스크립트가 `bltnStrtDtm=YYYYMMDD000000`,
   `bltnEndDtm=YYYYMMDD999999`를 `schDtBase`(DCM_RGT_DTM 생산일 / FRS_RGT_DTM 등록일)와 함께 보낸다(2026-12-08 실측).
   예전에 0건으로 깨졌던 건 형식이 달랐던 것. 이제 total_count도 기간 기준이고, 등록일 기준·등록일 정렬
   (`FRS_RGT_DTM/DESC`)로 '최근 새로 올라온 해석'을 찾는다.
5. ~~법제처 law.go.kr 통합~~ → **완료 (v5, 2026-08 서버컴퓨터 이전과 함께).** 판례
   (`prec`)·법령해석례(`expc`)·법령 연혁 및 특정 시점 조문(`law`/`eflaw`)·행정규칙
   (`admrul`)·조약(`trty`)·자치법규(`ordin`) 6개 target을 `law_go_kr.py`로 클라이언트화하고,
   `server_ext.py`에서 도구 8개로 노출. `law_article_as_of`의 조문 위치 기반 슬라이스
   파싱 방식은 2026-07-21에 별도로 확립되어 있던 것을 이전 과정에서 통합했다. IP
   화이트리스트 전제는 3장 참고.

### NTS 세목 코드표 (실측)

| 코드 | 세목 | 코드 | 세목 |
|---|---|---|---|
| 301 | 국세기본 | 309 | 조세특례 |
| 302 | 국세징수 | 310 | 국제조세 |
| 303 | 법인세 | 311 | 종합부동산세 |
| 305 | 종합소득세 | 312 | 원천세 |
| 306 | 부가가치세 | 313 | 소비세 |
| 307 | 양도소득세 | 314 | 주세 |
| 308 | 상속증여세 | 315 | 교육세 |

### OLTA 컬렉션 코드표 (실측)

| MCP 카테고리 | 목록 화면 (v5.15) | 서버 collection 값 | 본문 조회 (v5.15) |
|---|---|---|---|
| tax_tribunal | judgeDecisionList.do | screen | judgeDecisionDetail.do?num= |
| audit | dlbDcnList.do | evaluation | dlbDcnDetail.do?num= |
| constitutional | constitutionDcnList.do | ordinance | constitutionDcnDetail.do?num= |
| court | decisionList.do?menuNo=90010100&upperMenuId=90010000 (menuNo 없으면 500, 다른 화면엔 넣으면 깨짐) | sentencing_supreme (고등법원 포함) | detailView/decisionDtlView.do?num=&relationshipNum= (두 숫자) |
| mole_ruling | lawInterpretationList.do | legal | lawInterpretationDetail.do?num= |
| moi_ruling | authoInterpretationList.do | authoritative | authoInterpretationDetail.do?num= |
| local_gov_ruling | /itemInfo/taxItemInfoList.do (lawItem=80000) | — | authoInterpretationLocalDetail.do?num= |

---

## 7. 다음 기능 후보 (2026-08-26 토의 기록, 미착수)

우선순위 추천: **① → ④ → ⑤ 또는 ⑥** 순. 원칙: 같은 데이터면 API 우선,
스크래핑은 최후 수단(사이트 개편 리스크). Korea Public MCP(별도 서버)에 이미 있는
의안정보·법령개정·DART 공시와 중복하지 않는다. 헌재 결정례(target=detc)는 보류
결정 유지(별도 MCP로 분리 선호).

### 축 1 — 법령 리서치 심화 (기존 law.go.kr 키로 가능, 새 인증 불필요)

1. ~~**조문 개정 diff(신구조문 대비)**~~ → **완료 (v5.4, 2026-08-28).**
   `law_article_diff` 도구로 구현 — 이진탐색 변경 시점 특정 + 부칙 연결까지 반영.
2. law.go.kr 추가 target: 별표서식 본문(기준경비율표·세율표류), 조항호목 단위
   조회, 영문법령. 법-령-규칙 3단비교는 Open API 제공 여부 실측 필요.
3. 기재부 세법개정안 자료 — 보도자료 스크래핑 + PDF 파싱. 시즌성(매년 7~8월 발표,
   12월 국회 통과, 이듬해 2월 시행령). PDF 표 파싱 품질이 관건이라
   "보도자료 목록·링크" 수준부터 시작 권장.

### 축 2 — 실무 데이터 (공공데이터포털 인증키 신청 필요, 무료)

4. **사업자등록 상태·진위 조회** (국세청 공식 API) — 휴폐업·간이/일반 과세유형.
   JSON API라 구현 반나절. **실용성 대비 난이도 최저.**
5. **상장주식 일별시세** (금융위 API) — 상증세법상 평가기준일 전후 2개월
   종가평균 자동 계산까지 도구화하면 상속·증여 업무 임팩트 큼.
6. 부동산 공시가격·기준시가 — 공동주택·개별주택·공시지가(국토부 API),
   오피스텔·상업용 기준시가(국세청 — 홈택스 조회라 스크래핑 필요할 수도).
   소스 파편화로 사전 조사 필요.
7. 기준환율(한국은행 ECOS) — 해외자산 평가·외화 환산용. 쉬움, 보조적.
