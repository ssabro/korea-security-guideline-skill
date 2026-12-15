#!/usr/bin/env python3
"""통제항목 데이터 한 벌에서 원고의 표·명세·점검표·단계표를 만든다.

통제항목은 원고에 여러 번 나온다 — 본문 표, 상세 명세, 점검표, 단계별 표,
등급별 개수. 손으로 쓰면 하나를 고칠 때마다 다른 곳이 어긋난다. 예제 원고는
두 차례 독립 검토에서 High 18건을 받았는데, 절반이 이런 어긋남이었다(점검표
결과 칸이 판정 정의와 다름, 양성 대조 규칙을 정해 놓고 명세에 빠뜨림, 구현
방법 누락, 등급이 다른 통제에 의존).

  python controls.py controls.json 원고.md --check   # 검증만
  python controls.py controls.json 원고.md           # 검증하고 원고에 쓴다

원고에는 표지만 둔다. 표지 사이를 통째로 다시 쓰고, 표지 밖은 건드리지 않는다.

  <!-- controls:table IN -->        도메인 IN 의 본문 통제항목 표
  <!-- controls:spec -->            상세 명세 전체
  <!-- controls:checklist -->       자가점검 체크리스트
  <!-- controls:stage 검수·인수 -->  단계별 확인 대상 표
  <!-- controls:verdicts -->        판정 결과 정의 표
  <!-- controls:counts -->          통제항목 수 문장
  ...
  <!-- /controls -->

**검증을 통과하지 못하면 아무것도 쓰지 않는다.** 검증 항목은 rules/03·04 의
규칙이다 — 등급 연속성, 강화 항목의 모항목, 상세 명세 속성, 차단·안전 통제의
동작 시험과 양성 대조, 단계 배정, 의존 통제의 등급, 판정 용어.

JSON 형식은 skills/guideline-writer/references/controls-schema.md 에 있다.
표준 라이브러리만 쓴다.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

GRADES = {"CSO": "기밀·민감·공개", "CS": "기밀·민감", "C": "기밀"}
TYPES = {"차단", "안전", "설정", "문서", "절차"}
ATTRS = [  # (JSON 키, 명세의 속성 이름)
    ("type", "통제 유형"), ("purpose", "통제 목적"), ("grade_reason", "적용 등급·근거"),
    ("owner", "이행 책임 주체"), ("impl", "구현 방법"), ("verify", "검증 방법"),
    ("criteria", "판정 기준"), ("evidence", "증빙자료"), ("exception", "예외·대안"),
]
KINDS = ["문서 확인", "설정값 확인", "동작 시험", "절차 확인"]  # 검증 방법 4유형, 표시 순서
RX_KIND = re.compile(r"(문서 확인|설정값 확인|동작 시험|절차 확인)\s*:")
RX_ID = re.compile(r"^([A-Z][A-Z0-9]{1,7})-([A-Z]{2})-(M?\d{1,3})(?:\((\d{1,2})\))?$")
# 표지 사이는 비어 있을 수 있고, 다른 표지를 넘어가면 안 된다. 처음에는
# `\n.*?\n` 으로 썼다가 빈 표지에서 다음 표지의 닫는 줄까지 건너뛰어 사이의
# 본문을 삼킬 뻔했다(검증 실패로 쓰기 전에 멈췄다).
RX_BLOCK = re.compile(
    r"(<!-- controls:(\w+)(?: ([^>]*?))? -->)\n"
    r"((?:(?!<!-- controls:|<!-- /controls -->).)*?)"
    r"(<!-- /controls -->)", re.S)


def kinds_of(text: str) -> list[str]:
    """검증 방법 문장에 나오는 유형, 표시 순서대로."""
    found = set(RX_KIND.findall(text))
    return [k for k in KINDS if k in found]


def stage_how(c: dict, st: dict) -> list[str]:
    """단계에서 수행하는 확인 방법. 적지 않았으면 검증 방법 전체."""
    if st.get("how"):
        return [k for k in KINDS if k in st["how"]]
    return kinds_of(c.get("verify", ""))


def exceptions_of(c: dict, data: dict) -> list[dict]:
    """예외·대안 목록. `"@이름"` 은 최상위 shared_exceptions 를 가리킨다."""
    out = []
    for e in c.get("exceptions", []):
        out.append(data.get("shared_exceptions", {}).get(e[1:], {}) if isinstance(e, str) else e)
    return out


def check(data: dict) -> list[str]:
    errs: list[str] = []
    cs = data["controls"]
    by_id = {c["id"]: c for c in cs}
    if len(by_id) != len(cs):
        errs.append("ID 중복")
    verdicts = [v["name"] for v in data.get("verdicts", [])]
    stages = data.get("stages", [])
    for c in cs:
        cid = c["id"]
        m = RX_ID.match(cid)
        if not m:
            errs.append(f"{cid}: ID 문법")
            continue
        if c["grades"] not in GRADES:
            errs.append(f"{cid}: 등급 '{c['grades']}' — C / CS / CSO 중 하나여야 한다(포함 관계)")
        if m.group(4):  # 강화 항목
            parent = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            if parent not in by_id:
                errs.append(f"{cid}: 모항목 {parent} 없음")
            elif not set(c["grades"]) <= set(by_id[parent]["grades"]):
                errs.append(f"{cid}: 모항목보다 넓은 등급")
        for key, name in ATTRS:
            if key == "exception":
                continue
            if not str(c.get(key, "")).strip():
                errs.append(f"{cid}: '{name}' 비어 있음")
        vk = kinds_of(c.get("verify", ""))
        if c.get("verify") and not vk:
            errs.append(f"{cid}: 검증 방법이 {'·'.join(KINDS)} 가운데 무엇인지 표시되지 않았다")
        # 예외·대안 — 조건 / 대안 / 대안 검증. 대안 충족은 '대안의 검증 통과'를
        # 요구하므로 대안 검증이 없는 대안은 판정할 수 없다(예제 0.4판 검토 R-02).
        if "exception" in c and c["exception"] != "없음":
            errs.append(f"{cid}: 예외·대안을 자유 문장으로 적었다 — exceptions 의 "
                        "condition / alternative / verify 로 나눠 적는다")
        for e in c.get("exceptions", []):
            if isinstance(e, str) and e[1:] not in data.get("shared_exceptions", {}):
                errs.append(f"{cid}: 정의되지 않은 공유 예외 '{e}'")
        for i, e in enumerate(exceptions_of(c, data), 1):
            for k, name in (("condition", "조건"), ("alternative", "대안"), ("verify", "대안 검증")):
                if not str(e.get(k, "")).strip():
                    errs.append(f"{cid}: 예외 {i}의 '{name}' 비어 있음")
            # 대안 검증이 이 통제의 특정 검증 유형을 가리키는데 그 유형이 없으면
            # 따라 할 수 없다(예제 0.4판 검토 R-01 — 동작 시험 없는 통제 6개에
            # '이 통제의 동작 시험을 같은 방법으로' 를 붙였다).
            for k in KINDS:
                if f"이 통제의 {k}" in e.get("verify", "") and k not in vk:
                    errs.append(f"{cid}: 예외 {i}의 대안 검증이 '이 통제의 {k}'을 가리키는데 "
                                f"검증 방법에 {k}이 없다")
        if c.get("type") not in TYPES:
            errs.append(f"{cid}: 통제 유형 '{c.get('type')}'")
        v = c.get("verify", "")
        if c.get("type") in ("차단", "안전") and "동작 시험" not in v:
            errs.append(f"{cid}: {c['type']} 통제인데 동작 시험이 없다")
        if c.get("type") == "차단" and "양성 대조" not in v:
            errs.append(f"{cid}: 차단 통제인데 양성 대조가 없다")
        if not c.get("stages"):
            errs.append(f"{cid}: 어느 단계에도 배정되지 않았다")
        covered: set[str] = set()
        for st in c.get("stages", []):
            if st.get("stage") not in stages:
                errs.append(f"{cid}: 정의되지 않은 단계 '{st.get('stage')}'")
            how = stage_how(c, st)
            extra = [k for k in how if k not in vk]
            if extra:
                errs.append(f"{cid}: '{st.get('stage')}' 단계에서 {'·'.join(extra)}을 한다고 "
                            "적었는데 검증 방법에 없다")
            covered |= set(how)
        # 검증 방법의 모든 유형이 어느 단계엔가 배정되어야 한다. 예제 0.4판은
        # 차단 통제의 동작 시험이 어느 단계에도 없었다(검토 R-03).
        left = [k for k in vk if k not in covered]
        if c.get("stages") and left:
            errs.append(f"{cid}: 검증 방법의 {'·'.join(left)}이 어느 단계에도 배정되지 않았다")
        for dep in c.get("depends_on", []):
            if dep not in by_id:
                errs.append(f"{cid}: 의존 통제 {dep} 없음")
            elif not set(c["grades"]) <= set(by_id[dep]["grades"]):
                errs.append(f"{cid}: 판정에 {dep} 가 필요한데 {dep} 의 등급이 더 좁다 "
                            f"({c['grades']} ⊄ {by_id[dep]['grades']})")
        text = c.get("criteria", "") + " ".join(
            " ".join(e.values()) for e in exceptions_of(c, data))
        for w in ("대안 충족", "판정 보류", "해당 없음"):
            if w in text and w not in verdicts:
                errs.append(f"{cid}: 정의되지 않은 판정 '{w}'")
    return errs


def render_exceptions(c: dict, data: dict) -> str:
    es = exceptions_of(c, data)
    if not es:
        return "없음"
    strip = lambda t: t.strip().rstrip(".")
    parts = [f"{'(' + str(i) + ') ' if len(es) > 1 else ''}조건: {strip(e['condition'])}. "
             f"대안: {strip(e['alternative'])}. 대안 검증: {strip(e['verify'])}"
             for i, e in enumerate(es, 1)]
    return " ".join(parts)


def grade_marks(g: str) -> str:
    return " | ".join("●" if x in g else "" for x in "CSO")


def render(kind: str, arg: str, data: dict) -> str:
    cs = data["controls"]
    if kind == "table":
        rows = ["| ID | 소항목 | 보안통제설명 | C | S | O |", "|---|---|---|---|---|---|"]
        rows += [f"| {c['id']} | {c['name']} | {c['desc']} | {grade_marks(c['grades'])} |"
                 for c in cs if c["id"].split("-")[1] == arg]
        if len(rows) == 2:
            raise SystemExit(f"도메인 {arg} 의 통제가 없습니다")
        return "\n".join(rows)
    if kind == "spec":
        out = []
        for c in cs:
            out += [f"### {c['id']} {c['name']}", "", "| 속성 | 내용 |", "|---|---|"]
            for key, name in ATTRS:
                val = render_exceptions(c, data) if key == "exception" else c[key]
                if key == "grade_reason":
                    val = f"{GRADES[c['grades']]}. {val}"
                out.append(f"| {name} | {val} |")
            out.append("")
        return "\n".join(out).rstrip()
    if kind == "checklist":
        names = "·".join(v["name"] for v in data["verdicts"])
        out = [data.get("checklist_intro", "").format(verdicts=names), "",
               "| ID | 확인 방법 | 충족 기준 | 적용 등급 | 결과 |", "|---|---|---|---|---|"]
        for c in cs:
            ok = c["criteria"].replace("충족으로 판정한다", "충족").rstrip(".")
            out.append(f"| {c['id']} | {c['verify']} | {ok} | {'·'.join(c['grades'])} |  |")
        return "\n".join(out)
    if kind == "stage":
        groups: dict[tuple, list[str]] = {}
        for c in cs:
            for st in c["stages"]:
                if st["stage"] == arg:
                    how = ", ".join(stage_how(c, st))
                    groups.setdefault((st["what"], how, st["who"]), []).append(c["id"])
        if not groups:
            raise SystemExit(f"단계 {arg} 에 배정된 통제가 없습니다")
        out = ["| 확인 내용 | 통제항목 | 확인 방법 | 확인 주체 |", "|---|---|---|---|"]
        out += [f"| {w} | {', '.join(ids)} | {h} | {who} |" for (w, h, who), ids in groups.items()]
        return "\n".join(out)
    if kind == "verdicts":
        out = ["| 판정 | 설명 |", "|---|---|"]
        out += [f"| {v['name']} | {v['desc']} |" for v in data["verdicts"]]
        return "\n".join(out)
    if kind == "counts":
        n = {g: sum(1 for c in cs if g in c["grades"]) for g in "CSO"}
        return (f"본 가이드라인의 통제항목은 {len(cs)}개이며 등급별 요구 항목 수는 "
                f"기밀 {n['C']}개, 민감 {n['S']}개, 공개 {n['O']}개이다.")
    raise SystemExit(f"알 수 없는 표지: controls:{kind}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    a = sys.argv[1:]
    if len(a) < 2:
        print(__doc__.split("\n\n")[0])
        return 2
    data = json.loads(Path(a[0]).read_text(encoding="utf-8"))
    path = Path(a[1])
    errs = check(data)
    if errs:
        print(f"검증 실패 {len(errs)}건 — 원고를 쓰지 않습니다")
        for e in errs:
            print("  " + e)
        return 1
    text = path.read_text(encoding="utf-8")
    seen: set[tuple] = set()

    def sub(m: re.Match) -> str:
        seen.add((m.group(2), (m.group(3) or "").strip()))
        body = render(m.group(2), (m.group(3) or "").strip(), data)
        return f"{m.group(1)}\n{body}\n{m.group(5)}"

    new = RX_BLOCK.sub(sub, text)
    tables = {c["id"].split("-")[1] for c in data["controls"]}
    missing = sorted(tables - {arg for k, arg in seen if k == "table"})
    if missing:
        print(f"본문 표지가 없는 도메인: {', '.join(missing)}")
        return 1
    cs = data["controls"]
    n = {g: sum(1 for c in cs if g in c["grades"]) for g in "CSO"}
    print(f"검증 통과 — 통제 {len(cs)}개 (C {n['C']} · S {n['S']} · O {n['O']}), 표지 {len(seen)}곳")
    if "--check" in a:
        return 0
    path.write_text(new, encoding="utf-8")
    print(f"썼습니다: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
