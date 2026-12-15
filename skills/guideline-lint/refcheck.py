#!/usr/bin/env python3
"""참고 자료가 실재하는지 확인한다.

AI 가 쓴 원고의 참고 자료는 그럴듯하지만 없는 것이 섞인다. 제목은 있는데
저자·연도가 다르거나, DOI 가 다른 논문을 가리키거나, 폐지된 판을 인용한다.
lint.py 의 REF-UNUSED·SOURCE-COUNT 는 원고 **안에서** 앞뒤가 맞는지만 본다.
이 스크립트는 식별자를 **밖에서** 조회한다.

  python refcheck.py 원고.md                    # 오프라인: 형식·연도만
  python refcheck.py 원고.md --online           # 발행처 API 로 조회
  python refcheck.py 원고.md --online --ledger 원고-출처대장.md

**확인하는 것은 실재뿐이다.** 그 자료가 본문의 주장을 실제로 말하는지는
사람이 원문을 펴서 대조해야 한다. 그래서 대장에 '원문 대조' 칸을 비워 둔다.

--online 은 원고의 식별자(DOI·RFC·CVE·arXiv 번호, URL)만 외부에 보낸다.
원고 본문은 보내지 않는다. 표준 라이브러리만 쓴다.
"""
from __future__ import annotations

import argparse
import html
import datetime as dt
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lint  # noqa: E402  zones_of · RX_HEAD_REF · body_lines 를 같이 쓴다

UA = "guideline-refcheck/1.0"
TIMEOUT = 15
THIS_YEAR = dt.date.today().year

# ── 식별자 ───────────────────────────────────────────────────────────────
RX_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>｣」\]）)]+)")
RX_ARXIV = re.compile(r"arXiv:\s?(\d{4})\.(\d{4,5})(v\d+)?", re.I)
RX_RFC = re.compile(r"\bRFC\s?(\d{1,5})\b")
RX_CVE = re.compile(r"\bCVE-(\d{4})-(\d{4,7})\b")
RX_URL = re.compile(r"https?://[^\s)>\]｣」\"'`“”‘’<]+")
# 사람이 확인할 것 — 조회 API 가 없거나 키가 필요하다
RX_ISO = re.compile(r"\b(?:ISO(?:/IEC)?|IEC)\s?\d{3,5}(?:-\d+)*(?::(\d{4}))?")
RX_NIST = re.compile(r"\bNIST\s+(?:SP|IR)\s+\d{3,4}-\d+[A-Za-z]?(?:\s*Rev\.?\s*\d+)?")
RX_LAW_CITE = re.compile(r"[｢「]([^｣」]{2,40})[｣」]\s*제\s?\d+조(?:의\d+)?"
                         r"(?:\s?제\s?\d+항)?(?:\s?제\s?\d+호)?(?:\s?[가-하]목)?")
RX_ENTRY_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?:\s*[.년)]|\s*$|,)")
RX_BOT_WALL = re.compile(
    r"not a bot|just a moment|attention required|captcha|cf-chl|\.within\.website"
    r"|verify you are human|access denied", re.I)
RX_SOFT_404 = re.compile(r"\b404\b|not found|page not found|찾을 수 없|존재하지 않", re.I)
# 브랜치 주소 — 내용이 시간에 따라 바뀐다. 태그·커밋으로 고정해야 다시 확인할 수 있다.
BRANCHES = r"(?:main|master|rolling|develop|devel|HEAD|gh-pages|latest)"
RX_UNPINNED = re.compile(
    r"github\.com/[^/]+/[^/]+/(?:blob|tree|raw)/" + BRANCHES + r"/"
    r"|raw\.githubusercontent\.com/[^/]+/[^/]+/" + BRANCHES + r"/"
    r"|gitlab\.com/.+?/-/(?:blob|tree)/" + BRANCHES + r"/"
    r"|docs\.ros\.org/en/(?:rolling|latest)/")
