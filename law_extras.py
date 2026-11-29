# -*- coding: utf-8 -*-
"""
law_extras.py — 법령 조문 도구 보강 (v5.13, 2026-11-29)

법제처 공식 OPEN LAW MCP(2026-11-26 공개)와 세무 질문 12건을 나란히 비교해 찾은 보완점:
  1. 부칙 특례 자동 표시 — 조문 본문만 주면 '2026년 과세기간분은 9세 이상'(소득세법 제59조의2, 2026.4.21 개정
     부칙 제2조) 같은 부칙 특례를 놓친다. 공식 MCP도 우리도 알려 주지 않았다.
  2. 조문 인용 검증 — 글 속 '법령명 제N조'를 찾아 실존·삭제 여부와 숫자(세·원·%·년)를 원문과 대조한다.
     숫자는 본문에 없으면 부칙 특례에서도 찾는다(공식 MCP는 본문만 본다).
  3. 별표·별지서식 — 시행본 통합본 XML의 <별표단위>(제목·내용·PDF 링크)를 잘라 준다.
law_go_kr.LawGoKrClient의 기존 메서드(law_history·_version_xml·law_article_as_of·law_addenda·search_laws)만 쓴다.
"""
import re

import law_go_kr as L

BASE = "https://www.law.go.kr"

# ── 1. 부칙 특례 ────────────────────────────────────────────────────────────────
_SPECIAL = ("불구하고", "특례")
_TRANSITIONAL = ("종전의",)


def pick_addenda_notes(addenda: dict, as_of_date: str, limit: int = 3, excerpt: int = 700) -> list:
    """law_addenda(article_no=…) 결과에서 '본문과 다르게 적용되는' 부칙 항만 고른다.
    고르는 기준: ① '…개정규정에도 불구하고'·'특례'가 있고 최근 4년 안 공포이거나 기준연도를 언급
    ② '종전의 …' 경과조치가 최근 4년 안 공포 ③ 기준연도('2026년')를 직접 언급. 최신 공포순, limit개."""
    year = int(str(as_of_date)[:4])
    out = []
    for item in addenda.get("언급된_부칙_최신순") or []:
        promul = str(item.get("공포일자") or "")
        recent = promul[:4].isdigit() and int(promul[:4]) >= year - 4
        for para in item.get("해당항") or []:
            year_hit = f"{year}년" in para
            special = any(k in para for k in _SPECIAL)
            transitional = any(k in para for k in _TRANSITIONAL)
            if (special and (recent or year_hit)) or (transitional and recent) or year_hit:
                text = para if len(para) <= excerpt else para[:excerpt] + " …(생략)"
                title = para[:60]
                kind = ("경과조치" if "경과조치" in title else "특례" if (special or "특례" in title)
                        else "경과조치" if transitional else "적용례")
                out.append({"공포일자": promul, "공포번호": item.get("공포번호", ""), "종류": kind,
                            "기준연도_언급": year_hit, "부칙": text})
                break
        if len(out) >= limit:
            break
    for item in addenda.get("시행전_개정_부칙_언급") or []:  # 공포됐지만 아직 시행 전인 개정의 부칙
        paras = item.get("해당항") or item.get("이_조문_언급_항") or []
        if paras and len(out) < limit + 1:
            out.append({"공포일자": item.get("공포일자", ""), "공포번호": item.get("공포번호", ""),
                        "종류": "시행 전 개정", "기준연도_언급": False,
                        "부칙": paras[0][:excerpt]})
    return out


ADDENDA_GUIDE = ("본문 문구와 다르게 적용되는 부칙 규정(특례·경과조치)이 있습니다 — 답변 전에 해당 과세기간·거래일·"
                 "상속개시일에 본문과 부칙 중 어느 규정이 적용되는지 확인하세요. 전체 부칙은 law_addenda_search(article_no).")


