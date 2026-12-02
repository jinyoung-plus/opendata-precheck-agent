"""공공데이터 개방 파일 사전 검수 도구.

규칙 점검과 수정은 모두 결정적 코드로 처리한다.
LLM은 이 도구들을 언제, 어떤 값으로 부를지만 판단한다.
"""
import json
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
from langchain.tools import tool

# ── 규칙 정의 ──────────────────────────────────────────────
DATETIME_OK = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
DATE_OK = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 자동 변환을 시도할 입력 형태: 구분자 있는 날짜 / 8자리 붙여 쓴 날짜 (+ 선택적 시간)
_TIME = r"(?:[ T]+(\d{1,2}):?(\d{2})(?::\d{2})?)?"
_PARSERS = [
    re.compile(r"^(\d{4}|\d{2})[-./](\d{1,2})[-./](\d{1,2})" + _TIME + r"$"),
    re.compile(r"^(\d{4})(\d{2})(\d{2})" + _TIME + r"$"),
]

PII_NAME_HINTS = ["이름", "성명", "담당자", "연락처", "전화", "휴대폰",
                  "이메일", "메일", "주소", "주민", "생년월일"]
PII_VALUE_PATTERNS = {
    "전화번호 형식": re.compile(r"01[016789]-?\d{3,4}-?\d{4}"),
    "이메일 형식": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
}


# ── 내부 함수 (LLM 없이도 테스트 가능) ─────────────────────
def _read(path: str) -> pd.DataFrame:
    # 모든 값을 문자열 그대로 읽고, 빈칸은 ""로 둔다(자동 형변환 방지).
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")


def _column_kind(name: str) -> str | None:
    if name.endswith("일시"):
        return "datetime"
    if name.endswith(("일자", "날짜")):
        return "date"
    return None


def _normalize(value: str, kind: str) -> tuple[str, str | None]:
    """값 하나를 점검한다. 반환: (상태, 제안값)

    상태: "ok"(규칙 준수) / "fixable"(자동 변환 가능) / "manual"(사람 확인 필요)
    """
    value = value.strip()
    if (DATETIME_OK if kind == "datetime" else DATE_OK).match(value):
        return "ok", value

    for parser in _PARSERS:
        m = parser.match(value)
        if not m:
            continue
        year, month, day, hour, minute = m.groups()
        if len(year) == 2:
            year = "20" + year
        if kind == "datetime" and hour is None:
            return "manual", None  # 시간이 없으면 지어내지 않는다
        try:
            dt = datetime(int(year), int(month), int(day),
                          int(hour or 0), int(minute or 0))
        except ValueError:
            return "manual", None  # 13월, 25시처럼 존재하지 않는 값
        fmt = "%Y-%m-%d %H:%M" if kind == "datetime" else "%Y-%m-%d"
        return "fixable", dt.strftime(fmt)

    return "manual", None


def _is_blank(series: pd.Series) -> pd.Series:
    return series.str.strip() == ""


# ── LLM에 공개하는 도구 ────────────────────────────────────
@tool
def inspect_csv(path: str) -> str:
    """CSV 파일을 공공데이터 포털 등록 규칙으로 점검하고 결과를 JSON으로 돌려준다.

    점검 항목: 일시/일자 컬럼 서식, 빈칸, 개인정보 의심 컬럼.
    파일을 수정하지 않는다. 수정 전과 수정 후 확인에 모두 사용한다.

    Args:
        path: 점검할 CSV 파일 경로. 예: data/sample.csv
    """
    df = _read(path)
    report = {
        "파일": path,
        "행수": len(df),
        "컬럼": list(df.columns),
        "서식위반": [],
        "빈칸": {},
        "개인정보의심컬럼": [],
    }

    for col in df.columns:
        blank = _is_blank(df[col])
        if blank.any():
            report["빈칸"][col] = int(blank.sum())

        kind = _column_kind(col)
        if kind:
            for i, value in df.loc[~blank, col].items():
                status, suggestion = _normalize(value, kind)
                if status != "ok":
                    report["서식위반"].append({
                        "행": i + 1, "컬럼": col, "현재값": value,
                        "자동수정": status == "fixable", "제안값": suggestion,
                    })

        reasons = [f"컬럼명에 '{h}' 포함" for h in PII_NAME_HINTS if h in col]
        for label, pattern in PII_VALUE_PATTERNS.items():
            if df[col].str.contains(pattern).any():
                reasons.append(f"값이 {label}")
        if reasons:
            report["개인정보의심컬럼"].append({"컬럼": col, "근거": reasons})

    report["요약"] = {
        "서식위반_건수": len(report["서식위반"]),
        "사람확인필요_건수": sum(not v["자동수정"] for v in report["서식위반"]),
        "빈칸_건수": sum(report["빈칸"].values()),
        "개인정보의심컬럼_수": len(report["개인정보의심컬럼"]),
    }
    return json.dumps(report, ensure_ascii=False)


@tool
def fix_csv(path: str, fill_values: dict[str, str]) -> str:
    """CSV의 서식 위반과 빈칸을 고쳐 '<원본이름>_fixed.csv'로 저장한다. 원본은 건드리지 않는다.

    일시/일자 값은 자동 변환이 가능한 것만 바꾼다. 변환할 수 없는 값과
    개인정보 의심 컬럼은 그대로 두므로, 결과의 '미해결' 항목을 사람에게 보고해야 한다.

    Args:
        path: 원본 CSV 파일 경로. 예: data/sample.csv
        fill_values: 컬럼별 빈칸 대체값. 예: {"비고": "해당없음", "연락처": "미기재"}.
            여기에 없는 컬럼의 빈칸은 "미기재"로 채운다.
    """
    df = _read(path)
    changed, unresolved, filled = 0, [], {}

    for col in df.columns:
        kind = _column_kind(col)
        blank = _is_blank(df[col])

        if kind:
            for i, value in df.loc[~blank, col].items():
                status, suggestion = _normalize(value, kind)
                if status == "fixable":
                    df.at[i, col] = suggestion
                    changed += 1
                elif status == "manual":
                    unresolved.append({"행": i + 1, "컬럼": col, "현재값": value})

        if blank.any():
            fill = fill_values.get(col, "미기재")
            df.loc[blank, col] = fill
            filled[col] = {"건수": int(blank.sum()), "대체값": fill}

    src = Path(path)
    out = src.with_name(f"{src.stem}_fixed.csv")
    df.to_csv(out, index=False, encoding="utf-8-sig")

    return json.dumps({
        "저장파일": out.as_posix(),
        "서식수정_건수": changed,
        "빈칸채움": filled,
        "미해결": unresolved,
    }, ensure_ascii=False)


TOOLS = [inspect_csv, fix_csv]


if __name__ == "__main__":
    # LLM 없이 도구만 단독 점검 (비용 0원)
    def show(title: str, result: str) -> None:
        print(f"\n== {title} ==")
        print(json.dumps(json.loads(result), ensure_ascii=False, indent=2))

    before = inspect_csv.invoke({"path": "data/sample.csv"})
    show("수정 전 요약", json.dumps(json.loads(before)["요약"], ensure_ascii=False))

    show("수정 결과", fix_csv.invoke({"path": "data/sample.csv",
                                    "fill_values": {"비고": "해당없음"}}))

    after = inspect_csv.invoke({"path": "data/sample_fixed.csv"})
    show("수정 후 요약", json.dumps(json.loads(after)["요약"], ensure_ascii=False))