RX_YEAR_RANGE = re.compile(r"(?:19|20)\d{2}\s*[~∼–-]\s*(?:19|20)\d{2}")
RX_LIST_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)]|\[\d+\])\s+(.+)")


@dataclass
class Item:
    kind: str           # doi · arxiv · rfc · cve · url · iso · nist · law · entry
    ident: str
    lines: list[int] = field(default_factory=list)
    entry: str = ""     # 참고 자료 목록의 해당 줄 (있으면)
    status: str = ""    # ok · missing · mismatch · superseded · format · future · manual · unknown
    note: str = ""


# ── 원고 읽기 ────────────────────────────────────────────────────────────
def load(path: Path) -> lint.Doc:
    text = path.read_text(encoding="utf-8")
    return lint.Doc(path=path, lines=text.splitlines(), genre="guideline", text=text)


def ref_entries(doc: lint.Doc) -> list[tuple[int, str]]:
    """참고 자료 절의 항목 — 목록 한 줄 또는 표 한 행."""
    out = []
    for a, b in lint.zones_of(doc, lint.RX_HEAD_REF):
        for n in range(a + 1, min(b, len(doc.lines)) + 1):
            l = doc.lines[n - 1]
            m = RX_LIST_ITEM.match(l)
            if m:
                out.append((n, m.group(1).strip()))
            elif lint.TABLE_ROW.match(l) and not re.match(r"^\s*\|[\s:|-]+\|\s*$", l):
                cells = [c.strip() for c in l.strip().strip("|").split("|")]
                if any(cells) and n != a + 1 and not _is_header(doc, n):
                    out.append((n, " · ".join(c for c in cells if c)))
    return out


def _is_header(doc: lint.Doc, n: int) -> bool:
    nxt = doc.lines[n] if n < len(doc.lines) else ""
    return bool(re.match(r"^\s*\|[\s:|-]+\|\s*$", nxt))


def collect(doc: lint.Doc) -> dict[tuple[str, str], Item]:
    items: dict[tuple[str, str], Item] = {}

    def add(kind: str, ident: str, n: int, entry: str = "") -> Item:
        it = items.setdefault((kind, ident), Item(kind, ident))
        if n not in it.lines:
            it.lines.append(n)
        if entry and not it.entry:
            it.entry = entry
        return it

    entries = dict(ref_entries(doc))
    for n, l in lint.body_lines(doc):
        entry = entries.get(n, "")
        for m in RX_DOI.finditer(l):
            add("doi", m.group(1).rstrip(".,;"), n, entry)
        for m in RX_ARXIV.finditer(l):
            add("arxiv", f"{m.group(1)}.{m.group(2)}", n, entry)
        for m in RX_RFC.finditer(l):
            add("rfc", f"RFC {int(m.group(1))}", n, entry)
        for m in RX_CVE.finditer(l):
            add("cve", f"CVE-{m.group(1)}-{m.group(2)}", n, entry)
        for m in RX_URL.finditer(l):
            u = m.group(0).rstrip(".,;")
            if "doi.org/" not in u:          # DOI 로 따로 본다
                add("url", u, n, entry)
        for m in RX_ISO.finditer(l):
            add("iso", m.group(0), n, entry)
        for m in RX_NIST.finditer(l):
            add("nist", m.group(0), n, entry)
        for m in RX_LAW_CITE.finditer(l):
            add("law", re.sub(r"\s+", " ", m.group(0)), n, entry)

    # 식별자가 하나도 없는 참고 자료 항목 — 실재를 확인할 손잡이가 없다
    with_id = {n for it in items.values() for n in it.lines}
    for n, e in entries.items():
        if n not in with_id:
            add("entry", e[:80], n, e)
    return items