def addenda_notes(client, law_name: str, article_no: str, as_of_date: str, law_id: str = "") -> list:
    """조문 조회에 붙일 부칙 특례. 실패해도 조문 응답을 깨지 않도록 호출부에서 감싼다."""
    res = client.law_addenda(law_name=law_name, law_id=law_id, article_no=article_no,
                             as_of_date=as_of_date if as_of_date < L._today_kst() else "", max_chars=12000)
    return pick_addenda_notes(res, as_of_date)


# ── 3. 별표·별지서식 ───────────────────────────────────────────────────────────
_ATTACH_RE = re.compile(r"^\s*(별표|별지|서식)\s*(?:제\s*)?(\d+)?\s*(?:호)?\s*(?:의\s*(\d+))?\s*(?:호)?\s*(?:서식)?\s*$")


def is_attachment_ref(article_no) -> bool:
    return bool(re.match(r"^\s*(별표|별지|서식)", str(article_no or "")))


def _cdata_join(block: str) -> str:
    parts = re.findall(r"<!\[CDATA\[(.*?)\]\]>", block, re.S)
    text = "\n".join(parts) if parts else L._strip_tags(block)
    import html as _h
    return re.sub(r"\n{3,}", "\n\n", _h.unescape(text)).strip()


def parse_attachments(xml: str) -> list:
    out = []
    for block in re.findall(r"<별표단위[^>]*>(.*?)</별표단위>", xml, re.S):
        def tag(name):
            m = re.search(rf"<{name}>(.*?)</{name}>", block, re.S)
            return m.group(1) if m else ""
        kind = L._strip_cdata(tag("별표구분")) or "별표"
        no = int(tag("별표번호") or 0)
        branch = int(tag("별표가지번호") or 0)
        if no == 0:  # 번호 없는 단일 별표·서식 ('[별표]') — 법령 원문 표기 그대로
            label = "별표" if kind == "별표" else "별지 서식"
        else:
            label = (f"별표 {no}" if kind == "별표" else f"별지 제{no}호서식") + (f"의{branch}" if branch else "")
        pdf = L._strip_cdata(tag("별표서식PDF파일링크"))
        out.append({"구분": kind, "번호": label, "no": no, "branch": branch,
                    "제목": L._strip_cdata(tag("별표제목")), "시행일자": tag("별표시행일자").strip(),
                    "내용": _cdata_join(tag("별표내용")),
                    "PDF": BASE + pdf if pdf else ""})
    return out


def law_attachments(client, law_name: str, as_of_date: str, ref: str = "", query: str = "",
                    law_id: str = "", max_chars: int = 12000) -> dict:
    """ref='별표 6'·'별표6의2'·'별지 제1호서식'·'별표'(목록) — query는 제목·내용 낱말. 기준일 시행본의 통합본에서."""
    history = client.law_history(law_name, law_id=law_id)
    if not history:
        raise L.LawGoKrNotFound(f"연혁 없음: {law_name}")
    if not law_id:
        L._require_exact_name(history, law_name)
    cands = [r for r in history if r.get("시행일자") and r["시행일자"] <= as_of_date]
    if not cands:
        raise L.LawGoKrNotFound(f"{as_of_date} 이전 시행본 없음")
    chosen = cands[-1]
    xml, note = client._version_xml(chosen["MST"], chosen["시행일자"])
    items = parse_attachments(xml)
    base = {"법령명": chosen["법령명"], "적용시행본": {k: chosen[k] for k in ("시행일자", "공포일자", "공포번호", "MST")}}
    if note:
        base["주의"] = note
    m = _ATTACH_RE.match(str(ref or ""))
    want_kind = None
    if m:
        want_kind = "별표" if m.group(1) == "별표" else "서식"
    kind_items = [x for x in items if want_kind is None or x["구분"] == want_kind]
    single = len(kind_items) == 1 and kind_items[0]["no"] == 0
    if (m and m.group(2)) or (single and not query):
        no, branch = (int(m.group(2)), int(m.group(3) or 0)) if (m and m.group(2)) else (0, 0)
        hit = [x for x in items if x["no"] == no and x["branch"] == branch and x["구분"] == want_kind]
        if not hit and single:  # 번호 없는 단일 별표를 '별표 1'로 물은 경우
            hit = kind_items
            base["안내"] = "이 법령의 별표는 번호 없는 하나뿐이라 그것을 줍니다"
        if not hit:
            raise L.LawGoKrNotFound(f"{chosen['법령명']}에 {ref.strip()} 없음 (이 시행본의 {want_kind} {sum(1 for x in items if x['구분'] == want_kind)}개)")
        x = hit[0]
        body = x["내용"]
        out = {**base, "번호": x["번호"], "제목": x["제목"], "별표_시행일자": x["시행일자"], "PDF": x["PDF"],
               "내용": body[:max_chars], "내용_전체자수": len(body),
               "출처": f"{BASE}/법령별표서식/({chosen['법령명']},{x['no']})"}
        if len(body) > max_chars:
            out["잘림"] = f"내용 {len(body)}자 중 {max_chars}자 — max_chars를 늘려 다시 조회"
        if x["구분"] == "서식" and len(body) < 200:
            out["안내"] = "서식은 글자가 적거나 양식 그림뿐인 경우가 많습니다 — PDF로 확인하세요"
        return {**out, "status": "OK"}
    sel = [x for x in items if (want_kind is None or x["구분"] == want_kind)]
    if query:
        q = [w for w in re.split(r"\s+", query.strip()) if w]
        sel = [x for x in sel if all(w in x["제목"] or w in x["내용"] for w in q)]
    rows = [{"번호": x["번호"], "제목": x["제목"], "시행일자": x["시행일자"],
             **({"발췌": _excerpt(x["내용"], query)} if query else {})} for x in sel[:40]]
    out = {**base, "총건수": len(sel), "목록": rows,
           "안내": "번호로 다시 조회하면 내용(표)과 PDF 링크를 줍니다 — 예: article_no='별표 6'"}
    if not sel:
        out["status"] = "NOT_FOUND"
    return out