# ── 오프라인 검사 ────────────────────────────────────────────────────────
def offline(it: Item) -> None:
    if it.kind == "arxiv":
        yymm, num = it.ident.split(".")
        yy, mm = int(yymm[:2]), int(yymm[2:])
        if not 1 <= mm <= 12:
            it.status, it.note = "format", f"월이 {mm:02d} — arXiv 번호의 앞 네 자리는 연·월이다"
        elif 2000 + yy > THIS_YEAR:
            it.status, it.note = "future", f"20{yy:02d}년 번호"
        elif (yy, mm) >= (15, 1) and len(num) != 5:
            it.status, it.note = "format", "2015년 이후 번호는 점 뒤가 다섯 자리다"
        elif (yy, mm) < (15, 1) and len(num) != 4:
            it.status, it.note = "format", "2014년까지 번호는 점 뒤가 네 자리다"
    elif it.kind == "cve":
        y = int(it.ident.split("-")[1])
        if y < 1999 or y > THIS_YEAR:
            it.status, it.note = "format" if y < 1999 else "future", f"{y}년 CVE"
    elif it.kind == "iso":
        m = re.search(r":(\d{4})$", it.ident)
        if m and int(m.group(1)) > THIS_YEAR:
            it.status, it.note = "future", f"{m.group(1)}년 판"
    if it.entry and not it.status:
        # `(2024~2028)` 같은 기간은 발행 연도가 아니다. 코퍼스의 로봇
        # 보안모델이 '제4차 지능형로봇 기본계획(2024~2028)' 을 인용한다.
        entry = RX_YEAR_RANGE.sub(" ", it.entry)
        ys = [int(y) for y in RX_ENTRY_YEAR.findall(entry)]
        if ys and max(ys) > THIS_YEAR:
            it.status, it.note = "future", f"참고 자료에 {max(ys)}년"
    if not it.status and it.kind in ("iso", "nist", "law", "entry"):
        it.status = "manual"
        it.note = {
            "iso": "조회 API 없음 — iso.org 에서 번호·판·폐지 여부 확인",
            "nist": "csrc.nist.gov 에서 판(Rev.)과 폐지(withdrawn) 여부 확인",
            "law": "국가법령정보센터에서 조문 본문 대조 (rules/06-notation.md)",
            "entry": "식별자 없음 — 발간등록번호·DOI·URL 을 적어 두면 다시 찾을 수 있다",
        }[it.kind]


# ── 온라인 조회 ──────────────────────────────────────────────────────────
def fetch(url: str) -> tuple[int, str]:
    # 한글 경로나 둥근 따옴표가 섞인 URL 은 그대로 보내면 요청이 깨진다.
    url = urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:  # noqa: BLE001  조회 실패는 '모름' 이지 '없음' 이 아니다
        return 0, f"{type(e).__name__}: {e}"


def words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", s.lower())
            if w not in {"the", "and", "for", "with", "from", "into", "via"}}


def title_check(it: Item, title: str) -> None:
    """참고 자료 항목에 적힌 제목이 조회한 제목과 맞는지. 영문 제목만 본다.

    항목 안의 URL·DOI 는 지우고 비교한다. 지우지 않으면 `doi.org` 의 낱말이
    겹친 것으로 센다. 짧은 제목도 본다 — 실제로 `LibreCAN` 한 단어짜리 논문의
    DOI 에 지어낸 제목을 붙였는데, 세 낱말 이상만 보던 검사가 통과시켰다.
    """
    it.status, it.note = "ok", title
    entry = RX_DOI.sub(" ", RX_URL.sub(" ", it.entry))
    tw, ew = words(title), words(entry)
    if not it.entry or not tw or len(ew) < 2:
        return
    share = len(tw & ew) / len(tw)
    if share < (1.0 if len(tw) <= 2 else 0.5):
        it.status = "mismatch"
        it.note = f"조회한 제목: {title}  (겹치는 낱말 {share:.0%})"