def _excerpt(text: str, query: str, width: int = 120) -> str:
    w = (query or "").split()[0] if query else ""
    i = text.find(w) if w else -1
    if i < 0:
        return text[:width]
    return ("…" if i > width // 2 else "") + text[max(0, i - width // 2): i + width // 2] + "…"


# ── 2. 조문 인용 검증 ─────────────────────────────────────────────────────────
LAW_ABBR = {
    "상증법": "상속세 및 증여세법", "상증세법": "상속세 및 증여세법", "상증령": "상속세 및 증여세법 시행령",
    "상증칙": "상속세 및 증여세법 시행규칙", "조특법": "조세특례제한법", "조특령": "조세특례제한법 시행령",
    "조특칙": "조세특례제한법 시행규칙", "국기법": "국세기본법", "국기령": "국세기본법 시행령", "국징법": "국세징수법",
    "부가법": "부가가치세법", "부가세법": "부가가치세법", "부가령": "부가가치세법 시행령", "소득법": "소득세법",
    "소득령": "소득세법 시행령", "법법": "법인세법", "법인법": "법인세법", "법인령": "법인세법 시행령",
    "지특법": "지방세특례제한법", "지특령": "지방세특례제한법 시행령", "지기법": "지방세기본법",
    "국조법": "국제조세조정에 관한 법률", "종부세법": "종합부동산세법", "개소세법": "개별소비세법",
    "조처법": "조세범 처벌법", "근기법": "근로기준법",
}
_STOP = {"또", "및", "그리고", "또는", "이는", "이", "그", "위", "아래", "해당", "현행", "개정", "구", "신", "따라", "따른",
         "의하여", "의한", "에", "관련", "규정", "같이", "특히", "다만", "나아가", "즉"}
_ART_RE = re.compile(r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?(?:\s*제\s*(\d+)\s*항)?(?:\s*제\s*(\d+)\s*호)?")
_NUM_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(세|억\s*원|만\s*원|천\s*원|원|%|퍼센트|년|개월|일|배|명)")
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
VERIFY_MAX = 10


def _norm_num(s: str) -> str:
    return re.sub(r"[\s,]", "", s).replace("퍼센트", "%")


def _num_in(num: str, text_n: str) -> bool:
    """정규화한 숫자 표기가 원문(정규화)에 있는지 — 'N%'는 법령 표기 '100분의N'·'1000분의…'도 본다."""
    n = _norm_num(num)
    if n in text_n:
        return True
    m = re.fullmatch(r"(\d+(?:\.\d+)?)%", n)
    if m:
        v = float(m.group(1))
        for base in (100, 1000):
            k = v * base / 100
            if k == int(k) and f"{base}분의{int(k)}" in text_n:
                return True
    return False


def extract_statute_citations(text: str) -> list:
    """글에서 '법령명 제N조(의M)(제N항)(제N호)'를 찾는다. 법령명은 앞 낱말들에서 고르고(약칭 포함),
    '같은 법'·'동법'은 바로 앞 인용의 법령으로 본다. → [{raw, law_cands, art, branch, hang, ho, start, end}]"""
    cits, prev_law = [], ""
    for m in _ART_RE.finditer(text or ""):
        before = text[max(0, m.start() - 60): m.start()]
        seg = re.split(r"[.\n;:()\[\]\"'“”‘’·,]", before)[-1]
        bracket = re.search(r"「([^」]+)」\s*$", before)
        cands = []
        if bracket:
            cands = [bracket.group(1).strip()]
        else:
            words = re.findall(r"[가-힣A-Za-z]+", seg)
            if words and (words[-1] in ("동법",) or (len(words) >= 2 and words[-2:] == ["같은", "법"])):
                cands = [prev_law] if prev_law else []
            elif len(words) >= 2 and words[-1] in ("시행령", "시행규칙") and (words[-2] == "동법" or words[-2:-1] == ["법"]):
                cands = [f"{prev_law.split(' 시행')[0]} {words[-1]}"] if prev_law else []
            else:
                for k in range(min(6, len(words)), 0, -1):
                    tail = words[-k:]
                    if tail[0] in _STOP:
                        continue
                    name = " ".join(tail)
                    if name in LAW_ABBR:
                        cands.append(LAW_ABBR[name])
                    elif re.search(r"(법|법률|시행령|시행규칙|령|규칙)$", name):
                        cands.append(name)
        if not cands:
            continue
        cits.append({"raw": (cands[0] + " " + m.group(0)).strip(), "law_cands": cands,
                     "art": m.group(1), "branch": m.group(2), "hang": m.group(3), "ho": m.group(4),
                     "start": m.start(), "end": m.end()})
        prev_law = cands[0]
    return cits


def _resolve_law(client, cands: list, cache: dict) -> str:
    """후보 이름 중 법제처에 '이름이 정확히 같은' 현행 법령이 있는 첫 번째 (긴 후보부터)."""
    for name in cands:
        key = L._norm_name(name)
        if key in cache:
            if cache[key]:
                return cache[key]
            continue
        rows = client.search_laws(name, display=20)
        exact = next((r["법령명"] for r in rows if L._norm_name(r["법령명"]) == key), "")
        cache[key] = exact
        if exact:
            return exact
    return ""


def verify_statute_citations(client, text: str, as_of_date: str = "") -> dict:
    as_of = as_of_date or L._today_kst()
    cits = extract_statute_citations(text)
    skipped = max(0, len(cits) - VERIFY_MAX)
    cits = cits[:VERIFY_MAX]
    cache, results = {}, []
    for i, c in enumerate(cits):
        art_no = c["art"] + (f"의{c['branch']}" if c["branch"] else "")
        label = f"제{c['art']}조" + (f"의{c['branch']}" if c["branch"] else "")
        end = cits[i + 1]["start"] if i + 1 < len(cits) else len(text)
        sentence_end = re.search(r"[.。\n]", text[c["end"]:end])
        seg = text[c["start"]: c["end"] + (sentence_end.start() if sentence_end else min(250, end - c["end"]))]
        nums = list(dict.fromkeys(f"{n}{u}" for n, u in _NUM_RE.findall(seg)))
        entry = {"인용": c["raw"], "숫자": nums}
        try:
            law = _resolve_law(client, c["law_cands"], cache)
            if not law:
                entry.update({"판정": "법령 없음", "비고": f"'{c['law_cands'][0]}'와 이름이 같은 현행 법령을 못 찾음 — 정식 이름으로 다시"})
                results.append(entry)
                continue
            entry["법령명"] = law
            art = client.law_article_as_of(law, as_of, art_no)
        except L.LawGoKrNotFound as e:
            entry.update({"판정": "조문 없음", "비고": f"{as_of} 시행본에 {label} 없음 — 신설 전·삭제·조번호 오류 확인 ({L.mask_oc(e)})",
                          "경고": "존재하지 않는 조문으로 보이면 답변에서 빼거나 고칠 것"})
            results.append(entry)
            continue
        except (L.LawGoKrError, L.LawGoKrUpstreamError) as e:
            entry.update({"판정": "판단불가", "오류": L.mask_oc(e)})
            results.append(entry)
            continue
        except Exception as e:  # noqa: BLE001 — requests 오류 등
            entry.update({"판정": "판단불가", "오류": L.mask_oc(f"{type(e).__name__}: {e}")})
            results.append(entry)
            continue
        body = art.get("원문") or ""
        head = re.sub(r"^\s*제\d+조(?:의\d+)?(?:\([^)]*\))?\s*", "", body)
        entry.update({"조문": label, "조문제목": art.get("조문제목", ""), "적용시행본": art.get("적용시행본", {}),
                      "출처": f"{BASE}/법령/{law}/{label}"})
        if head.startswith("삭제"):
            entry.update({"판정": "삭제된 조문", "경고": f"{label}는 삭제됐습니다 — {head[:40]}"})
            results.append(entry)
            continue
        entry["판정"] = "확인"
        if c["hang"]:
            h = int(c["hang"])
            if h <= len(_CIRCLED) and _CIRCLED[h - 1] not in body:
                entry["주의_항"] = f"제{h}항이 원문에 없습니다 (조문 {label}의 항 기호 기준)"
        body_n = _norm_num(body)
        missing = [n for n in nums if not _num_in(n, body_n)]
        if nums:
            entry["숫자_대조"] = {"원문에_있음": [n for n in nums if n not in missing]}
        notes = []
        if missing or nums:
            try:
                notes = addenda_notes(client, law, art_no, as_of)
            except Exception:  # noqa: BLE001
                notes = []
        if missing:
            in_add = [n for n in missing if any(_num_in(n, _norm_num(x["부칙"])) for x in notes)]
            not_found = [n for n in missing if n not in in_add]
            if in_add:
                entry["숫자_대조"]["본문엔_없고_부칙에_있음"] = in_add
            if not_found:
                entry["숫자_대조"]["못_찾음"] = not_found
                entry["주의"] = (f"인용문의 숫자 {not_found}를 본문·부칙에서 못 찾았습니다 — 다른 조문 내용이거나 표기(100분의 5 ↔ 5%)가 "
                               f"다를 수 있으니 원문과 대조하세요")
        if notes:
            entry["부칙_확인"] = notes
        results.append(entry)
    counts = {}
    for r in results:
        counts[r["판정"]] = counts.get(r["판정"], 0) + 1
    out = {"기준일": as_of, "요약": counts, "결과": results}
    if skipped:
        out["안내"] = f"조문 인용은 호출당 {VERIFY_MAX}건까지 — 뒤의 {skipped}건은 검증하지 않음"
    if not cits:
        out["안내"] = "글에서 '법령명 제N조' 꼴의 인용을 찾지 못했습니다"
    return out