def online(it: Item) -> None:
    if it.status in ("format", "future"):
        return
    k, i = it.kind, it.ident
    if k == "doi":
        code, body = fetch("https://api.crossref.org/works/" + urllib.parse.quote(i))
        if code == 200:
            t = (json.loads(body)["message"].get("title") or [""])[0]
            title_check(it, t)
            return
        # Crossref 에 없어도 DataCite 등 다른 등록기관의 DOI 일 수 있다
        code, body = fetch("https://doi.org/api/handles/" + urllib.parse.quote(i))
        if code == 200:
            it.status, it.note = "ok", "DOI 등록됨 (Crossref 밖) — 제목은 사람이 확인"
        elif code == 404:
            it.status, it.note = "missing", "doi.org 에 등록되지 않은 DOI"
        else:
            it.status, it.note = "unknown", f"조회 실패 ({code or body})"
    elif k == "arxiv":
        code, body = fetch("https://export.arxiv.org/api/query?id_list=" + i)
        ts = re.findall(r"<entry>.*?<title>(.*?)</title>", body, re.S)
        if code == 200 and ts and ts[0].strip() != "Error":
            title_check(it, re.sub(r"\s+", " ", ts[0]).strip())
        elif code == 200:
            it.status, it.note = "missing", "arXiv 에 없는 번호"
        else:
            it.status, it.note = "unknown", f"조회 실패 ({code or body})"
    elif k == "rfc":
        code, body = fetch(f"https://www.rfc-editor.org/rfc/rfc{int(i.split()[1])}.json")
        if code == 200:
            j = json.loads(body)
            title_check(it, j.get("title", ""))
            if it.status == "ok" and j.get("obsoleted_by"):
                it.status = "superseded"
                it.note = f"{j['title']} — {', '.join(j['obsoleted_by'])} 로 대체됨"
        elif code == 404:
            it.status, it.note = "missing", "RFC Editor 에 없는 번호"
        else:
            it.status, it.note = "unknown", f"조회 실패 ({code or body})"
    elif k == "cve":
        code, body = fetch("https://cveawg.mitre.org/api/cve/" + i)
        if code == 200:
            j = json.loads(body)
            st = j.get("cveMetadata", {}).get("state", "")
            it.status = "ok" if st == "PUBLISHED" else "superseded"
            it.note = st
        elif code == 404:
            it.status, it.note = "missing", "CVE 목록에 없는 번호"
        else:
            it.status, it.note = "unknown", f"조회 실패 ({code or body})"
    elif k == "url":
        code, body = fetch(i)
        m = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
        title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
        if 200 <= code < 400 and RX_BOT_WALL.search(title + body[:3000]):
            # 봇 확인 화면은 200 으로 온다. 없는 페이지도 '있음' 이 된다 —
            # ros.org 가 그랬다(curl 은 404, urllib 은 200 + 확인 화면).
            it.status, it.note = "unknown", f"봇 확인 화면 ({title}) — 브라우저로 확인"
        elif 200 <= code < 400 and RX_SOFT_404.search(title):
            it.status, it.note = "missing", f"{code} 이지만 제목이 '{title}' — 없는 페이지로 보임"
        elif 200 <= code < 400:
            it.status, it.note = "ok", title or str(code)
        elif code in (404, 410):
            it.status, it.note = "missing", f"{code} — 없는 주소"
            if i.endswith(("-", "/", "_")):
                it.note += ". 끝이 잘렸다 — URL 중간의 공백·줄바꿈을 지우고 다시 보라"
        else:
            # 403·429 는 봇을 막는 사이트가 흔하다. 없다고 단정하지 않는다.
            it.status, it.note = "unknown", f"{code or body[:80]} — 브라우저로 확인"


def pin_check(it: Item) -> None:
    """있는 것은 확인했지만 주소가 브랜치를 가리키는 경우.

    예제 원고가 SROS2 기본 거버넌스 파일을 `blob/rolling/` 로 인용했다. 외부
    검토가 "적용 배포판과 소스 버전을 명시하라" 고 짚었다. 같은 주소가 내일은
    다른 내용을 보여 줄 수 있으니, 실재와 별개로 알린다.
    """
    if it.kind == "url" and it.status in ("", "ok") and RX_UNPINNED.search(it.ident):
        seen = f" (조회한 제목: {it.note})" if it.note else ""
        it.status = "unpinned"
        it.note = ("브랜치 주소라 내용이 바뀐다 — 태그나 커밋 주소로 바꾸거나 "
                   "확인일과 배포판을 함께 적는다" + seen)


# ── 보고 ────────────────────────────────────────────────────────────────
LABEL = {
    "missing": ("오류", "찾을 수 없음"),
    "mismatch": ("오류", "제목 불일치"),
    "format": ("오류", "형식 오류"),
    "future": ("오류", "미래 연도"),
    "superseded": ("경고", "폐지·대체됨"),
    "unknown": ("경고", "조회 실패"),
    "unpinned": ("경고", "버전 고정 안 됨"),
    "manual": ("참고", "사람이 확인"),
    "": ("참고", "조회하지 않음"),
    "ok": ("확인", "실재 확인"),
}
ORDER = ["missing", "mismatch", "format", "future", "superseded", "unpinned", "unknown", "manual", "", "ok"]


def report(path: Path, items: list[Item], did_online: bool) -> int:
    print(f"\n{path}  식별자·참고 자료 {len(items)}개"
          + ("" if did_online else "  (오프라인 — --online 으로 조회)"))
    bad = 0
    for st in ORDER:
        group = [it for it in items if it.status == st]
        if not group:
            continue
        sev, name = LABEL[st]
        bad += sev == "오류" and len(group)
        print(f"\n  [{sev}] {name} — {len(group)}개")
        for it in group:
            where = ", ".join(map(str, it.lines[:5])) + (" …" if len(it.lines) > 5 else "")
            print(f"    {it.kind:5} {it.ident}  (줄 {where})")
            if it.note:
                print(f"          → {it.note}")
    print("\n  실재를 확인했을 뿐이다. 그 자료가 본문의 주장을 말하는지는 원문을 펴서 대조한다.")
    return 1 if bad else 0


def write_ledger(path: Path, src: Path, items: list[Item]) -> None:
    if path.exists():
        sys.exit(f"{path} 가 이미 있습니다. 덮어쓰지 않습니다 — 다른 이름을 주세요.")
    today = dt.date.today().isoformat()
    rows = []
    for st in ORDER:
        for it in (x for x in items if x.status == st):
            note = it.note.replace("|", "/")
            rows.append(f"| {it.kind} | {it.ident} | {LABEL[st][1]}: {note} | "
                        f"{today} | | {', '.join(map(str, it.lines))} |")
    path.write_text(f"""# 출처 검증 대장 — 참고 자료 실재 확인

대상: `{src.name}`
자동 확인일: {today} (`refcheck.py{' --online' if any(i.status == 'ok' for i in items) else ''}`)

'원문 대조' 칸은 사람이 채운다. 자료를 열어 **본문이 인용한 내용이 그 자료에
실제로 있는지** 보고, 있으면 쪽·절을, 없으면 `불일치`를 적는다. 실재만
확인된 자료를 근거로 쓰지 않는다.

| 종류 | 식별자 | 자동 확인 | 확인일 | 원문 대조 | 인용 줄 |
|---|---|---|---|---|---|
""" + "\n".join(rows) + "\n", encoding="utf-8")
    print(f"\n  대장을 썼습니다: {path}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file")
    ap.add_argument("--online", action="store_true", help="DOI·arXiv·RFC·CVE·URL 을 발행처에 조회")
    ap.add_argument("--ledger", help="출처 검증 대장을 쓸 경로 (있으면 덮어쓰지 않음)")
    a = ap.parse_args()
    path = Path(a.file)
    doc = load(path)
    items = list(collect(doc).values())
    for it in items:
        offline(it)
    if a.online:
        for it in items:
            if it.kind in ("doi", "arxiv", "rfc", "cve", "url"):
                online(it)
    for it in items:
        pin_check(it)
    code = report(path, items, a.online)
    if a.ledger:
        write_ledger(Path(a.ledger), path, items)
    return code


if __name__ == "__main__":
    sys.exit(main())
